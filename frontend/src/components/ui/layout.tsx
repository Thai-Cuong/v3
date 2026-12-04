import React, { useEffect, useState } from 'react'
import { Boxes, ExternalLink, Film, Laptop, ShoppingBag, X } from 'lucide-react'
import { cn, fmtDuration, fmtVndFull } from '@/shared/format'
import { useStudio } from '@/shared/context'
import { buildLocalMediaUrl } from '@/shared/localPreview'
import type { SemanticTone } from '@/shared/types'
import { safeExternalHttpUrl } from '@/shared/url'
import { Button } from './primitives'

export function PageHeader({
  title,
  subtitle,
  count,
  actions,
}: {
  title: React.ReactNode
  subtitle?: React.ReactNode
  count?: number | string
  actions?: React.ReactNode
}) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div className="min-w-0">
        <div className="flex items-baseline gap-2.5">
          <h1 className="text-[21px] font-semibold tracking-[-0.02em] text-ink leading-tight">
            {title}
          </h1>
          {count !== undefined && (
            <span className="font-mono text-[13px] font-semibold text-ink-muted tabular-nums">
              ({count})
            </span>
          )}
        </div>
        {subtitle && <p className="mt-1 text-[13px] text-ink-muted leading-snug">{subtitle}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2 shrink-0">{actions}</div>}
    </div>
  )
}

export function SectionPanel({
  title,
  subtitle,
  actions,
  toolbar,
  selectionBar,
  footer,
  children,
  className,
}: {
  title?: React.ReactNode
  subtitle?: React.ReactNode
  actions?: React.ReactNode
  toolbar?: React.ReactNode
  selectionBar?: React.ReactNode
  footer?: React.ReactNode
  children: React.ReactNode
  className?: string
}) {
  return (
    <section
      className={cn(
        'overflow-hidden rounded-xl border border-line bg-surface',
        className
      )}
    >
      {(title || actions) && (
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-5 py-3.5">
          <div className="min-w-0">
            {title && <h2 className="text-[14.5px] font-semibold text-ink">{title}</h2>}
            {subtitle && <p className="mt-0.5 text-[12.5px] text-ink-muted">{subtitle}</p>}
          </div>
          {actions && <div className="flex flex-wrap items-center gap-2 shrink-0">{actions}</div>}
        </div>
      )}

      {selectionBar ? (
        <div className="flex min-h-[60px] flex-wrap items-center justify-between gap-2.5 border-b border-brand-border bg-brand-soft px-5 py-2.5">
          {selectionBar}
        </div>
      ) : toolbar ? (
        <div className="flex min-h-[60px] flex-wrap items-center justify-between gap-2.5 border-b border-line bg-surface-subtle/50 px-5 py-2.5">
          {toolbar}
        </div>
      ) : null}

      {children}

      {footer && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line bg-surface-subtle/40 px-5 py-3">
          {footer}
        </div>
      )}
    </section>
  )
}

export function SelectionToolbar({
  count,
  label = 'mục',
  onClear,
  children,
}: {
  count: number
  label?: string
  onClear: () => void
  children: React.ReactNode
}) {
  if (count <= 0) return null
  return (
    <div className="flex w-full flex-wrap items-center justify-between gap-3">
      <div className="flex flex-wrap items-center gap-2.5">
        <span className="whitespace-nowrap text-[13px] font-semibold text-brand">
          Đã chọn <span className="font-mono tabular-nums">{count}</span> {label}
        </span>
        <span className="h-4 w-px bg-brand-border" aria-hidden="true" />
        <div className="flex flex-wrap items-center gap-2">{children}</div>
      </div>
      <button
        type="button"
        onClick={onClear}
        className="inline-flex h-8 items-center gap-1 rounded-lg px-2.5 text-[12.5px] font-medium text-ink-secondary transition-colors hover:bg-surface hover:text-ink"
      >
        <X className="h-3.5 w-3.5" /> Bỏ chọn
      </button>
    </div>
  )
}

const kpiToneAccent: Record<SemanticTone, string> = {
  neutral: 'text-ink-secondary',
  success: 'text-emerald-700',
  info: 'text-blue-700',
  warning: 'text-amber-700',
  danger: 'text-red-700',
}

export function KpiStrip({
  items,
  cols = 4,
}: {
  items: {
    label: string
    value: React.ReactNode
    sub?: React.ReactNode
    tone?: SemanticTone
    active?: boolean
    onClick?: () => void
  }[]
  cols?: 3 | 4 | 5
}) {
  return (
    <div
      className={cn(
        'grid gap-3',
        cols === 3
          ? 'grid-cols-1 sm:grid-cols-3'
          : cols === 5
            ? 'grid-cols-2 sm:grid-cols-3 xl:grid-cols-5'
            : 'grid-cols-2 lg:grid-cols-4'
      )}
    >
      {items.map((item, idx) => {
        const Interactive = item.onClick ? 'button' : 'div'
        return (
          <Interactive
            key={idx}
            type={item.onClick ? 'button' : undefined}
            onClick={item.onClick}
            className={cn(
              'flex flex-col justify-between gap-2 rounded-xl border bg-surface px-4 py-3.5 text-left transition-colors',
              item.active ? 'border-brand bg-brand-soft/25' : 'border-line',
              item.onClick && 'hover:border-line-strong'
            )}
          >
            <div className="text-[12.5px] font-medium text-ink-muted">{item.label}</div>
            <div>
              <div
                className={cn(
                  'font-mono text-[23px] font-bold leading-none tracking-tight tabular-nums',
                  item.tone ? kpiToneAccent[item.tone] : 'text-ink'
                )}
              >
                {item.value}
              </div>
              {item.sub && (
                <div className="mt-1.5 truncate text-[12px] text-ink-muted">{item.sub}</div>
              )}
            </div>
          </Interactive>
        )
      })}
    </div>
  )
}

export function EmptyState({
  icon,
  title,
  detail,
  action,
}: {
  icon?: React.ReactNode
  title: string
  detail?: string
  action?: React.ReactNode
}) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 px-6 py-14 text-center">
      <div className="mb-1 flex h-11 w-11 items-center justify-center rounded-xl border border-line bg-surface-subtle text-ink-muted">
        {icon || <Boxes className="h-5 w-5" />}
      </div>
      <div className="text-[14.5px] font-semibold text-ink">{title}</div>
      {detail && <p className="max-w-md text-[13px] leading-relaxed text-ink-muted">{detail}</p>}
      {action && <div className="mt-2 flex flex-wrap items-center justify-center gap-2">{action}</div>}
    </div>
  )
}

export function KeyValueGrid({
  items,
  cols = 2,
}: {
  items: { label: string; value: React.ReactNode; mono?: boolean; span?: 1 | 2 }[]
  cols?: 2 | 3
}) {
  return (
    <div className={cn('grid gap-2.5', cols === 3 ? 'grid-cols-1 sm:grid-cols-3' : 'grid-cols-1 sm:grid-cols-2')}>
      {items.map((item, idx) => (
        <div
          key={idx}
          className={cn(
            'rounded-lg border border-line-subtle bg-surface-subtle/60 px-3.5 py-2.5',
            item.span === 2 && 'sm:col-span-2'
          )}
        >
          <div className="text-[12px] text-ink-muted">{item.label}</div>
          <div
            className={cn(
              'mt-1 text-[13.5px] font-semibold text-ink break-words',
              item.mono && 'font-mono text-[12.5px] tabular-nums'
            )}
          >
            {item.value ?? '—'}
          </div>
        </div>
      ))}
    </div>
  )
}

export function DesktopNoticeBanner({ contextText }: { contextText: string }) {
  const { desktopOnline, openDesktopModal } = useStudio()
  if (desktopOnline) return null

  return (
    <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50/75 px-4 py-3 text-[13px] text-amber-950">
      <div className="flex items-center gap-2.5 min-w-0">
        <Laptop className="h-4 w-4 shrink-0 text-amber-700" />
        <span className="min-w-0">
          <strong>App máy tính chưa kết nối.</strong> {contextText}
        </span>
      </div>
      <Button size="sm" variant="secondary" onClick={openDesktopModal}>
        Kết nối máy tính
      </Button>
    </div>
  )
}

export function MediaThumb({
  src,
  alt,
  className,
  fallbackIcon,
}: {
  src?: string | null
  alt: string
  className?: string
  fallbackIcon?: React.ReactNode
}) {
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    setFailed(false)
  }, [src])

  if (!src || failed) {
    return (
      <div
        className={cn(
          'flex items-center justify-center bg-surface-subtle text-ink-faint',
          className
        )}
      >
        {fallbackIcon || <Film className="h-4 w-4" />}
      </div>
    )
  }
  return (
    <img
      src={src}
      alt={alt}
      loading="lazy"
      decoding="async"
      referrerPolicy="no-referrer"
      onError={() => setFailed(true)}
      className={cn('object-cover bg-slate-900', className)}
    />
  )
}

/**
 * 9:16 Video Preview Modal:
 * - Plays the real local MP4 stream from `ShopeeVideo.exe` when `localAssetId && desktopOnline && previewToken`.
 * - For undownloaded (`REMOTE`) videos, embeds the official TikTok player iframe (`https://www.tiktok.com/player/v1/{video_id}`)
 *   with a clean link to open the original TikTok page (0 VPS bandwidth, 0 raw MP4 URL exposed).
 */
export function VideoPreviewModal() {
  const { videoPreview, closeVideoPreview, desktopOnline, desktopDevices, previewToken, localMediaUrl } = useStudio()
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

  const targetMachineId = (videoPreview.deviceMachineId || '').trim()
  let streamUrl = ''
  if (videoPreview.localAssetId && !videoFailed) {
    if (targetMachineId && desktopDevices.length > 0) {
      const exactDev = desktopDevices.find((d) => d.online && d.machine_id === targetMachineId)
      if (exactDev && exactDev.preview_token) {
        streamUrl = buildLocalMediaUrl(
          videoPreview.localAssetId,
          exactDev.preview_token,
          exactDev.preview_addr || undefined
        )
      }
    } else if (desktopOnline && previewToken) {
      streamUrl = localMediaUrl(videoPreview.localAssetId)
    }
  }
  const canPlayLocalVideo = Boolean(streamUrl)

  const cleanVideoId = String(videoPreview.videoId || '').trim()
  const cleanHandle = String(videoPreview.handle || '').replace(/^@+/, '').trim()
  const isValidTikTokVideoId = /^[0-9A-Za-z_-]{5,64}$/.test(cleanVideoId)
  const canEmbedTikTok = !canPlayLocalVideo && isValidTikTokVideoId
  const tiktokEmbedUrl = canEmbedTikTok
    ? `https://www.tiktok.com/player/v1/${encodeURIComponent(cleanVideoId)}`
    : ''
  const rawTiktokOriginUrl = isValidTikTokVideoId
    ? cleanHandle
      ? `https://www.tiktok.com/@${encodeURIComponent(cleanHandle)}/video/${encodeURIComponent(cleanVideoId)}`
      : `https://www.tiktok.com/video/${encodeURIComponent(cleanVideoId)}`
    : ''
  const safeTikTokOriginUrl = safeExternalHttpUrl(rawTiktokOriginUrl)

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
