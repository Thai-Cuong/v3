"""Health & liveness endpoints (`/healthz` and cached `/api/v3/health`)."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime

from fastapi import APIRouter

from app.core.config import get_settings
from app.core.database import ping_postgres
from app.core.redis_client import ping_redis_cache, ping_redis_queue
from app.schemas.health import HealthCheckResponse, LivenessResponse

router = APIRouter(tags=["health"])

_HEALTH_CACHE_TTL_SEC = 5.0
_health_cache_lock = asyncio.Lock()
_health_cache_value: HealthCheckResponse | None = None
_health_cache_expires_monotonic: float = 0.0


def clear_health_cache() -> None:
    global _health_cache_value, _health_cache_expires_monotonic
    _health_cache_value = None
    _health_cache_expires_monotonic = 0.0


async def _ping_signer_tcp(host: str, port: int, timeout_sec: float = 1.5) -> bool:
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout_sec)
        _ = reader
        writer.close()
        await writer.wait_closed()
        return True
    except Exception:
        return False


@router.get("/healthz", response_model=LivenessResponse)
async def liveness_probe() -> LivenessResponse:
    """Fast liveness probe for Docker/Caddy without touching DB or Redis."""
    return LivenessResponse(ok=True)


@router.get("/api/v3/health", response_model=HealthCheckResponse)
async def readiness_health() -> HealthCheckResponse:
    """5-second RAM-cached readiness check for PostgreSQL, Redis Queue, Redis Cache, and Signer Pool."""
    global _health_cache_value, _health_cache_expires_monotonic

    now_mono = time.monotonic()
    if _health_cache_value is not None and now_mono < _health_cache_expires_monotonic:
        return _health_cache_value

    async with _health_cache_lock:
        now_mono = time.monotonic()
        if _health_cache_value is not None and now_mono < _health_cache_expires_monotonic:
            return _health_cache_value

        settings = get_settings()
        pg_ok, rq_ok, rc_ok, signer_ok = await asyncio.gather(
            ping_postgres(),
            ping_redis_queue(),
            ping_redis_cache(),
            _ping_signer_tcp(settings.signer_pool_host, settings.signer_pool_port),
        )
        result = HealthCheckResponse(
            ok=bool(pg_ok and rq_ok and rc_ok),
            version=settings.app_version,
            postgres_ok=bool(pg_ok),
            redis_queue_ok=bool(rq_ok),
            redis_cache_ok=bool(rc_ok),
            signer_ok=bool(signer_ok),
            cached_at=datetime.now(UTC),
        )
        _health_cache_value = result
        _health_cache_expires_monotonic = time.monotonic() + _HEALTH_CACHE_TTL_SEC
        return result
