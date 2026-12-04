"""Customer email OTP issuance & verification helpers."""

from __future__ import annotations

import hmac
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.core.mailer import send_email_otp
from app.core.redis_client import get_redis_queue
from app.core.security import generate_otp_code, sha256_hex
from app.models.auth import EmailToken, User
from app.services.infra.activity_log import log_activity


def otp_token_hash(token_id: uuid.UUID, otp_code: str) -> str:
    return sha256_hex(f"{token_id}:{otp_code.strip()}")


async def issue_email_otp(
    session: AsyncSession,
    *,
    user: User,
    purpose: str,
    settings: Settings,
) -> tuple[EmailToken, str]:
    now = datetime.now(UTC)
    await session.execute(
        update(EmailToken)
        .where(
            EmailToken.user_id == user.id,
            EmailToken.purpose == purpose,
            EmailToken.consumed_at.is_(None),
        )
        .values(consumed_at=now)
    )
    otp_code = generate_otp_code()
    token_id = uuid.uuid4()
    token = EmailToken(
        id=token_id,
        user_id=user.id,
        purpose=purpose,
        token_hash=otp_token_hash(token_id, otp_code),
        failed_attempts=0,
        expires_at=now + timedelta(minutes=settings.email_token_expire_minutes),
        consumed_at=None,
    )
    session.add(token)
    await session.flush()
    await send_email_otp(
        session,
        to_email=user.email,
        purpose=purpose,
        otp_code=otp_code,
        user_name=user.name,
        settings=settings,
    )
    return token, otp_code


async def clear_otp_verify_rate_limit(purpose: str, email: str, ip: str, settings: Settings) -> None:
    redis_q = get_redis_queue(settings)
    key_prefix = "verify_email" if purpose == "verify_email" else "reset_password"
    await redis_q.delete(settings.prefixed_key(f"rl:{key_prefix}:{email}:{ip}"))


async def verify_and_consume_otp(
    session: AsyncSession,
    *,
    user: User,
    purpose: str,
    code: str,
    settings: Settings,
    lock_message: str,
) -> EmailToken:
    """Lock, verify, and consume the latest active OTP token; raises 400 INVALID_TOKEN on mismatch."""
    now = datetime.now(UTC)
    token = (
        await session.execute(
            select(EmailToken)
            .where(
                EmailToken.user_id == user.id,
                EmailToken.purpose == purpose,
                EmailToken.consumed_at.is_(None),
                EmailToken.expires_at > now,
            )
            .order_by(EmailToken.created_at.desc())
            .limit(1)
            .with_for_update()
        )
    ).scalar_one_or_none()

    if token is None:
        raise AppError(
            status_code=400,
            code=ErrorCode.INVALID_TOKEN,
            message="Mã xác nhận không đúng hoặc đã hết hạn. Vui lòng yêu cầu mã mới.",
        )

    expected_hash = otp_token_hash(token.id, code)
    if not hmac.compare_digest(token.token_hash, expected_hash):
        token.failed_attempts += 1
        invalidated = False
        if token.failed_attempts >= settings.otp_max_failed_attempts:
            token.consumed_at = now
            invalidated = True
        await session.commit()
        if invalidated:
            await log_activity(
                user.id,
                area="auth",
                level="WARNING",
                action_status="OTP_LOCKED",
                message=lock_message,
                response_code=400,
            )
        raise AppError(
            status_code=400,
            code=ErrorCode.INVALID_TOKEN,
            message=(
                "Bạn đã nhập sai mã quá 5 lần. Vui lòng yêu cầu mã mới."
                if invalidated
                else "Mã xác nhận không đúng."
            ),
            details={
                "failed_attempts": token.failed_attempts,
                "token_invalidated": invalidated,
            },
        )

    token.consumed_at = now
    return token
