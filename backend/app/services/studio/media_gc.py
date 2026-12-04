"""Safe Media Lifecycle GC & Instant Missing-Asset Sync helpers (Wave 6 M1 & M5).

Guarantees:
- Never deletes any `asset_id` referenced by an active `PublishJob` (QUEUED/SCHEDULED/PREPARING_MIX/READY/RUNNING/RETRY_WAIT/OUTCOME_UNKNOWN).
- Never deletes `render_jobs` rows (audit history preserved 100%).
- Multi-PC safe: checks `media_assets` across all `device_machine_id`, skips offline PCs safely.
- Best-effort: never fails a Mix or Publish operation if desktop cleanup fails.
"""

from __future__ import annotations

import inspect
import logging
import uuid
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session_factory, with_tenant_tx
from app.models.publishing import PublishJob
from app.models.studio import MediaAsset, RenderJob
from app.models.tiktok import TiktokVideo
from app.services.infra.activity_log import log_activity
from app.services.infra.egress_client import TunnelHubProtocol
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.tunnel_hub import TunnelOfflineError

logger = logging.getLogger(__name__)

ACTIVE_PUBLISH_JOB_STATUSES: tuple[str, ...] = (
    "QUEUED",
    "SCHEDULED",
    "PREPARING_MIX",
    "READY",
    "RUNNING",
    "RETRY_WAIT",
    "OUTCOME_UNKNOWN",
)

MISSING_LOCAL_ASSET_TOKENS: tuple[str, ...] = (
    "source_asset_not_found",
    "local_asset_not_found",
    "asset_not_found",
)


def is_missing_local_asset_error(err_msg: str) -> bool:
    """Detect Desktop Companion missing-file RPC errors (`source_asset_not_found` / `local_asset_not_found`)."""
    low = (err_msg or "").lower()
    return any(tok in low for tok in MISSING_LOCAL_ASSET_TOKENS)


async def _collect_protected_asset_ids_in_tx(
    session: AsyncSession,
    user_id: uuid.UUID,
) -> set[str]:
    rows = (
        await session.execute(
            select(PublishJob.local_asset_id, PublishJob.tiktok_video_id).where(
                PublishJob.user_id == user_id,
                PublishJob.status.in_(ACTIVE_PUBLISH_JOB_STATUSES),
            )
        )
    ).all()

    protected: set[str] = set()
    active_video_ids: set[str] = set()
    for local_asset_id, tiktok_video_id in rows:
        aid = str(local_asset_id or "").strip()
        if aid:
            protected.add(aid)
        vid = str(tiktok_video_id or "").strip()
        if vid:
            active_video_ids.add(vid)

    if active_video_ids:
        vid_rows = (
            await session.execute(
                select(TiktokVideo.asset_id, TiktokVideo.latest_render_asset_id).where(
                    TiktokVideo.user_id == user_id,
                    TiktokVideo.video_id.in_(list(active_video_ids)),
                )
            )
        ).all()
        for src_aid, rnd_aid in vid_rows:
            s_aid = str(src_aid or "").strip()
            if s_aid:
                protected.add(s_aid)
            r_aid = str(rnd_aid or "").strip()
            if r_aid:
                protected.add(r_aid)

    return protected


async def get_protected_asset_ids(
    session: AsyncSession,
    user_id: uuid.UUID,
) -> set[str]:
    """Return all `asset_id`s protected by active `PublishJob`s for `user_id` under FORCE RLS."""
    async with with_tenant_tx(session, user_id):
        return await _collect_protected_asset_ids_in_tx(session, user_id)


async def prune_superseded_renders(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    video_id: str,
    keep_asset_id: str,
    tunnel: TunnelHubProtocol | None,
) -> dict[str, Any]:
    """Best-effort delete superseded RENDER assets on online PCs + `media_assets` (keeps `render_jobs` & protected jobs)."""
    clean_video_id = str(video_id or "").strip()
    clean_keep_id = str(keep_asset_id or "").strip()
    removed: list[str] = []
    skipped_protected: list[str] = []
    skipped_offline: list[str] = []
    errors: list[str] = []

    if not clean_video_id:
        return {
            "video_id": clean_video_id,
            "keep_asset_id": clean_keep_id,
            "removed": removed,
            "skipped_protected": skipped_protected,
            "skipped_offline": skipped_offline,
            "errors": errors,
        }

    if session.in_transaction():
        await session.commit()

    asset_targets: list[tuple[str, str]] = []
    async with with_tenant_tx(session, user_id):
        protected_ids = await _collect_protected_asset_ids_in_tx(session, user_id)

        rj_rows = (
            await session.execute(
                select(RenderJob.output_asset_id).where(
                    RenderJob.user_id == user_id,
                    RenderJob.video_id == clean_video_id,
                    RenderJob.output_asset_id != "",
                )
            )
        ).scalars().all()

        candidate_ids: list[str] = []
        seen_candidates: set[str] = set()
        for raw_aid in rj_rows:
            aid = str(raw_aid or "").strip()
            if not aid or aid == clean_keep_id or aid in seen_candidates:
                continue
            seen_candidates.add(aid)
            if aid in protected_ids:
                skipped_protected.append(aid)
            else:
                candidate_ids.append(aid)

        if candidate_ids:
            ma_rows = (
                await session.execute(
                    select(MediaAsset.device_machine_id, MediaAsset.asset_id).where(
                        MediaAsset.user_id == user_id,
                        MediaAsset.kind == "RENDER",
                        MediaAsset.asset_id.in_(candidate_ids),
                    )
                )
            ).all()
            asset_targets = [(str(mid), str(aid)) for mid, aid in ma_rows]

    if session.in_transaction():
        await session.commit()

    confirmed_removed_pairs: list[tuple[str, str]] = []
    is_online_fn = getattr(tunnel, "is_online", None) if tunnel is not None else None

    for machine_id, asset_id in asset_targets:
        if tunnel is None:
            skipped_offline.append(asset_id)
            continue
        if callable(is_online_fn):
            try:
                if not is_online_fn(user_id, machine_id):
                    skipped_offline.append(asset_id)
                    continue
            except Exception:
                skipped_offline.append(asset_id)
                continue

        try:
            rpc_res = await tunnel.dispatch(
                user_id=user_id,
                action="delete_asset",
                payload={"asset_id": asset_id},
                target_machine_id=machine_id,
                timeout_sec=10.0,
            )
            if isinstance(rpc_res, dict) and rpc_res.get("ok") is False:
                err_txt = str(rpc_res.get("error") or "")
                low_err = err_txt.lower()
                if "asset_not_found" in low_err or "not found" in low_err:
                    confirmed_removed_pairs.append((machine_id, asset_id))
                else:
                    errors.append(f"{machine_id}:{asset_id}:{err_txt}")
            else:
                confirmed_removed_pairs.append((machine_id, asset_id))
        except TunnelOfflineError:
            skipped_offline.append(asset_id)
        except Exception as exc:
            low_exc = str(exc).lower()
            if "asset_not_found" in low_exc or "not found" in low_exc:
                confirmed_removed_pairs.append((machine_id, asset_id))
            elif "offline" in low_exc:
                skipped_offline.append(asset_id)
            else:
                logger.warning(
                    "prune_superseded_renders delete_asset failed user=%s machine=%s asset=%s: %s",
                    user_id,
                    machine_id,
                    asset_id,
                    exc,
                )
                errors.append(f"{machine_id}:{asset_id}:{exc}")

    if confirmed_removed_pairs:
        async with with_tenant_tx(session, user_id):
            for machine_id, asset_id in confirmed_removed_pairs:
                await session.execute(
                    delete(MediaAsset).where(
                        MediaAsset.user_id == user_id,
                        MediaAsset.kind == "RENDER",
                        MediaAsset.device_machine_id == machine_id,
                        MediaAsset.asset_id == asset_id,
                    )
                )
                removed.append(asset_id)
        if session.in_transaction():
            await session.commit()

    if errors:
        await log_activity(
            user_id,
            area="mix",
            level="WARNING",
            action_status="CLEANUP_FAILED",
            message=f"Dọn bản Mix cũ trên máy tính gặp {len(errors)} lỗi ({errors[0][:180]}).",
            video_id=clean_video_id,
        )
    return {
        "video_id": clean_video_id,
        "keep_asset_id": clean_keep_id,
        "removed": removed,
        "skipped_protected": skipped_protected,
        "skipped_offline": skipped_offline,
        "errors": errors,
    }


async def prune_superseded_renders_for_completed_job(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    tiktok_video_id: str,
    job_local_asset_id: str,
    tunnel: TunnelHubProtocol | None,
) -> dict[str, Any] | None:
    """Best-effort prune old render assets after a PublishJob completes/cancels/deletes."""
    vid = str(tiktok_video_id or "").strip()
    if not vid:
        return None
    try:
        if session.in_transaction():
            await session.commit()
        latest_render_id = ""
        async with with_tenant_tx(session, user_id):
            video = (
                await session.execute(
                    select(TiktokVideo.latest_render_asset_id).where(
                        TiktokVideo.user_id == user_id,
                        TiktokVideo.video_id == vid,
                    )
                )
            ).scalar_one_or_none()
            if isinstance(video, str):
                latest_render_id = video.strip()
        if session.in_transaction():
            await session.commit()

        if latest_render_id and str(job_local_asset_id or "").strip() != latest_render_id:
            return await prune_superseded_renders(
                session,
                user_id,
                video_id=vid,
                keep_asset_id=latest_render_id,
                tunnel=tunnel,
            )
    except Exception as exc:
        logger.warning(
            "prune_superseded_renders_for_completed_job ignored error user=%s video=%s: %s",
            user_id,
            vid,
            exc,
        )
    return None


async def trigger_missing_asset_sync(
    tunnel: Any,
    *,
    user_id: uuid.UUID,
    machine_id: str,
    realtime_hub: RealtimeHub | None = None,
    session_factory: Any | None = None,
) -> dict[str, Any] | None:
    """Best-effort trigger `tunnel.sync_assets_on_connect(...)` immediately on cleanup or missing local file."""
    clean_mid = str(machine_id or "").strip()
    if tunnel is None or not clean_mid:
        return None
    sync_fn = getattr(tunnel, "sync_assets_on_connect", None)
    if not callable(sync_fn):
        return None
    try:
        call_res = sync_fn(
            user_id=user_id,
            machine_id=clean_mid,
            session_factory=session_factory or get_session_factory(),
            realtime_hub=realtime_hub,
        )
        resolved = await call_res if inspect.isawaitable(call_res) else call_res
        return resolved if isinstance(resolved, dict) else None
    except Exception as exc:
        logger.warning(
            "trigger_missing_asset_sync ignored error user=%s machine=%s: %s",
            user_id,
            clean_mid,
            exc,
        )
        return None
