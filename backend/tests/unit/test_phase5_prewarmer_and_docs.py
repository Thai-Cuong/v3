"""Phase 5 Verification Suite (TC-R5.6): Prewarmer `list_templates` SSOT, caching, graceful restart & Docs Hygiene."""

from __future__ import annotations

import ast
import asyncio
import hmac
import json
import socket
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session_factory
from app.core.redis_client import get_redis_queue
from app.models.shopee import PrewarmedProfile
from app.services.infra.signer_client import SignerClient
from app.workers.profile_prewarmer import (
    get_prewarmer_lock_key,
    reset_template_cache,
    run_profile_prewarmer,
)

V3_ROOT = Path(__file__).resolve().parents[3]
PREWARMER_PATH = V3_ROOT / "backend" / "app" / "workers" / "profile_prewarmer.py"
DOCS_DIR = V3_ROOT / "docs"

_SAMPLE_12_TEMPLATES: list[dict[str, Any]] = [
    {"hw_key": "samsung_s23_ultra_SM_S918B", "short": "s23u", "model": "SM-S918B", "weight_pct": 12, "live_verified_76b": True},
    {"hw_key": "samsung_s22_ultra_SM_S908U1", "short": "s22u", "model": "SM-S908U1", "weight_pct": 10, "live_verified_76b": True},
    {"hw_key": "samsung_s24_ultra_SM_S928B", "short": "s24u", "model": "SM-S928B", "weight_pct": 8, "live_verified_76b": True},
    {"hw_key": "samsung_a54_SM_A546E", "short": "a54", "model": "SM-A546E", "weight_pct": 7, "live_verified_76b": False},
    {"hw_key": "samsung_a55_SM_A556E", "short": "a55", "model": "SM-A556E", "weight_pct": 5, "live_verified_76b": False},
    {"hw_key": "xiaomi_13_pro_2210132G", "short": "x13p", "model": "2210132G", "weight_pct": 10, "live_verified_76b": True},
    {"hw_key": "xiaomi_14_23127PN0CG", "short": "x14", "model": "23127PN0CG", "weight_pct": 8, "live_verified_76b": True},
    {"hw_key": "redmi_note13_pro_2312DRA50G", "short": "rn13p", "model": "2312DRA50G", "weight_pct": 12, "live_verified_76b": True},
    {"hw_key": "oppo_find_x6_pro_PGEM10", "short": "fx6p", "model": "PGEM10", "weight_pct": 8, "live_verified_76b": True},
    {"hw_key": "oppo_reno10_pro_CPH2525", "short": "r10p", "model": "CPH2525", "weight_pct": 8, "live_verified_76b": True},
    {"hw_key": "vivo_x100_pro_V2309A", "short": "vx100", "model": "V2309A", "weight_pct": 6, "live_verified_76b": False},
    {"hw_key": "google_pixel_8_pro", "short": "px8p", "model": "Pixel 8 Pro", "weight_pct": 6, "live_verified_76b": False},
]


@asynccontextmanager
async def _ephemeral_signer_for_prewarmer(secret: str) -> AsyncIterator[tuple[str, int, dict[str, int]]]:
    counts = {"list_templates": 0, "provision_profile": 0}
    by_key = {t["hw_key"]: t for t in _SAMPLE_12_TEMPLATES}

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                req = json.loads(line.decode("utf-8"))
                provided = str(req.get("secret") or "")
                if secret and not hmac.compare_digest(provided, secret):
                    resp: dict[str, Any] = {"ok": False, "error": "unauthorized"}
                elif req.get("action") == "list_templates":
                    counts["list_templates"] += 1
                    resp = {"ok": True, "templates": list(_SAMPLE_12_TEMPLATES)}
                elif req.get("action") == "provision_profile":
                    counts["provision_profile"] += 1
                    inp = req.get("input") or {}
                    hw_key = str(inp.get("hw_key") or "")
                    resp = {
                        "ok": True,
                        "profile_name": str(inp.get("profile_name") or ""),
                        "b1_len": 76,
                        "is_3layer_76b": True,
                        "search_ready": True,
                        "device_model": str(by_key[hw_key]["model"]),
                        "android_id": f"aid_{inp.get('seed_id')}",
                    }
                else:
                    resp = {"ok": False, "error": "unknown_action"}
                if req.get("req_id"):
                    resp["req_id"] = req["req_id"]
                writer.write((json.dumps(resp) + "\n").encode("utf-8"))
                await writer.drain()
        finally:
            writer.close()
            with suppress(Exception):
                await writer.wait_closed()

    server = await asyncio.start_server(_handle, "127.0.0.1", 0)
    host, port = server.sockets[0].getsockname()[:2]
    try:
        yield str(host), int(port), counts
    finally:
        server.close()
        await server.wait_closed()


def test_tcr56_prewarmer_has_zero_hardcoded_hardware_templates() -> None:
    src = PREWARMER_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(PREWARMER_PATH))
    defined_names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    defined_names.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            defined_names.add(node.target.id)

    assert "HARDWARE_TEMPLATES" not in defined_names, "profile_prewarmer.py must NOT duplicate HARDWARE_TEMPLATES"
    assert "LIVE_VERIFIED_76B_HW_KEYS" not in defined_names, "profile_prewarmer.py must NOT duplicate LIVE_VERIFIED_76B_HW_KEYS"
    assert "samsung_s23_ultra_SM_S918B" not in src


async def test_tcr56_prewarmer_list_templates_cache_and_graceful_restart(
    db_session: AsyncSession,
) -> None:
    reset_template_cache()
    secret = "tcr56-prewarm-" + uuid.uuid4().hex[:10]

    # 1. Signer unavailable / restarting (closed port) -> graceful skip, zero crash, Redis lock released
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        closed_port = int(s.getsockname()[1])

    offline_client = SignerClient(host="127.0.0.1", port=closed_port, secret=secret, connect_timeout=0.5, read_timeout=1.0)
    try:
        skipped = await run_profile_prewarmer(
            min_ready=3,
            target_ready=5,
            max_batch=2,
            signer_client=offline_client,
            session_factory=get_session_factory(),
            pause_sec=0.0,
        )
        assert skipped["provisioned"] == 0
        assert skipped["failed"] == 0
        assert skipped.get("skipped_signer_unavailable") is True
        assert await get_redis_queue().get(get_prewarmer_lock_key()) is None
    finally:
        await offline_client.close()

    # 2. Live TCP `list_templates` fetched once and cached across consecutive prewarmer ticks
    async with _ephemeral_signer_for_prewarmer(secret) as (host, port, counts):
        client = SignerClient(host=host, port=port, secret=secret)
        try:
            r1 = await run_profile_prewarmer(
                min_ready=4,
                target_ready=6,
                max_batch=1,
                signer_client=client,
                session_factory=get_session_factory(),
                pause_sec=0.0,
            )
            assert r1["provisioned"] == 1
            assert counts["list_templates"] == 1
            assert counts["provision_profile"] == 1

            r2 = await run_profile_prewarmer(
                min_ready=4,
                target_ready=6,
                max_batch=1,
                signer_client=client,
                session_factory=get_session_factory(),
                pause_sec=0.0,
            )
            assert r2["provisioned"] == 1
            assert counts["list_templates"] == 1, "10-min template cache must prevent duplicate list_templates RPC"
            assert counts["provision_profile"] == 2
        finally:
            await client.close()

    rows = (await db_session.execute(select(PrewarmedProfile))).scalars().all()
    assert len(rows) == 2
    live_keys = {t["hw_key"] for t in _SAMPLE_12_TEMPLATES if t["live_verified_76b"]}
    assert all(r.hw_key in live_keys and r.b1_len == 76 and r.status == "READY" for r in rows)


def test_tcr56_docs_01_to_12_superseded_banners_and_readme() -> None:
    expected_prefixes = [f"{i:02d}_" for i in range(1, 13)]
    matched_files: list[Path] = []
    for prefix in expected_prefixes:
        found = sorted(DOCS_DIR.glob(f"{prefix}*.md"))
        assert len(found) == 1, f"Expected exactly 1 doc matching {prefix}*.md, found {found}"
        doc_path = found[0]
        matched_files.append(doc_path)
        top_lines = "\n".join(doc_path.read_text(encoding="utf-8").splitlines()[:5])
        assert "[LEGACY / SUPERSEDED BY DOC 13–15]" in top_lines, (
            f"{doc_path.name} missing [LEGACY / SUPERSEDED BY DOC 13–15] banner at top"
        )

    assert len(matched_files) == 12
    readme_text = (DOCS_DIR / "README.md").read_text(encoding="utf-8")
    assert "[LEGACY / SUPERSEDED BY DOC 13–15]" in readme_text
    assert "sẽ được gắn banner" not in readme_text
