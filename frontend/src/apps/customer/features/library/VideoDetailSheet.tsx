import React from 'react'
import {
  Clapperboard,
  Download,
  ExternalLink,
  RefreshCw,
  ShoppingBag,
  Zap,
} from 'lucide-react'
import type { LibraryVideoItem } from '@/api/queries/library'
import type { AutoPrepareState } from '@/apps/customer/shell/JobTrayProvider'
import { cleanDisplayText, fmtCompact, fmtDuration, fmtShortDateTime } from '@/shared/format'
import { Button, KeyValueGrid, MediaThumb, SideSheet, StatusText } from '@/shared/ui'
import { buildTikTokOriginUrl } from '@/shared/utils/video'
import { resolveLocalMp4Badge, resolveMappingMeta } from './libraryHelpers'

export interface VideoDetailSheetProps {
  video: LibraryVideoItem | null
  autoPrep?: AutoPrepareState
  canStreamDetail: boolean
  detailStreamUrl: string
  refreshPending: boolean
  downloadPending: boolean
  onClose: () => void
  onVideoError: () => void
  onOpenQuickPipeline: (videoId: string) => void
  onRefreshUrl: (v: LibraryVideoItem) => void
  onDownload: (videoId: string) => void
  onNavigateStudio: (videoId: string) => void
  onNavigateMatching: (query: string) => void
}

export function VideoDetailSheet({
  video,
  autoPrep,
  canStreamDetail,
  detailStreamUrl,
  refreshPending,
  downloadPending,
  onClose,
  onVideoError,
  onOpenQuickPipeline,
  onRefreshUrl,
  onDownload,
  onNavigateStudio,
  onNavigateMatching,
}: VideoDetailSheetProps) {
  const safeOriginUrl = video ? buildTikTokOriginUrl(video.video_id, video.channel_handle) : null
  const products = video?.products ?? []

  return (
    <SideSheet
      open={Boolean(video)}
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      title={video ? `Video #${video.video_id}` : ''}
      subtitle={
        video
          ? `@${video.channel_handle || 'tiktok'} · ${fmtShortDateTime(video.created_time || video.updated_at)}`
          : ''
      }
      width="xl"
      footer={
        video && (
          <>
            {!resolveMappingMeta(video).needsMapping && (
              <Button
                variant="primary"
                onClick={() => {
                  const id = video.video_id
                  onClose()
                  onOpenQuickPipeline(id)
                }}
              >
                <Zap className="h-3.5 w-3.5" /> Đăng nhanh
              </Button>
            )}
            <Button
              variant="secondary"
              loading={refreshPending}
              onClick={() => onRefreshUrl(video)}
            >
              <RefreshCw className="h-3.5 w-3.5" /> Làm mới link &amp; ảnh
            </Button>
            {video.local_status === 'REMOTE' && (
              <Button
                variant="secondary"
                loading={downloadPending}
                onClick={() => onDownload(video.video_id)}
              >
                <Download className="h-3.5 w-3.5" /> Tải MP4
              </Button>
            )}
            <Button
              variant="secondary"
              onClick={() => {
                const id = video.video_id
                onClose()
                onNavigateStudio(id)
              }}
            >
              <Clapperboard className="h-3.5 w-3.5" /> Sang Mix video
            </Button>
          </>
        )
      }
    >
      {video && (
        <div
          data-testid="library-video-detail-body"
          className="grid grid-cols-1 gap-6 sm:grid-cols-[296px_1fr] items-start"
        >
          {/* Left: Large 9:16 Video Player / Cover Poster */}
          <div
            data-testid="library-video-player-stage"
            className="relative aspect-[9/16] w-full overflow-hidden rounded-xl border border-line bg-slate-950 shadow-sm"
          >
            {canStreamDetail && detailStreamUrl ? (
              <video
                key={detailStreamUrl}
                data-testid="library-detail-video-player"
                src={detailStreamUrl}
                poster={video.cover_url || undefined}
                controls
                playsInline
                onError={onVideoError}
                className="h-full w-full object-contain"
              />
            ) : (
              <div className="relative h-full w-full">
                <MediaThumb
                  src={video.cover_url}
                  alt={video.video_id}
                  className="h-full w-full"
                />
                <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 bg-slate-950/60 p-4 text-center">
                  <span className="rounded-full bg-black/65 px-2.5 py-1 text-[11.5px] font-medium text-white/90">
                    {video.local_status === 'REMOTE'
                      ? 'Video chưa tải về máy'
                      : 'Chưa thể phát trực tiếp (kiểm tra App máy tính)'}
                  </span>
                  {video.local_status === 'REMOTE' && (
                    <Button
                      size="sm"
                      variant="primary"
                      loading={downloadPending}
                      onClick={() => onDownload(video.video_id)}
                    >
                      <Download className="h-3.5 w-3.5" /> Tải video về máy
                    </Button>
                  )}
                </div>
              </div>
            )}
          </div>

          {/* Right: Info + "Mở trên TikTok" grouped tightly with "Sản phẩm trong giỏ TikTok" */}
          <div className="flex min-w-0 flex-col gap-4">
            <div>
              <div className="text-[12px] text-ink-muted">Mô tả gốc</div>
              <p className="mt-1 whitespace-pre-wrap text-[13.5px] leading-relaxed text-ink">
                {cleanDisplayText(video.description) || '(Không có mô tả)'}
              </p>
            </div>

            <KeyValueGrid
              cols={2}
              items={[
                { label: 'Lượt xem', value: fmtCompact(video.views), mono: true },
                { label: 'Lượt thích', value: fmtCompact(video.likes), mono: true },
                { label: 'Thời lượng', value: fmtDuration(video.duration_sec), mono: true },
                {
                  label: 'Trạng thái file',
                  value: resolveLocalMp4Badge(video, autoPrep).label,
                },
              ]}
            />

            {(safeOriginUrl || products.length > 0) && (
              <div
                data-testid="library-detail-origin-and-products"
                className="flex flex-col gap-3 rounded-xl border border-line bg-surface-subtle/50 p-3.5"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  {safeOriginUrl ? (
                    <a
                      href={safeOriginUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-line bg-surface px-2.5 text-[12.5px] font-medium text-ink-secondary hover:bg-surface-subtle hover:text-ink"
                    >
                      <ExternalLink className="h-3.5 w-3.5" /> Mở trên TikTok
                    </a>
                  ) : (
                    <span />
                  )}

                  {products.length > 0 && (
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => {
                        const q = cleanDisplayText(products[0]?.title) || video.video_id
                        onClose()
                        onNavigateMatching(q)
                      }}
                    >
                      <ShoppingBag className="h-3.5 w-3.5" /> Mở Ghép SP
                    </Button>
                  )}
                </div>

                {products.length > 0 && (
                  <div className="border-t border-line-subtle pt-3">
                    <div className="mb-2 text-[12.5px] font-semibold text-ink">
                      Sản phẩm trong giỏ TikTok ({products.length})
                    </div>
                    <div className="flex flex-col gap-2">
                      {products.map((p) => (
                        <div
                          key={p.product_id}
                          className="flex items-center gap-2.5 rounded-lg border border-line bg-surface p-2"
                        >
                          <MediaThumb
                            src={p.cover_url}
                            alt={cleanDisplayText(p.title)}
                            className="h-12 w-12 shrink-0 rounded-md border border-line"
                          />
                          <div className="min-w-0 flex-1">
                            <div className="truncate text-[13px] font-medium text-ink">
                              {cleanDisplayText(p.title) || p.product_id}
                            </div>
                            <div className="mt-0.5 text-[11.5px] text-ink-muted">
                              {p.confirmed_match_count > 0
                                ? `Đã ghép ${p.confirmed_match_count} SP Shopee`
                                : 'Chưa ghép sản phẩm Shopee'}
                            </div>
                          </div>
                          <StatusText tone={p.confirmed_match_count > 0 ? 'success' : 'warning'}>
                            {p.confirmed_match_count > 0 ? 'Đã ghép' : 'Chưa ghép'}
                          </StatusText>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </SideSheet>
  )
}
