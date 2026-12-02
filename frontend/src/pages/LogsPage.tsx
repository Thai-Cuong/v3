import React, { useMemo, useState } from 'react'
import {
  ChevronDown,
  ChevronRight,
  RefreshCw,
  RotateCcw,
  ScrollText,
  Search,
  Trash2,
} from 'lucide-react'
import { ApiError } from '@/api/client'
import {
  useEventsList,
  useEventsSummary,
  usePruneLogs,
  type ActivityEventItem,
} from '@/api/queries/system'
import { useAuth } from '@/shared/authContext'
import { cn, fmtInt, fmtShortDateTime } from '@/shared/format'
import type { SemanticTone } from '@/shared/types'
import {
  Button,
  ConfirmDialog,
  EmptyState,
  Input,
  KpiStrip,
  PageHeader,
  Pagination,
  SectionPanel,
  StatusText,
} from '@/components/ui'

type LevelFilter = 'ALL' | 'SUCCESS' | 'WARNING' | 'ERROR' | 'INFO'

const PAGE_SIZE = 20

const AREA_OPTIONS: { value: string; label: string }[] = [
  { value: 'all', label: 'Tất cả khu vực' },
  { value: 'publish', label: 'Đăng & Lịch' },
  { value: 'download', label: 'Tải MP4' },
  { value: 'mix', label: 'Video Mix Studio' },
  { value: 'matching', label: 'Ghép sản phẩm' },
  { value: 'tiktok', label: 'Kênh TikTok' },
  { value: 'account', label: 'Tài khoản Shopee' },
  { value: 'system', label: 'Hệ thống' },
]

const AREA_LABELS: Record<string, string> = Object.fromEntries(
  AREA_OPTIONS.map((o) => [o.value, o.label])
)

const LEVEL_OPTIONS: { value: LevelFilter; label: string }[] = [
  { value: 'ALL', label: 'Tất cả mức độ' },
  { value: 'SUCCESS', label: 'Thành công' },
  { value: 'INFO', label: 'Thông tin' },
  { value: 'WARNING', label: 'Cảnh báo' },
  { value: 'ERROR', label: 'Lỗi' },
]

function levelMeta(level: string): { label: string; tone: SemanticTone } {
  switch (String(level || '').toUpperCase()) {
    case 'SUCCESS':
      return { label: 'Thành công', tone: 'success' }
    case 'WARNING':
      return { label: 'Cảnh báo', tone: 'warning' }
    case 'ERROR':
      return { label: 'Lỗi', tone: 'danger' }
    default:
      return { label: 'Thông tin', tone: 'info' }
  }
}

function formatDetailPayload(ev: ActivityEventItem): string {
  return JSON.stringify(
    {
      id: ev.id,
      level: ev.level,
      area: ev.area,
      action_status: ev.action_status,
      account_name: ev.account_name || undefined,
      video_id: ev.video_id || undefined,
      job_id: ev.job_id || undefined,
      response_code: ev.response_code ?? undefined,
      message: ev.message,
      created_at: ev.created_at,
    },
    null,
    2
  )
}

export default function LogsPage() {
  const { pushToast } = useAuth()
  const [page, setPage] = useState(1)
  const [levelFilter, setLevelFilter] = useState<LevelFilter>('ALL')
  const [areaFilter, setAreaFilter] = useState('all')
  const [search, setSearch] = useState('')
  const [expandedId, setExpandedId] = useState<number | null>(null)
  const [pruneDialogOpen, setPruneDialogOpen] = useState(false)

  const summaryQuery = useEventsSummary()
  const listQuery = useEventsList({
    page,
    page_size: PAGE_SIZE,
    level: levelFilter,
    area: areaFilter,
    search,
  })
  const pruneMut = usePruneLogs()

  const summary = summaryQuery.data
  const items = listQuery.data?.items ?? []
  const total = listQuery.data?.total ?? 0
  const activeTasks = summary?.active_tasks

  const levelCounts = useMemo(() => {
    const raw = summary?.level_counts ?? {}
    return {
      ALL: summary?.total ?? total,
      SUCCESS: raw.SUCCESS ?? 0,
      INFO: raw.INFO ?? 0,
      WARNING: raw.WARNING ?? 0,
      ERROR: raw.ERROR ?? 0,
    }
  }, [summary, total])

  const areaCounts = summary?.area_counts ?? {}

  const handlePruneConfirm = async () => {
    try {
      const res = await pruneMut.mutateAsync({ days: 30 })
      pushToast(
        'success',
        `Đã dọn ${fmtInt(res.deleted_count)} dòng nhật ký cũ hơn ${res.days} ngày.`
      )
      setPruneDialogOpen(false)
    } catch (err) {
      pushToast('error', err instanceof ApiError ? err.message : String(err))
    }
  }

  return (
    <div className="flex flex-col gap-5 pb-10">
      <PageHeader
        title="Nhật ký"
        count={total}
        subtitle="Tra cứu lịch sử vận hành, tác vụ nền đang chạy và chi tiết kỹ thuật khi phát sinh lỗi."
        actions={
          <>
            <Button
              variant="secondary"
              loading={listQuery.isFetching || summaryQuery.isFetching}
              onClick={() => {
                void summaryQuery.refetch()
                void listQuery.refetch()
              }}
            >
              <RefreshCw className="h-3.5 w-3.5" /> Làm mới
            </Button>
            <Button variant="danger" onClick={() => setPruneDialogOpen(true)}>
              <Trash2 className="h-3.5 w-3.5" /> Dọn nhật ký cũ
            </Button>
          </>
        }
      />

      {/* Active Background Tasks Strip */}
      <KpiStrip
        cols={4}
        items={[
          {
            label: 'Đang tải MP4',
            value: fmtInt(activeTasks?.downloads_active ?? 0),
            sub: 'Tác vụ tải video trên PC',
            tone: (activeTasks?.downloads_active ?? 0) > 0 ? 'info' : 'neutral',
          },
          {
            label: 'Đang xử lý Mix',
            value: fmtInt(activeTasks?.mix_active ?? 0),
            sub: 'Xử lý Mix video trên máy tính',
            tone: (activeTasks?.mix_active ?? 0) > 0 ? 'info' : 'neutral',
          },
          {
            label: 'Đang đăng bài',
            value: fmtInt(activeTasks?.publish_running ?? 0),
            sub: 'Tác vụ gửi lên Shopee Video',
            tone: (activeTasks?.publish_running ?? 0) > 0 ? 'warning' : 'neutral',
          },
          {
            label: 'Đang hẹn giờ đăng',
            value: fmtInt(activeTasks?.publish_scheduled ?? 0),
            sub: `Tổng ${fmtInt(summary?.total ?? total)} dòng nhật ký`,
            tone: 'success',
          },
        ]}
      />

      <SectionPanel
        toolbar={
          <div className="flex w-full flex-col gap-3">
            <div className="flex w-full flex-wrap items-center gap-2 lg:flex-nowrap">
              <div className="relative min-w-[220px] flex-1">
                <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-muted" />
                <Input
                  value={search}
                  onChange={(e) => {
                    setSearch(e.target.value)
                    setPage(1)
                  }}
                  placeholder="Tìm kiếm tiếng Việt không dấu, mã lỗi, tài khoản, Video ID..."
                  className="pl-9"
                />
              </div>

              <Button
                variant="secondary"
                disabled={levelFilter === 'ALL' && areaFilter === 'all' && search.trim() === ''}
                onClick={() => {
                  setLevelFilter('ALL')
                  setAreaFilter('all')
                  setSearch('')
                  setPage(1)
                }}
              >
                <RotateCcw className="h-3.5 w-3.5" /> Đặt lại
              </Button>
            </div>

            {/* Level Filter Chips */}
            <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Lọc theo mức độ">
              {LEVEL_OPTIONS.map((opt) => {
                const active = levelFilter === opt.value
                const cnt = levelCounts[opt.value] ?? 0
                return (
                  <button
                    key={opt.value}
                    type="button"
                    onClick={() => {
                      setLevelFilter(opt.value)
                      setPage(1)
                    }}
                    className={cn(
                      'inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[12px] font-medium transition-colors',
                      active
                        ? 'border-brand bg-brand-soft text-brand'
                        : 'border-line bg-surface text-ink-secondary hover:border-line-strong'
                    )}
                  >
                    <span>{opt.label}</span>
                    <span className="font-mono text-[11px] opacity-80">{cnt}</span>
                  </button>
                )
              })}
            </div>

            {/* Area Filter Chips */}
            <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Lọc theo khu vực">
              {AREA_OPTIONS.map((opt) => {
                const active = areaFilter === opt.value
                const cnt = opt.value === 'all' ? summary?.total : areaCounts[opt.value]
                return (
                  <button
                    key={opt.value}
                    type="button"
                    onClick={() => {
                      setAreaFilter(opt.value)
                      setPage(1)
                    }}
                    className={cn(
                      'inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[12px] font-medium transition-colors',
                      active
                        ? 'border-brand bg-brand-soft text-brand'
                        : 'border-line bg-surface text-ink-secondary hover:border-line-strong'
                    )}
                  >
                    <span>{opt.label}</span>
                    {cnt !== undefined && (
                      <span className="font-mono text-[11px] opacity-75">({cnt})</span>
                    )}
                  </button>
                )
              })}
            </div>
          </div>
        }
        footer={
          total > PAGE_SIZE ? (
            <Pagination
              page={page}
              totalPages={Math.max(1, Math.ceil(total / PAGE_SIZE))}
              totalItems={total}
              itemLabel="dòng nhật ký"
              onPageChange={setPage}
            />
          ) : undefined
        }
      >
        {items.length === 0 ? (
          <EmptyState
            icon={<ScrollText className="h-5 w-5" />}
            title="Không có dòng nhật ký phù hợp"
            detail="Thử mở rộng bộ lọc khu vực, mức độ hoặc từ khóa tìm kiếm."
          />
        ) : (
          <div className="divide-y divide-line-subtle">
            {items.map((ev) => {
              const meta = levelMeta(ev.level)
              const expanded = expandedId === ev.id
              return (
                <div key={ev.id} className="bg-surface">
                  <button
                    type="button"
                    onClick={() => setExpandedId(expanded ? null : ev.id)}
                    className="grid w-full grid-cols-1 gap-2 px-5 py-3.5 text-left transition-colors hover:bg-surface-subtle/65 md:grid-cols-[136px_150px_1fr_124px] md:items-center md:gap-5"
                  >
                    <div className="flex items-center gap-2">
                      {expanded ? (
                        <ChevronDown className="h-3.5 w-3.5 shrink-0 text-ink-muted" />
                      ) : (
                        <ChevronRight className="h-3.5 w-3.5 shrink-0 text-ink-muted" />
                      )}
                      <StatusText tone={meta.tone}>{meta.label}</StatusText>
                    </div>

                    <div className="text-[12.5px] font-medium text-ink-secondary">
                      {AREA_LABELS[ev.area] || ev.area}
                    </div>

                    <div className="min-w-0">
                      <div className="flex flex-wrap items-baseline gap-x-2 text-[13px]">
                        <span className="font-semibold text-ink">{ev.action_status}</span>
                        {ev.account_name && (
                          <span className="text-[12px] text-ink-muted">· {ev.account_name}</span>
                        )}
                        {ev.video_id && (
                          <span className="font-mono text-[11.5px] text-ink-muted">
                            #{ev.video_id}
                          </span>
                        )}
                      </div>
                      <div className="mt-0.5 text-[12.5px] text-ink-muted">{ev.message}</div>
                    </div>

                    <div className="font-mono text-[12px] text-ink-muted tabular-nums md:text-right">
                      {fmtShortDateTime(ev.created_at)}
                    </div>
                  </button>

                  {expanded && (
                    <div className="border-t border-line-subtle bg-surface-subtle/60 px-5 py-3 pl-11">
                      <div className="text-[11.5px] font-medium text-ink-muted">
                        Chi tiết kỹ thuật (JSON)
                      </div>
                      <pre className="mt-1 overflow-x-auto whitespace-pre-wrap break-words font-mono text-[12px] text-ink-secondary">
                        {formatDetailPayload(ev)}
                      </pre>
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        )}
      </SectionPanel>

      <ConfirmDialog
        open={pruneDialogOpen}
        onOpenChange={setPruneDialogOpen}
        title="Dọn nhật ký cũ hơn 30 ngày?"
        description="Hành động này sẽ xóa vĩnh viễn các dòng nhật ký hoạt động cũ hơn 30 ngày của tài khoản bạn."
        confirmLabel="Xác nhận dọn"
        loading={pruneMut.isPending}
        onConfirm={handlePruneConfirm}
      />
    </div>
  )
}
