"""Pure VOD crypto, AWS4-HMAC-SHA256 S3 signing, strict int64 builders, and biz/post/create payload."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app.services.infra.egress_client import EgressResponse
from app.services.shopee.headers import (
    DEFAULT_APP_VER_CODE,
    DEFAULT_APP_VER_STR,
    DEFAULT_DEVICE_MODEL,
    DEFAULT_DEVICE_SDK,
)

VOD_BIZ_ID = 124
MAX_CART_PRODUCTS = 5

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


def build_multipart_jpeg(jpeg_bytes: bytes, filename: str = "cover.jpg") -> tuple[bytes, str]:
    boundary = f"----OkHttpFormBoundary{uuid.uuid4().hex[:16]}"
    parts = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: image/jpeg\r\n\r\n"
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    return parts + jpeg_bytes + tail, f"multipart/form-data; boundary={boundary}"


def parse_json_dict(resp: EgressResponse) -> dict[str, Any]:
    try:
        parsed = resp.json()
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def resolve_publish_url_host(url: str) -> str:
    return (urlparse(url).hostname or "").lower()
