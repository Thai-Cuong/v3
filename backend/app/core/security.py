"""Security primitives: Argon2id, HS256 JWT, HttpOnly refresh cookie, AES-256-GCM, masking, HMAC compare."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import Response

from app.core.config import Settings, get_settings
from app.core.constants import (
    ADMIN_REFRESH_COOKIE_NAME,
    ADMIN_REFRESH_COOKIE_PATH,
    AUDIENCE_ADMIN,
    AUDIENCE_CUSTOMER,
    REFRESH_COOKIE_NAME,
    REFRESH_COOKIE_PATH,
    VALID_JWT_AUDIENCES,
)
from app.core.errors import AppError, ErrorCode

JWT_ALGORITHM = "HS256"

_password_hasher = PasswordHasher(
    time_cost=2,
    memory_cost=65536,
    parallelism=2,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)


def normalize_email(email: str) -> str:
    return email.strip().lower()


def hash_password(password: str) -> str:
    return _password_hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _password_hasher.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


async def hash_password_async(password: str) -> str:
    """Offload CPU-intensive Argon2id hashing to a worker thread so the asyncio event loop stays responsive."""
    return await asyncio.to_thread(hash_password, password)


async def verify_password_async(password_hash: str, password: str) -> bool:
    """Offload CPU-intensive Argon2id verification to a worker thread so the asyncio event loop stays responsive."""
    return await asyncio.to_thread(verify_password, password_hash, password)


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def generate_otp_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def generate_opaque_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def _require_jwt_secret(settings: Settings | None = None) -> str:
    cfg = settings or get_settings()
    if not cfg.jwt_secret or len(cfg.jwt_secret) < 16:
        raise AppError(
            status_code=500,
            code=ErrorCode.INTERNAL_ERROR,
            message="JWT secret chưa được cấu hình hợp lệ.",
        )
    return cfg.jwt_secret


def create_access_token(
    *,
    user_id: uuid.UUID,
    email: str,
    audience: str = AUDIENCE_CUSTOMER,
    role: str | None = None,
    settings: Settings | None = None,
    expires_minutes: int | None = None,
) -> str:
    if audience not in VALID_JWT_AUDIENCES:
        raise ValueError(f"Unsupported JWT audience: {audience}")
    cfg = settings or get_settings()
    secret = _require_jwt_secret(cfg)
    now = datetime.now(UTC)
    ttl = expires_minutes if expires_minutes is not None else cfg.access_token_expire_minutes
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "email": email,
        "aud": audience,
        "typ": "access",
        "iat": int(now.timestamp()),
        "iat_ms": int(now.timestamp() * 1000),
        "exp": int((now + timedelta(minutes=ttl)).timestamp()),
        "jti": uuid.uuid4().hex,
    }
    if audience == AUDIENCE_ADMIN and role:
        payload["role"] = role
    return str(jwt.encode(payload, secret, algorithm=JWT_ALGORITHM))


def decode_access_token(
    token: str,
    *,
    expected_audience: str | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    cfg = settings or get_settings()
    secret = _require_jwt_secret(cfg)
    try:
        decoded = jwt.decode(
            token,
            secret,
            algorithms=[JWT_ALGORITHM],
            options={"verify_aud": False},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AppError(
            status_code=401,
            code=ErrorCode.TOKEN_EXPIRED,
            message="Phiên đăng nhập đã hết hạn, vui lòng làm mới token.",
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Token xác thực không hợp lệ.",
        ) from exc

    if decoded.get("typ") != "access" or not decoded.get("sub"):
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Token xác thực không đúng loại.",
        )

    aud = decoded.get("aud")
    if not isinstance(aud, str) or aud not in VALID_JWT_AUDIENCES:
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Token xác thực thiếu hoặc sai phạm vi (audience).",
        )

    if expected_audience is not None and aud != expected_audience:
        raise AppError(
            status_code=403,
            code=ErrorCode.ADMIN_REQUIRED if expected_audience == AUDIENCE_ADMIN else ErrorCode.FORBIDDEN,
            message=(
                "Yêu cầu quyền quản trị viên để truy cập cổng Admin."
                if expected_audience == AUDIENCE_ADMIN
                else "Token quản trị không được phép truy cập không gian khách hàng."
            ),
        )
    return dict(decoded)


def set_refresh_cookie(response: Response, refresh_token: str, settings: Settings | None = None) -> None:
    cfg = settings or get_settings()
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=refresh_token,
        httponly=True,
        secure=not cfg.is_local,
        samesite="lax",
        path=REFRESH_COOKIE_PATH,
        max_age=cfg.refresh_token_expire_days * 86400,
    )


def clear_refresh_cookie(response: Response, settings: Settings | None = None) -> None:
    cfg = settings or get_settings()
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        httponly=True,
        secure=not cfg.is_local,
        samesite="lax",
        path=REFRESH_COOKIE_PATH,
    )


def set_admin_refresh_cookie(response: Response, refresh_token: str, settings: Settings | None = None) -> None:
    cfg = settings or get_settings()
    response.set_cookie(
        key=ADMIN_REFRESH_COOKIE_NAME,
        value=refresh_token,
        httponly=True,
        secure=not cfg.is_local,
        samesite="lax",
        path=ADMIN_REFRESH_COOKIE_PATH,
        max_age=cfg.refresh_token_expire_days * 86400,
    )


def clear_admin_refresh_cookie(response: Response, settings: Settings | None = None) -> None:
    cfg = settings or get_settings()
    response.delete_cookie(
        key=ADMIN_REFRESH_COOKIE_NAME,
        httponly=True,
        secure=not cfg.is_local,
        samesite="lax",
        path=ADMIN_REFRESH_COOKIE_PATH,
    )


def _derive_aes_key(master_key: str) -> bytes:
    clean = master_key.strip()
    if len(clean) == 64:
        try:
            raw = bytes.fromhex(clean)
            if len(raw) == 32:
                return raw
        except ValueError:
            pass
    if len(clean.encode("utf-8")) >= 32:
        return hashlib.sha256(clean.encode("utf-8")).digest()
    raise ValueError("SVS_MASTER_KEY must be a 64-character hex string (32 bytes) or >= 32 UTF-8 bytes.")


def encrypt_secret(plaintext: str, master_key: str | None = None) -> bytes:
    key_str = master_key if master_key is not None else get_settings().svs_master_key
    key = _derive_aes_key(key_str)
    nonce = secrets.token_bytes(12)
    aesgcm = AESGCM(key)
    ciphertext = aesgcm.encrypt(nonce, plaintext.encode("utf-8"), None)
    return nonce + ciphertext


def decrypt_secret(blob: bytes, master_key: str | None = None) -> str:
    if len(blob) < 28:
        raise ValueError("Encrypted blob is too short to contain AES-256-GCM nonce and tag.")
    key_str = master_key if master_key is not None else get_settings().svs_master_key
    key = _derive_aes_key(key_str)
    nonce = blob[:12]
    ciphertext = blob[12:]
    aesgcm = AESGCM(key)
    plaintext_bytes = aesgcm.decrypt(nonce, ciphertext, None)
    return plaintext_bytes.decode("utf-8")


def mask_email(email: str) -> str:
    cleaned = email.strip()
    if "@" not in cleaned:
        return "***"
    local, domain = cleaned.split("@", 1)
    if len(local) <= 1:
        masked_local = "*"
    elif len(local) <= 3:
        masked_local = local[0] + "***"
    else:
        masked_local = local[:3] + "***"
    return f"{masked_local}@{domain}"


def verify_internal_secret(provided: str | None, expected: str | None = None) -> bool:
    exp = expected if expected is not None else get_settings().internal_secret
    if not provided or not exp:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), exp.encode("utf-8"))
