"""ARQ background worker for pre-warming 3-Layer 76B Shopee device profiles (zero `mv` on disk)."""

from __future__ import annotations

import asyncio
import logging
import random
import re
import secrets
from typing import Any

from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.database import get_session_factory
from app.core.redis_client import get_redis_queue
from app.models.shopee import PrewarmedProfile
from app.services.infra.signer_client import SignerClient, get_signer_client

logger = logging.getLogger(__name__)

REQUIRED_B1_LEN = 76
PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
PREWARMER_LOCK_KEY = "svs:lock:profile_prewarmer"
PREWARMER_LOCK_TTL_SEC = 330
DEFAULT_PREWARMER_MAX_BATCH = 2


def get_prewarmer_lock_key() -> str:
    return get_settings().prefixed_key("lock:profile_prewarmer")

_RELEASE_LOCK_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""

# 12 Android hardware templates synchronized 1:1 with `signer-pool/device_gen_3layer.py`
HARDWARE_TEMPLATES: dict[str, dict[str, Any]] = {
    "samsung_s23_ultra_SM_S918B": {"short": "s23u", "model": "SM-S918B", "weight_pct": 12},
    "samsung_s22_ultra_SM_S908U1": {"short": "s22u", "model": "SM-S908U1", "weight_pct": 10},
    "samsung_s24_ultra_SM_S928B": {"short": "s24u", "model": "SM-S928B", "weight_pct": 8},
    "samsung_a54_SM_A546E": {"short": "a54", "model": "SM-A546E", "weight_pct": 7},
    "samsung_a55_SM_A556E": {"short": "a55", "model": "SM-A556E", "weight_pct": 5},
    "xiaomi_13_pro_2210132G": {"short": "x13p", "model": "2210132G", "weight_pct": 10},
    "xiaomi_14_23127PN0CG": {"short": "x14", "model": "23127PN0CG", "weight_pct": 8},
    "redmi_note13_pro_2312DRA50G": {"short": "rn13p", "model": "2312DRA50G", "weight_pct": 12},
    "oppo_find_x6_pro_PGEM10": {"short": "fx6p", "model": "PGEM10", "weight_pct": 8},
    "oppo_reno10_pro_CPH2525": {"short": "r10p", "model": "CPH2525", "weight_pct": 8},
    "vivo_x100_pro_V2309A": {"short": "vx100", "model": "V2309A", "weight_pct": 6},
    "google_pixel_8_pro": {"short": "px8p", "model": "Pixel 8 Pro", "weight_pct": 6},
}


# Qualcomm Adreno templates verified 100% live b1_len == 76 against Shopee /v3/shpsec/report
LIVE_VERIFIED_76B_HW_KEYS: tuple[str, ...] = (
    "samsung_s23_ultra_SM_S918B",
    "samsung_s22_ultra_SM_S908U1",
    "samsung_s24_ultra_SM_S928B",
    "xiaomi_13_pro_2210132G",
    "xiaomi_14_23127PN0CG",
    "redmi_note13_pro_2312DRA50G",
    "oppo_find_x6_pro_PGEM10",
    "oppo_reno10_pro_CPH2525",
)


def pick_weighted_hw_key(rng: random.Random | None = None) -> str:
    keys = list(LIVE_VERIFIED_76B_HW_KEYS)
    weights = [int(HARDWARE_TEMPLATES[k]["weight_pct"]) for k in keys]
    chooser = rng or random
    return chooser.choices(keys, weights=weights, k=1)[0]


def generate_prewarmed_profile_name(hw_key: str) -> str:
    meta = HARDWARE_TEMPLATES.get(hw_key)
    short = str(meta["short"]) if meta else "dev"
    suffix = secrets.token_hex(4)
    name = f"pw_{short}_{suffix}"
    if not PROFILE_NAME_RE.fullmatch(name):
        raise ValueError(f"Generated invalid profile name: {name}")
    return name


async def _release_prewarmer_lock(redis_client: Any, lock_key: str, lock_owner: str) -> None:
    try:
        if hasattr(redis_client, "eval"):
            await redis_client.eval(_RELEASE_LOCK_LUA, 1, lock_key, lock_owner)
        else:
            current = await redis_client.get(lock_key)
            if isinstance(current, bytes):
                current = current.decode("utf-8", errors="ignore")
            if current == lock_owner:
                await redis_client.delete(lock_key)
    except Exception as exc:
        logger.warning("Prewarmer failed to release Redis lock %s: %s", lock_key, exc)


async def run_profile_prewarmer(
    ctx: dict[str, Any] | None = None,
    *,
    min_ready: int = 10,
    target_ready: int = 15,
    max_batch: int = DEFAULT_PREWARMER_MAX_BATCH,
    signer_client: SignerClient | None = None,
    session_factory: Any | None = None,
    redis_client: Any | None = None,
    pause_sec: float = 2.0,
) -> dict[str, Any]:
    """Maintain a READY pool of 3-Layer 76B device profiles in PostgreSQL without renaming dirs on disk.

    Acquires a Redis distributed lock (`SET svs:lock:profile_prewarmer <owner> NX EX 330`)
    and bounds default `max_batch=2` (2 * 95s = 190s) so overlapping 5-minute cron cycles
    never stampede `PROVISION_WORKERS=1` or exceed `WorkerSettings.job_timeout=360`.
    """
    _ = ctx
    lock_client = redis_client if redis_client is not None else get_redis_queue()
    lock_key = get_prewarmer_lock_key()
    lock_owner = secrets.token_hex(16)
    acquired = await lock_client.set(
        lock_key,
        lock_owner,
        nx=True,
        ex=PREWARMER_LOCK_TTL_SEC,
    )
    if not acquired:
        logger.info("Prewarmer skipped cycle because distributed lock %s is already held.", lock_key)
        return {
            "ready_before": 0,
            "provisioned": 0,
            "failed": 0,
            "ready_after": 0,
            "profiles": [],
            "skipped_locked": True,
        }

    try:
        factory = session_factory or get_session_factory()
        client = signer_client or get_signer_client()

        async with factory() as session:
            ready_before = int(
                (
                    await session.execute(
                        select(func.count(PrewarmedProfile.profile_name)).where(
                            PrewarmedProfile.status == "READY"
                        )
                    )
                ).scalar_one()
                or 0
            )

        if ready_before >= min_ready:
            return {
                "ready_before": ready_before,
                "provisioned": 0,
                "failed": 0,
                "ready_after": ready_before,
                "profiles": [],
            }

        needed = max(0, target_ready - ready_before)
        batch_size = min(max(0, int(max_batch)), needed)

        created_names: list[str] = []
        failed_count = 0

        for idx in range(batch_size):
            hw_key = pick_weighted_hw_key()
            profile_name = generate_prewarmed_profile_name(hw_key)
            seed_id = secrets.randbelow(899_999_999) + 100_000_000
            try:
                resp = await client.provision_profile(
                    profile_name=profile_name,
                    seed_id=seed_id,
                    hw_key=hw_key,
                )
                b1_len = int(resp.get("b1_len") or 0)
                if b1_len != REQUIRED_B1_LEN:
                    logger.warning(
                        "Prewarmer rejected profile %s due to invalid b1_len=%s (required 76)",
                        profile_name,
                        b1_len,
                    )
                    failed_count += 1
                    continue

                hw_model = str(resp.get("device_model") or HARDWARE_TEMPLATES[hw_key]["model"])
                android_id = str(resp.get("android_id") or "")

                async with factory() as session, session.begin():
                    session.add(
                        PrewarmedProfile(
                            profile_name=profile_name,
                            hw_key=hw_key,
                            hw_model=hw_model,
                            android_id=android_id,
                            b1_len=REQUIRED_B1_LEN,
                            status="READY",
                        )
                    )
                created_names.append(profile_name)
            except Exception as exc:
                logger.warning("Prewarmer failed to provision %s (%s): %s", profile_name, hw_key, exc)
                failed_count += 1

            if pause_sec > 0 and idx + 1 < batch_size:
                await asyncio.sleep(pause_sec)

        async with factory() as session:
            ready_after = int(
                (
                    await session.execute(
                        select(func.count(PrewarmedProfile.profile_name)).where(
                            PrewarmedProfile.status == "READY"
                        )
                    )
                ).scalar_one()
                or 0
            )

        return {
            "ready_before": ready_before,
            "provisioned": len(created_names),
            "failed": failed_count,
            "ready_after": ready_after,
            "profiles": created_names,
        }
    finally:
        await _release_prewarmer_lock(lock_client, lock_key, lock_owner)
