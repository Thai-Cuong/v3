import React from 'react'
import { Archive, Edit3, RefreshCw } from 'lucide-react'
import type { ChannelItem } from '@/api/queries/channels'
import { ApiError } from '@/shared/api/httpClient'
import { fmtCompact, fmtInt, fmtRelativeTime } from '@/shared/format'
import { Button, RowActionMenu, StatusText, type ColumnSpec } from '@/shared/ui'

export function isChannelErrorStatus(status: string): boolean {
  return status === 'ERROR' || status === 'FAILED'
}

export function isChannelCrawlingStatus(status: string): boolean {
  return status === 'CRAWLING' || status === 'RUNNING'
}

export function formatChannelApiError(err: unknown, desktopOnline: boolean): string {
  if (err instanceof ApiError) {
    if (err.code === 'CHANNEL_LIMIT_REACHED' || (err.status === 429 && err.code.includes('CHANNEL'))) {
      return err.message || 'Đã đạt giới hạn số kênh TikTok của gói dịch vụ hiện tại.'
    }
    if (err.code === 'API_QUOTA_EXCEEDED' || err.status === 429) {
      return err.message || 'Đã hết hạn mức lượt gọi trong ngày.'
    }
    if (err.code === 'PLAN_EXPIRED' || err.status === 403) {
      return err.message || 'Gói dịch vụ đã hết hạn.'
    }
    if (err.code === 'DESKTOP_OFFLINE' || err.status === 503) {
      return 'App máy tính đang mất kết nối. Hãy mở ShopeeVideo.exe để quét kênh TikTok.'
    }
    return err.message || `Thao tác thất bại (HTTP ${err.status})`
  }
  if (!desktopOnline) {
    return `${err instanceof Error ? err.message : String(err)} (hãy kiểm tra kết nối ShopeeVideo.exe)`
  }
  return err instanceof Error ? err.message : String(err)
}

export function buildChannelColumns(params: {
  crawlingIds: Record<string, boolean>
  onRefresh: (ids: string[]) => void
  onEdit: (c: ChannelItem) => void
  onArchive: (ids: string[]) => void
  onShowError: (c: ChannelItem) => void
}): ColumnSpec<ChannelItem>[] {
  const { crawlingIds, onRefresh, onEdit, onArchive, onShowError } = params
  return [
    {
      id: 'channel',
      header: 'Kênh TikTok',
      width: '28%',
      sortValue: (c) => c.display_name || c.handle,
      cell: (c) => (
        <div className="min-w-0">
          <div className="truncate font-semibold text-ink">
            {c.display_name || c.nickname || `@${c.handle}`}
          </div>
          <div className="mt-0.5 truncate text-[12px] text-ink-muted">
            @{c.handle} · <span className="font-mono tabular-nums">{fmtCompact(c.follower_count)}</span>
          </div>
          {c.notes && <div className="mt-0.5 truncate text-[11.5px] text-ink-faint">{c.notes}</div>}
        </div>
      ),
    },
    {
      id: 'videos',
      header: 'Video',
      width: '15%',
      sortValue: (c) => c.video_count_saved,
      cell: (c) => (
        <div className="font-mono tabular-nums">
          <div className="font-semibold text-ink">{fmtInt(c.video_count_saved)}</div>
          <div className="truncate text-[11.5px] text-ink-muted">
            Tối đa {c.max_videos}
            {c.last_new_videos > 0 ? ` · +${c.last_new_videos}` : ''}
          </div>
        </div>
      ),
    },
    {
      id: 'ec',
      header: 'Có giỏ / SP',
      width: '15%',
      sortValue: (c) => c.ec_video_count ?? 0,
      cell: (c) => (
        <div className="font-mono tabular-nums">
          <div className="font-semibold text-ink">{fmtInt(c.ec_video_count ?? 0)} video</div>
          <div className="text-[11.5px] text-ink-muted">{fmtInt(c.product_count ?? 0)} SP</div>
        </div>
      ),
    },
    {
      id: 'downloaded',
      header: 'Đã tải',
      width: '12%',
      sortValue: (c) => c.downloaded_video_count ?? 0,
      cell: (c) => (
        <span className="font-mono font-medium text-ink-secondary tabular-nums">
          {fmtInt(c.downloaded_video_count ?? 0)}/{fmtInt(c.video_count_saved)}
        </span>
      ),
    },
    {
      id: 'status',
      header: 'Trạng thái',
      width: '21%',
      sortValue: (c) => c.crawl_status,
      cell: (c) => {
        const isRunning = Boolean(crawlingIds[c.id]) || isChannelCrawlingStatus(c.crawl_status)
        if (isRunning) {
          return (
            <div className="min-w-0">
              <StatusText tone="info">Đang quét...</StatusText>
            </div>
          )
        }
        const isError = isChannelErrorStatus(c.crawl_status)
        const isDone = c.crawl_status === 'COMPLETED'
        return (
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <StatusText tone={isDone ? 'success' : isError ? 'danger' : 'neutral'}>
                {isDone ? 'Đã quét' : isError ? 'Lỗi quét' : 'Chưa quét'}
              </StatusText>
              {isError && c.crawl_error && (
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation()
                    onShowError(c)
                  }}
                  className="shrink-0 text-[11.5px] font-medium text-red-600 underline decoration-red-300 underline-offset-2 transition-colors hover:text-red-700"
                >
                  Xem lỗi
                </button>
              )}
            </div>
            <div className="mt-0.5 truncate text-[11.5px] text-ink-muted">
              {c.last_crawled_at ? fmtRelativeTime(c.last_crawled_at) : 'Chưa quét lần nào'}
            </div>
          </div>
        )
      },
    },
    {
      id: 'actions',
      header: 'Thao tác',
      align: 'center',
      width: '92px',
      cell: (c) => {
        const isRunning = Boolean(crawlingIds[c.id]) || isChannelCrawlingStatus(c.crawl_status)
        return (
          <div
            className="flex items-center justify-center gap-1"
            onClick={(e) => e.stopPropagation()}
          >
            <Button
              size="sm"
              variant="ghost"
              loading={isRunning}
              disabled={isRunning}
              title={isRunning ? 'Đang quét kênh' : 'Quét video mới'}
              aria-label={`Quét video mới cho ${c.display_name || c.handle}`}
              data-testid={`channel-crawl-btn-${c.id}`}
              onClick={() => onRefresh([c.id])}
              className="w-8 px-0"
            >
              <RefreshCw className="h-3.5 w-3.5" />
            </Button>
            <RowActionMenu
              items={[
                {
                  label: 'Sửa',
                  icon: <Edit3 className="h-3.5 w-3.5" />,
                  onClick: () => onEdit(c),
                },
                {
                  label: 'Gỡ kênh',
                  icon: <Archive className="h-3.5 w-3.5" />,
                  danger: true,
                  onClick: () => onArchive([c.id]),
                },
              ]}
            />
          </div>
        )
      },
    },
  ]
}
