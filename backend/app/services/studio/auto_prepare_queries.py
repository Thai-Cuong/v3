"""Settings & eligibility DB queries for Auto-Prepare Pipeline."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.matching import ProductMatch
from app.models.publishing import UserSetting
from app.models.tiktok import TiktokProduct, TiktokVideo, TiktokVideoProduct


def _parse_bool_setting(raw: Any, default: bool) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    return bool(raw)


def _parse_int_setting(raw: Any, default: int, lo: int, hi: int) -> int:
    if raw is None or isinstance(raw, bool):
        return default
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, val))


async def load_auto_prepare_settings(
    session: AsyncSession,
    user_id: uuid.UUID,
) -> dict[str, Any]:
    """Load `pipeline.auto_prepare_*` and download/mix concurrency limits from `user_settings`."""
    rows = (
        await session.execute(
            select(UserSetting.key, UserSetting.value_json).where(
                UserSetting.user_id == user_id,
                UserSetting.key.in_(
                    (
                        "pipeline.auto_prepare_on_match",
                        "pipeline.auto_prepare_no_cart_videos",
                        "download.max_concurrency",
                        "mix.max_concurrency",
                    )
                ),
            )
        )
    ).all()
    kv = {str(k): v for k, v in rows}
    return {
        "auto_prepare_on_match": _parse_bool_setting(kv.get("pipeline.auto_prepare_on_match"), True),
        "auto_prepare_no_cart_videos": _parse_bool_setting(kv.get("pipeline.auto_prepare_no_cart_videos"), False),
        "download_max_concurrency": _parse_int_setting(kv.get("download.max_concurrency"), 3, 1, 8),
        "mix_max_concurrency": _parse_int_setting(kv.get("mix.max_concurrency"), 2, 1, 6),
    }


def get_online_devices_safe(tunnel: Any, user_id: uuid.UUID) -> list[dict[str, Any]]:
    fn = getattr(tunnel, "get_online_devices", None)
    if not callable(fn):
        return []
    try:
        devices = fn(user_id)
        if not devices:
            devices = fn(str(user_id))
        return list(devices) if isinstance(devices, list) else []
    except Exception:
        return []


async def select_eligible_crawled_videos(
    session: AsyncSession,
    user_id: uuid.UUID,
    unique_vids: list[str],
    *,
    want_no_cart: bool,
    want_matched: bool,
) -> tuple[list[TiktokVideo], str]:
    """Find unmixed crawled videos eligible for auto-prepare (cartless or cross-channel confirmed)."""
    unmixed_videos = list(
        (
            await session.execute(
                select(TiktokVideo).where(
                    TiktokVideo.user_id == user_id,
                    TiktokVideo.video_id.in_(unique_vids),
                    TiktokVideo.local_status != "MIXED",
                )
            )
        )
        .scalars()
        .all()
    )
    if not unmixed_videos:
        return [], "already_mixed"

    unmixed_ids = [str(v.video_id) for v in unmixed_videos]
    link_rows = (
        await session.execute(
            select(TiktokVideoProduct.video_id, TiktokVideoProduct.product_id).where(
                TiktokVideoProduct.user_id == user_id,
                TiktokVideoProduct.video_id.in_(unmixed_ids),
            )
        )
    ).all()
    vid_to_pids: dict[str, set[str]] = {}
    all_pids: set[str] = set()
    for v_id, p_id in link_rows:
        vid_to_pids.setdefault(str(v_id), set()).add(str(p_id))
        all_pids.add(str(p_id))

    confirmed_ext_pids: set[str] = set()
    if want_matched and all_pids:
        confirmed_rows = (
            await session.execute(
                select(TiktokProduct.product_id)
                .join(ProductMatch, ProductMatch.tiktok_product_id == TiktokProduct.id)
                .where(
                    TiktokProduct.user_id == user_id,
                    TiktokProduct.product_id.in_(list(all_pids)),
                    ProductMatch.user_id == user_id,
                    ProductMatch.status == "CONFIRMED",
                )
                .distinct()
            )
        ).scalars().all()
        confirmed_ext_pids = {str(p) for p in confirmed_rows}

    eligible: list[TiktokVideo] = []
    for vid in unmixed_videos:
        v_key = str(vid.video_id)
        pids = vid_to_pids.get(v_key, set())
        if not pids:
            if want_no_cart:
                eligible.append(vid)
        elif want_matched and (pids & confirmed_ext_pids):
            eligible.append(vid)

    if not eligible:
        return [], "no_eligible_videos"
    return eligible, ""


async def select_eligible_confirmed_videos(
    session: AsyncSession,
    user_id: uuid.UUID,
    unique_tp_uuids: list[uuid.UUID],
) -> tuple[list[TiktokVideo], str]:
    """Find unmixed videos linked to strictly CONFIRMED TikTok products."""
    confirmed_tp_ids = list(
        (
            await session.execute(
                select(ProductMatch.tiktok_product_id)
                .where(
                    ProductMatch.user_id == user_id,
                    ProductMatch.tiktok_product_id.in_(unique_tp_uuids),
                    ProductMatch.status == "CONFIRMED",
                )
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    if not confirmed_tp_ids:
        return [], "unconfirmed"

    ext_product_ids = list(
        (
            await session.execute(
                select(TiktokProduct.product_id).where(
                    TiktokProduct.user_id == user_id,
                    TiktokProduct.id.in_(confirmed_tp_ids),
                )
            )
        )
        .scalars()
        .all()
    )
    if not ext_product_ids:
        return [], "no_products"

    linked_video_ids = list(
        (
            await session.execute(
                select(TiktokVideoProduct.video_id)
                .where(
                    TiktokVideoProduct.user_id == user_id,
                    TiktokVideoProduct.product_id.in_(ext_product_ids),
                )
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    if not linked_video_ids:
        return [], "no_linked_videos"

    candidate_videos = list(
        (
            await session.execute(
                select(TiktokVideo).where(
                    TiktokVideo.user_id == user_id,
                    TiktokVideo.video_id.in_(linked_video_ids),
                    TiktokVideo.local_status != "MIXED",
                )
            )
        )
        .scalars()
        .all()
    )
    return candidate_videos, ""
