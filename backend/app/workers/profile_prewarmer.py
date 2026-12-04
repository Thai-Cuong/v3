"""ARQ background worker for pre-warming 3-Layer 76B Shopee device profiles (zero `mv` on disk)."""

from __future__ import annotations

import asyncio
import logging
import random
import re
import secrets
import time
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
TEMPLATE_CACHE_TTL_SEC = 600.0

_template_cache: list[dict[str, Any]] | None = None
_template_cache_expires_at: float = 0.0


def get_prewarmer_lock_key() -> str:
    return get_settings().prefixed_key("lock:profile_prewarmer")


def reset_template_cache() -> None:
    """Clear the in-process `list_templates` cache (for tests or forced refresh)."""
    global _template_cache, _template_cache_expires_at
    _template_cache = None
    _template_cache_expires_at = 0.0


_RELEASE_LOCK_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


def _normalize_templates(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        hw_key = str(item.get("hw_key") or "").strip()
        if not hw_key:
            continue
        short = str(item.get("short") or "dev").strip() or "dev"
        model = str(item.get("model") or "").strip()
        weight_pct = max(1, int(item.get("weight_pct") or 1))
        live_verified = bool(item.get("live_verified_76b"))
        normalized.append(
            {
                "hw_key": hw_key,
                "short": short,
                "model": model,
                "weight_pct": weight_pct,
                "live_verified_76b": live_verified,
            }
        )
    return normalized


async def fetch_signer_templates(
    client: SignerClient,
    *,
    force_refresh: bool = False,
) -> list[dict[str, Any]]:
    """Fetch SSOT hardware templates via TCP RPC `list_templates` with a 10-minute in-memory cache."""
    global _template_cache, _template_cache_expires_at
    now = time.monotonic()
    if not force_refresh and _template_cache and now < _template_cache_expires_at:
        return [dict(item) for item in _template_cache]

    raw = await client.list_templates()
    normalized = _normalize_templates(raw)
    if not normalized:
        raise ValueError("signer_returned_empty_templates")

    _template_cache = normalized
    _template_cache_expires_at = now + TEMPLATE_CACHE_TTL_SEC
    return [dict(item) for item in normalized]


def pick_weighted_hw_key(
    templates: list[dict[str, Any]],
    rng: random.Random | None = None,
) -> str:
    """Pick a weighted `hw_key` strictly from live-verified 76B templates returned by `signer-pool`."""
    eligible = [t for t in templates if t.get("live_verified_76b")]
    if not eligible:
        eligible = list(templates)
    if not eligible:
        raise ValueError("no_templates_available")
    keys = [str(t["hw_key"]) for t in eligible]
    weights = [max(1, int(t.get("weight_pct") or 1)) for t in eligible]
    chooser = rng or random
    return chooser.choices(keys, weights=weights, k=1)[0]


def generate_prewarmed_profile_name(
    hw_key: str,
    templates_by_key: dict[str, dict[str, Any]] | None = None,
) -> str:
    meta = (templates_by_key or {}).get(hw_key)
    short = str(meta.get("short") or "dev") if meta else "dev"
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

    Acquires a Redis distributed lock (`SET svs:lock:profile_prewarmer <owner> NX EX 330`),
    loads SSOT hardware templates via `signer-pool` TCP RPC `list_templates` (10-min cache,
    gracefully skipping the tick if signer-pool is restarting), and bounds default `max_batch=2`
    so overlapping 5-minute cron cycles never stampede `PROVISION_WORKERS=1`.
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

        try:
            templates = await fetch_signer_templates(client)
        except Exception as exc:
            logger.warning(
                "Prewarmer skipped cycle because signer-pool list_templates failed: %s",
                exc,
            )
            return {
                "ready_before": ready_before,
                "provisioned": 0,
                "failed": 0,
                "ready_after": ready_before,
                "profiles": [],
                "skipped_signer_unavailable": True,
            }

        templates_by_key = {str(t["hw_key"]): t for t in templates}
        needed = max(0, target_ready - ready_before)
        batch_size = min(max(0, int(max_batch)), needed)

        created_names: list[str] = []
        failed_count = 0

        for idx in range(batch_size):
            hw_key = pick_weighted_hw_key(templates)
            profile_name = generate_prewarmed_profile_name(hw_key, templates_by_key)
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

                hw_model = str(resp.get("device_model") or templates_by_key[hw_key]["model"])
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
