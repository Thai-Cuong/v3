import type { StudioVideoItem } from '@/api/queries/studio'
import { ApiError } from '@/shared/api/httpClient'

export interface PresetParamsDraft {
  speed: number
  audio_pitch: number
  crop_zoom: number
  width: number
  height: number
  flip_h: boolean
  brightness: number
  contrast: number
  saturation: number
  trim_start: number
  trim_end: number
  sharpen: number
  mute: boolean
  android_clean: boolean
}

export const DEFAULT_PRESET_PARAMS: PresetParamsDraft = {
  speed: 1.04,
  audio_pitch: 1.02,
  crop_zoom: 3,
  width: 1080,
  height: 1920,
  flip_h: false,
  brightness: 0.02,
  contrast: 1.05,
  saturation: 1.06,
  trim_start: 0.0,
  trim_end: 0.0,
  sharpen: 0.3,
  mute: false,
  android_clean: true,
}

export function clampFloat(val: number, min: number, max: number, fallback: number): number {
  if (!Number.isFinite(val)) return fallback
  return Math.max(min, Math.min(max, Number(val.toFixed(2))))
}

export function parsePresetParams(raw?: Record<string, unknown>): PresetParamsDraft {
  const r = raw ?? {}
  const androidClean =
    r.android_clean !== undefined
      ? Boolean(r.android_clean)
      : r.strip_metadata !== undefined
        ? Boolean(r.strip_metadata)
        : true
  const rawSharpen =
    typeof r.sharpen === 'number'
      ? r.sharpen
      : typeof r.sharpen === 'string'
        ? parseFloat(r.sharpen)
        : DEFAULT_PRESET_PARAMS.sharpen
  return {
    speed: Number(r.speed ?? DEFAULT_PRESET_PARAMS.speed),
    audio_pitch: Number(r.audio_pitch ?? DEFAULT_PRESET_PARAMS.audio_pitch),
    crop_zoom: Number(r.crop_zoom ?? DEFAULT_PRESET_PARAMS.crop_zoom),
    width: Number(r.width ?? DEFAULT_PRESET_PARAMS.width),
    height: Number(r.height ?? DEFAULT_PRESET_PARAMS.height),
    flip_h: Boolean(r.flip_h ?? DEFAULT_PRESET_PARAMS.flip_h),
    brightness: Number(r.brightness ?? DEFAULT_PRESET_PARAMS.brightness),
    contrast: Number(r.contrast ?? DEFAULT_PRESET_PARAMS.contrast),
    saturation: Number(r.saturation ?? DEFAULT_PRESET_PARAMS.saturation),
    trim_start: clampFloat(Number(r.trim_start ?? r.start ?? 0), 0, 30, 0),
    trim_end: clampFloat(Number(r.trim_end ?? 0), 0, 30, 0),
    sharpen: clampFloat(rawSharpen, 0, 1.5, 0.0),
    mute: Boolean(r.mute ?? r.mute_audio ?? false),
    android_clean: androidClean,
  }
}

export function isRemoteVideo(v: StudioVideoItem): boolean {
  return v.local_status === 'REMOTE' || v.mix_status === 'NOT_DOWNLOADED'
}

export function cssFilterFromParams(p: PresetParamsDraft): string {
  return `brightness(${1 + p.brightness}) contrast(${p.contrast}) saturate(${p.saturation})`
}

export function formatStudioError(err: unknown): string {
  if (err instanceof ApiError) {
    if (
      err.code === 'ASSET_NOT_DOWNLOADED' ||
      (err.status === 409 && err.code.includes('DOWNLOAD'))
    ) {
      return 'Video chưa được tải về máy tính. Vui lòng tải MP4 trước khi Mix.'
    }
    if (err.status === 409 || err.code === 'CONFLICT') {
      return `Tên mẫu Mix đã tồn tại. Vui lòng chọn tên khác. ${err.message}`
    }
    if (err.code === 'DESKTOP_OFFLINE' || err.status === 503) {
      return 'App máy tính đang mất kết nối. Hãy mở ShopeeVideo.exe để Mix video.'
    }
    return err.message || `Thao tác thất bại (HTTP ${err.status})`
  }
  return err instanceof Error ? err.message : String(err)
}
