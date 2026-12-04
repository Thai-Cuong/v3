import React from 'react'
import { ChevronLeft, ChevronRight, Play, RefreshCw, Trash2 } from 'lucide-react'
import type { AccountVideosResponse } from '@/api/queries/accounts'
import { cn, fmtCompact, fmtInt, fmtShortDateTime } from '@/shared/format'
import { Button, MediaThumb } from '@/shared/ui'

type AccountVideoItem = NonNullable<AccountVideosResponse['items']>[number]

export function TimelineTab({
  videoItems,
  currentVideoPageNum,
  canPrevPage,
  hasMoreVideos,
  loading,
  fetching,
  bulkDeleting,
  selectedPostIds,
  allOnPageSelected,
  onToggleSelectAll,
  onToggleSelectVideo,
  onClearSelection,
  onRefreshVideos,
  onPreviewVideo,
  onRequestDeleteSingle,
  onRequestBulkDelete,
  onPrevPage,
  onNextPage,
}: {
  videoItems: AccountVideoItem[]
  currentVideoPageNum: number
  canPrevPage: boolean
  hasMoreVideos: boolean
  loading: boolean
  fetching: boolean
  bulkDeleting: boolean
  selectedPostIds: string[]
  allOnPageSelected: boolean
  onToggleSelectAll: () => void
  onToggleSelectVideo: (postId: string) => void
  onClearSelection: () => void
  onRefreshVideos: () => void
  onPreviewVideo?: (video: AccountVideoItem) => void
  onRequestDeleteSingle: (postId: string) => void
  onRequestBulkDelete: () => void
  onPrevPage: () => void
  onNextPage: () => void
}) {
  return (
    <div className="flex flex-col gap-3" data-testid="drawer-panel-videos">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-3">
          <label className="inline-flex cursor-pointer items-center gap-2 text-[12.5px] font-medium text-ink-secondary">
            <input
              type="checkbox"
              data-testid="drawer-videos-select-all"
              checked={allOnPageSelected}
              onChange={onToggleSelectAll}
              disabled={videoItems.length === 0}
              className="h-4 w-4 rounded border-line-strong accent-brand"
            />
            <span>Chọn tất cả</span>
          </label>
          <span className="font-mono text-[12px] text-ink-muted tabular-nums">
            ({videoItems.length} video · Trang {currentVideoPageNum})
          </span>
        </div>
        <Button
          size="sm"
          variant="secondary"
          data-testid="drawer-videos-refresh"
          loading={fetching}
          onClick={onRefreshVideos}
        >
          <RefreshCw className="h-3.5 w-3.5" /> Làm mới
        </Button>
      </div>

      {selectedPostIds.length > 0 && (
        <div
          data-testid="drawer-videos-bulk-bar"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-brand-border bg-brand-soft px-3.5 py-2.5"
        >
          <span className="text-[12.5px] font-semibold text-brand">
            Đã chọn <span className="font-mono tabular-nums">{selectedPostIds.length}</span> video
          </span>
          <div className="flex items-center gap-2">
            <Button size="sm" variant="ghost" onClick={onClearSelection}>
              Bỏ chọn
            </Button>
            <Button
              size="sm"
              variant="danger"
              data-testid="drawer-videos-bulk-delete-btn"
              loading={bulkDeleting}
              onClick={onRequestBulkDelete}
            >
              <Trash2 className="h-3.5 w-3.5" /> Xóa {selectedPostIds.length} video
            </Button>
          </div>
        </div>
      )}

      {loading && videoItems.length === 0 ? (
        <div className="h-24 rounded-xl svs-skeleton" />
      ) : videoItems.length === 0 ? (
        <div className="rounded-xl border border-line-subtle bg-surface-subtle/50 py-10 text-center text-[13px] text-ink-muted">
          Chưa có video nào trên kênh Shopee này.
        </div>
      ) : (
        <div className="divide-y divide-line-subtle overflow-hidden rounded-xl border border-line">
          {videoItems.map((v) => {
            const checked = selectedPostIds.includes(v.post_id)
            return (
              <div
                key={v.post_id}
                data-testid={`drawer-video-row-${v.post_id}`}
                onClick={() => onPreviewVideo?.(v)}
                className={cn(
                  'flex items-center justify-between gap-3.5 p-3.5 transition-colors',
                  onPreviewVideo && 'cursor-pointer hover:bg-surface-subtle/60',
                  checked ? 'bg-brand-soft/35' : 'bg-surface'
                )}
              >
                <div className="flex min-w-0 items-center gap-3.5">
                  <input
                    type="checkbox"
                    aria-label={`Chọn video ${v.post_id}`}
                    data-testid={`select-video-${v.post_id}`}
                    checked={checked}
                    onClick={(e) => e.stopPropagation()}
                    onChange={() => onToggleSelectVideo(v.post_id)}
                    className="h-4 w-4 shrink-0 rounded border-line-strong accent-brand"
                  />
                  <div className="group relative h-16 w-12 shrink-0 overflow-hidden rounded-md">
                    <MediaThumb
                      src={v.cover_url}
                      alt={v.caption || v.post_id}
                      className="h-full w-full rounded-md"
                    />
                    {onPreviewVideo && (
                      <span className="pointer-events-none absolute inset-0 flex items-center justify-center bg-black/30 opacity-80 transition-opacity group-hover:opacity-100">
                        <Play className="h-4 w-4 fill-white text-white" />
                      </span>
                    )}
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="line-clamp-2 text-[13px] font-medium text-ink">
                      {v.caption || `Video #${v.post_id}`}
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-2 font-mono text-[11.5px] text-ink-muted tabular-nums">
                      <span>{fmtCompact(v.views)} lượt xem</span>
                      <span>·</span>
                      <span>{fmtCompact(v.likes)} lượt thích</span>
                      <span>·</span>
                      <span>{fmtInt(v.products_count)} SP</span>
                      {v.create_time > 0 && (
                        <>
                          <span>·</span>
                          <span>{fmtShortDateTime(v.create_time)}</span>
                        </>
                      )}
                    </div>
                  </div>
                </div>
                <div className="flex shrink-0 items-center gap-1.5" onClick={(e) => e.stopPropagation()}>
                  <Button
                    size="sm"
                    variant="ghost"
                    data-testid={`delete-video-${v.post_id}`}
                    onClick={() => onRequestDeleteSingle(v.post_id)}
                    className="shrink-0 text-red-600 hover:bg-red-50 hover:text-red-700"
                  >
                    <Trash2 className="h-3.5 w-3.5" /> Xóa
                  </Button>
                </div>
              </div>
            )
          })}
        </div>
      )}

      <div
        data-testid="drawer-videos-pagination"
        className="flex items-center justify-between border-t border-line pt-3"
      >
        <Button
          size="sm"
          variant="secondary"
          data-testid="drawer-videos-prev-page"
          disabled={!canPrevPage || fetching}
          onClick={onPrevPage}
        >
          <ChevronLeft className="h-3.5 w-3.5" /> Trang trước
        </Button>
        <span className="font-mono text-[12px] font-medium text-ink-secondary tabular-nums">
          Trang {currentVideoPageNum}
        </span>
        <Button
          size="sm"
          variant="secondary"
          data-testid="drawer-videos-next-page"
          disabled={!hasMoreVideos || fetching}
          loading={fetching}
          onClick={onNextPage}
        >
          Trang sau <ChevronRight className="h-3.5 w-3.5" />
        </Button>
      </div>
    </div>
  )
}
