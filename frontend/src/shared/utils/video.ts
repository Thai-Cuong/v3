import { buildLocalMediaUrl } from '@/shared/localPreview'
import type { DesktopDeviceInfo } from '@/shared/types'
import { safeExternalHttpUrl } from '@/shared/url'

export function isValidTikTokVideoId(videoId: string | null | undefined): boolean {
  return /^[0-9A-Za-z_-]{5,64}$/.test(String(videoId || '').trim())
}

export function buildTikTokEmbedUrl(videoId: string | null | undefined): string {
  const cleanId = String(videoId || '').trim()
  if (!isValidTikTokVideoId(cleanId)) return ''
  return `https://www.tiktok.com/player/v1/${encodeURIComponent(cleanId)}`
}

export function buildTikTokOriginUrl(
  videoId: string | null | undefined,
  handle?: string | null
): string | null {
  const cleanId = String(videoId || '').trim()
  if (!isValidTikTokVideoId(cleanId)) return null
  const cleanHandle = String(handle || '').replace(/^@+/, '').trim()
  const raw = cleanHandle
    ? `https://www.tiktok.com/@${encodeURIComponent(cleanHandle)}/video/${encodeURIComponent(cleanId)}`
    : `https://www.tiktok.com/video/${encodeURIComponent(cleanId)}`
  return safeExternalHttpUrl(raw) ?? null
}

export function resolveLocalStreamUrl(params: {
  localAssetId?: string | null
  deviceMachineId?: string | null
  desktopOnline: boolean
  desktopDevices: DesktopDeviceInfo[]
  previewToken: string
  localMediaUrl: (assetId: string) => string
}): string {
  const { localAssetId, deviceMachineId, desktopOnline, desktopDevices, previewToken, localMediaUrl } = params
  if (!localAssetId) return ''
  const targetMachineId = (deviceMachineId || '').trim()
  if (targetMachineId && desktopDevices.length > 0) {
    const exactDev = desktopDevices.find((d) => d.online && d.machine_id === targetMachineId)
    if (exactDev && exactDev.preview_token) {
      return buildLocalMediaUrl(localAssetId, exactDev.preview_token, exactDev.preview_addr || undefined)
    }
    return ''
  }
  if (desktopOnline && previewToken) {
    return localMediaUrl(localAssetId)
  }
  return ''
}

export function resolveVideoThumbUrl(params: {
  thumbnailUrl?: string | null
  coverUrl?: string | null
  localThumbUrl?: string | null
}): string {
  return params.localThumbUrl || params.thumbnailUrl || params.coverUrl || ''
}
