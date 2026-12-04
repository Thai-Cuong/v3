"""Unified Security Guard Middleware, Anti-Replay (Nonce + Timestamp), Layered Rate-Limit,
Instant JWT `jti` Revocation, TikTok Fair-Use Redis Gates, and Abuse Signal Counters.
"""

from __future__ import annotations

import ipaddress
import math
import re
import time
import uuid
from typing import Any, Literal

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from app.core.config import Settings, get_settings
from app.core.constants import AUDIENCE_ADMIN, AUDIENCE_CUSTOMER
from app.core.errors import AppError, ErrorCode, build_error_payload, get_request_id
from app.core.quota import vn_now, vn_today
from app.core.redis_client import check_rate_limit, get_redis_queue
from app.core.security import decode_access_token

WRITE_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})

ANTI_REPLAY_EXEMPT_PATHS: frozenset[str] = frozenset(
    {
        "/api/v3/auth/refresh",
        "/api/v3/admin/auth/refresh",
        "/api/v3/desktop/pair/exchange",
    }
)

SHOPEE_HEAVY_PATHS: frozenset[str] = frozenset(
    {
        "/api/v3/matching/search",
        "/api/v3/matching/detect-boxes",
        "/api/v3/matching/bulk-auto",
        "/api/v3/matching/refresh-commissions",
    }
)

BULK_ACTION_EXACT_PATHS: frozenset[str] = frozenset(
    {
        "/api/v3/accounts/bulk-delete",
        "/api/v3/publishing/jobs/batch",
        "/api/v3/downloads",
        "/api/v3/studio/mix/apply-bulk",
    }
)

_ACCOUNT_VIDEOS_BULK_DELETE_RE = re.compile(r"^/api/v3/accounts/[^/]+/videos/bulk-delete$")

_BOUNDED_INCR_LUA = """
local cur = tonumber(redis.call('GET', KEYS[1]) or '0')
local lim = tonumber(ARGV[1])
if cur >= lim then
    local ttl = redis.call('TTL', KEYS[1])
    if ttl < 0 then ttl = tonumber(ARGV[2]) end
    return {0, cur, ttl}
end
local nxt = redis.call('INCR', KEYS[1])
if nxt == 1 then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
end
local ttl = redis.call('TTL', KEYS[1])
if ttl < 0 then ttl = tonumber(ARGV[2]) end
return {1, nxt, ttl}
"""


def _parse_ip(raw: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    cleaned = raw.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    if "%" in cleaned:
        cleaned = cleaned.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


def _is_trusted_proxy(ip_str: str, trusted_raw: str) -> bool:
    addr = _parse_ip(ip_str)
    if addr is None:
        return False
    for entry in trusted_raw.split(","):
        token = entry.strip()
        if not token:
            continue
        try:
            if "/" in token:
                net = ipaddress.ip_network(token, strict=False)
                if addr.version == net.version and addr in net:
                    return True
            else:
                trusted_addr = _parse_ip(token)
                if trusted_addr is not None and addr == trusted_addr:
                    return True
        except ValueError:
            continue
    return False


def resolve_client_ip(request: Request, settings: Settings | None = None) -> str:
    peer_ip = (request.client.host if request.client and request.client.host else "").strip()
    if not peer_ip:
        return "127.0.0.1"
    parsed_peer = _parse_ip(peer_ip)
    canon_peer = str(parsed_peer) if parsed_peer is not None else peer_ip
    cfg = settings or get_settings()
    trusted_raw = cfg.trusted_proxy_ips
    if not _is_trusted_proxy(canon_peer, trusted_raw):
        return canon_peer[:64]
    forwarded = request.headers.get("X-Forwarded-For", "").strip()
    if forwarded:
        hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
        valid_hops = [str(p) for hop in hops if (p := _parse_ip(hop)) is not None]
        for hop in reversed(valid_hops):
            if not _is_trusted_proxy(hop, trusted_raw):
                return hop[:64]
        if valid_hops:
            return valid_hops[0][:64]
    real_ip = request.headers.get("X-Real-IP", "").strip()
    parsed_real = _parse_ip(real_ip) if real_ip else None
    if parsed_real is not None:
        return str(parsed_real)[:64]
    return canon_peer[:64]


def _extract_bearer_sub(request: Request, settings: Settings) -> str | None:
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None
    raw_token = auth[7:].strip()
    if not raw_token:
        return None
    expected_aud = AUDIENCE_ADMIN if request.url.path.startswith("/api/v3/admin/") else AUDIENCE_CUSTOMER
    try:
        payload = decode_access_token(raw_token, expected_audience=expected_aud, settings=settings)
    except AppError:
        return None
    sub = payload.get("sub")
    return str(sub) if sub else None


# =============================================================================
# Instant JWT `jti` Blacklist & User-Level Token Revocation (Redis `redis-queue`)
# =============================================================================


async def revoke_jti(
    jti: str,
    exp: int | None = None,
    *,
    settings: Settings | None = None,
) -> None:
    clean_jti = (jti or "").strip()
    if not clean_jti:
        return
    cfg = settings or get_settings()
    redis_q = get_redis_queue(cfg)
    now_sec = int(time.time())
    if exp is not None:
        ttl = max(1, min(int(exp) - now_sec + 5, 1800))
    else:
        ttl = max(60, cfg.access_token_expire_minutes * 60)
    await redis_q.set(cfg.prefixed_key(f"revoked_jti:{clean_jti}"), "1", ex=ttl)


async def revoke_all_user_tokens(
    user_id: uuid.UUID | str,
    *,
    ttl_seconds: int = 1200,
    settings: Settings | None = None,
) -> int:
    cfg = settings or get_settings()
    redis_q = get_redis_queue(cfg)
    now_ms = int(time.time() * 1000)
    key = cfg.prefixed_key(f"user_tokens_revoked_before:{user_id}")
    await redis_q.set(key, str(now_ms), ex=max(60, ttl_seconds))
    return now_ms


async def revoke_all_admin_tokens(
    admin_id: uuid.UUID | str,
    *,
    ttl_seconds: int = 1200,
    settings: Settings | None = None,
) -> int:
    cfg = settings or get_settings()
    redis_q = get_redis_queue(cfg)
    now_ms = int(time.time() * 1000)
    key = cfg.prefixed_key(f"admin_tokens_revoked_before:{admin_id}")
    await redis_q.set(key, str(now_ms), ex=max(60, ttl_seconds))
    return now_ms


async def is_token_revoked(
    payload: dict[str, Any],
    *,
    settings: Settings | None = None,
) -> bool:
    cfg = settings or get_settings()
    redis_q = get_redis_queue(cfg)
    jti = str(payload.get("jti") or "").strip()
    sub = str(payload.get("sub") or "").strip()
    aud = str(payload.get("aud") or AUDIENCE_CUSTOMER).strip()
    keys: list[str] = []
    if jti:
        keys.append(cfg.prefixed_key(f"revoked_jti:{jti}"))
    if sub:
        prefix = "admin_tokens_revoked_before" if aud == AUDIENCE_ADMIN else "user_tokens_revoked_before"
        keys.append(cfg.prefixed_key(f"{prefix}:{sub}"))
    if not keys:
        return False

    values = await redis_q.mget(keys)
    idx = 0
    if jti:
        if values[idx]:
            return True
        idx += 1
    if sub:
        raw_before = values[idx]
        if raw_before:
            try:
                revoked_val = int(float(raw_before))
            except (TypeError, ValueError):
                revoked_val = 0
            if revoked_val > 0:
                revoked_ms = revoked_val if revoked_val >= 10_000_000_000 else revoked_val * 1000
                if "iat_ms" in payload and payload["iat_ms"] is not None:
                    tok_ms = int(payload["iat_ms"])
                else:
                    tok_ms = int(payload.get("iat") or 0) * 1000
                if tok_ms <= revoked_ms:
                    return True
    return False


# =============================================================================
# Abuse Telemetry Counters (Redis `redis-queue`, TTL 48h)
# =============================================================================


async def record_abuse_event(
    user_id: uuid.UUID | str,
    kind: Literal["replay_or_rl", "channel_cap_hit"],
    *,
    settings: Settings | None = None,
) -> int:
    cfg = settings or get_settings()
    redis_q = get_redis_queue(cfg)
    day_str = vn_today().isoformat()
    key = cfg.prefixed_key(f"abuse:{kind}:{user_id}:{day_str}")
    try:
        cnt = int(await redis_q.incr(key))
        if cnt == 1:
            await redis_q.expire(key, 48 * 3600)
        return cnt
    except Exception:
        return 0


# =============================================================================
# TikTok Fair-Use 3 Redis Gates (Pillar 2)
# =============================================================================


async def consume_daily_new_channel_slot(
    user_id: uuid.UUID | str,
    limit: int,
    *,
    settings: Settings | None = None,
) -> tuple[bool, int]:
    """Atomically increment `tiktok_new_ch:{user_id}:{vn_today}` up to `limit` (TTL 48h). Never refunded on delete."""
    cfg = settings or get_settings()
    redis_q = get_redis_queue(cfg)
    key = cfg.prefixed_key(f"tiktok_new_ch:{user_id}:{vn_today().isoformat()}")
    raw = await redis_q.eval(_BOUNDED_INCR_LUA, 1, key, str(max(1, limit)), str(48 * 3600))  # type: ignore[misc]
    allowed = int(raw[0]) == 1
    current = int(raw[1])
    if not allowed:
        await record_abuse_event(user_id, "channel_cap_hit", settings=cfg)
    return allowed, current


async def get_daily_new_channel_count(
    user_id: uuid.UUID | str,
    *,
    day_iso: str | None = None,
    settings: Settings | None = None,
) -> int:
    cfg = settings or get_settings()
    redis_q = get_redis_queue(cfg)
    day_str = day_iso or vn_today().isoformat()
    raw = await redis_q.get(cfg.prefixed_key(f"tiktok_new_ch:{user_id}:{day_str}"))
    try:
        return int(raw) if raw is not None else 0
    except (TypeError, ValueError):
        return 0


async def check_crawl_cooldown(
    user_id: uuid.UUID | str,
    channel_id: uuid.UUID | str,
    *,
    settings: Settings | None = None,
) -> int:
    cfg = settings or get_settings()
    redis_q = get_redis_queue(cfg)
    key = cfg.prefixed_key(f"crawl_cd:{user_id}:{channel_id}")
    ttl = int(await redis_q.ttl(key))
    return max(0, ttl)


async def set_crawl_cooldown(
    user_id: uuid.UUID | str,
    channel_id: uuid.UUID | str,
    cooldown_sec: int,
    *,
    settings: Settings | None = None,
) -> None:
    if cooldown_sec <= 0:
        return
    cfg = settings or get_settings()
    redis_q = get_redis_queue(cfg)
    key = cfg.prefixed_key(f"crawl_cd:{user_id}:{channel_id}")
    await redis_q.set(key, "1", ex=int(cooldown_sec))


async def clear_crawl_cooldown(
    user_id: uuid.UUID | str,
    channel_id: uuid.UUID | str,
    *,
    settings: Settings | None = None,
) -> None:
    cfg = settings or get_settings()
    redis_q = get_redis_queue(cfg)
    key = cfg.prefixed_key(f"crawl_cd:{user_id}:{channel_id}")
    await redis_q.delete(key)


async def refund_hourly_tiktok_crawl(
    user_id: uuid.UUID | str,
    *,
    settings: Settings | None = None,
) -> None:
    """Decrement current hour TikTok crawl counter if pre-egress error prevented the crawl from running."""
    cfg = settings or get_settings()
    redis_q = get_redis_queue(cfg)
    hour_bucket = vn_now().strftime("%Y%m%d%H")
    key = cfg.prefixed_key(f"crawl_hr:{user_id}:{hour_bucket}")
    val = await redis_q.decr(key)
    if int(val) < 0:
        await redis_q.set(key, "0", ex=3700)


async def consume_hourly_tiktok_crawl(
    user_id: uuid.UUID | str,
    limit: int,
    *,
    settings: Settings | None = None,
) -> tuple[bool, int, int]:
    """Atomically increment `crawl_hr:{user_id}:{YYYYMMDDHH}` up to `limit` (TTL 3700s)."""
    cfg = settings or get_settings()
    redis_q = get_redis_queue(cfg)
    hour_bucket = vn_now().strftime("%Y%m%d%H")
    key = cfg.prefixed_key(f"crawl_hr:{user_id}:{hour_bucket}")
    raw = await redis_q.eval(_BOUNDED_INCR_LUA, 1, key, str(max(1, limit)), "3700")  # type: ignore[misc]
    allowed = int(raw[0]) == 1
    current = int(raw[1])
    retry_after = max(1, int(raw[2]))
    if not allowed:
        await record_abuse_event(user_id, "replay_or_rl", settings=cfg)
    return allowed, current, retry_after


# =============================================================================
# Unified SecurityGuardMiddleware (Anti-Replay + Layered Rate-Limit)
# =============================================================================


def _match_rate_limit_tier(method: str, path: str) -> tuple[str, int, int, str] | None:
    if method == "POST" and path in SHOPEE_HEAVY_PATHS:
        return (
            "shopee_heavy",
            30,
            60,
            "Bạn gửi yêu cầu tìm kiếm/xử lý Shopee quá nhanh (tối đa 30 lượt/phút).",
        )
    if method == "POST" and (path in BULK_ACTION_EXACT_PATHS or _ACCOUNT_VIDEOS_BULK_DELETE_RE.match(path)):
        return (
            "bulk_actions",
            15,
            60,
            "Bạn thực hiện thao tác hàng loạt quá nhanh (tối đa 15 lượt/phút).",
        )
    if method in WRITE_METHODS and path.startswith("/api/v3/"):
        if (
            path.startswith("/api/v3/auth/")
            or path.startswith("/api/v3/admin/")
            or path.startswith("/api/v3/desktop/pair")
        ):
            return None
        return (
            "biz_write",
            120,
            60,
            "Bạn thao tác quá nhanh, vui lòng chậm lại trong ít giây.",
        )
    return None


class SecurityGuardMiddleware(BaseHTTPMiddleware):
    """Single middleware layer enforcing Write Anti-Replay (Nonce + Timestamp) and Layered Redis Rate-Limits."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        path = request.url.path
        method = request.method.upper()

        if not path.startswith("/api/v3/") or method == "OPTIONS":
            return await call_next(request)

        settings = get_settings()
        redis_q = get_redis_queue(settings)
        user_sub = _extract_bearer_sub(request, settings)

        # 1. Anti-Replay for write methods (`POST`, `PUT`, `PATCH`, `DELETE`)
        if method in WRITE_METHODS and path not in ANTI_REPLAY_EXEMPT_PATHS:
            req_id_hdr = (request.headers.get("X-Request-Id") or "").strip()
            req_ts_hdr = (request.headers.get("X-Request-Timestamp") or "").strip()
            strict = settings.effective_anti_replay_strict

            if strict and not req_ts_hdr:
                return JSONResponse(
                    status_code=400,
                    content=build_error_payload(
                        code=ErrorCode.REQUEST_TIMESTAMP_EXPIRED,
                        message="Thiếu header X-Request-Timestamp hợp lệ cho yêu cầu ghi.",
                        details={"max_skew_seconds": settings.anti_replay_window_seconds},
                        request_id=get_request_id(request),
                    ),
                )
            if strict and not req_id_hdr:
                return JSONResponse(
                    status_code=400,
                    content=build_error_payload(
                        code=ErrorCode.BAD_REQUEST,
                        message="Thiếu header X-Request-Id cho yêu cầu ghi.",
                        details={},
                        request_id=get_request_id(request),
                    ),
                )

            if req_ts_hdr:
                try:
                    req_ts = float(req_ts_hdr)
                except ValueError:
                    req_ts = math.nan
                if not math.isfinite(req_ts):
                    return JSONResponse(
                        status_code=400,
                        content=build_error_payload(
                            code=ErrorCode.REQUEST_TIMESTAMP_EXPIRED,
                            message="Giá trị X-Request-Timestamp không hợp lệ (cần UTC Unix giây).",
                            details={"max_skew_seconds": settings.anti_replay_window_seconds},
                            request_id=get_request_id(request),
                        ),
                    )
                skew = abs(time.time() - req_ts)
                if skew > settings.anti_replay_window_seconds:
                    return JSONResponse(
                        status_code=400,
                        content=build_error_payload(
                            code=ErrorCode.REQUEST_TIMESTAMP_EXPIRED,
                            message=(
                                f"Thời gian yêu cầu lệch quá ±{settings.anti_replay_window_seconds} giây "
                                "so với máy chủ. Vui lòng đồng bộ lại giờ hệ thống."
                            ),
                            details={
                                "skew_seconds": round(skew, 2),
                                "max_skew_seconds": settings.anti_replay_window_seconds,
                            },
                            request_id=get_request_id(request),
                        ),
                    )

            if req_id_hdr:
                scope = user_sub if user_sub else f"ip:{resolve_client_ip(request, settings)}"
                replay_key = settings.prefixed_key(f"replay:{scope}:{req_id_hdr[:128]}")
                acquired = await redis_q.set(
                    replay_key,
                    "1",
                    nx=True,
                    ex=settings.anti_replay_ttl_seconds,
                )
                if not acquired:
                    if user_sub:
                        await record_abuse_event(user_sub, "replay_or_rl", settings=settings)
                    return JSONResponse(
                        status_code=409,
                        content=build_error_payload(
                            code=ErrorCode.REPLAY_DETECTED,
                            message="Phát hiện yêu cầu bị gửi lặp lại (Replay Detected).",
                            details={"x_request_id": req_id_hdr[:128]},
                            request_id=get_request_id(request),
                        ),
                    )

        # 2. Tiered per-user Rate-Limit across business routers
        if user_sub:
            tier = _match_rate_limit_tier(method, path)
            if tier is not None:
                tier_name, limit, window_sec, msg = tier
                res = await check_rate_limit(
                    key=f"tier:{tier_name}:{user_sub}",
                    limit=limit,
                    window_seconds=window_sec,
                    redis_client=redis_q,
                    settings=settings,
                )
                if not res.allowed:
                    await record_abuse_event(user_sub, "replay_or_rl", settings=settings)
                    return JSONResponse(
                        status_code=429,
                        headers={"Retry-After": str(res.retry_after_sec)},
                        content=build_error_payload(
                            code=ErrorCode.RATE_LIMIT_EXCEEDED,
                            message=msg,
                            details={
                                "tier": tier_name,
                                "limit": res.limit,
                                "retry_after_sec": res.retry_after_sec,
                            },
                            request_id=get_request_id(request),
                        ),
                    )

        return await call_next(request)
