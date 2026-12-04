"""In-memory WebSocket hub for browser `/ws/web` realtime events (single-worker uvloop RAM)."""

from __future__ import annotations

import uuid
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any


class RealtimeHub:
    """Manages active `/ws/web` browser WebSocket connections per `user_id`."""

    def __init__(self) -> None:
        self._connections: dict[str, set[Any]] = {}

    def connect(self, user_id: str | uuid.UUID, ws: Any) -> None:
        uid = str(user_id)
        bucket = self._connections.setdefault(uid, set())
        bucket.add(ws)

    def disconnect(self, user_id: str | uuid.UUID, ws: Any) -> None:
        uid = str(user_id)
        bucket = self._connections.get(uid)
        if not bucket:
            return
        bucket.discard(ws)
        if not bucket:
            self._connections.pop(uid, None)

    def connection_count(self, user_id: str | uuid.UUID) -> int:
        return len(self._connections.get(str(user_id), ()))

    async def emit(
        self,
        user_id: str | uuid.UUID,
        event: str,
        data: dict[str, Any] | None = None,
    ) -> int:
        uid = str(user_id)
        sockets = list(self._connections.get(uid, ()))
        if not sockets:
            return 0

        now_iso = datetime.now(UTC).isoformat()
        payload_dict = data if data is not None else {}
        frame = {
            "type": event,
            "event": event,
            "payload": payload_dict,
            "data": payload_dict,
            "timestamp": now_iso,
            "ts": now_iso,
        }
        delivered = 0
        dead: list[Any] = []
        for ws in sockets:
            try:
                await ws.send_json(frame)
                delivered += 1
            except Exception:
                dead.append(ws)

        for ws in dead:
            self.disconnect(uid, ws)
        return delivered

    async def disconnect_user(
        self,
        user_id: str | uuid.UUID,
        *,
        code: int = 4003,
        reason: str = "Account suspended",
    ) -> int:
        uid = str(user_id)
        sockets = list(self._connections.pop(uid, ()))
        closed = 0
        for ws in sockets:
            with suppress(Exception):
                await ws.close(code=code, reason=reason)
            closed += 1
        return closed


_realtime_hub: RealtimeHub | None = None


def get_realtime_hub() -> RealtimeHub:
    global _realtime_hub
    if _realtime_hub is None:
        _realtime_hub = RealtimeHub()
    return _realtime_hub
