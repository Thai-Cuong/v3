import React, { useEffect, useState } from 'react'
import { ExternalLink, Eye, Heart, MessageCircle, Share2, ShoppingBag, Video } from 'lucide-react'
import { fmtCompact, fmtInt, fmtShortDateTime } from '@/shared/format'
import { safeExternalHttpUrl } from '@/shared/url'
import { MediaThumb } from './layout'
import { Dialog } from './overlays'

export interface ShopeeChannelVideoPreview {
  post_id: string
  video_id?: string
  caption?: string
  cover_url?: string
  video_url?: string
  views?: number
  likes?: number
  comments?: number
  shares?: number
  products_count?: number
  create_time?: number
  posted_at?: string | null
}

export function ShopeeVideoPreviewModal({
  video,
  open,
  onOpenChange,
}: {
  video: ShopeeChannelVideoPreview | null
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const [playbackError, setPlaybackError] = useState(false)

  useEffect(() => {
    setPlaybackError(false)
  }, [video?.post_id, video?.video_url, open])

  const safeVideoUrl = safeExternalHttpUrl(video?.video_url)
  const safeCoverUrl = safeExternalHttpUrl(video?.cover_url)
  const postedLabel =
    video?.posted_at
      ? fmtShortDateTime(video.posted_at)
      : video?.create_time && video.create_time > 0
        ? fmtShortDateTime(video.create_time)
        : ''

  return (
    <Dialog
      open={open && Boolean(video)}
      onOpenChange={onOpenChange}
      title="Xem video trên kênh Shopee"
      description={video?.video_id ? `Mã video: ${video.video_id}` : video?.post_id ? `Post ID: ${video.post_id}` : undefined}
      size="md"
    >
      {video && (
        <div data-testid="shopee-video-preview-modal" className="flex flex-col gap-3.5 text-[13px]">
          <div className="relative overflow-hidden rounded-xl border border-line bg-black">
            {safeVideoUrl && !playbackError ? (
              <video
                key={video.post_id || safeVideoUrl}
                data-testid="shopee-video-preview-player"
                src={safeVideoUrl}
                poster={safeCoverUrl || undefined}
                controls
                autoPlay
                playsInline
                preload="metadata"
                onError={() => setPlaybackError(true)}
                className="mx-auto max-h-[58vh] w-full bg-black object-contain"
              />
            ) : (
              <div className="flex flex-col items-center justify-center gap-3 px-6 py-10 text-center text-white/85">
                {video.cover_url ? (
                  <MediaThumb
                    src={video.cover_url}
                    alt={video.caption || video.post_id}
                    className="h-44 w-32 rounded-lg"
                  />
                ) : (
                  <Video className="h-10 w-10 text-white/50" />
                )}
                <p className="max-w-sm text-[12.5px] leading-relaxed text-white/80">
                  {safeVideoUrl
                    ? 'Trình duyệt không thể phát trực tiếp luồng video này. Bạn có thể mở liên kết video gốc ở tab mới.'
                    : 'Video này chưa có đường dẫn phát trực tiếp (video_url) từ lần đồng bộ gần nhất.'}
                </p>
              </div>
            )}
          </div>

          <div className="rounded-xl border border-line bg-surface-subtle/60 p-3.5">
            <div className="text-[13px] font-medium leading-relaxed text-ink">
              {video.caption || `Video #${video.post_id}`}
            </div>
            <div className="mt-2.5 flex flex-wrap items-center gap-x-4 gap-y-1.5 font-mono text-[11.5px] text-ink-muted tabular-nums">
              <span className="inline-flex items-center gap-1">
                <Eye className="h-3.5 w-3.5" /> {fmtCompact(video.views ?? 0)} lượt xem
              </span>
              <span className="inline-flex items-center gap-1">
                <Heart className="h-3.5 w-3.5" /> {fmtCompact(video.likes ?? 0)} thích
              </span>
              <span className="inline-flex items-center gap-1">
                <MessageCircle className="h-3.5 w-3.5" /> {fmtCompact(video.comments ?? 0)} bình luận
              </span>
              <span className="inline-flex items-center gap-1">
                <Share2 className="h-3.5 w-3.5" /> {fmtCompact(video.shares ?? 0)} chia sẻ
              </span>
              <span className="inline-flex items-center gap-1">
                <ShoppingBag className="h-3.5 w-3.5" /> {fmtInt(video.products_count ?? 0)} SP
              </span>
              {postedLabel && <span>Đăng lúc: {postedLabel}</span>}
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 text-[11.5px] text-ink-muted">
            <span className="truncate font-mono">Post ID: {video.post_id}</span>
            {safeVideoUrl && (
              <a
                href={safeVideoUrl}
                target="_blank"
                rel="noopener noreferrer"
                data-testid="shopee-video-preview-open-external"
                className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-surface px-3 py-1.5 text-[12px] font-medium text-ink transition-colors hover:bg-surface-subtle"
              >
                <ExternalLink className="h-3.5 w-3.5" />
                Mở video gốc
              </a>
            )}
          </div>
        </div>
      )}
    </Dialog>
  )
}
