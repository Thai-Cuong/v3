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
import { ApiError } from '@/shared/api/httpClient'
import {
  useEventsList,
  useEventsSummary,
  usePruneLogs,
  type ActivityEventItem,
} from '@/api/queries/system'
import { useShellUI } from '@/apps/customer/shell/ShellUIProvider'
import { fmtInt, fmtShortDateTime } from '@/shared/format'
import type { SemanticTone } from '@/shared/types'
import {
  Button,
  ConfirmDialog,
  EmptyState,
  Input,
  PageHeader,
  Pagination,
  SectionPanel,
  Select,
  StatusText,
} from '@/shared/ui'

type LevelFilter = 'ALL' | 'SUCCESS' | 'WARNING' | 'ERROR' | 'INFO'
type DaysFilter = 'all' | '1' | '7' | '30'

const PAGE_SIZE = 20

const AREA_LABELS: Record<string, string> = {
  all: 'Tất cả mục',
  publish: 'Lịch đăng',
  download: 'Tải MP4',
  mix: 'Mix video',
  matching: 'Ghép sản phẩm',
  tiktok: 'Kênh TikTok',
  account: 'Tài khoản Shopee',
  system: 'Hệ thống',
  auth: 'Bảo mật',
}

const ACTION_STATUS_LABELS: Record<string, string> = {
  CLEANED: 'Dọn file tạm',
  CLEANUP_FAILED: 'Dọn file lỗi',
  PUBLISHED: 'Đã đăng Shopee Video',
  DRYRUN_OK: 'Chạy thử OK',
  COMPLETED: 'Hoàn tất',
  SUCCESS: 'Thành công',
  OK: 'Bình thường',
  FAILED: 'Thất bại',
  ERROR: 'Lỗi',
  WARNING: 'Cảnh báo',
  SYNCED: 'Đã đồng bộ',
  CREATED: 'Tạo mới',
  UPDATED: 'Cập nhật',
  DELETED: 'Đã xóa',
  CANCELLED: 'Đã hủy',
  PRUNED: 'Xóa nhật ký cũ',
  SCHEDULED: 'Đã lên lịch',
  RETRY_WAIT: 'Chờ thử lại',
  OUTCOME_UNKNOWN: 'Chưa rõ kết quả',
  NO_CART_BLOCKED: 'Chưa mở quyền giỏ hàng',
  SETTINGS_SAVED: 'Lưu cài đặt',
  CRAWLED: 'Quét kênh TikTok',
  CRAWL_FAILED: 'Quét kênh lỗi',
  DOWNLOADED: 'Tải video MP4',
  DOWNLOAD_FAILED: 'Tải video lỗi',
  MIXED: 'Mix video',
  MIX_FAILED: 'Mix video lỗi',
  MATCHED: 'Ghép sản phẩm',
  MATCH_BLOCKED: 'Sản phẩm bị chặn',
  COOKIE_EXPIRED: 'Cookie hết hạn',
  PROXY_ERROR: 'Lỗi Proxy / Mạng',
  IMPORTED: 'Nhập dữ liệu',
  EXPORTED: 'Xuất dữ liệu',
  DEVICE_PAIRED: 'Kết nối App máy tính',
  DEVICE_REMOVED: 'Gỡ thiết bị máy tính',
  DEVICE_LIMIT_REACHED: 'Đạt giới hạn thiết bị',
  WEBHOOK_OK: 'Gửi thông báo thành công',
  WEBHOOK_FAILED: 'Gửi thông báo thất bại',
  LOGIN: 'Đăng nhập',
  EMAIL_VERIFIED: 'Xác thực email',
  PASSWORD_CHANGED: 'Đổi mật khẩu',
  PASSWORD_RESET: 'Đặt lại mật khẩu',
  ACCOUNT_LOCKED: 'Tạm khóa đăng nhập',
  OTP_LOCKED: 'Tạm khóa mã OTP',
  REFRESH_TOKEN_REUSE: 'Cảnh báo phiên đăng nhập',
  ADMIN_UPDATED: 'Quản trị viên cập nhật',
}

function formatActionTitle(raw: string): string {
  const trimmed = (raw || '').trim()
  if (!trimmed) return 'Hoạt động hệ thống'
  return ACTION_STATUS_LABELS[trimmed.toUpperCase()] || trimmed
}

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
  const { pushToast } = useShellUI()
  const [page, setPage] = useState(1)
  const [levelFilter, setLevelFilter] = useState<LevelFilter>('ALL')
  const [areaFilter, setAreaFilter] = useState('all')
  const [daysFilter, setDaysFilter] = useState<DaysFilter>('all')
  const [search, setSearch] = useState('')
  const [expandedId, setExpandedId] = useState<number | null>(null)
  const [pruneDialogOpen, setPruneDialogOpen] = useState(false)

  const selectedDays = daysFilter === 'all' ? undefined : Number(daysFilter)
  const summaryQuery = useEventsSummary(true, selectedDays)
  const listQuery = useEventsList({
    page,
    page_size: PAGE_SIZE,
    level: levelFilter,
    area: areaFilter,
    days: selectedDays,
    search,
  })
  const pruneMut = usePruneLogs()

  const summary = summaryQuery.data
  const items = listQuery.data?.items ?? []
  const total = listQuery.data?.total ?? 0

  const levelCounts = useMemo(() => {
    const raw = summary?.level_counts ?? {}
    return {
      ALL: summary?.total ?? total,
      SUCCESS: raw.SUCCESS ?? 0,
      WARNING: raw.WARNING ?? 0,
      ERROR: raw.ERROR ?? 0,
      INFO: raw.INFO ?? 0,
    }
  }, [summary, total])

  const areaCounts = useMemo<Record<string, number>>(() => {
    const raw = summary?.area_counts ?? {}
    return {
      all: summary?.total ?? total,
      publish: raw.publish ?? 0,
      download: raw.download ?? 0,
      mix: raw.mix ?? 0,
      matching: raw.matching ?? 0,
      tiktok: raw.tiktok ?? 0,
      account: raw.account ?? 0,
      system: raw.system ?? 0,
      auth: raw.auth ?? 0,
    }
  }, [summary, total])

  const handlePruneConfirm = async () => {
    try {
      const res = await pruneMut.mutateAsync({ days: 30 })
      pushToast(
        'success',
        `Đã xóa ${fmtInt(res.deleted_count)} dòng nhật ký cũ hơn ${res.days} ngày.`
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
        subtitle="Lịch sử hoạt động và chi tiết lỗi của phần mềm."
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
            <Button variant="secondary" onClick={() => setPruneDialogOpen(true)}>
              <Trash2 className="h-3.5 w-3.5" /> Xóa nhật ký cũ
            </Button>
          </>
        }
      />

      <SectionPanel
        toolbar={
          <div className="flex w-full flex-wrap items-center gap-2 lg:flex-nowrap">
            <div className="relative min-w-[200px] flex-1">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-muted" />
              <Input
                value={search}
                onChange={(e) => {
                  setSearch(e.target.value)
                  setPage(1)
                }}
                placeholder="Tìm mã lỗi, tài khoản, Video ID..."
                className="pl-9"
              />
            </div>

            <Select
              aria-label="Lọc theo mức độ"
              value={levelFilter}
              onChange={(e) => {
                setLevelFilter(e.target.value as LevelFilter)
                setPage(1)
              }}
              className="w-40 shrink-0"
            >
              <option value="ALL">Tất cả mức độ ({levelCounts.ALL})</option>
              <option value="SUCCESS">Thành công ({levelCounts.SUCCESS})</option>
              <option value="WARNING">Cảnh báo ({levelCounts.WARNING})</option>
              <option value="ERROR">Lỗi ({levelCounts.ERROR})</option>
              <option value="INFO">Thông tin ({levelCounts.INFO})</option>
            </Select>

            <Select
              aria-label="Lọc theo khu vực"
              value={areaFilter}
              onChange={(e) => {
                setAreaFilter(e.target.value)
                setPage(1)
              }}
              className="w-48 shrink-0"
            >
              {Object.entries(AREA_LABELS).map(([k, v]) => (
                <option key={k} value={k}>
                  {v} ({fmtInt(areaCounts[k] ?? 0)})
                </option>
              ))}
            </Select>

            <Select
              aria-label="Lọc theo thời gian"
              value={daysFilter}
              onChange={(e) => {
                setDaysFilter(e.target.value as DaysFilter)
                setPage(1)
              }}
              className="w-36 shrink-0"
            >
              <option value="all">Mọi thời gian</option>
              <option value="1">24 giờ qua</option>
              <option value="7">7 ngày qua</option>
              <option value="30">30 ngày qua</option>
            </Select>

            <Button
              variant="secondary"
              disabled={
                levelFilter === 'ALL' &&
                areaFilter === 'all' &&
                daysFilter === 'all' &&
                search.trim() === ''
              }
              onClick={() => {
                setLevelFilter('ALL')
                setAreaFilter('all')
                setDaysFilter('all')
                setSearch('')
                setPage(1)
              }}
              className="shrink-0"
            >
              <RotateCcw className="h-3.5 w-3.5" /> Đặt lại
            </Button>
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
            detail="Thử mở rộng bộ lọc hoặc mức độ sự kiện."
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
                    className="grid w-full grid-cols-1 gap-2 px-5 py-3.5 text-left transition-colors hover:bg-surface-subtle/65 md:grid-cols-[136px_156px_1fr_124px] md:items-center md:gap-6"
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
                        <span className="font-semibold text-ink">{formatActionTitle(ev.action_status)}</span>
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
                        Chi tiết kỹ thuật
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
        title="Xóa nhật ký cũ hơn 30 ngày?"
        description="Xóa vĩnh viễn các dòng nhật ký cũ hơn 30 ngày của tài khoản bạn."
        confirmLabel="Xác nhận xóa"
        loading={pruneMut.isPending}
        onConfirm={handlePruneConfirm}
      />
    </div>
  )
}
