import React, { useEffect, useState } from 'react'
import { ExternalLink, Film, ShoppingBag, X } from 'lucide-react'
import { fmtDuration, fmtVndFull } from '@/shared/format'
import { Button, KeyValueGrid } from '@/shared/ui'
import {
  buildTikTokEmbedUrl,
  buildTikTokOriginUrl,
  resolveLocalStreamUrl,
} from '@/shared/utils/video'
import { useCustomerAuth } from './CustomerAuthProvider'
import { useShellUI } from './ShellUIProvider'

/**
 * 9:16 Video Preview Modal:
 * - Plays the real local MP4 stream from `ShopeeVideo.exe` when `localAssetId && desktopOnline && previewToken`.
 * - For undownloaded (`REMOTE`) videos, embeds the official TikTok player iframe (`https://www.tiktok.com/player/v1/{video_id}`)
 *   with a clean link to open the original TikTok page (0 VPS bandwidth, 0 raw MP4 URL exposed).
 */
export function VideoPreviewModal() {
  const { desktopOnline, desktopDevices, previewToken, localMediaUrl } = useCustomerAuth()
  const { videoPreview, closeVideoPreview } = useShellUI()
  const [videoFailed, setVideoFailed] = useState(false)

  useEffect(() => {
    if (!videoPreview) return
    setVideoFailed(false)
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') closeVideoPreview()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [videoPreview, closeVideoPreview])

  if (!videoPreview) return null

  const streamUrl = videoFailed
    ? ''
    : resolveLocalStreamUrl({
        localAssetId: videoPreview.localAssetId,
        deviceMachineId: videoPreview.deviceMachineId,
        desktopOnline,
        desktopDevices,
        previewToken,
        localMediaUrl,
      })
  const canPlayLocalVideo = Boolean(streamUrl)

  const cleanVideoId = String(videoPreview.videoId || '').trim()
  const tiktokEmbedUrl = !canPlayLocalVideo ? buildTikTokEmbedUrl(cleanVideoId) : ''
  const canEmbedTikTok = Boolean(tiktokEmbedUrl)
  const safeTikTokOriginUrl = buildTikTokOriginUrl(cleanVideoId, videoPreview.handle)

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/70 p-4 backdrop-blur-[2px]"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) closeVideoPreview()
      }}
    >
      <div className="grid w-full max-w-3xl grid-cols-1 overflow-hidden rounded-2xl border border-line bg-surface shadow-2xl md:grid-cols-[320px_1fr]">
        {/* 9:16 Vertical Stage */}
        <div className="relative flex aspect-[9/16] max-h-[560px] w-full flex-col justify-between overflow-hidden bg-slate-950">
          {canPlayLocalVideo && streamUrl ? (
            <video
              key={streamUrl}
              data-testid="preview-local-video"
              controls
              autoPlay
              playsInline
              poster={videoPreview.thumbnailUrl || undefined}
              src={streamUrl}
              onError={() => setVideoFailed(true)}
              className="h-full w-full bg-black object-contain"
            />
          ) : canEmbedTikTok && tiktokEmbedUrl ? (
            <iframe
              key={tiktokEmbedUrl}
              data-testid="tiktok-embed-iframe"
              src={tiktokEmbedUrl}
              title={`Xem trước TikTok ${cleanVideoId}`}
              allow="fullscreen"
              referrerPolicy="no-referrer"
              className="h-full w-full border-0 bg-black"
            />
          ) : (
            <>
              {videoPreview.thumbnailUrl ? (
                <img
                  src={videoPreview.thumbnailUrl}
                  alt={videoPreview.caption}
                  referrerPolicy="no-referrer"
                  className="absolute inset-0 h-full w-full object-cover"
                />
              ) : (
                <div className="absolute inset-0 flex items-center justify-center text-white/40">
                  <Film className="h-10 w-10" />
                </div>
              )}
              <div className="pointer-events-none absolute inset-0 bg-gradient-to-t from-black/85 via-black/15 to-black/35" />

              <div className="relative z-10 flex items-center justify-between px-3.5 py-3 text-xs text-white/90">
                <span className="font-medium">@{videoPreview.handle}</span>
                <span className="font-mono text-[11px] tabular-nums">
                  {fmtDuration(videoPreview.durationSeconds)}
                </span>
              </div>

              <div className="relative z-10 mx-auto rounded-lg bg-black/60 px-3 py-1.5 text-center text-[11.5px] text-white/90 backdrop-blur-xs">
                {videoPreview.localAssetId
                  ? !desktopOnline
                    ? 'Kết nối App máy tính để phát file MP4'
                    : 'Không phát được video — đang hiển thị ảnh bìa'
                  : 'Tải video về máy để xem trực tiếp'}
              </div>

              <div className="relative z-10 flex flex-col gap-2 px-3.5 pb-3.5 text-white">
                {videoPreview.productTitle && (
                  <div className="flex items-center gap-2 rounded-lg bg-black/55 px-2.5 py-1.5 text-[11.5px] backdrop-blur-xs">
                    <ShoppingBag className="h-3.5 w-3.5 shrink-0 text-amber-300" />
                    <span className="truncate">{videoPreview.productTitle}</span>
                  </div>
                )}
                <p className="line-clamp-2 text-[12px] leading-snug text-white/90">{videoPreview.caption}</p>
              </div>
            </>
          )}
        </div>

        {/* Metadata Inspector */}
        <div className="flex flex-col justify-between p-6">
          <div className="flex flex-col gap-4">
            <div className="flex items-start justify-between gap-3">
              <div>
                <h3 className="text-[16px] font-semibold text-ink">Xem trước video</h3>
                <p className="mt-0.5 font-mono text-[12px] text-ink-muted">Video ID: {videoPreview.videoId}</p>
              </div>
              <button
                type="button"
                aria-label="Đóng"
                onClick={closeVideoPreview}
                className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-ink-muted hover:bg-surface-hover hover:text-ink"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="text-[13.5px] leading-relaxed text-ink-secondary">{videoPreview.caption}</div>

            <KeyValueGrid
              items={[
                { label: 'Kênh TikTok', value: `@${videoPreview.handle}` },
                { label: 'Thời lượng', value: fmtDuration(videoPreview.durationSeconds), mono: true },
                { label: 'Mẫu Mix', value: videoPreview.presetName || 'Video gốc' },
                {
                  label: 'Hoa hồng dự kiến',
                  value:
                    videoPreview.productPrice && videoPreview.productCommission
                      ? `${videoPreview.productCommission}% (~${fmtVndFull((videoPreview.productPrice * videoPreview.productCommission) / 100)}/đơn)`
                      : 'Chưa gắn sản phẩm',
                  mono: true,
                },
              ]}
            />
          </div>

          <div className="mt-6 flex flex-wrap items-center justify-between gap-2 border-t border-line pt-4">
            <span className="text-[12px] text-ink-muted">
              {canPlayLocalVideo
                ? 'Đang phát từ máy tính'
                : canEmbedTikTok
                  ? 'Xem trực tiếp từ TikTok'
                  : ''}
            </span>
            <div className="flex items-center gap-2">
              {safeTikTokOriginUrl && (
                <a
                  href={safeTikTokOriginUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  data-testid="open-tiktok-origin-btn"
                  className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-line bg-surface px-3 text-[12.5px] font-medium text-ink-secondary transition-colors hover:bg-surface-subtle hover:text-ink"
                >
                  <ExternalLink className="h-3.5 w-3.5" /> Mở trên TikTok
                </a>
              )}
              <Button variant="secondary" onClick={closeVideoPreview}>
                Đóng
              </Button>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
