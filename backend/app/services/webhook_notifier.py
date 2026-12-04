"""Async SSRF-guarded alert webhook dispatcher (`alerts.webhook_url` in `user_settings`).

Used by `publish_executor` (on `FAILED` / `OUTCOME_UNKNOWN`) and `accounts` router
(when `cookie_status` transitions to `EXPIRED`). Best-effort & non-blocking: errors are
logged and never crash the caller's main workflow.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import select

from app.core.database import get_session_factory, with_tenant_tx
from app.core.ssrf import SSRFBlockedError, safe_http_request
from app.models.publishing import UserSetting
from app.services.activity_log import log_activity

logger = logging.getLogger(__name__)

WEBHOOK_SETTING_KEY = "alerts.webhook_url"
DEFAULT_WEBHOOK_TIMEOUT_SEC = 4.0


async def resolve_user_webhook_url(
    user_id: uuid.UUID,
    *,
    session_factory: Any = None,
) -> str:
    """Load `alerts.webhook_url` for `user_id` in an independent short read-only session."""
    factory = session_factory or get_session_factory()
    try:
        async with factory() as session, with_tenant_tx(session, user_id):
            saved = (
                await session.execute(
                    select(UserSetting.value_json).where(
                        UserSetting.user_id == user_id,
                        UserSetting.key == WEBHOOK_SETTING_KEY,
                    )
                )
            ).scalar_one_or_none()
        if isinstance(saved, str):
            return saved.strip()
    except Exception as exc:
        logger.debug("Failed loading %s for user %s: %s", WEBHOOK_SETTING_KEY, user_id, exc)
    return ""


async def send_alert_webhook(
    user_id: uuid.UUID,
    *,
    event: str,
    title: str,
    message: str,
    level: str = "ERROR",
    details: dict[str, Any] | None = None,
    webhook_url: str | None = None,
    session_factory: Any = None,
    timeout_sec: float = DEFAULT_WEBHOOK_TIMEOUT_SEC,
    transport: httpx.AsyncBaseTransport | None = None,
) -> bool:
    """Send a best-effort JSON alert webhook via `safe_http_request` (SSRF-guarded, HTTPS-only).

    Returns True if a webhook was configured and returned HTTP 2xx, False otherwise.
    Never raises to callers.
    """
    target_url = (webhook_url or "").strip()
    if webhook_url is None:
        target_url = await resolve_user_webhook_url(user_id, session_factory=session_factory)
    if not target_url:
        return False

    formatted_text = f"[Shopee Video Studio V3] [{level}] {title}: {message}"
    body_payload: dict[str, Any] = {
        "content": formatted_text,
        "text": formatted_text,
        "title": title,
        "message": message,
        "event": event,
        "level": level,
        "source": "ShopeeVideoStudioV3",
        "timestamp": datetime.now(UTC).isoformat(),
        "details": details or {},
    }

    try:
        resp = await safe_http_request(
            "POST",
            target_url,
            require_https=True,
            max_redirects=2,
            timeout_sec=timeout_sec,
            json_body=body_payload,
            transport=transport,
        )
        if 200 <= resp.status_code < 300:
            return True
        logger.warning(
            "Alert webhook (%s) returned HTTP %s for user %s",
            event,
            resp.status_code,
            user_id,
        )
        await log_activity(
            user_id,
            area="system",
            level="WARNING",
            action_status="WEBHOOK_FAILED",
            message=f"Gửi cảnh báo Webhook ({event}) thất bại (HTTP {resp.status_code}). Hãy kiểm tra lại Link Webhook trong Cài đặt.",
            response_code=resp.status_code,
            session_factory=session_factory,
        )
        return False
    except SSRFBlockedError as exc:
        logger.warning(
            "Alert webhook (%s) blocked by SSRF guard for user %s: %s",
            event,
            user_id,
            exc,
        )
        await log_activity(
            user_id,
            area="system",
            level="WARNING",
            action_status="WEBHOOK_FAILED",
            message=f"Cảnh báo Webhook ({event}) bị chặn vì Link Webhook không hợp lệ.",
            session_factory=session_factory,
        )
        return False
    except Exception as exc:
        logger.warning(
            "Alert webhook (%s) delivery failed for user %s: %s",
            event,
            user_id,
            exc,
        )
        await log_activity(
            user_id,
            area="system",
            level="WARNING",
            action_status="WEBHOOK_FAILED",
            message=f"Không thể gửi cảnh báo tới Link Webhook ({event}): {exc}",
            session_factory=session_factory,
        )
        return False
