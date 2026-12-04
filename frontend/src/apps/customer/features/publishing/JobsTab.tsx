import React, { useMemo } from 'react'
import {
  CalendarClock,
  CheckCircle2,
  Clock,
  Play,
  RotateCcw,
  Search,
  Send,
  ShieldAlert,
  ShieldCheck,
  Trash2,
} from 'lucide-react'
import type {
  PublishJobResponse,
  PublishingAccountSummary,
  PublishingReadyVideo,
} from '@/api/queries/publishing'
import { cleanDisplayText, fmtShortDateTime } from '@/shared/format'
import type { VideoPreviewRequest } from '@/shared/types'
import {
  Button,
  DataTable,
  Input,
  MediaThumb,
  RowActionMenu,
  SectionPanel,
  Select,
  StatusText,
  type ColumnSpec,
} from '@/shared/ui'
import { publishStatusMeta, type JobStatusFilter } from './publishingHelpers'

export interface JobsTabProps {
  jobs: PublishJobResponse[]
  loading: boolean
  accounts: PublishingAccountSummary[]
  readyVideoById: Map<string, PublishingReadyVideo>
  counts: {
    all: number
    pending: number
    published: number
    dryrun: number
    failed: number
    unknown: number
  }
  search: string
  onSearchChange: (v: string) => void
  statusFilter: JobStatusFilter
  onStatusFilterChange: (v: JobStatusFilter) => void
  accountFilter: string
  onAccountFilterChange: (v: string) => void
  onResetFilters: () => void
  executePending: boolean
  onRowClick: (job: PublishJobResponse) => void
  onPreviewVideo: (payload: VideoPreviewRequest) => void
  onExecuteJob: (job: PublishJobResponse, dryRun: boolean) => void
  onOpenReschedule: (job: PublishJobResponse) => void
  onOpenOutcomeReview: (job: PublishJobResponse) => void
  onRequestDeleteJob: (job: PublishJobResponse) => void
}

export function JobsTab({
  jobs,
  loading,
  accounts,
  readyVideoById,
  counts,
  search,
  onSearchChange,
  statusFilter,
  onStatusFilterChange,
  accountFilter,
  onAccountFilterChange,
  onResetFilters,
  executePending,
  onRowClick,
  onPreviewVideo,
  onExecuteJob,
  onOpenReschedule,
  onOpenOutcomeReview,
  onRequestDeleteJob,
}: JobsTabProps) {
  const jobColumns = useMemo<ColumnSpec<PublishJobResponse>[]>(
    () => [
      {
        id: 'video',
        header: 'Video đăng',
        width: '26%',
        cell: (j) => {
          const readyVid = j.video_id ? readyVideoById.get(j.video_id) : undefined
          const thumbSrc = readyVid?.cover_url || j.products?.[0]?.image_url || ''
          return (
            <div className="flex min-w-0 items-center gap-3">
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation()
                  onPreviewVideo({
                    videoId: j.video_id || j.id.slice(0, 8),
                    caption: j.caption || '',
                    handle: readyVid?.channel_handle || 'shopee',
                    thumbnailUrl: thumbSrc,
                    durationSeconds: readyVid?.duration_sec || 0,
                    productTitle: j.products?.[0]?.title,
                    localAssetId: j.local_asset_id || undefined,
                  })
                }}
                className="group relative h-14 w-10 shrink-0 overflow-hidden rounded-md border border-line bg-slate-900"
                title="Xem trước video"
              >
                <MediaThumb src={thumbSrc} alt={j.video_id || j.id} className="h-full w-full" />
                <span className="absolute inset-0 flex items-center justify-center bg-black/35 opacity-0 transition-opacity group-hover:opacity-100">
                  <Play className="h-3.5 w-3.5 text-white" />
                </span>
              </button>
              <div className="min-w-0" title={`ID: ${j.video_id || j.id}`}>
                <div className="line-clamp-2 text-[13px] font-semibold text-ink">
                  {cleanDisplayText(j.caption) || `Video #${j.video_id || j.id.slice(0, 8)}`}
                </div>
                <div className="mt-0.5 truncate font-mono text-[11.5px] text-ink-muted">
                  #{j.video_id || j.local_asset_id || j.id.slice(0, 8)}
                </div>
              </div>
            </div>
          )
        },
      },
      {
        id: 'account',
        header: 'Tài khoản & Giỏ',
        width: '21%',
        sortValue: (j) => j.account_name || '',
        cell: (j) => {
          const prods = j.products ?? []
          const firstProd = prods[0]
          const extra = prods.length > 1 ? prods.length - 1 : 0
          return (
            <div className="min-w-0">
              <div className="truncate font-semibold text-ink">{j.account_name || '—'}</div>
              <div className="flex items-center gap-1.5 text-[11.5px] text-ink-muted">
                <span className="truncate" title={cleanDisplayText(firstProd?.title) || undefined}>
                  {firstProd ? cleanDisplayText(firstProd.title) || `SP #${firstProd.item_id}` : 'Không gắn giỏ'}
                </span>
                {extra > 0 && (
                  <span className="shrink-0 font-mono text-[11px] font-semibold text-brand">
                    +{extra} SP
                  </span>
                )}
              </div>
            </div>
          )
        },
      },
      {
        id: 'schedule',
        header: 'Giờ đăng',
        width: '14%',
        sortValue: (j) => (j.scheduled_at ? new Date(j.scheduled_at).getTime() : 0),
        cell: (j) => (
          <div className="font-mono text-[12px] tabular-nums">
            <div className="font-semibold text-ink">
              {j.scheduled_at ? fmtShortDateTime(j.scheduled_at) : 'Đăng ngay'}
            </div>
            {j.published_post_id ? (
              <div className="truncate text-[11px] text-emerald-700">#{j.published_post_id}</div>
            ) : (
              <div className="text-[11px] text-ink-muted">{j.target_date}</div>
            )}
          </div>
        ),
      },
      {
        id: 'status',
        header: 'Trạng thái',
        width: '26%',
        sortValue: (j) => j.status,
        cell: (j) => {
          const meta = publishStatusMeta(j.status)
          return (
            <div className="min-w-0">
              <StatusText tone={meta.tone}>{meta.label}</StatusText>
              {j.error_message && (
                <div
                  className="mt-0.5 line-clamp-2 text-[11.5px] text-red-700"
                  title={j.error_message}
                >
                  {j.error_message}
                </div>
              )}
              {j.status === 'OUTCOME_UNKNOWN' && (
                <div className="mt-1.5" onClick={(e) => e.stopPropagation()}>
                  <Button
                    size="sm"
                    variant="primary"
                    onClick={() => onOpenOutcomeReview(j)}
                  >
                    <ShieldAlert className="h-3 w-3" /> Xác nhận kết quả
                  </Button>
                </div>
              )}
            </div>
          )
        },
      },
      {
        id: 'actions',
        header: 'Thao tác',
        align: 'center',
        width: '144px',
        cell: (j) => {
          const canExec = !['PUBLISHED', 'RUNNING', 'OUTCOME_UNKNOWN', 'CANCELLED'].includes(
            j.status
          )
          const canResched = [
            'QUEUED',
            'SCHEDULED',
            'READY',
            'DRYRUN_OK',
            'RETRY_WAIT',
            'FAILED',
          ].includes(j.status)

          return (
            <div
              className="flex items-center justify-end gap-1"
              onClick={(e) => e.stopPropagation()}
            >
              {j.status === 'PUBLISHED' ? (
                <Button size="sm" variant="ghost" disabled className="min-w-[96px]">
                  <CheckCircle2 className="h-3.5 w-3.5" /> Đã đăng
                </Button>
              ) : j.status === 'OUTCOME_UNKNOWN' ? (
                <Button
                  size="sm"
                  variant="ghost"
                  className="min-w-[96px]"
                  onClick={() => onOpenOutcomeReview(j)}
                >
                  <ShieldAlert className="h-3.5 w-3.5" /> Xác nhận kết quả
                </Button>
              ) : (
                <Button
                  size="sm"
                  variant="ghost"
                  className="min-w-[96px]"
                  disabled={!canExec || executePending}
                  onClick={() => onExecuteJob(j, false)}
                >
                  <Send className="h-3.5 w-3.5" /> Đăng ngay
                </Button>
              )}

              <RowActionMenu
                items={[
                  {
                    label: 'Chạy thử',
                    icon: <ShieldCheck className="h-3.5 w-3.5" />,
                    disabled: !canExec || executePending,
                    onClick: () => onExecuteJob(j, true),
                  },
                  {
                    label: 'Sửa lịch & mô tả',
                    icon: <Clock className="h-3.5 w-3.5" />,
                    disabled: !canResched,
                    onClick: () => onOpenReschedule(j),
                  },
                  ...(j.status === 'OUTCOME_UNKNOWN'
                    ? [
                        {
                          label: 'Xác nhận kết quả',
                          icon: <ShieldAlert className="h-3.5 w-3.5" />,
                          onClick: () => onOpenOutcomeReview(j),
                        },
                      ]
                    : []),
                  {
                    label: 'Xóa bài đăng',
                    icon: <Trash2 className="h-3.5 w-3.5" />,
                    danger: true,
                    onClick: () => onRequestDeleteJob(j),
                  },
                ]}
              />
            </div>
          )
        },
      },
    ],
    [
      executePending,
      onExecuteJob,
      onOpenOutcomeReview,
      onOpenReschedule,
      onPreviewVideo,
      onRequestDeleteJob,
      readyVideoById,
    ]
  )

  return (
    <SectionPanel
      toolbar={
        <div className="flex w-full flex-wrap items-center gap-2 lg:flex-nowrap">
          <div className="relative min-w-[200px] flex-1">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-muted" />
            <Input
              value={search}
              onChange={(e) => onSearchChange(e.target.value)}
              placeholder="Tìm tài khoản, mô tả, Video ID..."
              className="pl-9"
            />
          </div>

          <Select
            aria-label="Lọc theo trạng thái bài đăng"
            value={statusFilter}
            onChange={(e) => onStatusFilterChange(e.target.value as JobStatusFilter)}
            className="w-40 shrink-0"
          >
            <option value="ALL">Tất cả ({counts.all})</option>
            <option value="PENDING">Chờ đăng ({counts.pending})</option>
            <option value="PUBLISHED">Đã đăng ({counts.published})</option>
            <option value="DRYRUN_OK">Chạy thử OK ({counts.dryrun})</option>
            <option value="OUTCOME_UNKNOWN">Chưa rõ kết quả ({counts.unknown})</option>
            <option value="FAILED">Lỗi ({counts.failed})</option>
          </Select>

          <Select
            aria-label="Lọc theo tài khoản Shopee"
            value={accountFilter}
            onChange={(e) => onAccountFilterChange(e.target.value)}
            className="w-48 shrink-0"
          >
            <option value="ALL">Tài khoản ({accounts.length})</option>
            {accounts.map((acc) => (
              <option key={acc.id} value={acc.id}>
                {acc.name}
              </option>
            ))}
          </Select>

          <Button
            variant="secondary"
            disabled={statusFilter === 'ALL' && accountFilter === 'ALL' && search.trim() === ''}
            onClick={onResetFilters}
            className="shrink-0"
          >
            <RotateCcw className="h-3.5 w-3.5" /> Đặt lại
          </Button>
        </div>
      }
    >
      <DataTable
        columns={jobColumns}
        data={jobs}
        getRowId={(j) => j.id}
        loading={loading}
        minWidth="760px"
        onRowClick={onRowClick}
        emptyIcon={<CalendarClock className="h-5 w-5" />}
        emptyTitle="Chưa có bài đăng nào"
        emptyDetail="Bấm Tạo bài đăng hoặc thiết lập Lịch tự động để bắt đầu."
      />
    </SectionPanel>
  )
}
