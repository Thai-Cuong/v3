"""Email mailer with SMTP transport + `email_outbox` recording (plain OTP only in APP_ENV=local)."""

from __future__ import annotations

import asyncio
import logging
import smtplib
from datetime import UTC, datetime
from email.message import EmailMessage

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.models.auth import EmailOutbox

logger = logging.getLogger(__name__)


def _build_email_content(purpose: str, otp_code: str, user_name: str) -> tuple[str, str]:
    greeting = f"Xin chào {user_name}," if user_name else "Xin chào,"
    if purpose == "reset_password":
        subject = "[Shopee Video Studio] Mã xác nhận đặt lại mật khẩu"
        body = (
            f"{greeting}\n\n"
            f"Mã xác nhận đặt lại mật khẩu của bạn là: {otp_code}\n"
            f"Mã có hiệu lực trong 15 phút và sẽ tự hủy sau 5 lần nhập sai.\n"
        )
    else:
        subject = "[Shopee Video Studio] Mã xác nhận email"
        body = (
            f"{greeting}\n\n"
            f"Mã xác nhận email của bạn là: {otp_code}\n"
            f"Mã có hiệu lực trong 15 phút và sẽ tự hủy sau 5 lần nhập sai.\n"
        )
    return subject, body


def _send_smtp_sync(
    *,
    host: str,
    port: int,
    user: str,
    password: str,
    use_tls: bool,
    sender: str,
    recipient: str,
    subject: str,
    body: str,
) -> None:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.set_content(body)

    with smtplib.SMTP(host, port, timeout=15) as server:
        if use_tls:
            server.starttls()
        if user and password:
            server.login(user, password)
        server.send_message(msg)


async def send_email_otp(
    session: AsyncSession,
    *,
    to_email: str,
    purpose: str,
    otp_code: str,
    user_name: str = "",
    settings: Settings | None = None,
) -> EmailOutbox:
    cfg = settings or get_settings()
    subject, body = _build_email_content(purpose, otp_code, user_name)

    if cfg.app_env.strip().lower() == "local":
        preview = f"OTP={otp_code}"
    else:
        preview = "OTP đã được gửi qua email (đã che trong môi trường production)."

    outbox = EmailOutbox(
        to_email=to_email,
        subject=subject,
        purpose=purpose,
        body_preview=preview,
        status="PENDING",
        error="",
    )
    session.add(outbox)
    await session.flush()

    if cfg.smtp_host.strip():
        try:
            await asyncio.to_thread(
                _send_smtp_sync,
                host=cfg.smtp_host.strip(),
                port=cfg.smtp_port,
                user=cfg.smtp_user,
                password=cfg.smtp_password,
                use_tls=cfg.smtp_use_tls,
                sender=cfg.smtp_from,
                recipient=to_email,
                subject=subject,
                body=body,
            )
            outbox.status = "SENT"
            outbox.sent_at = datetime.now(UTC)
        except Exception as exc:
            outbox.status = "FAILED"
            outbox.error = str(exc)[:500]
    elif cfg.is_local:
        outbox.status = "SENT"
        outbox.sent_at = datetime.now(UTC)
    else:
        outbox.status = "FAILED"
        outbox.error = "SMTP_HOST chưa được cấu hình trong môi trường production."
        logger.error(
            "Email delivery FAILED for %s (purpose=%s): SMTP_HOST is empty in non-local environment (%s).",
            to_email,
            purpose,
            cfg.app_env,
        )

    await session.flush()
    return outbox
