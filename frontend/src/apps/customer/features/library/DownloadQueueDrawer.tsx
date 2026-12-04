import React from 'react'
import { Download, RefreshCw } from 'lucide-react'
import type { DownloadJobItem, LibraryVideoItem } from '@/api/queries/library'
import { cleanDisplayText, fmtBytes, fmtRelativeTime } from '@/shared/format'
import { Button, EmptyState, MediaThumb, SideSheet, StatusText } from '@/shared/ui'

export function DownloadQueueDrawer({
  open,
  onOpenChange,
  downloads,
  items,
  retrying,
  onRetry,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  downloads: DownloadJobItem[]
  items: LibraryVideoItem[]
  retrying: boolean
  onRetry: (job: DownloadJobItem) => void
}) {
  const activeDownloads = downloads.filter((d) => d.status !== 'COMPLETED' && d.status !== 'FAILED')
  const historyDownloads = downloads.filter((d) => d.status === 'COMPLETED' || d.status === 'FAILED')

  const renderJobCard = (dl: DownloadJobItem) => {
    const matchedVid = items.find((v) => v.video_id === dl.video_id)
    return (
      <div
        key={dl.id}
        className="flex items-center gap-3.5 rounded-xl border border-line bg-surface p-3.5"
      >
        {matchedVid && (
          <MediaThumb
            src={matchedVid.cover_url}
            alt={dl.video_id}
            className="h-14 w-10 shrink-0 rounded-md"
          />
        )}
        <div className="min-w-0 flex-1">
          <div className="truncate text-[13px] font-semibold text-ink">
            {cleanDisplayText(matchedVid?.description) || `Video #${dl.video_id}`}
          </div>
          <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[11.5px] text-ink-muted">
            {matchedVid?.channel_handle && (
              <>
                <span>@{matchedVid.channel_handle}</span>
                <span>·</span>
              </>
            )}
            <span className="font-mono">{dl.video_id}</span>
            {dl.byte_size > 0 && (
              <>
                <span>·</span>
                <span className="font-mono">{fmtBytes(dl.byte_size)}</span>
              </>
            )}
            <span>·</span>
            <span>{fmtRelativeTime(dl.updated_at)}</span>
          </div>
          {dl.error && <div className="mt-1 text-[12px] text-red-600">{dl.error}</div>}
        </div>
        <div className="shrink-0">
          {dl.status === 'COMPLETED' ? (
            <StatusText tone="success">Hoàn tất</StatusText>
          ) : dl.status === 'FAILED' ? (
            <Button
              size="sm"
              variant="secondary"
              loading={retrying}
              onClick={() => onRetry(dl)}
            >
              <RefreshCw className="h-3.5 w-3.5" /> Thử lại
            </Button>
          ) : (
            <StatusText tone="info">Đang tải</StatusText>
          )}
        </div>
      </div>
    )
  }

  return (
    <SideSheet
      open={open}
      onOpenChange={onOpenChange}
      title="Hàng đợi tải MP4"
      subtitle={`Đang tải ${activeDownloads.length} · Lịch sử gần đây ${historyDownloads.length}`}
      width="lg"
    >
      <div className="flex flex-col gap-4">
        {downloads.length === 0 ? (
          <EmptyState
            icon={<Download className="h-5 w-5" />}
            title="Hàng đợi tải đang trống"
            detail="Chọn một hoặc nhiều video trong Thư viện và bấm Tải MP4 để bắt đầu."
          />
        ) : (
          <>
            {activeDownloads.length > 0 && (
              <div className="flex flex-col gap-2.5">
                <div className="text-[12px] font-semibold text-ink-muted">
                  Đang tải / Chờ tải ({activeDownloads.length})
                </div>
                {activeDownloads.map(renderJobCard)}
              </div>
            )}
            {historyDownloads.length > 0 && (
              <div className="flex flex-col gap-2.5">
                <div className="text-[12px] font-semibold text-ink-muted">
                  Lịch sử tải gần đây ({historyDownloads.length})
                </div>
                {historyDownloads.map(renderJobCard)}
              </div>
            )}
          </>
        )}
      </div>
    </SideSheet>
  )
}
