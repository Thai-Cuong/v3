"""SSOT FFmpeg mix option normalization and user_settings merge for Studio, QuickRun, and AutoPrepare."""

from __future__ import annotations

import math
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.publishing import UserSetting

DEFAULT_MIX_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "name": "Chống trùng cơ bản",
        "description": "Đổi nhẹ tốc độ, cắt nhẹ khung hình và tối ưu mã hóa chuẩn Android.",
        "is_default": True,
        "params": {
            "android_clean": True,
            "crop_zoom": 2.0,
            "speed": 1.02,
            "brightness": 0.01,
            "contrast": 1.02,
            "saturation": 1.02,
            "volume": 1.02,
            "flip_h": False,
        },
    },
    {
        "name": "Chống trùng nâng cao",
        "description": "Lật ngang, chỉnh màu sắc nhẹ, zoom 4% và xử lý lại âm thanh.",
        "is_default": False,
        "params": {
            "android_clean": True,
            "crop_zoom": 4.0,
            "speed": 1.04,
            "brightness": 0.03,
            "contrast": 1.05,
            "saturation": 1.06,
            "volume": 1.05,
            "flip_h": True,
        },
    },
    {
        "name": "Mix nhanh (Đổi mã file)",
        "description": "Đổi mã file nhanh và xóa metadata gốc, không nén lại video.",
        "is_default": False,
        "params": {
            "android_clean": False,
            "speed": 1.0,
            "flip_h": False,
        },
    },
)

GO_MIX_OPTION_KEYS: frozenset[str] = frozenset(
    {
        "android_clean",
        "flip_h",
        "mirror",
        "flip_v",
        "speed",
        "crop_zoom",
        "zoom",
        "start",
        "trim_start",
        "trim_end",
        "duration",
        "width",
        "height",
        "fps",
        "fit",
        "brightness",
        "contrast",
        "saturation",
        "sharpen",
        "audio_pitch",
        "volume",
        "mute",
        "text",
        "text_position",
        "font_size",
        "text_color",
        "crf",
        "preset",
        "encoder",
        "hw_accel",
        "threads",
    }
)


def _clamp_float(val: Any, lo: float, hi: float, default: float = 0.0) -> float:
    if isinstance(val, bool):
        return default
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    if math.isnan(num) or math.isinf(num):
        return default
    return max(lo, min(hi, num))


def to_go_mix_options(params: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize preset params (including legacy & Wave 7 aliases) to Go `media.MixOptions` JSON keys."""
    if not isinstance(params, dict):
        return {}
    out: dict[str, Any] = {}
    alias_map = {
        "reencode_android": "android_clean",
        "crop_pct": "crop_zoom",
        "video_codec": "encoder",
        "mute_audio": "mute",
        "start_trim": "trim_start",
        "end_trim": "trim_end",
    }
    for k, v in params.items():
        if v is None:
            continue
        target_key = alias_map.get(k, k)
        if target_key not in GO_MIX_OPTION_KEYS:
            continue
        if target_key in ("trim_start", "trim_end"):
            out[target_key] = round(_clamp_float(v, 0.0, 30.0, 0.0), 3)
        elif target_key == "sharpen":
            # Go MixOptions.Sharpen is strictly float64 in [0.0, 1.5], never boolean
            if isinstance(v, bool):
                out[target_key] = 0.35 if v else 0.0
            else:
                out[target_key] = round(_clamp_float(v, 0.0, 1.5, 0.0), 3)
        elif target_key == "mute":
            if isinstance(v, bool):
                out[target_key] = v
            elif isinstance(v, str):
                out[target_key] = v.strip().lower() in ("1", "true", "yes", "on")
            else:
                out[target_key] = bool(v)
        else:
            out[target_key] = v
    return out


async def load_ffmpeg_settings(session: AsyncSession, user_id: uuid.UUID) -> dict[str, Any]:
    """Load global FFmpeg encoding settings from `user_settings` (Settings Tab 1)."""
    rows = (
        await session.execute(
            select(UserSetting.key, UserSetting.value_json).where(
                UserSetting.user_id == user_id,
                UserSetting.key.in_(
                    (
                        "ffmpeg.hw_accel",
                        "ffmpeg.preset",
                        "ffmpeg.threads",
                        "studio.timeline_fps",
                        "ffmpeg.crf",
                    )
                ),
            )
        )
    ).all()
    kv = {str(k): v for k, v in rows}

    hw_accel = str(kv.get("ffmpeg.hw_accel") or "auto").strip().lower()
    if hw_accel not in ("auto", "nvenc", "qsv", "amf", "cpu"):
        hw_accel = "auto"

    preset = str(kv.get("ffmpeg.preset") or "veryfast").strip().lower()
    if preset not in ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"):
        preset = "veryfast"

    raw_threads = kv.get("ffmpeg.threads", 0)
    try:
        threads = 0 if isinstance(raw_threads, bool) else max(0, min(16, int(raw_threads or 0)))
    except (TypeError, ValueError):
        threads = 0

    raw_fps = kv.get("studio.timeline_fps", 30)
    try:
        fps = 30 if isinstance(raw_fps, bool) else max(12, min(60, int(raw_fps or 30)))
    except (TypeError, ValueError):
        fps = 30

    raw_crf = kv.get("ffmpeg.crf", 23)
    try:
        crf = 23 if isinstance(raw_crf, bool) else max(16, min(35, int(raw_crf or 23)))
    except (TypeError, ValueError):
        crf = 23

    return {
        "hw_accel": hw_accel,
        "preset": preset,
        "threads": threads,
        "fps": fps,
        "crf": crf,
        "encoder": "libx264",
    }


def merge_ffmpeg_settings(
    preset_params: dict[str, Any] | None,
    ffmpeg_defaults: dict[str, Any],
) -> dict[str, Any]:
    """Merge normalized preset options with global FFmpeg encoding settings (global always wins)."""
    go_options = to_go_mix_options(preset_params)
    go_options["encoder"] = str(ffmpeg_defaults.get("encoder") or "libx264")
    go_options["hw_accel"] = ffmpeg_defaults["hw_accel"]
    go_options["preset"] = ffmpeg_defaults["preset"]
    go_options["threads"] = ffmpeg_defaults["threads"]
    go_options["fps"] = ffmpeg_defaults["fps"]
    go_options["crf"] = ffmpeg_defaults["crf"]
    return go_options


async def build_effective_mix_options(
    session: AsyncSession,
    user_id: uuid.UUID,
    preset_params: dict[str, Any] | None,
) -> dict[str, Any]:
    """SSOT helper: load global FFmpeg settings from DB and merge onto preset params."""
    ffmpeg_defaults = await load_ffmpeg_settings(session, user_id)
    return merge_ffmpeg_settings(preset_params, ffmpeg_defaults)


async def load_mix_max_concurrency(session: AsyncSession, user_id: uuid.UUID) -> int:
    raw = (
        await session.execute(
            select(UserSetting.value_json).where(
                UserSetting.user_id == user_id,
                UserSetting.key == "mix.max_concurrency",
            )
        )
    ).scalar_one_or_none()
    if isinstance(raw, bool):
        return 2
    try:
        val = int(raw) if raw is not None else 2
    except (TypeError, ValueError):
        val = 2
    return max(1, min(6, val))
