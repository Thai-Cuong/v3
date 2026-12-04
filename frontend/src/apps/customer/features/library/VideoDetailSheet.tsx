import React from 'react'
import {
  Clapperboard,
  Download,
  ExternalLink,
  Play,
  RefreshCw,
  ShoppingBag,
  Zap,
} from 'lucide-react'
import type { LibraryVideoItem } from '@/api/queries/library'
import type { AutoPrepareState } from '@/apps/customer/shell/JobTrayProvider'
import { fmtCompact, fmtDuration, fmtShortDateTime } from '@/shared/format'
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
  onOpenPreview: (v: LibraryVideoItem) => void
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
  onOpenPreview,
  onOpenQuickPipeline,
  onRefreshUrl,
  onDownload,
  onNavigateStudio,
  onNavigateMatching,
}: VideoDetailSheetProps) {
  const safeOriginUrl = video ? buildTikTokOriginUrl(video.video_id, video.channel_handle) : null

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
      width="lg"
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
        <div className="flex flex-col gap-5">
          <div className="grid grid-cols-1 gap-5 sm:grid-cols-[170px_1fr]">
            <div className="relative aspect-[9/16] w-full overflow-hidden rounded-xl border border-line bg-slate-900">
              {canStreamDetail && detailStreamUrl ? (
                <video
                  key={detailStreamUrl}
                  src={detailStreamUrl}
                  poster={video.cover_url || undefined}
                  controls
                  playsInline
                  onError={onVideoError}
                  className="h-full w-full object-contain"
                />
              ) : (
                <button
                  type="button"
                  onClick={() => onOpenPreview(video)}
                  className="group relative h-full w-full"
                >
                  <MediaThumb
                    src={video.cover_url}
                    alt={video.video_id}
                    className="h-full w-full"
                  />
                  <span className="absolute inset-0 flex items-center justify-center bg-black/35 text-white transition-opacity group-hover:bg-black/45">
                    <Play className="h-7 w-7" />
                  </span>
                </button>
              )}
            </div>

            <div className="flex flex-col gap-3.5">
              <div>
                <div className="text-[12px] text-ink-muted">Mô tả gốc</div>
                <p className="mt-1 whitespace-pre-wrap text-[13.5px] leading-relaxed text-ink">
                  {video.description || '(Không có mô tả)'}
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

              {safeOriginUrl && (
                <div>
                  <a
                    href={safeOriginUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-line bg-surface px-2.5 text-[12.5px] font-medium text-ink-secondary hover:bg-surface-subtle hover:text-ink"
                  >
                    <ExternalLink className="h-3.5 w-3.5" /> Mở trên TikTok
                  </a>
                </div>
              )}
            </div>
          </div>

          {(video.products ?? []).length > 0 && (
            <div className="rounded-xl border border-line bg-surface-subtle/50 p-4">
              <div className="mb-2.5 flex items-center justify-between gap-2">
                <span className="text-[13px] font-semibold text-ink">
                  Sản phẩm trong giỏ TikTok ({(video.products ?? []).length})
                </span>
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => {
                    const q = video.products?.[0]?.title || video.video_id
                    onClose()
                    onNavigateMatching(q)
                  }}
                >
                  <ShoppingBag className="h-3.5 w-3.5" /> Mở Ghép SP
                </Button>
              </div>
              <div className="flex flex-col gap-2">
                {(video.products ?? []).map((p) => (
                  <div
                    key={p.product_id}
                    className="flex items-center gap-3 rounded-lg border border-line bg-surface p-2.5"
                  >
                    <MediaThumb
                      src={p.cover_url}
                      alt={p.title}
                      className="h-14 w-14 shrink-0 rounded-lg border border-line"
                    />
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-[13.5px] font-medium text-ink">
                        {p.title || p.product_id}
                      </div>
                      <div className="mt-0.5 text-[12px] text-ink-muted">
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
    </SideSheet>
  )
}
