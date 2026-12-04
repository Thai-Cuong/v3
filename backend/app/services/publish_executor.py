"""Shopee Video 8-API Publishing Executor (video_upload/01..08 + shop/01 + signature/03).

Architecture Lock (AGENTS.md & Design Lock v3):
- 100% Mobile API Gateway (`sv.shopee.vn` + `api-quic.mms.shopee.vn`), ending at
  `POST https://sv.shopee.vn/api/v2/biz/post/create`.
- State Machine with persistent transitions in `publish_job_transitions`:
  CLAIMED -> PRECHECKED -> UPLOAD_DISPATCHED -> UPLOAD_RECEIPTED -> REPORTED -> PUBLISH_SENT -> PUBLISHED | OUTCOME_UNKNOWN | FAILED | DRYRUN_OK.
- Background Lease Heartbeat (60s) renewing `lease_expires_at` (+5m) with guaranteed `finally` cleanup.
- Dual execution mode: `api` (direct `tunnel_hub` & `realtime_hub`) vs `worker`
  (`tunnel_proxy_client` -> `/internal/tunnel/dispatch` & `/internal/realtime/emit`).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import time
import uuid
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, cast
from urllib.parse import urlparse

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import get_session_factory, with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import QuotaGuard, quota_guard, vn_today
from app.core.security import decrypt_secret
from app.models.auth import User
from app.models.publishing import ActivityEvent, PublishJob, PublishJobTransition, UserSetting
from app.models.quota import UsageDailyAccount
from app.models.shopee import ShopeeAccount
from app.models.studio import MediaAsset
from app.models.tiktok import TiktokVideo
from app.services.activity_log import emit_event_logged
from app.services.caption_builder import build_publish_caption
from app.services.egress_client import EgressClient, EgressResponse, TunnelHubProtocol
from app.services.media_gc import (
    is_missing_local_asset_error,
    prune_superseded_renders_for_completed_job,
    trigger_missing_asset_sync,
)
from app.services.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.shopee_gateway import ShopeeGateway, get_shopee_gateway
from app.services.shopee_headers import (
    DEFAULT_APP_VER_CODE,
    DEFAULT_APP_VER_STR,
    DEFAULT_DEVICE_MODEL,
    DEFAULT_DEVICE_SDK,
    DeviceInfo,
    HeaderGroup,
    build_whitelist_cookie,
)
from app.services.task_tracker import upsert_task
from app.services.tunnel_hub import TunnelHub, TunnelOfflineError, TunnelRpcError, get_tunnel_hub
from app.services.tunnel_proxy_client import TunnelProxyClient, get_tunnel_proxy_client
from app.services.webhook_notifier import send_alert_webhook

logger = logging.getLogger(__name__)

VOD_BIZ_ID = 124
MAX_CART_PRODUCTS = 5
LEASE_DURATION_SECONDS = 300
DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 60.0
DEFAULT_VOD_SETTLE_DELAY_SECONDS = 5.5
CLAIMABLE_PUBLISH_STATUSES: tuple[str, ...] = (
    "SCHEDULED",
    "READY",
    "RETRY_WAIT",
    "QUEUED",
    "PREPARING_MIX",
    "FAILED",
)

TEXT_PRECHECK_URL = "https://sv.shopee.vn/api/v2/biz/text/precheck"
CONTENT_CHECK_URL = "https://sv.shopee.vn/api/v2/post/content_check"
POST_PRECHECK_URL = "https://sv.shopee.vn/api/v2/biz/post/precheck"
VOD_PREUPLOAD_URL = "https://api-quic.mms.shopee.vn/uploadapi/api/v1/vod/preupload"
VOD_REPORTUPLOAD_URL = "https://api-quic.mms.shopee.vn/uploadapi/api/v1/vod/reportupload"
COVER_IMAGE_UPLOAD_URL = "https://sv.shopee.vn/api/v2/biz/file/image"
POST_CREATE_URL = "https://sv.shopee.vn/api/v2/biz/post/create"
SHOP_VOUCHERS_URL = "https://mall.shopee.vn/api/v4/voucher_wallet/get_shop_vouchers_by_shopid"

_WANGSU_IV_CONSTANTS: tuple[int, int, int, int] = (
    -1740239670,
    -2142370622,
    -1705769280,
    -1840509240,
)


# =============================================================================
# Signature / 03 — VOD AES-128-CBC Token Decryption & S3 AWS4-HMAC-SHA256
# =============================================================================


def get_wangsu_iv() -> bytes:
    """Derive the exact 16-byte APK Shopee VOD IV (ROR32(x, 25) ^ 0x12345678, Big-Endian)."""
    iv_bytes = bytearray()
    for val in _WANGSU_IV_CONSTANTS:
        u_val = val & 0xFFFFFFFF
        rot = ((u_val >> 25) | ((u_val << 7) & 0xFFFFFFFF)) & 0xFFFFFFFF
        xored = rot ^ 0x12345678
        iv_bytes.extend(
            (
                (xored >> 24) & 0xFF,
                (xored >> 16) & 0xFF,
                (xored >> 8) & 0xFF,
                xored & 0xFF,
            )
        )
    return bytes(iv_bytes)


def _pkcs7_unpad(data: bytes, block_size: int = 16) -> bytes:
    if not data or len(data) % block_size != 0:
        raise ValueError("Ciphertext decrypted length is not a multiple of 16 bytes.")
    pad_len = data[-1]
    if pad_len < 1 or pad_len > block_size or data[-pad_len:] != bytes([pad_len] * pad_len):
        raise ValueError("Invalid PKCS7 padding on VOD token.")
    return data[:-pad_len]


def decrypt_vod_token(enc_token_b64: str, biz: int = VOD_BIZ_ID) -> str:
    """Decrypt `services[].access_key` (shopeeuss) or `services[].token` (wscloud) via AES-128-CBC."""
    cleaned = enc_token_b64.strip()
    if not cleaned:
        return ""
    key = f"shopee_vod_{biz:05d}".encode()
    iv = get_wangsu_iv()
    ciphertext = base64.b64decode(cleaned)
    decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    plaintext = _pkcs7_unpad(decryptor.update(ciphertext) + decryptor.finalize(), 16)
    return plaintext.decode("utf-8")


def sign_shopeeuss_s3_headers(
    method: str,
    host: str,
    uri: str,
    query_str: str,
    payload: bytes,
    access_key: str,
    secret_key: str,
    content_type: str = "",
) -> dict[str, str]:
    """Generate AWS4-HMAC-SHA256 headers for `shopeeuss` S3 upload (signature/03)."""
    payload_hash = hashlib.sha256(payload).hexdigest()
    now_utc = datetime.now(UTC)
    amzdate = now_utc.strftime("%Y%m%dT%H%M%SZ")
    datestamp = now_utc.strftime("%Y%m%d")

    canon_hdr = f"host:{host}\nx-amz-content-sha256:{payload_hash}\nx-amz-date:{amzdate}\n"
    signed_hdr = "host;x-amz-content-sha256;x-amz-date"
    canon_req = f"{method}\n{uri}\n{query_str}\n{canon_hdr}\n{signed_hdr}\n{payload_hash}"
    scope = f"{datestamp}/us-east-1/s3/aws4_request"
    string_to_sign = (
        f"AWS4-HMAC-SHA256\n{amzdate}\n{scope}\n"
        f"{hashlib.sha256(canon_req.encode('utf-8')).hexdigest()}"
    )

    def _hmac(key_bytes: bytes, msg: str) -> bytes:
        return hmac.new(key_bytes, msg.encode("utf-8"), hashlib.sha256).digest()

    k_sig = _hmac(
        _hmac(_hmac(_hmac(("AWS4" + secret_key).encode("utf-8"), datestamp), "us-east-1"), "s3"),
        "aws4_request",
    )
    signature = hmac.new(k_sig, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    headers: dict[str, str] = {
        "Host": host,
        "x-amz-date": amzdate,
        "x-amz-content-sha256": payload_hash,
        "Authorization": (
            f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
            f"SignedHeaders={signed_hdr}, Signature={signature}"
        ),
    }
    if content_type:
        headers["Content-Type"] = content_type
    return headers


# =============================================================================
# Strict 64-bit ID Parsing & Post-Create Payload Builder (video_upload/08)
# =============================================================================


def parse_strict_int64(raw: str | int, field_name: str) -> int:
    """Strictly convert a 64-bit external ID to exact Python `int` without ever touching float."""
    if isinstance(raw, bool):
        raise ValueError(f"Trường '{field_name}' không hợp lệ (kiểu boolean).")
    if isinstance(raw, int):
        if raw <= 0:
            raise ValueError(f"Trường '{field_name}' phải là số nguyên dương.")
        return raw
    cleaned = str(raw).strip()
    if not cleaned or not cleaned.isdigit():
        raise ValueError(f"Trường '{field_name}' ('{cleaned}') phải là chuỗi chữ số nguyên 64-bit hợp lệ.")
    value = int(cleaned)
    if value <= 0:
        raise ValueError(f"Trường '{field_name}' phải lớn hơn 0.")
    return value


def build_shopee_products_wire_list(raw_products: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize up to 5 cart products into exact `biz/post/create` wire JSON with strict int64 IDs."""
    wire_products: list[dict[str, Any]] = []
    for prod in raw_products[:MAX_CART_PRODUCTS]:
        raw_item = prod.get("item_id") or prod.get("shopee_item_id") or ""
        raw_shop = prod.get("shop_id") or prod.get("shopee_shop_id") or ""
        item_id_int = parse_strict_int64(raw_item, "item_id")
        shop_id_int = parse_strict_int64(raw_shop, "shop_id") if str(raw_shop).strip() else 0
        raw_tab = prod.get("source_tab", 2)
        source_tab = int(raw_tab) if str(raw_tab).isdigit() and int(raw_tab) in (1, 2) else 2
        wire_products.append(
            {
                "item_id": item_id_int,
                "shop_id": shop_id_int,
                "custom_name": str(prod.get("custom_name") or "").strip()[:120],
                "source_tab": source_tab,
                "mcn_campaign_token": str(prod.get("mcn_campaign_token") or "").strip(),
                "free_sample_info": None,
            }
        )
    return wire_products


def build_post_create_payload(
    *,
    video_url: str,
    video_id: str,
    cover_url: str,
    caption: str,
    width: int,
    height: int,
    size: int,
    duration_ms: int,
    products: list[dict[str, Any]],
    vouchers: list[dict[str, Any]] | None = None,
    extra_context: str = "",
    user_id_spc_u: str = "",
    device_model: str = DEFAULT_DEVICE_MODEL,
    sdk: str = DEFAULT_DEVICE_SDK,
    app_ver_code: str = DEFAULT_APP_VER_CODE,
    app_ver_str: str = DEFAULT_APP_VER_STR,
) -> dict[str, Any]:
    """Build exact APK `i1.java` + `SSZMediaPageToolTrack.fromAlbum()` JSON body for `biz/post/create`."""
    creation_id = uuid.uuid4().hex
    safe_duration_ms = max(1000, int(duration_ms or 15000))
    dur_sec = max(1, int(round(safe_duration_ms / 1000.0)))

    basic: dict[str, Any] = {
        "creation_id": creation_id,
        "scene_code": "video",
        "app_source": "shopee",
        "deprecate_creation_id": "",
        "voice_effect_id": "0",
        "music_id": "",
        "camera_magic_id": [],
        "effect_id": [],
        "is_use_beautify": 0,
        "is_use_timer": 0,
        "is_use_voice_over": 0,
        "is_use_effect": 0,
        "is_use_trimmer": 0,
        "is_use_camera_magic": 0,
        "is_use_text": 0,
        "is_use_sticker": 0,
        "is_use_speed": 0,
        "is_use_timer_to_pause": 0,
        "is_use_text_to_speech": 0,
        "media_source": "album",
        "is_create_from_multiple_videos": 0,
        "multiple_video_seg_cnt": 0,
        "multiple_video_seg_cnt_duration": "",
        "hashtag_name_list": [],
        "seg_cnt": 1,
        "app_version": app_ver_str,
        "os": "Android",
        "video_time": f"{dur_sec}s",
    }
    clean_spc_u = str(user_id_spc_u or "").strip()
    if clean_spc_u.isdigit():
        spc_u_int = int(clean_spc_u)
        basic["mainAccountID"] = spc_u_int
        basic["subAccountID"] = spc_u_int

    report_str = json.dumps(
        {
            "hashtag_info": [],
            "creation_basic_info": [basic],
            "beautify_info": [],
            "music_info": [
                {
                    "creation_id": creation_id,
                    "music_id": "",
                    "is_trimmed": 0,
                    "music_start_time": 0,
                    "trim_start": 0,
                    "trim_end": 0,
                    "music_md5": "",
                    "used_page": "",
                }
            ],
            "magic_info": [],
            "effect_info": [],
            "speed_info": [],
            "trimmer_info": [
                {
                    "creation_id": creation_id,
                    "begin_time": 0,
                    "end_time": safe_duration_ms,
                    "rank": 0,
                }
            ],
            "timer_info": [],
            "text_info": [],
            "sticker_info": [],
            "timer_to_pause_info": [],
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )

    content_obj: dict[str, Any] = {
        "from_source": "app",
        "caption": caption,
        "video": {
            "url": video_url,
            "video_id": video_id,
            "cover": cover_url,
            "width": int(width or 576),
            "height": int(height or 1024),
            "size": int(size or 0),
            "duration": safe_duration_ms,
            "watermark_cover_url": "",
            "skip_cover_check": False,
            "is_ugc_cover": True,
        },
        "mentions": [],
        "hashtags": [],
        "products": products,
        "post_attr": {"share_to_friends": False},
        "images": [],
        "content_type": 0,
        "content_source": 0,
        "is_creator_claim_aigc": False,
    }
    if vouchers:
        content_obj["vouchers"] = vouchers

    return {
        "content": content_obj,
        "app_info": {
            "system_os": "Android",
            "system_version": sdk.strip() or DEFAULT_DEVICE_SDK,
            "app_version": app_ver_code,
            "device_model": device_model.strip() or DEFAULT_DEVICE_MODEL,
        },
        "media_sdk_info": {
            "edit": [
                {
                    "beauty_filter": [],
                    "magic": [],
                    "media_type": 1,
                    "text": 0,
                    "sticker": [],
                    "magic_type": [],
                    "filter_id": [],
                }
            ],
            "game_info": "",
            "cover_text_info": "",
            "ug_reward_context_value": "",
            "use_product_clip": False,
        },
        "media_sdk_report": report_str,
        "allow_info": {"allow_stitch": True, "allow_duet": True},
        "extra_context": extra_context,
    }


def _build_multipart_jpeg(jpeg_bytes: bytes, filename: str = "cover.jpg") -> tuple[bytes, str]:
    boundary = f"----OkHttpFormBoundary{uuid.uuid4().hex[:16]}"
    parts = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: image/jpeg\r\n\r\n"
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    return parts + jpeg_bytes + tail, f"multipart/form-data; boundary={boundary}"


def _parse_json_dict(resp: EgressResponse) -> dict[str, Any]:
    try:
        parsed = resp.json()
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


class _WorkerTunnelAdapter:
    """Adapter implementing `TunnelHubProtocol` via `/internal/tunnel/dispatch` for ARQ worker mode."""

    def __init__(self, proxy_client: TunnelProxyClient) -> None:
        self._proxy_client = proxy_client

    async def dispatch(
        self,
        *,
        user_id: uuid.UUID,
        action: str,
        payload: dict[str, Any],
        target_machine_id: str | None = None,
        timeout_sec: float = 30.0,
    ) -> dict[str, Any]:
        return await self._proxy_client.dispatch_tunnel_rpc(
            user_id=user_id,
            action=action,
            payload=payload,
            target_machine_id=target_machine_id,
            timeout_sec=timeout_sec,
        )


@dataclass
class PublishExecutionResult:
    ok: bool
    dry_run: bool
    job_id: uuid.UUID
    status: str
    checkpoint: str
    published_post_id: str = ""
    published_post_url: str = ""
    error_code: str = ""
    error_message: str = ""
    dry_run_payload: dict[str, Any] | None = None
    steps_completed: list[str] = field(default_factory=list)


class PublishExecutor:
    """Executes the full 8-API Shopee Video publishing pipeline with state-machine safety & lease heartbeat."""

    def __init__(
        self,
        *,
        execution_mode: Literal["api", "worker"] = "api",
        gateway: ShopeeGateway | None = None,
        tunnel_hub: TunnelHub | None = None,
        realtime_hub: RealtimeHub | None = None,
        tunnel_proxy_client: TunnelProxyClient | None = None,
        quota_service: QuotaGuard | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        heartbeat_interval_sec: float = DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
        vod_settle_delay_sec: float = DEFAULT_VOD_SETTLE_DELAY_SECONDS,
        enable_shop_vouchers: bool = False,
    ) -> None:
        self._execution_mode: Literal["api", "worker"] = execution_mode
        self._tunnel_proxy_client = tunnel_proxy_client or get_tunnel_proxy_client()
        self._tunnel_hub = tunnel_hub
        self._realtime_hub = realtime_hub
        self._quota = quota_service or quota_guard
        self._session_factory = session_factory
        self._heartbeat_interval_sec = max(0.05, float(heartbeat_interval_sec))
        self._vod_settle_delay_sec = max(0.0, float(vod_settle_delay_sec))
        self._enable_shop_vouchers = enable_shop_vouchers

        if gateway is not None:
            self._gateway = gateway
        elif execution_mode == "worker":
            worker_adapter = _WorkerTunnelAdapter(self._tunnel_proxy_client)
            self._gateway = ShopeeGateway(
                egress_client=EgressClient(tunnel_hub=worker_adapter),
                quota_service=self._quota,
            )
        else:
            self._gateway = get_shopee_gateway()

    def _get_session_factory(self) -> async_sessionmaker[AsyncSession]:
        return self._session_factory or get_session_factory()

    def _get_gc_tunnel(self) -> TunnelHubProtocol:
        if self._execution_mode == "worker":
            return _WorkerTunnelAdapter(self._tunnel_proxy_client)
        return self._tunnel_hub or get_tunnel_hub()

    async def _dispatch_desktop(
        self,
        *,
        user_id: uuid.UUID,
        action: str,
        payload: dict[str, Any],
        target_machine_id: str | None = None,
        timeout_sec: float | None = None,
        message_id: str | None = None,
    ) -> dict[str, Any]:
        if self._execution_mode == "worker":
            return await self._tunnel_proxy_client.dispatch_tunnel_rpc(
                user_id=user_id,
                action=action,
                payload=payload,
                target_machine_id=target_machine_id,
                timeout_sec=timeout_sec,
                message_id=message_id,
            )
        hub = self._tunnel_hub or get_tunnel_hub()
        return await hub.dispatch(
            user_id=user_id,
            action=action,
            payload=payload,
            target_machine_id=target_machine_id,
            timeout_sec=timeout_sec,
            message_id=message_id,
        )

    async def _emit_progress(
        self,
        *,
        user_id: uuid.UUID,
        job_id: uuid.UUID,
        stage: str,
        status: str,
        progress: int,
        message: str = "",
        extra: dict[str, Any] | None = None,
    ) -> None:
        event_data: dict[str, Any] = {
            "job_id": str(job_id),
            "stage": stage,
            "status": status,
            "progress": progress,
            "message": message,
        }
        if extra:
            event_data.update(extra)
        detail_msg = message
        if not detail_msg:
            st_up = status.upper()
            if st_up == "RETRY_WAIT":
                detail_msg = "Tạm lỗi — đang chờ thử lại tự động"
            elif st_up == "OUTCOME_UNKNOWN":
                detail_msg = "Chưa xác nhận được kết quả đăng — vui lòng kiểm tra"
            elif st_up == "CANCELLED":
                detail_msg = "Bài đăng đã hủy"
            elif st_up in ("PUBLISHED", "DRYRUN_OK", "DONE"):
                detail_msg = "Đăng video hoàn tất"
            elif st_up in ("FAILED", "ERROR"):
                detail_msg = "Đăng bài gặp lỗi"
            else:
                detail_msg = f"Đang tải lên & đăng Shopee Video ({stage or status})..."
        await upsert_task(
            user_id,
            task_id=f"publish_{job_id}",
            kind="publish",
            label=f"Đăng bài #{str(job_id)[:8]}",
            status=status,
            detail=detail_msg,
            progress=progress,
            realtime=self._realtime_hub if self._execution_mode != "worker" else None,
            tunnel_proxy_client=self._tunnel_proxy_client if self._execution_mode == "worker" else None,
        )
        try:
            if self._execution_mode == "worker":
                await self._tunnel_proxy_client.emit_realtime_event(
                    user_id=user_id,
                    event="publish.progress",
                    data=event_data,
                )
            else:
                hub = self._realtime_hub or get_realtime_hub()
                await hub.emit(user_id, "publish.progress", event_data)
        except Exception as exc:
            logger.debug("publish.progress emit ignored: %s", exc)

    async def _lease_heartbeat_loop(
        self,
        *,
        user_id: uuid.UUID,
        job_id: uuid.UUID,
        lease_token: uuid.UUID,
    ) -> None:
        """Background heartbeat renewing `lease_expires_at` every 60s while upload/publish is running."""
        factory = self._get_session_factory()
        while True:
            await asyncio.sleep(self._heartbeat_interval_sec)
            try:
                async with factory() as hb_session, with_tenant_tx(hb_session, user_id):
                    await hb_session.execute(
                        text(
                            """
                            UPDATE publish_jobs
                            SET lease_expires_at = NOW() + make_interval(secs => :secs),
                                updated_at = NOW()
                            WHERE id = :job_id
                              AND user_id = :user_id
                              AND lease_token = :lease_token
                              AND status = 'RUNNING'
                            """
                        ),
                        {
                            "secs": LEASE_DURATION_SECONDS,
                            "job_id": job_id,
                            "user_id": user_id,
                            "lease_token": lease_token,
                        },
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Lease heartbeat error for job %s: %s", job_id, exc)

    async def _record_transition(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        job_id: uuid.UUID,
        from_status: str,
        to_status: str,
        checkpoint: str,
        note: str = "",
    ) -> None:
        session.add(
            PublishJobTransition(
                user_id=user_id,
                job_id=job_id,
                from_status=from_status,
                to_status=to_status,
                checkpoint=checkpoint,
                note=note[:500],
            )
        )

    async def _log_activity(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        level: str,
        action_status: str,
        message: str,
        account_name: str,
        video_id: str,
        job_id: uuid.UUID,
        response_code: int | None = None,
    ) -> None:
        session.add(
            ActivityEvent(
                user_id=user_id,
                level=level,
                area="publish",
                action_status=action_status,
                message=message[:500],
                account_name=account_name,
                video_id=video_id,
                job_id=job_id,
                response_code=response_code,
            )
        )

    async def _mark_terminal(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        job_id: uuid.UUID,
        from_status: str,
        to_status: str,
        checkpoint: str,
        error_code: str = "",
        error_message: str = "",
        response_code: int | None = None,
        next_retry_at: datetime | None = None,
        note: str = "",
        account_name: str = "",
        video_id: str = "",
    ) -> None:
        async with with_tenant_tx(session, user_id):
            job_row = await session.get(PublishJob, job_id)
            if job_row is not None:
                job_row.status = to_status
                job_row.checkpoint = checkpoint
                job_row.error_code = error_code
                job_row.error_message = error_message[:1000]
                if response_code is not None:
                    job_row.response_code = response_code
                job_row.lease_token = None
                job_row.lease_expires_at = None
                job_row.next_retry_at = next_retry_at
                job_row.updated_at = datetime.now(UTC)
            await self._record_transition(
                session,
                user_id=user_id,
                job_id=job_id,
                from_status=from_status,
                to_status=to_status,
                checkpoint=checkpoint,
                note=note or error_message or error_code,
            )
            level = "WARNING" if to_status in ("RETRY_WAIT", "OUTCOME_UNKNOWN") else "ERROR"
            terminal_msg = error_message or error_code or f"Publish transitioned to {to_status}"
            await self._log_activity(
                session,
                user_id=user_id,
                level=level,
                action_status=to_status,
                message=terminal_msg,
                account_name=account_name,
                video_id=video_id,
                job_id=job_id,
                response_code=response_code,
            )

        await self._emit_progress(
            user_id=user_id,
            job_id=job_id,
            stage=(checkpoint or to_status).lower(),
            status=to_status,
            progress=0 if to_status == "RETRY_WAIT" else 100,
            message=terminal_msg,
        )
        await emit_event_logged(
            user_id,
            area="publish",
            level=level,
            action_status=to_status,
            realtime=self._realtime_hub if self._execution_mode != "worker" else None,
            tunnel_proxy_client=self._tunnel_proxy_client if self._execution_mode == "worker" else None,
        )

        if to_status in ("FAILED", "OUTCOME_UNKNOWN"):
            await send_alert_webhook(
                user_id,
                event=f"publish.{to_status.lower()}",
                title=f"Xuất bản video {to_status} ({account_name or 'Shopee'})",
                message=error_message or error_code or f"Publish job transitioned to {to_status}",
                level="WARNING" if to_status == "OUTCOME_UNKNOWN" else "ERROR",
                details={
                    "job_id": str(job_id),
                    "status": to_status,
                    "checkpoint": checkpoint,
                    "error_code": error_code,
                    "account_name": account_name,
                    "video_id": video_id,
                },
                session_factory=self._get_session_factory(),
            )

    async def _update_checkpoint(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        job_id: uuid.UUID,
        checkpoint: str,
        note: str = "",
    ) -> None:
        async with with_tenant_tx(session, user_id):
            job_row = await session.get(PublishJob, job_id)
            if job_row is not None:
                job_row.checkpoint = checkpoint
                job_row.updated_at = datetime.now(UTC)
            await self._record_transition(
                session,
                user_id=user_id,
                job_id=job_id,
                from_status="RUNNING",
                to_status="RUNNING",
                checkpoint=checkpoint,
                note=note,
            )

    async def _fetch_shop_vouchers(
        self,
        session: AsyncSession,
        user: User,
        account: ShopeeAccount,
        *,
        cookie_str: str,
        proxy_url: str,
        dev: DeviceInfo,
        products: list[dict[str, Any]],
        target_machine_id: str | None,
    ) -> list[dict[str, Any]]:
        """Best-effort `shop/01_get_shop_vouchers` (Unsigned Mobile) for attached cart products."""
        shop_to_items: dict[int, list[int]] = {}
        for p in products:
            sid = int(p.get("shop_id") or 0)
            iid = int(p.get("item_id") or 0)
            if sid > 0 and iid > 0:
                shop_to_items.setdefault(sid, []).append(iid)

        vouchers_out: list[dict[str, Any]] = []
        now_ts = int(time.time())
        egress_mode = cast(Literal["pc_tunnel", "proxy"], account.egress_mode)
        for shop_id_int, item_ids in shop_to_items.items():
            try:
                url = f"{SHOP_VOUCHERS_URL}?shopid={shop_id_int}&with_claiming_status=true"
                resp = await self._gateway.request(
                    session,
                    user,
                    method="GET",
                    url=url,
                    action="shopee.shop.vouchers",
                    cookie_str=cookie_str,
                    egress_mode=egress_mode,
                    proxy_url=proxy_url or None,
                    account_id=account.id,
                    device_profile_name=account.device_profile_name,
                    device_info=dev,
                    header_group=HeaderGroup.UNSIGNED_MOBILE,
                    target_machine_id=target_machine_id,
                )
                body = _parse_json_dict(resp)
                if resp.status_code != 200 or int(body.get("error", -1)) != 0:
                    continue
                vlist = (body.get("data") or {}).get("voucher_list") or []
                for v in vlist:
                    if not isinstance(v, dict):
                        continue
                    if v.get("disabled") or v.get("fully_used") or v.get("fully_claimed"):
                        continue
                    if int(v.get("percentage_used") or 0) >= 100:
                        continue
                    end_time = int(v.get("end_time") or 0)
                    if end_time and end_time <= now_ts:
                        continue
                    promo_raw = v.get("promotionid")
                    code_str = str(v.get("voucher_code") or "").strip()
                    if promo_raw is None or not code_str:
                        continue
                    promo_id = parse_strict_int64(promo_raw, "promotion_id")
                    vouchers_out.append(
                        {
                            "shop_item_ids": item_ids,
                            "promotion_id": promo_id,
                            "voucher_code": code_str,
                        }
                    )
                    break
            except Exception:
                continue
        return vouchers_out

    async def execute_job(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        job_id: uuid.UUID,
        dry_run: bool = False,
        require_cart: bool = False,
    ) -> PublishExecutionResult:
        """Execute a single publish job through the full 8-API Shopee Video mobile pipeline."""
        if session.in_transaction():
            await session.commit()

        user = await session.get(User, user_id)
        if user is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy người dùng.")

        if session.in_transaction():
            await session.commit()

        # 1. Load tenant records under FORCE RLS
        async with with_tenant_tx(session, user_id):
            job = await session.get(PublishJob, job_id)
            if job is None:
                raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy lệnh đăng bài.")
            if job.status == "RUNNING":
                raise AppError(status_code=409, code=ErrorCode.CONFLICT, message="Bài đăng này đang được thực thi.")
            if job.status == "CANCELLED":
                raise AppError(
                    status_code=409,
                    code=ErrorCode.CONFLICT,
                    message="Bài đăng đã bị hủy (CANCELLED) và không thể thực thi lại.",
                )
            if job.status == "PUBLISHED" and not dry_run:
                raise AppError(status_code=409, code=ErrorCode.CONFLICT, message="Bài đăng này đã xuất bản thành công.")
            if job.status == "OUTCOME_UNKNOWN" and not dry_run:
                raise AppError(
                    status_code=409,
                    code=ErrorCode.CONFLICT,
                    message="Bài đăng đang ở trạng thái OUTCOME_UNKNOWN — cần đối soát thủ công qua /outcome-review.",
                )

            account = await session.get(ShopeeAccount, job.account_id)
            if account is None or account.archived_at is not None:
                raise AppError(
                    status_code=404,
                    code=ErrorCode.NOT_FOUND,
                    message="Tài khoản Shopee của bài đăng không tồn tại hoặc đã bị lưu trữ.",
                )

            settings_rows = (
                await session.execute(
                    select(UserSetting).where(
                        UserSetting.user_id == user_id,
                        UserSetting.key.in_(
                            (
                                "publish.no_cart_policy",
                                "publish.default_no_cart_policy",
                                "publish.default_daily_quota",
                                "publish.caption_template",
                                "publish.default_hashtags",
                            )
                        ),
                    )
                )
            ).scalars().all()
            user_settings_map: dict[str, Any] = {row.key: row.value_json for row in settings_rows}

            video_row: TiktokVideo | None = None
            if job.tiktok_video_id:
                video_row = (
                    await session.execute(
                        select(TiktokVideo).where(
                            TiktokVideo.user_id == user_id,
                            TiktokVideo.video_id == job.tiktok_video_id,
                        )
                    )
                ).scalar_one_or_none()

            resolved_asset_id = (
                job.local_asset_id.strip()
                or (video_row.latest_render_asset_id.strip() if video_row and video_row.latest_render_asset_id else "")
                or (video_row.asset_id.strip() if video_row and video_row.asset_id else "")
            )
            media_asset: MediaAsset | None = None
            if resolved_asset_id:
                media_assets = list(
                    (
                        await session.execute(
                            select(MediaAsset)
                            .where(
                                MediaAsset.user_id == user_id,
                                MediaAsset.asset_id == resolved_asset_id,
                            )
                            .order_by(MediaAsset.created_at.desc())
                        )
                    )
                    .scalars()
                    .all()
                )
                if media_assets:
                    hub = self._tunnel_hub or get_tunnel_hub()
                    is_online_fn = getattr(hub, "is_online", None)
                    if callable(is_online_fn):
                        for candidate_asset in media_assets:
                            if is_online_fn(user_id, candidate_asset.device_machine_id):
                                media_asset = candidate_asset
                                break
                    if media_asset is None:
                        media_asset = media_assets[0]

            first_active_acc_id = (
                await session.execute(
                    select(ShopeeAccount.id)
                    .where(
                        ShopeeAccount.user_id == user_id,
                        ShopeeAccount.archived_at.is_(None),
                        ShopeeAccount.enabled.is_(True),
                    )
                    .order_by(ShopeeAccount.created_at.asc())
                    .limit(1)
                )
            ).scalar_one_or_none()

            today_vn = vn_today()
            quota_day: date = (job.target_date or today_vn) if dry_run else today_vn
            published_on_day = int(
                (
                    await session.execute(
                        select(UsageDailyAccount.publish_count).where(
                            UsageDailyAccount.user_id == user_id,
                            UsageDailyAccount.account_id == account.id,
                            UsageDailyAccount.usage_date == quota_day,
                        )
                    )
                ).scalar_one_or_none()
                or 0
            )

            prev_status = job.status
            job_caption_raw = job.caption
            job_products_raw = list(job.shopee_products_json or [])
            job_video_id = job.tiktok_video_id or ""
            job_attempt_count = int(job.attempt_count or 0)

        steps_completed: list[str] = []

        # 2. Check user suspension
        if user.is_suspended:
            await self._mark_terminal(
                session,
                user_id=user_id,
                job_id=job_id,
                from_status=prev_status,
                to_status="FAILED",
                checkpoint="CLAIMED",
                error_code=ErrorCode.ACCOUNT_SUSPENDED,
                error_message="Tài khoản người dùng đang bị tạm khóa.",
                account_name=account.name,
                video_id=job_video_id,
            )
            return PublishExecutionResult(
                ok=False,
                dry_run=dry_run,
                job_id=job_id,
                status="FAILED",
                checkpoint="CLAIMED",
                error_code=ErrorCode.ACCOUNT_SUSPENDED,
                error_message="Tài khoản người dùng đang bị tạm khóa.",
                steps_completed=steps_completed,
            )

        # 3. Re-verify `plan_expires_at` RIGHT AT EXECUTION TIME (docs/01 §4.2, TC-6.2)
        effective_plan = await self._quota.resolve_effective_plan(session, user)
        if effective_plan.hard_expired:
            msg = "Gói dịch vụ đã hết hạn lúc thực thi. Vui lòng gia hạn để tiếp tục đăng video."
            await self._mark_terminal(
                session,
                user_id=user_id,
                job_id=job_id,
                from_status=prev_status,
                to_status="FAILED",
                checkpoint="CLAIMED",
                error_code=ErrorCode.PLAN_EXPIRED,
                error_message=msg,
                account_name=account.name,
                video_id=job_video_id,
            )
            return PublishExecutionResult(
                ok=False,
                dry_run=dry_run,
                job_id=job_id,
                status="FAILED",
                checkpoint="CLAIMED",
                error_code=ErrorCode.PLAN_EXPIRED,
                error_message=msg,
                steps_completed=steps_completed,
            )
        if effective_plan.plan_expired:
            if first_active_acc_id is not None and first_active_acc_id != account.id:
                msg = (
                    "Gói VIP đã hết hạn lúc thực thi. Chỉ tài khoản Shopee đầu tiên được phép đăng "
                    "theo giới hạn gói Dùng thử."
                )
                await self._mark_terminal(
                    session,
                    user_id=user_id,
                    job_id=job_id,
                    from_status=prev_status,
                    to_status="FAILED",
                    checkpoint="CLAIMED",
                    error_code=ErrorCode.PLAN_EXPIRED,
                    error_message=msg,
                    account_name=account.name,
                    video_id=job_video_id,
                )
                return PublishExecutionResult(
                    ok=False,
                    dry_run=dry_run,
                    job_id=job_id,
                    status="FAILED",
                    checkpoint="CLAIMED",
                    error_code=ErrorCode.PLAN_EXPIRED,
                    error_message=msg,
                    steps_completed=steps_completed,
                )
            if published_on_day >= effective_plan.daily_publish_per_account:
                msg = (
                    f"Gói VIP đã hết hạn lúc thực thi và tài khoản đã đạt trần "
                    f"{effective_plan.daily_publish_per_account} bài/ngày của gói Dùng thử."
                )
                await self._mark_terminal(
                    session,
                    user_id=user_id,
                    job_id=job_id,
                    from_status=prev_status,
                    to_status="FAILED",
                    checkpoint="CLAIMED",
                    error_code=ErrorCode.PLAN_EXPIRED,
                    error_message=msg,
                    account_name=account.name,
                    video_id=job_video_id,
                )
                return PublishExecutionResult(
                    ok=False,
                    dry_run=dry_run,
                    job_id=job_id,
                    status="FAILED",
                    checkpoint="CLAIMED",
                    error_code=ErrorCode.PLAN_EXPIRED,
                    error_message=msg,
                    steps_completed=steps_completed,
                )
        steps_completed.append("plan_check")

        # Hard publish quota guard on execution day
        setting_quota_raw = user_settings_map.get("publish.default_daily_quota")
        setting_quota = int(setting_quota_raw) if isinstance(setting_quota_raw, int) and setting_quota_raw > 0 else None
        configured_quota = account.daily_quota if account.daily_quota is not None else setting_quota
        effective_daily_limit = (
            min(configured_quota, effective_plan.daily_publish_per_account)
            if configured_quota is not None and configured_quota > 0
            else effective_plan.daily_publish_per_account
        )
        if not dry_run and published_on_day >= effective_daily_limit:
            msg = f"Tài khoản '{account.name}' đã đạt giới hạn {effective_daily_limit} bài đăng trong ngày {quota_day.isoformat()}."
            await self._mark_terminal(
                session,
                user_id=user_id,
                job_id=job_id,
                from_status=prev_status,
                to_status="FAILED",
                checkpoint="CLAIMED",
                error_code=ErrorCode.PUBLISH_QUOTA_EXCEEDED,
                error_message=msg,
                account_name=account.name,
                video_id=job_video_id,
            )
            return PublishExecutionResult(
                ok=False,
                dry_run=dry_run,
                job_id=job_id,
                status="FAILED",
                checkpoint="CLAIMED",
                error_code=ErrorCode.PUBLISH_QUOTA_EXCEEDED,
                error_message=msg,
                steps_completed=steps_completed,
            )

        # 4. Validate Shopee mobile cookie (`SPC_ST` required)
        cookie_str = ""
        if account.cookie_whitelist_enc:
            cookie_str = decrypt_secret(account.cookie_whitelist_enc)
        elif account.cookie_raw_enc:
            cookie_str = decrypt_secret(account.cookie_raw_enc)
        proxy_url = decrypt_secret(account.proxy_url_enc) if account.proxy_url_enc else ""

        if not account.has_spc_st or not cookie_str.strip():
            msg = "Tài khoản Shopee thiếu cookie di động SPC_ST hợp lệ."
            await self._mark_terminal(
                session,
                user_id=user_id,
                job_id=job_id,
                from_status=prev_status,
                to_status="FAILED",
                checkpoint="CLAIMED",
                error_code="NO_SPC_ST",
                error_message=msg,
                account_name=account.name,
                video_id=job_video_id,
            )
            return PublishExecutionResult(
                ok=False,
                dry_run=dry_run,
                job_id=job_id,
                status="FAILED",
                checkpoint="CLAIMED",
                error_code="NO_SPC_ST",
                error_message=msg,
                steps_completed=steps_completed,
            )
        steps_completed.append("account_check")

        # 5. Enforce `no_cart_policy` & max 5 cart products
        perms = account.permissions_json if isinstance(account.permissions_json, dict) else {}
        can_attach_cart_raw = perms.get("can_attach_cart")
        can_attach_cart: bool = True if can_attach_cart_raw is None else bool(can_attach_cart_raw)

        default_no_cart_policy = str(
            user_settings_map.get("publish.no_cart_policy")
            or user_settings_map.get("publish.default_no_cart_policy")
            or "post_without_cart"
        ).strip()
        if default_no_cart_policy not in ("block", "post_without_cart"):
            default_no_cart_policy = "post_without_cart"
        effective_no_cart_policy = (
            account.no_cart_policy
            if account.no_cart_policy in ("block", "post_without_cart")
            else default_no_cart_policy
        )

        wire_products: list[dict[str, Any]] = []
        if not job_products_raw:
            if require_cart and effective_no_cart_policy == "block":
                msg = "Bài đăng chưa gắn sản phẩm Shopee và chính sách đang đặt là 'block' (NO_CART_BLOCKED)."
                await self._mark_terminal(
                    session,
                    user_id=user_id,
                    job_id=job_id,
                    from_status=prev_status,
                    to_status="FAILED",
                    checkpoint="CLAIMED",
                    error_code="NO_CART_BLOCKED",
                    error_message=msg,
                    account_name=account.name,
                    video_id=job_video_id,
                )
                return PublishExecutionResult(
                    ok=False,
                    dry_run=dry_run,
                    job_id=job_id,
                    status="FAILED",
                    checkpoint="CLAIMED",
                    error_code="NO_CART_BLOCKED",
                    error_message=msg,
                    steps_completed=steps_completed,
                )
            wire_products = []
        elif not can_attach_cart:
            if effective_no_cart_policy == "block":
                msg = "Tài khoản không có quyền gắn giỏ hàng và chính sách đang đặt là 'block' (NO_CART_BLOCKED)."
                await self._mark_terminal(
                    session,
                    user_id=user_id,
                    job_id=job_id,
                    from_status=prev_status,
                    to_status="FAILED",
                    checkpoint="CLAIMED",
                    error_code="NO_CART_BLOCKED",
                    error_message=msg,
                    account_name=account.name,
                    video_id=job_video_id,
                )
                return PublishExecutionResult(
                    ok=False,
                    dry_run=dry_run,
                    job_id=job_id,
                    status="FAILED",
                    checkpoint="CLAIMED",
                    error_code="NO_CART_BLOCKED",
                    error_message=msg,
                    steps_completed=steps_completed,
                )
            wire_products = []
        else:
            if len(job_products_raw) > MAX_CART_PRODUCTS:
                job_products_raw = job_products_raw[:MAX_CART_PRODUCTS]
            try:
                wire_products = build_shopee_products_wire_list(job_products_raw)
            except ValueError as exc:
                await self._mark_terminal(
                    session,
                    user_id=user_id,
                    job_id=job_id,
                    from_status=prev_status,
                    to_status="FAILED",
                    checkpoint="CLAIMED",
                    error_code="INVALID_PRODUCT_ID",
                    error_message=str(exc),
                    account_name=account.name,
                    video_id=job_video_id,
                )
                return PublishExecutionResult(
                    ok=False,
                    dry_run=dry_run,
                    job_id=job_id,
                    status="FAILED",
                    checkpoint="CLAIMED",
                    error_code="INVALID_PRODUCT_ID",
                    error_message=str(exc),
                    steps_completed=steps_completed,
                )
        steps_completed.append("no_cart_policy_check")

        # 6. Verify local MediaAsset + target_machine_id
        if not resolved_asset_id or media_asset is None:
            msg = "Không tìm thấy tệp video cục bộ (media_assets) trên máy tính khách để đăng."
            await self._mark_terminal(
                session,
                user_id=user_id,
                job_id=job_id,
                from_status=prev_status,
                to_status="FAILED",
                checkpoint="CLAIMED",
                error_code=ErrorCode.ASSET_NOT_DOWNLOADED,
                error_message=msg,
                account_name=account.name,
                video_id=job_video_id,
            )
            return PublishExecutionResult(
                ok=False,
                dry_run=dry_run,
                job_id=job_id,
                status="FAILED",
                checkpoint="CLAIMED",
                error_code=ErrorCode.ASSET_NOT_DOWNLOADED,
                error_message=msg,
                steps_completed=steps_completed,
            )
        target_machine_id = media_asset.device_machine_id
        steps_completed.append("local_asset_check")

        # Normalize caption cleanly (<= 150 chars, zero raw placeholders)
        default_hashtags = str(user_settings_map.get("publish.default_hashtags") or "")
        clean_caption = build_publish_caption(
            job_caption_raw,
            product_title="",
            video_caption=job_caption_raw,
            hashtags=default_hashtags if "{" in job_caption_raw else "",
        )

        dev_info = DeviceInfo(
            device_id=account.device_android_id or "",
            device_model=account.device_model or "",
            sdk=DEFAULT_DEVICE_SDK,
        ).normalized()
        egress_mode = cast(Literal["pc_tunnel", "proxy"], account.egress_mode)

        # 7. Claim Lease (`CLAIMED`) & Start 60s Lease Heartbeat
        lease_token = uuid.uuid4()
        heartbeat_task: asyncio.Task[None] | None = None
        current_checkpoint = "CLAIMED"

        if not dry_run:
            async with with_tenant_tx(session, user_id):
                claim_now = datetime.now(UTC)
                claim_stmt = (
                    update(PublishJob)
                    .where(
                        PublishJob.id == job_id,
                        PublishJob.user_id == user_id,
                        PublishJob.status.in_(CLAIMABLE_PUBLISH_STATUSES),
                    )
                    .values(
                        status="RUNNING",
                        checkpoint="CLAIMED",
                        attempt_count=PublishJob.attempt_count + 1,
                        lease_token=lease_token,
                        lease_expires_at=claim_now + timedelta(seconds=LEASE_DURATION_SECONDS),
                        local_asset_id=resolved_asset_id,
                        caption=clean_caption,
                        target_date=today_vn,
                        error_code="",
                        error_message="",
                        updated_at=claim_now,
                    )
                    .returning(PublishJob.id)
                )
                claimed_id = (await session.execute(claim_stmt)).scalar_one_or_none()
                if claimed_id is None:
                    return PublishExecutionResult(
                        ok=False,
                        dry_run=False,
                        job_id=job_id,
                        status="RUNNING",
                        checkpoint="CLAIMED",
                        error_code="ALREADY_CLAIMED",
                        error_message="Bài đăng đã được worker khác nhận thực thi (CAS skip).",
                        steps_completed=steps_completed,
                    )
                await self._record_transition(
                    session,
                    user_id=user_id,
                    job_id=job_id,
                    from_status=prev_status,
                    to_status="RUNNING",
                    checkpoint="CLAIMED",
                    note=f"Claimed lease {lease_token} on machine {target_machine_id}",
                )
            steps_completed.append("claimed")
            await self._emit_progress(
                user_id=user_id,
                job_id=job_id,
                stage="claimed",
                status="RUNNING",
                progress=5,
                message="Đã nhận phiên thực thi và cấp lease.",
            )
            heartbeat_task = asyncio.create_task(
                self._lease_heartbeat_loop(
                    user_id=user_id,
                    job_id=job_id,
                    lease_token=lease_token,
                )
            )

        try:
            # =================================================================
            # API 01: POST https://sv.shopee.vn/api/v2/biz/text/precheck (Signed)
            # =================================================================
            resp_01 = await self._gateway.request(
                session,
                user,
                method="POST",
                url=TEXT_PRECHECK_URL,
                action="shopee.publish.text_precheck",
                cookie_str=cookie_str,
                egress_mode=egress_mode,
                proxy_url=proxy_url or None,
                account_id=account.id,
                device_profile_name=account.device_profile_name,
                device_info=dev_info,
                header_group=HeaderGroup.SIGNED_MOBILE,
                body_json={"text": clean_caption},
                target_machine_id=target_machine_id,
            )
            body_01 = _parse_json_dict(resp_01)
            code_01 = int(body_01.get("code", -1)) if body_01 else -1
            if resp_01.status_code != 200 or code_01 != 0:
                err_msg = str(body_01.get("msg") or f"text/precheck thất bại (HTTP {resp_01.status_code}, code={code_01})")
                await self._mark_terminal(
                    session,
                    user_id=user_id,
                    job_id=job_id,
                    from_status=prev_status if dry_run else "RUNNING",
                    to_status="FAILED",
                    checkpoint=current_checkpoint,
                    error_code="TEXT_PRECHECK_FAILED",
                    error_message=err_msg,
                    response_code=code_01 if code_01 != -1 else resp_01.status_code,
                    account_name=account.name,
                    video_id=job_video_id,
                )
                return PublishExecutionResult(
                    ok=False,
                    dry_run=dry_run,
                    job_id=job_id,
                    status="FAILED",
                    checkpoint=current_checkpoint,
                    error_code="TEXT_PRECHECK_FAILED",
                    error_message=err_msg,
                    steps_completed=steps_completed,
                )
            steps_completed.append("01_text_precheck")
            await self._emit_progress(
                user_id=user_id,
                job_id=job_id,
                stage="text_precheck",
                status="RUNNING" if not dry_run else prev_status,
                progress=15,
                message="Kiểm duyệt văn bản & hashtag hợp lệ.",
            )

            # =================================================================
            # API 02: POST https://sv.shopee.vn/api/v2/post/content_check (Signed)
            # =================================================================
            resp_02 = await self._gateway.request(
                session,
                user,
                method="POST",
                url=CONTENT_CHECK_URL,
                action="shopee.publish.content_check",
                cookie_str=cookie_str,
                egress_mode=egress_mode,
                proxy_url=proxy_url or None,
                account_id=account.id,
                device_profile_name=account.device_profile_name,
                device_info=dev_info,
                header_group=HeaderGroup.SIGNED_MOBILE,
                body_json={"content": clean_caption},
                target_machine_id=target_machine_id,
            )
            body_02 = _parse_json_dict(resp_02)
            code_02 = int(body_02.get("code", -1)) if body_02 else -1
            if resp_02.status_code != 200 or code_02 != 0:
                err_msg = str(body_02.get("msg") or f"content_check thất bại (HTTP {resp_02.status_code}, code={code_02})")
                await self._mark_terminal(
                    session,
                    user_id=user_id,
                    job_id=job_id,
                    from_status=prev_status if dry_run else "RUNNING",
                    to_status="FAILED",
                    checkpoint=current_checkpoint,
                    error_code="CONTENT_CHECK_FAILED",
                    error_message=err_msg,
                    response_code=code_02 if code_02 != -1 else resp_02.status_code,
                    account_name=account.name,
                    video_id=job_video_id,
                )
                return PublishExecutionResult(
                    ok=False,
                    dry_run=dry_run,
                    job_id=job_id,
                    status="FAILED",
                    checkpoint=current_checkpoint,
                    error_code="CONTENT_CHECK_FAILED",
                    error_message=err_msg,
                    steps_completed=steps_completed,
                )
            steps_completed.append("02_content_check")

            # =================================================================
            # API 03: POST https://sv.shopee.vn/api/v2/biz/post/precheck (Signed)
            # =================================================================
            resp_03 = await self._gateway.request(
                session,
                user,
                method="POST",
                url=POST_PRECHECK_URL,
                action="shopee.publish.post_precheck",
                cookie_str=cookie_str,
                egress_mode=egress_mode,
                proxy_url=proxy_url or None,
                account_id=account.id,
                device_profile_name=account.device_profile_name,
                device_info=dev_info,
                header_group=HeaderGroup.SIGNED_MOBILE,
                body_json={"content_type": 0},
                target_machine_id=target_machine_id,
            )
            body_03 = _parse_json_dict(resp_03)
            code_03 = int(body_03.get("code", -1)) if body_03 else -1
            raw_data_03 = body_03.get("data")
            data_03: dict[str, Any] = raw_data_03 if isinstance(raw_data_03, dict) else {}
            if resp_03.status_code != 200 or code_03 != 0 or data_03.get("can_post") is False:
                err_msg = str(
                    body_03.get("msg")
                    or "Tài khoản không đủ điều kiện đăng video (biz/post/precheck)."
                )
                await self._mark_terminal(
                    session,
                    user_id=user_id,
                    job_id=job_id,
                    from_status=prev_status if dry_run else "RUNNING",
                    to_status="FAILED",
                    checkpoint=current_checkpoint,
                    error_code="POST_PRECHECK_BLOCKED",
                    error_message=err_msg,
                    response_code=code_03 if code_03 != -1 else resp_03.status_code,
                    account_name=account.name,
                    video_id=job_video_id,
                )
                return PublishExecutionResult(
                    ok=False,
                    dry_run=dry_run,
                    job_id=job_id,
                    status="FAILED",
                    checkpoint=current_checkpoint,
                    error_code="POST_PRECHECK_BLOCKED",
                    error_message=err_msg,
                    steps_completed=steps_completed,
                )
            extra_context = str(data_03.get("extra_context") or "")
            steps_completed.append("03_post_precheck")

            vouchers_list: list[dict[str, Any]] = []
            if wire_products and self._enable_shop_vouchers:
                vouchers_list = await self._fetch_shop_vouchers(
                    session,
                    user,
                    account,
                    cookie_str=cookie_str,
                    proxy_url=proxy_url,
                    dev=dev_info,
                    products=wire_products,
                    target_machine_id=target_machine_id,
                )

            # =================================================================
            # DRY RUN STOP POINT: build payload and stop BEFORE CDN upload / post/create
            # =================================================================
            if dry_run:
                dry_payload = build_post_create_payload(
                    video_url=f"https://down-sp-vn.vod.susercontent.com/api/v4/11110124/mms/dryrun-{resolved_asset_id}.mp4",
                    video_id=f"dryrun-{resolved_asset_id}",
                    cover_url=f"https://down-vn.img.susercontent.com/file/dryrun-{resolved_asset_id}",
                    caption=clean_caption,
                    width=int(media_asset.width or 576),
                    height=int(media_asset.height or 1024),
                    size=int(media_asset.byte_size or 0),
                    duration_ms=int(media_asset.duration_ms or 15000),
                    products=wire_products,
                    vouchers=vouchers_list or None,
                    extra_context=extra_context,
                    user_id_spc_u=account.spc_u,
                    device_model=dev_info.device_model,
                    sdk=dev_info.sdk,
                )
                async with with_tenant_tx(session, user_id):
                    job_row = await session.get(PublishJob, job_id)
                    if job_row is not None:
                        job_row.status = "DRYRUN_OK"
                        job_row.checkpoint = "PRECHECKED"
                        job_row.caption = clean_caption
                        job_row.local_asset_id = resolved_asset_id
                        job_row.error_code = ""
                        job_row.error_message = ""
                        job_row.lease_token = None
                        job_row.lease_expires_at = None
                        job_row.updated_at = datetime.now(UTC)
                    await self._record_transition(
                        session,
                        user_id=user_id,
                        job_id=job_id,
                        from_status=prev_status,
                        to_status="DRYRUN_OK",
                        checkpoint="PRECHECKED",
                        note="Dry-run passed; stopped prior to CDN upload and biz/post/create",
                    )
                    await self._log_activity(
                        session,
                        user_id=user_id,
                        level="INFO",
                        action_status="DRYRUN_OK",
                        message="Chạy thử (Dry-Run) hợp lệ — đã dừng trước khi tải CDN & xuất bản.",
                        account_name=account.name,
                        video_id=job_video_id,
                        job_id=job_id,
                        response_code=0,
                    )
                steps_completed.append("dry_run_payload_built")
                await self._emit_progress(
                    user_id=user_id,
                    job_id=job_id,
                    stage="dryrun_ok",
                    status="DRYRUN_OK",
                    progress=100,
                    message="Chạy thử thành công (DRYRUN_OK).",
                )
                await emit_event_logged(
                    user_id,
                    area="publish",
                    level="INFO",
                    action_status="DRYRUN_OK",
                    realtime=self._realtime_hub if self._execution_mode != "worker" else None,
                    tunnel_proxy_client=self._tunnel_proxy_client if self._execution_mode == "worker" else None,
                )
                return PublishExecutionResult(
                    ok=True,
                    dry_run=True,
                    job_id=job_id,
                    status="DRYRUN_OK",
                    checkpoint="PRECHECKED",
                    dry_run_payload=dry_payload,
                    steps_completed=steps_completed,
                )

            current_checkpoint = "PRECHECKED"
            await self._update_checkpoint(
                session,
                user_id=user_id,
                job_id=job_id,
                checkpoint="PRECHECKED",
                note="Completed text/content/post prechecks",
            )
            await self._emit_progress(
                user_id=user_id,
                job_id=job_id,
                stage="post_precheck",
                status="RUNNING",
                progress=35,
                message="Tiền kiểm thành công, khởi tạo phiên VOD.",
            )

            # =================================================================
            # API 04: POST https://api-quic.mms.shopee.vn/uploadapi/api/v1/vod/preupload (VOD Group)
            # =================================================================
            preupload_body = {
                "biz": VOD_BIZ_ID,
                "ver": 3,
                "reportdata": {
                    "mediatype": 1,
                    "sdkversion": "1.0",
                    "appversion": DEFAULT_APP_VER_CODE,
                    "ostype": "2",
                    "osversion": dev_info.sdk,
                    "token_type": 1,
                    "reporttime": int(time.time()),
                },
            }
            resp_04 = await self._gateway.request(
                session,
                user,
                method="POST",
                url=VOD_PREUPLOAD_URL,
                action="shopee.publish.vod_preupload",
                cookie_str=cookie_str,
                egress_mode=egress_mode,
                proxy_url=proxy_url or None,
                account_id=account.id,
                device_profile_name=account.device_profile_name,
                device_info=dev_info,
                header_group=HeaderGroup.VOD_UPLOAD,
                body_json=preupload_body,
                target_machine_id=target_machine_id,
            )
            body_04 = _parse_json_dict(resp_04)
            code_04 = int(body_04.get("code", -1)) if body_04 else -1
            raw_data_04 = body_04.get("data")
            data_04: dict[str, Any] = raw_data_04 if isinstance(raw_data_04, dict) else {}
            vid = str(data_04.get("vid") or "").strip()
            services = data_04.get("services") if isinstance(data_04.get("services"), list) else []
            if resp_04.status_code != 200 or code_04 != 0 or not vid or not services:
                err_msg = str(body_04.get("msg") or f"vod/preupload thất bại (HTTP {resp_04.status_code}, code={code_04})")
                await self._mark_terminal(
                    session,
                    user_id=user_id,
                    job_id=job_id,
                    from_status="RUNNING",
                    to_status="FAILED",
                    checkpoint=current_checkpoint,
                    error_code="VOD_PREUPLOAD_FAILED",
                    error_message=err_msg,
                    response_code=code_04 if code_04 != -1 else resp_04.status_code,
                    account_name=account.name,
                    video_id=job_video_id,
                )
                return PublishExecutionResult(
                    ok=False,
                    dry_run=False,
                    job_id=job_id,
                    status="FAILED",
                    checkpoint=current_checkpoint,
                    error_code="VOD_PREUPLOAD_FAILED",
                    error_message=err_msg,
                    steps_completed=steps_completed,
                )

            s3_url = ""
            s3_ak = ""
            s3_sk = ""
            s3_video_url = ""
            slice_size = 1048576
            ws_url = ""
            ws_token = ""
            ws_video_url = ""

            for svc in services:
                if not isinstance(svc, dict):
                    continue
                sid = str(svc.get("serviceid") or "").strip().lower()
                if sid == "shopeeuss":
                    enc_ak = str(svc.get("access_key") or "").strip()
                    s3_ak = decrypt_vod_token(enc_ak, biz=VOD_BIZ_ID) if enc_ak else ""
                    s3_sk = str(svc.get("secret_key") or "").strip()
                    bucket = str(svc.get("bucket") or "mms").strip().strip("/")
                    domain = str(svc.get("uploaddomain") or "").strip().rstrip("/")
                    if domain:
                        s3_url = f"{domain}/{bucket}/{vid}.mp4"
                    url_fmt = str(svc.get("urlformat") or "").strip()
                    if url_fmt:
                        s3_video_url = url_fmt.replace("{vid}", vid).replace("{extend}", "mp4")
                    else:
                        s3_video_url = f"https://down-sp-vn.vod.susercontent.com/api/v4/11110124/{bucket}/{vid}.mp4"
                    raw_slice = svc.get("slicesize")
                    if isinstance(raw_slice, int) and raw_slice > 0:
                        slice_size = raw_slice
                elif sid == "wscloud":
                    enc_tok = str(svc.get("token") or "").strip()
                    ws_token = decrypt_vod_token(enc_tok, biz=VOD_BIZ_ID) if enc_tok else ""
                    domain = str(svc.get("uploaddomain") or "").strip().rstrip("/")
                    if domain:
                        ws_url = f"{domain}/file/upload"
                    ws_video_url = f"https://down-ws-global.vod.susercontent.com/{vid}.mp4"

            steps_completed.append("04_vod_preupload")
            await self._emit_progress(
                user_id=user_id,
                job_id=job_id,
                stage="vod_preupload",
                status="RUNNING",
                progress=45,
                message="Đang tải tệp MP4 trực tiếp từ máy tính lên Shopee CDN...",
            )

            # =================================================================
            # API 05: Upload MP4 directly from customer PC via `upload_cdn` RPC
            # =================================================================
            current_checkpoint = "UPLOAD_DISPATCHED"
            await self._update_checkpoint(
                session,
                user_id=user_id,
                job_id=job_id,
                checkpoint="UPLOAD_DISPATCHED",
                note=f"Dispatching upload_cdn to {target_machine_id} (vid={vid})",
            )

            wl_cookie = build_whitelist_cookie(cookie_str, DEFAULT_APP_VER_CODE, True)
            upload_payload: dict[str, Any] = {
                "local_asset_id": resolved_asset_id,
                "s3_url": s3_url,
                "access_key": s3_ak,
                "secret_key": s3_sk,
                "s3_video_url": s3_video_url,
                "slice_size": slice_size,
                "wangsu_url": ws_url,
                "wangsu_token": ws_token,
                "wangsu_video_url": ws_video_url,
                "vid": vid,
                "cookie": wl_cookie,
                "egress_mode": egress_mode,
                "proxy_url": proxy_url,
                "device_id": dev_info.device_id,
                "device_model": dev_info.device_model,
                "sdk": dev_info.sdk,
            }
            cdn_res = await self._dispatch_desktop(
                user_id=user_id,
                action="upload_cdn",
                payload=upload_payload,
                target_machine_id=target_machine_id,
                timeout_sec=300.0,
                message_id=f"upload_{job_id.hex}_{job_attempt_count + 1}",
            )
            active_service_id = str(cdn_res.get("serviceid") or "shopeeuss").strip()
            video_url = str(cdn_res.get("video_url") or s3_video_url or ws_video_url).strip()
            cover_url = str(cdn_res.get("cover_url") or "").strip()
            mp4_md5 = str(cdn_res.get("md5") or media_asset.md5 or "").strip()
            mp4_size = int(cdn_res.get("file_size") or media_asset.byte_size or 0)
            mp4_duration_ms = int(cdn_res.get("duration_ms") or media_asset.duration_ms or 15000)
            mp4_width = int(cdn_res.get("width") or media_asset.width or 576)
            mp4_height = int(cdn_res.get("height") or media_asset.height or 1024)
            mp4_fps = max(1, int(round(float(cdn_res.get("fps") or 30))))
            mp4_vbitrate = max(1, int(cdn_res.get("vbitrate") or 1161000))
            mp4_abitrate = max(1, int(cdn_res.get("abitrate") or 128000))
            steps_completed.append("05_vod_file_upload")

            await self._emit_progress(
                user_id=user_id,
                job_id=job_id,
                stage="upload_cdn",
                status="RUNNING",
                progress=65,
                message="Tải MP4 lên CDN thành công, báo cáo hoàn tất VOD...",
            )

            # =================================================================
            # API 06: POST https://api-quic.mms.shopee.vn/uploadapi/api/v1/vod/reportupload (VOD Group)
            # =================================================================
            report_body = {
                "vid": vid,
                "biz": VOD_BIZ_ID,
                "ver": 1,
                "serviceid": active_service_id,
                "extendid": vid,
                "fsize": mp4_size,
                "md5": mp4_md5,
                "videourl": video_url,
                "cover": "",
                "cover_md5": "",
                "cover_fsize": 0,
                "code": 0,
                "fileinfos": {
                    "width": mp4_width,
                    "height": mp4_height,
                    "duration": max(1, int(round(mp4_duration_ms / 1000.0))),
                    "fps": mp4_fps,
                    "vbitrate": mp4_vbitrate,
                    "abitrate": mp4_abitrate,
                    "mediatype": 1,
                },
                "reportdata": {
                    "ostype": "0",
                    "app_id": "1",
                    "appversion": DEFAULT_APP_VER_CODE,
                    "userid": str(account.spc_u),
                },
            }
            resp_06 = await self._gateway.request(
                session,
                user,
                method="POST",
                url=VOD_REPORTUPLOAD_URL,
                action="shopee.publish.vod_reportupload",
                cookie_str=cookie_str,
                egress_mode=egress_mode,
                proxy_url=proxy_url or None,
                account_id=account.id,
                device_profile_name=account.device_profile_name,
                device_info=dev_info,
                header_group=HeaderGroup.VOD_UPLOAD,
                body_json=report_body,
                target_machine_id=target_machine_id,
            )
            body_06 = _parse_json_dict(resp_06)
            code_06 = int(body_06.get("code", -1)) if body_06 else -1
            if resp_06.status_code != 200 or code_06 != 0:
                err_msg = str(body_06.get("msg") or f"vod/reportupload thất bại (HTTP {resp_06.status_code}, code={code_06})")
                await self._mark_terminal(
                    session,
                    user_id=user_id,
                    job_id=job_id,
                    from_status="RUNNING",
                    to_status="FAILED",
                    checkpoint=current_checkpoint,
                    error_code="VOD_REPORTUPLOAD_FAILED",
                    error_message=err_msg,
                    response_code=code_06 if code_06 != -1 else resp_06.status_code,
                    account_name=account.name,
                    video_id=job_video_id,
                )
                return PublishExecutionResult(
                    ok=False,
                    dry_run=False,
                    job_id=job_id,
                    status="FAILED",
                    checkpoint=current_checkpoint,
                    error_code="VOD_REPORTUPLOAD_FAILED",
                    error_message=err_msg,
                    steps_completed=steps_completed,
                )

            current_checkpoint = "UPLOAD_RECEIPTED"
            await self._update_checkpoint(
                session,
                user_id=user_id,
                job_id=job_id,
                checkpoint="UPLOAD_RECEIPTED",
                note=f"VOD reportupload OK (service={active_service_id}, vid={vid})",
            )
            steps_completed.append("06_vod_reportupload")
            await self._emit_progress(
                user_id=user_id,
                job_id=job_id,
                stage="vod_reportupload",
                status="RUNNING",
                progress=78,
                message="VOD đã xác nhận tệp MP4, xử lý ảnh bìa...",
            )

            # =================================================================
            # API 07: Upload cover image (fallback if Desktop did not return cover_url) + VOD settle
            # =================================================================
            if not cover_url:
                frame_res = await self._dispatch_desktop(
                    user_id=user_id,
                    action="extract_frame",
                    payload={"asset_id": resolved_asset_id, "sec": 0.5},
                    target_machine_id=target_machine_id,
                    timeout_sec=20.0,
                )
                img_b64 = str(frame_res.get("image_b64") or "").strip()
                if img_b64:
                    jpeg_bytes = base64.b64decode(img_b64)
                    mp_body, mp_ct = _build_multipart_jpeg(jpeg_bytes)
                    resp_07 = await self._gateway.request(
                        session,
                        user,
                        method="POST",
                        url=COVER_IMAGE_UPLOAD_URL,
                        action="shopee.publish.cover_image",
                        cookie_str=cookie_str,
                        egress_mode=egress_mode,
                        proxy_url=proxy_url or None,
                        account_id=account.id,
                        device_profile_name=account.device_profile_name,
                        device_info=dev_info,
                        header_group=HeaderGroup.UNSIGNED_MOBILE,
                        body_bytes=mp_body,
                        content_type=mp_ct,
                        target_machine_id=target_machine_id,
                    )
                    body_07 = _parse_json_dict(resp_07)
                    data_07 = body_07.get("data")
                    if isinstance(data_07, list) and data_07 and isinstance(data_07[0], dict):
                        first_img = data_07[0]
                        cover_url = str(first_img.get("url") or "").strip()
                        if not cover_url and first_img.get("file_id"):
                            cover_url = f"https://down-vn.img.susercontent.com/file/{first_img['file_id']}"

            if not cover_url:
                raise AppError(
                    status_code=502,
                    code="COVER_UPLOAD_FAILED",
                    message="Không thể tải ảnh bìa (cover_url rỗng) sau API 07 — hủy lệnh đăng trước biz/post/create.",
                )

            if self._vod_settle_delay_sec > 0:
                await asyncio.sleep(self._vod_settle_delay_sec)

            current_checkpoint = "REPORTED"
            await self._update_checkpoint(
                session,
                user_id=user_id,
                job_id=job_id,
                checkpoint="REPORTED",
                note="Cover image & VOD settle ready",
            )
            steps_completed.append("07_cover_and_transcode_ready")
            await self._emit_progress(
                user_id=user_id,
                job_id=job_id,
                stage="cover_ready",
                status="RUNNING",
                progress=88,
                message="Chuẩn bị gửi lệnh xuất bản bài đăng Shopee Video...",
            )

            # =================================================================
            # API 08: POST https://sv.shopee.vn/api/v2/biz/post/create (Signed)
            # CRITICAL: Persist `PUBLISH_SENT` BEFORE firing HTTP request!
            # =================================================================
            post_payload = build_post_create_payload(
                video_url=video_url,
                video_id=vid,
                cover_url=cover_url,
                caption=clean_caption,
                width=mp4_width,
                height=mp4_height,
                size=mp4_size,
                duration_ms=mp4_duration_ms,
                products=wire_products,
                vouchers=vouchers_list or None,
                extra_context=extra_context,
                user_id_spc_u=account.spc_u,
                device_model=dev_info.device_model,
                sdk=dev_info.sdk,
            )

            current_checkpoint = "PUBLISH_SENT"
            await self._update_checkpoint(
                session,
                user_id=user_id,
                job_id=job_id,
                checkpoint="PUBLISH_SENT",
                note="Committed PUBLISH_SENT immediately prior to POST /api/v2/biz/post/create",
            )

            try:
                resp_08 = await self._gateway.request(
                    session,
                    user,
                    method="POST",
                    url=POST_CREATE_URL,
                    action="shopee.publish.post_create",
                    cookie_str=cookie_str,
                    egress_mode=egress_mode,
                    proxy_url=proxy_url or None,
                    account_id=account.id,
                    device_profile_name=account.device_profile_name,
                    device_info=dev_info,
                    header_group=HeaderGroup.SIGNED_MOBILE,
                    body_json=post_payload,
                    target_machine_id=target_machine_id,
                )
            except Exception as exc:
                # Ambiguous outcome after PUBLISH_SENT -> NEVER auto-retry; mark OUTCOME_UNKNOWN!
                err_msg = f"Lỗi mạng/timeout sau PUBLISH_SENT (cần đối soát thủ công): {exc}"
                await self._mark_terminal(
                    session,
                    user_id=user_id,
                    job_id=job_id,
                    from_status="RUNNING",
                    to_status="OUTCOME_UNKNOWN",
                    checkpoint="PUBLISH_SENT",
                    error_code="POST_CREATE_AMBIGUOUS",
                    error_message=err_msg,
                    account_name=account.name,
                    video_id=job_video_id,
                )
                await self._emit_progress(
                    user_id=user_id,
                    job_id=job_id,
                    stage="outcome_unknown",
                    status="OUTCOME_UNKNOWN",
                    progress=95,
                    message=err_msg,
                )
                return PublishExecutionResult(
                    ok=False,
                    dry_run=False,
                    job_id=job_id,
                    status="OUTCOME_UNKNOWN",
                    checkpoint="PUBLISH_SENT",
                    error_code="POST_CREATE_AMBIGUOUS",
                    error_message=err_msg,
                    steps_completed=steps_completed,
                )

            # 5xx or empty/non-JSON response after PUBLISH_SENT is ambiguous -> OUTCOME_UNKNOWN
            if resp_08.status_code >= 500 or resp_08.status_code == 0:
                err_msg = f"Shopee trả về HTTP {resp_08.status_code} sau PUBLISH_SENT; không rõ bài đã tạo chưa."
                await self._mark_terminal(
                    session,
                    user_id=user_id,
                    job_id=job_id,
                    from_status="RUNNING",
                    to_status="OUTCOME_UNKNOWN",
                    checkpoint="PUBLISH_SENT",
                    error_code="POST_CREATE_AMBIGUOUS",
                    error_message=err_msg,
                    response_code=resp_08.status_code,
                    account_name=account.name,
                    video_id=job_video_id,
                )
                await self._emit_progress(
                    user_id=user_id,
                    job_id=job_id,
                    stage="outcome_unknown",
                    status="OUTCOME_UNKNOWN",
                    progress=95,
                    message=err_msg,
                )
                return PublishExecutionResult(
                    ok=False,
                    dry_run=False,
                    job_id=job_id,
                    status="OUTCOME_UNKNOWN",
                    checkpoint="PUBLISH_SENT",
                    error_code="POST_CREATE_AMBIGUOUS",
                    error_message=err_msg,
                    steps_completed=steps_completed,
                )

            body_08 = _parse_json_dict(resp_08)
            if not body_08 and resp_08.status_code == 200:
                err_msg = "Phản hồi biz/post/create không hợp lệ sau PUBLISH_SENT; cần đối soát thủ công."
                await self._mark_terminal(
                    session,
                    user_id=user_id,
                    job_id=job_id,
                    from_status="RUNNING",
                    to_status="OUTCOME_UNKNOWN",
                    checkpoint="PUBLISH_SENT",
                    error_code="POST_CREATE_AMBIGUOUS",
                    error_message=err_msg,
                    response_code=resp_08.status_code,
                    account_name=account.name,
                    video_id=job_video_id,
                )
                return PublishExecutionResult(
                    ok=False,
                    dry_run=False,
                    job_id=job_id,
                    status="OUTCOME_UNKNOWN",
                    checkpoint="PUBLISH_SENT",
                    error_code="POST_CREATE_AMBIGUOUS",
                    error_message=err_msg,
                    steps_completed=steps_completed,
                )

            code_08 = int(body_08.get("code", -1)) if body_08 else -1
            if resp_08.status_code != 200 or code_08 != 0:
                err_msg = str(
                    body_08.get("msg")
                    or body_08.get("message")
                    or f"biz/post/create bị từ chối (HTTP {resp_08.status_code}, code={code_08})"
                )
                err_code = f"SHOPEE_ERR_{code_08}" if code_08 != -1 else f"HTTP_{resp_08.status_code}"
                await self._mark_terminal(
                    session,
                    user_id=user_id,
                    job_id=job_id,
                    from_status="RUNNING",
                    to_status="FAILED",
                    checkpoint="PUBLISH_SENT",
                    error_code=err_code,
                    error_message=err_msg,
                    response_code=code_08 if code_08 != -1 else resp_08.status_code,
                    account_name=account.name,
                    video_id=job_video_id,
                )
                await self._emit_progress(
                    user_id=user_id,
                    job_id=job_id,
                    stage="failed",
                    status="FAILED",
                    progress=100,
                    message=err_msg,
                )
                return PublishExecutionResult(
                    ok=False,
                    dry_run=False,
                    job_id=job_id,
                    status="FAILED",
                    checkpoint="PUBLISH_SENT",
                    error_code=err_code,
                    error_message=err_msg,
                    steps_completed=steps_completed,
                )

            # SUCCESS -> PUBLISHED
            raw_data_08 = body_08.get("data")
            data_08: dict[str, Any] = raw_data_08 if isinstance(raw_data_08, dict) else {}
            published_post_id = str(data_08.get("post_id") or "").strip()
            published_post_url = (
                f"https://sv.shopee.vn/share-video/{published_post_id}" if published_post_id else ""
            )

            now_utc = datetime.now(UTC)
            async with with_tenant_tx(session, user_id):
                job_row = await session.get(PublishJob, job_id)
                if job_row is not None:
                    job_row.status = "PUBLISHED"
                    job_row.checkpoint = "PUBLISH_SENT"
                    job_row.executed_at = now_utc
                    job_row.published_post_id = published_post_id
                    job_row.published_post_url = published_post_url
                    job_row.response_code = 0
                    job_row.error_code = ""
                    job_row.error_message = ""
                    job_row.lease_token = None
                    job_row.lease_expires_at = None
                    job_row.updated_at = now_utc
                await self._record_transition(
                    session,
                    user_id=user_id,
                    job_id=job_id,
                    from_status="RUNNING",
                    to_status="PUBLISHED",
                    checkpoint="PUBLISH_SENT",
                    note=f"Published successfully (post_id={published_post_id})",
                )
                await self._log_activity(
                    session,
                    user_id=user_id,
                    level="SUCCESS",
                    action_status="PUBLISHED",
                    message=f"Đăng video Shopee thành công (post_id={published_post_id}).",
                    account_name=account.name,
                    video_id=job_video_id,
                    job_id=job_id,
                    response_code=0,
                )

            # Increment usage_daily_accounts.publish_count + usage_daily.publish_total_used
            await self._quota.record_publish_success(
                session,
                user_id,
                account.id,
                target_date=quota_day,
            )
            steps_completed.append("08_post_create")

            # M1: Best-effort prune superseded renders once this PublishJob completes
            if job_video_id:
                await prune_superseded_renders_for_completed_job(
                    session,
                    user_id,
                    tiktok_video_id=job_video_id,
                    job_local_asset_id=resolved_asset_id,
                    tunnel=self._get_gc_tunnel(),
                )

            await self._emit_progress(
                user_id=user_id,
                job_id=job_id,
                stage="published",
                status="PUBLISHED",
                progress=100,
                message="Xuất bản video lên Shopee Video thành công!",
                extra={
                    "published_post_id": published_post_id,
                    "published_post_url": published_post_url,
                },
            )
            await emit_event_logged(
                user_id,
                area="publish",
                level="SUCCESS",
                action_status="PUBLISHED",
                realtime=self._realtime_hub if self._execution_mode != "worker" else None,
                tunnel_proxy_client=self._tunnel_proxy_client if self._execution_mode == "worker" else None,
            )
            return PublishExecutionResult(
                ok=True,
                dry_run=False,
                job_id=job_id,
                status="PUBLISHED",
                checkpoint="PUBLISH_SENT",
                published_post_id=published_post_id,
                published_post_url=published_post_url,
                steps_completed=steps_completed,
            )

        except (TunnelOfflineError, TunnelRpcError, AppError) as exc:
            err_code = exc.code if isinstance(exc, AppError) else "DESKTOP_ERROR"
            err_msg = exc.message if isinstance(exc, AppError) else str(exc)
            missing_asset = is_missing_local_asset_error(err_msg)
            if missing_asset and current_checkpoint != "PUBLISH_SENT":
                err_code = "LOCAL_ASSET_MISSING"
                err_msg = (
                    f"Tệp video cục bộ không còn tồn tại trên máy tính ({err_msg}). "
                    "Hệ thống đã tự động đồng bộ lại trạng thái thư viện."
                )
                if self._execution_mode != "worker":
                    await trigger_missing_asset_sync(
                        self._tunnel_hub or get_tunnel_hub(),
                        user_id=user_id,
                        machine_id=target_machine_id,
                        realtime_hub=self._realtime_hub,
                        session_factory=self._get_session_factory(),
                    )
            if current_checkpoint == "PUBLISH_SENT":
                target_status = "OUTCOME_UNKNOWN"
                retry_at = None
            elif (
                not dry_run
                and not missing_asset
                and current_checkpoint == "CLAIMED"
                and (job_attempt_count + 1) < 3
                and err_code in ("DESKTOP_OFFLINE", "DESKTOP_RPC_TIMEOUT")
            ):
                target_status = "RETRY_WAIT"
                retry_at = datetime.now(UTC) + timedelta(minutes=2)
            else:
                target_status = "FAILED"
                retry_at = None

            await self._mark_terminal(
                session,
                user_id=user_id,
                job_id=job_id,
                from_status=prev_status if dry_run else "RUNNING",
                to_status=target_status,
                checkpoint=current_checkpoint,
                error_code=err_code,
                error_message=err_msg,
                next_retry_at=retry_at,
                account_name=account.name,
                video_id=job_video_id,
            )
            await self._emit_progress(
                user_id=user_id,
                job_id=job_id,
                stage=target_status.lower(),
                status=target_status,
                progress=100,
                message=err_msg,
            )
            return PublishExecutionResult(
                ok=False,
                dry_run=dry_run,
                job_id=job_id,
                status=target_status,
                checkpoint=current_checkpoint,
                error_code=err_code,
                error_message=err_msg,
                steps_completed=steps_completed,
            )
        except Exception as exc:
            target_status = "OUTCOME_UNKNOWN" if current_checkpoint == "PUBLISH_SENT" else "FAILED"
            err_msg = f"Lỗi thực thi xuất bản video: {exc}"
            await self._mark_terminal(
                session,
                user_id=user_id,
                job_id=job_id,
                from_status=prev_status if dry_run else "RUNNING",
                to_status=target_status,
                checkpoint=current_checkpoint,
                error_code="EXECUTOR_EXCEPTION",
                error_message=err_msg,
                account_name=account.name,
                video_id=job_video_id,
            )
            await self._emit_progress(
                user_id=user_id,
                job_id=job_id,
                stage=target_status.lower(),
                status=target_status,
                progress=100,
                message=err_msg,
            )
            return PublishExecutionResult(
                ok=False,
                dry_run=dry_run,
                job_id=job_id,
                status=target_status,
                checkpoint=current_checkpoint,
                error_code="EXECUTOR_EXCEPTION",
                error_message=err_msg,
                steps_completed=steps_completed,
            )
        finally:
            if heartbeat_task is not None:
                heartbeat_task.cancel()
                with suppress(asyncio.CancelledError):
                    await heartbeat_task


def resolve_publish_url_host(url: str) -> str:
    return (urlparse(url).hostname or "").lower()
