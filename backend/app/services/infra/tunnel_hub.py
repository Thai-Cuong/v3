"""In-memory Multi-PC Desktop Companion WebSocket Tunnel Hub (JSON-RPC Multiplexed + Redis Presence)."""

from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, or_, select

from app.core.database import with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.logging import get_correlation_id, get_log_context
from app.core.redis_client import (
    clear_desktop_online,
    refresh_desktop_online,
    set_desktop_online,
)
from app.models.studio import MediaAsset
from app.models.tiktok import TiktokVideo
from app.services.infra.activity_log import log_activity
from app.services.infra.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.infra.tunnel_proxy_client import get_action_timeouts

logger = logging.getLogger(__name__)

DISK_BOUND_ACTIONS: frozenset[str] = frozenset(
    {
        "mix",
        "probe",
        "extract_frame",
        "upload_cdn",
        "delete_asset",
    }
)


class TunnelOfflineError(AppError):
    """Raised when the target desktop machine (or any desktop for the user) is offline."""

    def __init__(self, message: str, *, machine_id: str | None = None) -> None:
        super().__init__(
            status_code=503,
            code=ErrorCode.DESKTOP_OFFLINE,
            message=message,
            details={"machine_id": machine_id} if machine_id else {},
        )


class TunnelRpcError(AppError):
    """Raised when a Desktop Companion RPC returns `ok=False` or times out."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 502,
        code: str = "DESKTOP_RPC_ERROR",
        action: str = "",
        machine_id: str = "",
    ) -> None:
        super().__init__(
            status_code=status_code,
            code=code,
            message=message,
            details={"action": action, "machine_id": machine_id},
        )


@dataclass
class DesktopConnection:
    user_id: str
    machine_id: str
    hostname: str
    websocket: Any
    preview_token: str = ""
    preview_addr: str = ""
    connected_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    pending: dict[str, asyncio.Future[dict[str, Any]]] = field(default_factory=dict)


class TunnelHub:
    """Multiplexed JSON-RPC hub storing `/ws/desktop` sockets in RAM & syncing presence to Redis Queue."""

    def __init__(self, *, realtime_hub: RealtimeHub | None = None) -> None:
        self._connections: dict[tuple[str, str], DesktopConnection] = {}
        self._known_hostnames: dict[tuple[str, str], str] = {}
        self._realtime_hub = realtime_hub

    async def register(
        self,
        *,
        user_id: str | uuid.UUID,
        machine_id: str,
        hostname: str,
        websocket: Any,
        preview_token: str = "",
        preview_addr: str = "",
    ) -> DesktopConnection:
        uid = str(user_id)
        key = (uid, machine_id)
        if hostname:
            self._known_hostnames[key] = hostname

        conn = DesktopConnection(
            user_id=uid,
            machine_id=machine_id,
            hostname=hostname or machine_id,
            websocket=websocket,
            preview_token=preview_token,
            preview_addr=preview_addr,
        )
        # Register new connection BEFORE closing old socket so old socket's finally-block sees is_online=True
        existing = self._connections.get(key)
        self._connections[key] = conn
        if existing is not None:
            self._fail_pending(
                existing,
                TunnelOfflineError("Kết nối máy tính đã được thay thế bởi phiên mới.", machine_id=machine_id),
            )
            with suppress(Exception):
                await existing.websocket.close(code=4009, reason="Replaced by newer session")
        with suppress(Exception):
            await set_desktop_online(uid, machine_id, hostname=conn.hostname)
        return conn

    async def refresh_presence(self, user_id: str | uuid.UUID, machine_id: str) -> None:
        uid = str(user_id)
        conn = self._connections.get((uid, machine_id))
        if conn is None:
            return
        with suppress(Exception):
            await refresh_desktop_online(uid, machine_id, hostname=conn.hostname)

    def _schedule_clear_presence(self, uid: str, machine_id: str) -> None:
        with suppress(RuntimeError):
            loop = asyncio.get_running_loop()
            loop.create_task(self._clear_presence_safe(uid, machine_id))

    @staticmethod
    async def _clear_presence_safe(uid: str, machine_id: str) -> None:
        with suppress(Exception):
            await clear_desktop_online(uid, machine_id)

    def unregister(
        self,
        user_id: str | uuid.UUID,
        machine_id: str,
        *,
        websocket: Any | None = None,
    ) -> bool:
        uid = str(user_id)
        key = (uid, machine_id)
        current = self._connections.get(key)
        if current is None:
            return False
        if websocket is not None and current.websocket is not websocket:
            return False
        self._connections.pop(key, None)
        self._fail_pending(
            current,
            TunnelOfflineError(
                f"Máy tính {current.hostname} đang lưu video này hiện offline",
                machine_id=machine_id,
            ),
        )
        self._schedule_clear_presence(uid, machine_id)
        return True

    def _fail_pending(self, conn: DesktopConnection, exc: Exception) -> None:
        pending_items = list(conn.pending.values())
        conn.pending.clear()
        for fut in pending_items:
            if not fut.done():
                fut.set_exception(exc)

    def handle_message(
        self,
        user_id: str | uuid.UUID,
        machine_id: str,
        frame: dict[str, Any],
    ) -> bool:
        uid = str(user_id)
        conn = self._connections.get((uid, machine_id))
        if conn is None:
            return False
        rpc_id = frame.get("id")
        if not isinstance(rpc_id, str) or not rpc_id:
            return False
        fut = conn.pending.pop(rpc_id, None)
        if fut is None or fut.done():
            return False
        fut.set_result(frame)
        return True

    def is_online(self, user_id: str | uuid.UUID, machine_id: str) -> bool:
        return (str(user_id), machine_id) in self._connections

    def get_online_devices(self, user_id: str | uuid.UUID) -> list[dict[str, Any]]:
        uid = str(user_id)
        result: list[dict[str, Any]] = []
        for (conn_uid, _), conn in self._connections.items():
            if conn_uid == uid:
                result.append(
                    {
                        "machine_id": conn.machine_id,
                        "hostname": conn.hostname,
                        "preview_addr": conn.preview_addr,
                        "preview_token": conn.preview_token,
                        "connected_at": conn.connected_at.isoformat(),
                        "online": True,
                    }
                )
        return result

    def get_ephemeral_preview(self, user_id: str | uuid.UUID, machine_id: str) -> tuple[str, str]:
        conn = self._connections.get((str(user_id), machine_id))
        if conn is None:
            return ("", "")
        return (conn.preview_addr, conn.preview_token)

    def get_connected_at(self, user_id: str | uuid.UUID, machine_id: str) -> datetime | None:
        conn = self._connections.get((str(user_id), machine_id))
        if conn is None:
            return None
        return conn.connected_at

    def _select_connection(
        self,
        uid: str,
        *,
        action: str,
        target_machine_id: str | None,
    ) -> DesktopConnection:
        _ = action
        if target_machine_id:
            conn = self._connections.get((uid, target_machine_id))
            if conn is None:
                label = self._known_hostnames.get((uid, target_machine_id)) or target_machine_id
                raise TunnelOfflineError(
                    f"Máy tính {label} đang lưu video này hiện offline",
                    machine_id=target_machine_id,
                )
            return conn

        candidates = [
            conn for (conn_uid, _), conn in self._connections.items() if conn_uid == uid
        ]
        if not candidates:
            raise TunnelOfflineError(
                "App máy tính chưa kết nối. Hãy mở ShopeeVideo.exe.",
            )
        candidates.sort(key=lambda c: c.connected_at)
        return candidates[0]

    async def dispatch(
        self,
        *,
        user_id: str | uuid.UUID,
        action: str,
        payload: dict[str, Any],
        target_machine_id: str | None = None,
        timeout_sec: float | None = None,
        message_id: str | None = None,
        correlation_id: str | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        uid = str(user_id)
        conn = self._select_connection(uid, action=action, target_machine_id=target_machine_id)

        default_cmd_timeout, _ = get_action_timeouts(action)
        effective_timeout = float(timeout_sec) if timeout_sec is not None else default_cmd_timeout
        rpc_id = f"rpc_{uuid.uuid4().hex[:16]}"
        msg_id = message_id or f"msg_{uuid.uuid4().hex[:16]}"

        log_ctx = get_log_context()
        eff_cid = (correlation_id or get_correlation_id() or "").strip()[:64]
        eff_jid = (job_id or log_ctx.get("job_id") or "").strip()[:64]

        payload_out = dict(payload)
        if eff_cid and "correlation_id" not in payload_out:
            payload_out["correlation_id"] = eff_cid
        if eff_jid and "job_id" not in payload_out:
            payload_out["job_id"] = eff_jid

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        conn.pending[rpc_id] = fut

        frame: dict[str, Any] = {
            "protocol_version": 2,
            "id": rpc_id,
            "message_id": msg_id,
            "action": action,
            "payload": payload_out,
        }
        if eff_cid:
            frame["correlation_id"] = eff_cid
        if eff_jid:
            frame["job_id"] = eff_jid

        logger.info(
            "tunnel.dispatch action=%s rpc_id=%s",
            action,
            rpc_id,
            extra={
                "correlation_id": eff_cid,
                "job_id": eff_jid,
                "user_id": uid,
                "machine_id": conn.machine_id,
            },
        )

        try:
            async with conn.send_lock:
                await conn.websocket.send_json(frame)
        except Exception as exc:
            conn.pending.pop(rpc_id, None)
            self.unregister(uid, conn.machine_id, websocket=conn.websocket)
            raise TunnelOfflineError(
                f"Máy tính {conn.hostname} đang lưu video này hiện offline",
                machine_id=conn.machine_id,
            ) from exc

        try:
            response = await asyncio.wait_for(fut, timeout=effective_timeout)
        except TimeoutError as exc:
            raise TunnelRpcError(
                f"Lệnh '{action}' gửi tới máy tính {conn.hostname} quá thời gian ({effective_timeout:.0f}s).",
                status_code=504,
                code="DESKTOP_RPC_TIMEOUT",
                action=action,
                machine_id=conn.machine_id,
            ) from exc
        finally:
            conn.pending.pop(rpc_id, None)

        if not response.get("ok"):
            err_text = str(response.get("error") or f"Lệnh '{action}' thất bại trên máy tính.")
            raise TunnelRpcError(
                err_text,
                status_code=502,
                code="DESKTOP_RPC_ERROR",
                action=action,
                machine_id=conn.machine_id,
            )

        data = response.get("data")
        return dict(data) if isinstance(data, dict) else {}

    async def sync_assets_on_connect(
        self,
        *,
        user_id: str | uuid.UUID,
        machine_id: str,
        session_factory: Any,
        realtime_hub: RealtimeHub | None = None,
    ) -> dict[str, Any]:
        uid = str(user_id)
        uid_uuid = uuid.UUID(uid)
        rt_hub = realtime_hub or self._realtime_hub or get_realtime_hub()

        async with session_factory() as session, with_tenant_tx(session, uid_uuid):
            rows = (
                await session.execute(
                    select(MediaAsset.asset_id).where(
                        MediaAsset.user_id == uid_uuid,
                        MediaAsset.device_machine_id == machine_id,
                    )
                )
            ).scalars().all()
            asset_ids = [str(aid) for aid in rows]

        if not asset_ids:
            summary = {
                "machine_id": machine_id,
                "checked": 0,
                "present": 0,
                "removed": 0,
                "demoted_videos": 0,
            }
            await rt_hub.emit(uid, "library.synced", summary)
            return summary

        rpc_data = await self.dispatch(
            user_id=uid,
            action="check_assets",
            payload={"asset_ids": asset_ids},
            target_machine_id=machine_id,
            timeout_sec=20.0,
        )
        raw_present = rpc_data.get("assets")
        present_map: dict[str, int] = (
            {str(k): int(v) for k, v in raw_present.items() if isinstance(v, (int, float)) and int(v) >= 0}
            if isinstance(raw_present, dict)
            else {}
        )
        missing_ids = [aid for aid in asset_ids if aid not in present_map]

        demoted_videos = 0
        if missing_ids:
            missing_set = set(missing_ids)
            async with session_factory() as session, with_tenant_tx(session, uid_uuid):
                await session.execute(
                    delete(MediaAsset).where(
                        MediaAsset.user_id == uid_uuid,
                        MediaAsset.device_machine_id == machine_id,
                        MediaAsset.asset_id.in_(missing_ids),
                    )
                )

                affected_videos = (
                    await session.execute(
                        select(TiktokVideo).where(
                            TiktokVideo.user_id == uid_uuid,
                            or_(
                                TiktokVideo.asset_id.in_(missing_ids),
                                TiktokVideo.latest_render_asset_id.in_(missing_ids),
                            ),
                        )
                    )
                ).scalars().all()

                if affected_videos:
                    candidate_asset_ids: set[str] = set()
                    for vid in affected_videos:
                        if vid.asset_id:
                            candidate_asset_ids.add(vid.asset_id)
                        if vid.latest_render_asset_id:
                            candidate_asset_ids.add(vid.latest_render_asset_id)

                    remaining_rows = (
                        await session.execute(
                            select(MediaAsset.asset_id).where(
                                MediaAsset.user_id == uid_uuid,
                                MediaAsset.asset_id.in_(list(candidate_asset_ids)),
                            )
                        )
                    ).scalars().all()
                    remaining_anywhere = {str(aid) for aid in remaining_rows}

                    now = datetime.now(UTC)
                    for vid in affected_videos:
                        source_missing = bool(vid.asset_id) and vid.asset_id in missing_set
                        render_missing = bool(vid.latest_render_asset_id) and vid.latest_render_asset_id in missing_set

                        source_still_exists = bool(vid.asset_id) and vid.asset_id in remaining_anywhere
                        render_still_exists = (
                            bool(vid.latest_render_asset_id) and vid.latest_render_asset_id in remaining_anywhere
                        )

                        if source_missing and not source_still_exists:
                            vid.asset_id = ""

                        if render_missing and not render_still_exists:
                            vid.latest_render_asset_id = ""
                            vid.latest_render_id = None

                        if not source_still_exists and not render_still_exists:
                            if vid.asset_id:
                                vid.asset_id = ""
                            if vid.local_status != "REMOTE":
                                vid.local_status = "REMOTE"
                                vid.mix_status = "NOT_DOWNLOADED"
                                vid.updated_at = now
                                demoted_videos += 1
                        elif source_still_exists and not render_still_exists and vid.local_status == "MIXED":
                            vid.local_status = "DOWNLOADED"
                            vid.mix_status = "UNMIXED"
                            vid.updated_at = now
                        elif source_missing and not source_still_exists and render_still_exists:
                            vid.asset_id = ""
                            vid.updated_at = now

        summary = {
            "machine_id": machine_id,
            "checked": len(asset_ids),
            "present": len(asset_ids) - len(missing_ids),
            "removed": len(missing_ids),
            "demoted_videos": demoted_videos,
        }
        await rt_hub.emit(uid, "library.synced", summary)
        if missing_ids or demoted_videos > 0:
            await log_activity(
                uid_uuid,
                area="system",
                level="WARNING",
                action_status="SYNCED",
                message=(
                    f"Đồng bộ máy tính {machine_id}: phát hiện thiếu {len(missing_ids)} tệp video, "
                    f"đã hạ trạng thái {demoted_videos} video về chưa tải."
                ),
                session_factory=session_factory,
                realtime=rt_hub,
            )
        return summary

    async def disconnect_machine(self, user_id: str | uuid.UUID, machine_id: str) -> bool:
        uid = str(user_id)
        conn = self._connections.pop((uid, machine_id), None)
        with suppress(Exception):
            await clear_desktop_online(uid, machine_id)
        if conn is None:
            return False
        self._fail_pending(
            conn,
            TunnelOfflineError(
                f"Máy tính {conn.hostname} đã bị ngắt kết nối.",
                machine_id=machine_id,
            ),
        )
        with suppress(Exception):
            await conn.websocket.close(code=4000, reason="Disconnected by server")
        return True

    async def disconnect_user(self, user_id: str | uuid.UUID) -> int:
        uid = str(user_id)
        keys = [key for key in self._connections if key[0] == uid]
        closed = 0
        for _, machine_id in keys:
            conn = self._connections.pop((uid, machine_id), None)
            with suppress(Exception):
                await clear_desktop_online(uid, machine_id)
            if conn is None:
                continue
            self._fail_pending(
                conn,
                TunnelOfflineError("Tài khoản đã bị tạm khóa.", machine_id=machine_id),
            )
            with suppress(Exception):
                await conn.websocket.close(code=4003, reason="Account suspended")
            closed += 1
        return closed


_tunnel_hub: TunnelHub | None = None


def get_tunnel_hub() -> TunnelHub:
    global _tunnel_hub
    if _tunnel_hub is None:
        _tunnel_hub = TunnelHub()
    return _tunnel_hub
