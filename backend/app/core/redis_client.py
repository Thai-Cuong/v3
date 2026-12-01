"""Dual async Redis clients (`redis_queue` noeviction & `redis_cache` allkeys-lru) + atomic rate limiter."""

from __future__ import annotations

from dataclasses import dataclass

from redis.asyncio import Redis

from app.core.config import Settings, get_settings
from app.core.errors import AppError, ErrorCode

_redis_queue: Redis | None = None
_redis_cache: Redis | None = None

_RATE_LIMIT_LUA = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
end
local ttl = redis.call('TTL', KEYS[1])
if ttl < 0 then
    ttl = tonumber(ARGV[1])
end
return {current, ttl}
"""


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    current_count: int
    limit: int
    retry_after_sec: int


def init_redis(settings: Settings | None = None) -> tuple[Redis, Redis]:
    global _redis_queue, _redis_cache
    cfg = settings or get_settings()
    _redis_queue = Redis.from_url(cfg.redis_queue_url, decode_responses=True)
    _redis_cache = Redis.from_url(cfg.redis_cache_url, decode_responses=True)
    return _redis_queue, _redis_cache


def get_redis_queue(settings: Settings | None = None) -> Redis:
    global _redis_queue
    if _redis_queue is None:
        cfg = settings or get_settings()
        _redis_queue = Redis.from_url(cfg.redis_queue_url, decode_responses=True)
    return _redis_queue


def get_redis_cache(settings: Settings | None = None) -> Redis:
    global _redis_cache
    if _redis_cache is None:
        cfg = settings or get_settings()
        _redis_cache = Redis.from_url(cfg.redis_cache_url, decode_responses=True)
    return _redis_cache


async def close_redis() -> None:
    global _redis_queue, _redis_cache
    if _redis_queue is not None:
        await _redis_queue.aclose()
        _redis_queue = None
    if _redis_cache is not None:
        await _redis_cache.aclose()
        _redis_cache = None


async def ping_redis_queue() -> bool:
    try:
        client = get_redis_queue()
        return bool(await client.ping())
    except Exception:
        return False


async def ping_redis_cache() -> bool:
    try:
        client = get_redis_cache()
        return bool(await client.ping())
    except Exception:
        return False


async def check_rate_limit(
    *,
    key: str,
    limit: int,
    window_seconds: int,
    redis_client: Redis | None = None,
    settings: Settings | None = None,
) -> RateLimitResult:
    cfg = settings or get_settings()
    client = redis_client or get_redis_queue(cfg)
    full_key = cfg.prefixed_key(f"rl:{key}")
    raw_result = await client.eval(_RATE_LIMIT_LUA, 1, full_key, str(window_seconds))  # type: ignore[misc]
    current = int(raw_result[0])
    ttl = int(raw_result[1])
    return RateLimitResult(
        allowed=current <= limit,
        current_count=current,
        limit=limit,
        retry_after_sec=max(ttl, 1),
    )


async def enforce_rate_limit(
    *,
    key: str,
    limit: int,
    window_seconds: int,
    message: str = "Bạn thao tác quá nhanh, vui lòng thử lại sau.",
    redis_client: Redis | None = None,
    settings: Settings | None = None,
) -> RateLimitResult:
    res = await check_rate_limit(
        key=key,
        limit=limit,
        window_seconds=window_seconds,
        redis_client=redis_client,
        settings=settings,
    )
    if not res.allowed:
        raise AppError(
            status_code=429,
            code=ErrorCode.RATE_LIMIT_EXCEEDED,
            message=message,
            details={
                "limit": res.limit,
                "retry_after_sec": res.retry_after_sec,
            },
        )
    return res
