"""Stage 3 of PublishExecutor: API 04 vod/preupload, API 05 upload_cdn RPC, API 06 vod/reportupload, API 07 cover + settle."""

from __future__ import annotations

import asyncio
import base64
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.auth import User
from app.models.shopee import ShopeeAccount
from app.models.studio import MediaAsset
from app.services.publishing.executor.asset_resolver import (
    COVER_IMAGE_UPLOAD_URL,
    VOD_BIZ_ID,
    VOD_PREUPLOAD_URL,
    VOD_REPORTUPLOAD_URL,
    build_multipart_jpeg,
    decrypt_vod_token,
    parse_json_dict,
)
from app.services.publishing.executor.retry_policy import update_checkpoint
from app.services.shopee.gateway_timeline import ShopeeGateway
from app.services.shopee.headers import DEFAULT_APP_VER_CODE, DeviceInfo, HeaderGroup, build_whitelist_cookie

DispatchDesktopFn = Callable[..., Awaitable[dict[str, Any]]]
EmitProgressFn = Callable[..., Awaitable[None]]


@dataclass
class UploadedMediaBundle:
    ok: bool
    vid: str = ""
    video_url: str = ""
    cover_url: str = ""
    mp4_size: int = 0
    mp4_duration_ms: int = 15000
    mp4_width: int = 576
    mp4_height: int = 1024
    checkpoint: str = "PRECHECKED"
    error_code: str = ""
    error_message: str = ""
    response_code: int | None = None


async def execute_media_upload_stage(
    session: AsyncSession,
    *,
    gateway: ShopeeGateway,
    dispatch_desktop: DispatchDesktopFn,
    emit_progress: EmitProgressFn,
    user: User,
    account: ShopeeAccount,
    job_id: uuid.UUID,
    job_attempt_count: int,
    resolved_asset_id: str,
    media_asset: MediaAsset,
    target_machine_id: str,
    cookie_str: str,
    proxy_url: str,
    egress_mode: Literal["pc_tunnel", "proxy"],
    dev_info: DeviceInfo,
    vod_settle_delay_sec: float,
    steps_completed: list[str],
) -> UploadedMediaBundle:
    """Run APIs 04 -> 05 -> 06 -> 07 and VOD settle delay."""
    user_id = user.id
    current_checkpoint = "PRECHECKED"

    # API 04: vod/preupload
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
    resp_04 = await gateway.request(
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
    body_04 = parse_json_dict(resp_04)
    code_04 = int(body_04.get("code", -1)) if body_04 else -1
    raw_data_04 = body_04.get("data")
    data_04: dict[str, Any] = raw_data_04 if isinstance(raw_data_04, dict) else {}
    vid = str(data_04.get("vid") or "").strip()
    services = data_04.get("services") if isinstance(data_04.get("services"), list) else []
    if resp_04.status_code != 200 or code_04 != 0 or not vid or not services:
        err_msg = str(body_04.get("msg") or f"vod/preupload thất bại (HTTP {resp_04.status_code}, code={code_04})")
        return UploadedMediaBundle(
            ok=False,
            checkpoint=current_checkpoint,
            error_code="VOD_PREUPLOAD_FAILED",
            error_message=err_msg,
            response_code=code_04 if code_04 != -1 else resp_04.status_code,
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
    await emit_progress(
        user_id=user_id,
        job_id=job_id,
        stage="vod_preupload",
        status="RUNNING",
        progress=45,
        message="Đang tải tệp MP4 trực tiếp từ máy tính lên Shopee CDN...",
    )

    # API 05: Upload MP4 directly from customer PC via `upload_cdn` RPC
    current_checkpoint = "UPLOAD_DISPATCHED"
    await update_checkpoint(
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
    cdn_res = await dispatch_desktop(
        user_id=user_id,
        action="upload_cdn",
        payload=upload_payload,
        target_machine_id=target_machine_id,
        timeout_sec=300.0,
        message_id=f"upload_{job_id.hex}_{job_attempt_count + 1}",
        job_id=str(job_id),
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

    await emit_progress(
        user_id=user_id,
        job_id=job_id,
        stage="upload_cdn",
        status="RUNNING",
        progress=65,
        message="Tải MP4 lên CDN thành công, báo cáo hoàn tất VOD...",
    )

    # API 06: vod/reportupload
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
    resp_06 = await gateway.request(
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
    body_06 = parse_json_dict(resp_06)
    code_06 = int(body_06.get("code", -1)) if body_06 else -1
    if resp_06.status_code != 200 or code_06 != 0:
        err_msg = str(body_06.get("msg") or f"vod/reportupload thất bại (HTTP {resp_06.status_code}, code={code_06})")
        return UploadedMediaBundle(
            ok=False,
            checkpoint=current_checkpoint,
            error_code="VOD_REPORTUPLOAD_FAILED",
            error_message=err_msg,
            response_code=code_06 if code_06 != -1 else resp_06.status_code,
        )

    current_checkpoint = "UPLOAD_RECEIPTED"
    await update_checkpoint(
        session,
        user_id=user_id,
        job_id=job_id,
        checkpoint="UPLOAD_RECEIPTED",
        note=f"VOD reportupload OK (service={active_service_id}, vid={vid})",
    )
    steps_completed.append("06_vod_reportupload")
    await emit_progress(
        user_id=user_id,
        job_id=job_id,
        stage="vod_reportupload",
        status="RUNNING",
        progress=78,
        message="VOD đã xác nhận tệp MP4, xử lý ảnh bìa...",
    )

    # API 07: Upload cover image fallback + VOD settle
    if not cover_url:
        frame_res = await dispatch_desktop(
            user_id=user_id,
            action="extract_frame",
            payload={"asset_id": resolved_asset_id, "sec": 0.5},
            target_machine_id=target_machine_id,
            timeout_sec=20.0,
            job_id=str(job_id),
        )
        img_b64 = str(frame_res.get("image_b64") or "").strip()
        if img_b64:
            jpeg_bytes = base64.b64decode(img_b64)
            mp_body, mp_ct = build_multipart_jpeg(jpeg_bytes)
            resp_07 = await gateway.request(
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
            body_07 = parse_json_dict(resp_07)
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

    if vod_settle_delay_sec > 0:
        await asyncio.sleep(vod_settle_delay_sec)

    current_checkpoint = "REPORTED"
    await update_checkpoint(
        session,
        user_id=user_id,
        job_id=job_id,
        checkpoint="REPORTED",
        note="Cover image & VOD settle ready",
    )
    steps_completed.append("07_cover_and_transcode_ready")
    await emit_progress(
        user_id=user_id,
        job_id=job_id,
        stage="cover_ready",
        status="RUNNING",
        progress=88,
        message="Chuẩn bị gửi lệnh xuất bản bài đăng Shopee Video...",
    )

    return UploadedMediaBundle(
        ok=True,
        vid=vid,
        video_url=video_url,
        cover_url=cover_url,
        mp4_size=mp4_size,
        mp4_duration_ms=mp4_duration_ms,
        mp4_width=mp4_width,
        mp4_height=mp4_height,
        checkpoint=current_checkpoint,
    )
