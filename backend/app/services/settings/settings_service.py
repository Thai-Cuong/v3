"""Single Source of Truth (SSOT) for reading/writing user settings and encrypted hidden secrets."""

from __future__ import annotations

import base64
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.security import decrypt_secret, encrypt_secret
from app.models.publishing import UserSetting

HIDDEN_SETTING_KEYS: frozenset[str] = frozenset({"tiktok.fallback_cookie_enc"})
FALLBACK_COOKIE_KEY = "tiktok.fallback_cookie_enc"


class SettingsService:
    """Manages the 27 UI settings, 2 internal UI keys, and encrypted hidden settings without leaking secrets."""

    async def load_visible_settings(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        *,
        defaults: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        values = dict(defaults)
        revision = 1
        db_keys: set[str] = set()
        async with with_tenant_tx(session, user_id):
            rows = (
                await session.execute(
                    select(UserSetting.key, UserSetting.value_json, UserSetting.revision).where(
                        UserSetting.user_id == user_id,
                        UserSetting.key.notin_(HIDDEN_SETTING_KEYS),
                    )
                )
            ).all()
            for key, val_json, rev in rows:
                k_str = str(key)
                db_keys.add(k_str)
                values[k_str] = val_json
                if int(rev) > revision:
                    revision = int(rev)

        if values.get("accounts.default_perf_range") == "yesterday":
            values["accounts.default_perf_range"] = "2d"
        if values.get("ffmpeg.preset") == "faster":
            values["ffmpeg.preset"] = "fast"
        legacy_sync = values.get("sync.max_concurrency")
        if isinstance(legacy_sync, int) and not isinstance(legacy_sync, bool) and 1 <= legacy_sync <= 4:
            if "tiktok.sync_max_concurrency" not in db_keys:
                values["tiktok.sync_max_concurrency"] = legacy_sync
            if "shopee.sync_max_concurrency" not in db_keys:
                values["shopee.sync_max_concurrency"] = legacy_sync

        for hidden_key in HIDDEN_SETTING_KEYS:
            values.pop(hidden_key, None)
        return revision, values

    async def save_visible_settings_tx(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        *,
        patch: dict[str, Any],
        base_revision: int | None,
        now: datetime | None = None,
    ) -> int:
        """Persist visible settings inside an active `with_tenant_tx` with optimistic revision lock."""
        for hidden_key in HIDDEN_SETTING_KEYS:
            if hidden_key in patch:
                raise AppError(
                    status_code=400,
                    code=ErrorCode.BAD_REQUEST,
                    message=f"Khóa nội bộ '{hidden_key}' không được cập nhật qua API cài đặt chung.",
                )

        ts = now or datetime.now(UTC)
        existing_rows = (
            await session.execute(
                text(
                    """
                    SELECT key, revision
                    FROM user_settings
                    WHERE user_id = :uid
                      AND NOT (key = ANY(:hidden_keys))
                    FOR UPDATE
                    """
                ),
                {"uid": user_id, "hidden_keys": list(HIDDEN_SETTING_KEYS)},
            )
        ).mappings().all()

        cur_rev = max((int(r["revision"]) for r in existing_rows), default=1)
        if base_revision is not None and base_revision != cur_rev:
            raise AppError(
                status_code=409,
                code=ErrorCode.CONFLICT,
                message="Cài đặt vừa được cập nhật ở tab hoặc phiên khác. Vui lòng tải lại.",
                details={
                    "current_revision": cur_rev,
                    "base_revision": base_revision,
                },
            )

        if not patch:
            return cur_rev

        new_rev = cur_rev + 1
        for key, val in patch.items():
            stmt = (
                pg_insert(UserSetting)
                .values(
                    user_id=user_id,
                    key=key,
                    value_json=val,
                    revision=new_rev,
                    updated_at=ts,
                )
                .on_conflict_do_update(
                    index_elements=[UserSetting.user_id, UserSetting.key],
                    set_={
                        "value_json": val,
                        "revision": new_rev,
                        "updated_at": ts,
                    },
                )
            )
            await session.execute(stmt)
        return new_rev

    async def set_fallback_cookie(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        raw_cookie: str,
    ) -> datetime:
        """Store encrypted TikTok fallback cookie using canonical `ciphertext_b64` key."""
        clean = raw_cookie.strip()
        now = datetime.now(UTC)
        value_json: dict[str, Any] = (
            {"ciphertext_b64": base64.b64encode(encrypt_secret(clean)).decode("ascii")}
            if clean
            else {"ciphertext_b64": ""}
        )
        async with with_tenant_tx(session, user_id):
            stmt = (
                pg_insert(UserSetting)
                .values(
                    user_id=user_id,
                    key=FALLBACK_COOKIE_KEY,
                    value_json=value_json,
                    revision=1,
                    updated_at=now,
                )
                .on_conflict_do_update(
                    index_elements=[UserSetting.user_id, UserSetting.key],
                    set_={
                        "value_json": value_json,
                        "revision": UserSetting.revision + 1,
                        "updated_at": now,
                    },
                )
            )
            await session.execute(stmt)
        if session.in_transaction():
            await session.commit()
        return now

    @staticmethod
    def decode_fallback_cookie_value(raw_val: Any) -> str:
        """Decrypt canonical `ciphertext_b64` (with read-only legacy fallback for `b64`/`ciphertext`)."""
        b64_val = ""
        if isinstance(raw_val, dict):
            b64_val = str(raw_val.get("ciphertext_b64") or raw_val.get("b64") or raw_val.get("ciphertext") or "")
        elif isinstance(raw_val, str):
            b64_val = raw_val
        if not b64_val:
            return ""
        try:
            return decrypt_secret(base64.b64decode(b64_val))
        except Exception:
            return ""

    async def get_fallback_cookie_with_meta(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
    ) -> tuple[str, datetime | None]:
        async with with_tenant_tx(session, user_id):
            row = (
                await session.execute(
                    select(UserSetting.value_json, UserSetting.updated_at).where(
                        UserSetting.user_id == user_id,
                        UserSetting.key == FALLBACK_COOKIE_KEY,
                    )
                )
            ).one_or_none()
        if row is None:
            return "", None
        raw_val, updated_at = row
        return self.decode_fallback_cookie_value(raw_val), updated_at

    async def get_fallback_cookie(self, session: AsyncSession, user_id: uuid.UUID) -> str:
        plaintext, _ = await self.get_fallback_cookie_with_meta(session, user_id)
        return plaintext


settings_service = SettingsService()
