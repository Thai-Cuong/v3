import { ApiError } from '@/shared/api/httpClient'
import type { PublishJobResponse, PublishJobStatus } from '@/api/queries/publishing'
import { PUBLISH_JOB_STATUS_META } from '@/shared/constants/status'
import type { SemanticTone } from '@/shared/types'
import { safeExternalHttpUrl } from '@/shared/url'

export type PubTab = 'jobs' | 'campaigns' | 'calendar' | 'sheets'

export type JobStatusFilter =
  | 'ALL'
  | 'PENDING'
  | 'PUBLISHED'
  | 'DRYRUN_OK'
  | 'FAILED'
  | 'OUTCOME_UNKNOWN'

export const PENDING_STATUSES = new Set([
  'QUEUED',
  'SCHEDULED',
  'PREPARING_MIX',
  'READY',
  'RUNNING',
  'RETRY_WAIT',
])

const VN_DATE_FMT = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Ho_Chi_Minh',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
})

export function vnYmd(dateObj: Date): string {
  return VN_DATE_FMT.format(dateObj)
}

export function next7VnDays(): { ymd: string; label: string; sub: string; isToday: boolean }[] {
  const now = new Date()
  const todayStr = vnYmd(now)
  const weekdays = ['CN', 'T2', 'T3', 'T4', 'T5', 'T6', 'T7']
  return Array.from({ length: 7 }).map((_, i) => {
    const d = new Date(now.getTime() + i * 86_400_000)
    const ymd = vnYmd(d)
    const parts = ymd.split('-')
    const sub = parts.length === 3 ? `${parts[2]}/${parts[1]}` : ymd
    const vnWeekdayIdx = new Date(`${ymd}T12:00:00+07:00`).getDay()
    return {
      ymd,
      label: i === 0 ? 'Hôm nay' : i === 1 ? 'Ngày mai' : weekdays[vnWeekdayIdx] || ymd,
      sub,
      isToday: ymd === todayStr,
    }
  })
}

export function formatApiErrorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 429 || err.code === 'PUBLISH_QUOTA_EXCEEDED') {
      return `Tài khoản đã hết lượt đăng trong ngày: ${err.message}`
    }
    if (err.code === 'PLAN_EXPIRED') {
      return `Gói dịch vụ đã hết hạn: ${err.message}`
    }
    return err.message
  }
  if (err instanceof Error) return err.message
  return String(err)
}

export function buildIsoForVnDateAndTime(
  targetYmd: string,
  sourceScheduledAt?: string | null
): string {
  let hhmm = '09:00'
  if (sourceScheduledAt) {
    const dt = new Date(sourceScheduledAt)
    if (!Number.isNaN(dt.getTime())) {
      hhmm = dt.toLocaleTimeString('en-GB', {
        timeZone: 'Asia/Ho_Chi_Minh',
        hour: '2-digit',
        minute: '2-digit',
        hour12: false,
      })
    }
  }
  return new Date(`${targetYmd}T${hhmm}:00+07:00`).toISOString()
}

export function publishStatusMeta(
  status: PublishJobStatus | string
): { label: string; tone: SemanticTone } {
  const key = String(status || '').toUpperCase()
  return PUBLISH_JOB_STATUS_META[key] ?? { label: 'Chờ đăng', tone: 'warning' }
}

const PUBLISH_STEP_LABELS: Record<string, string> = {
  plan_check: 'Kiểm tra gói dịch vụ',
  account_check: 'Kiểm tra tài khoản',
  no_cart_policy_check: 'Kiểm tra quyền giỏ hàng',
  local_asset_check: 'Kiểm tra file MP4',
  claimed: 'Đã nhận lệnh',
  preflight: 'Kiểm tra điều kiện',
  preflight_passed: 'Đạt điều kiện đăng',
  mix_started: 'Đang Mix video',
  mix_completed: 'Đã Mix xong',
  '01_text_precheck': 'Kiểm tra mô tả',
  '02_content_check': 'Kiểm tra nội dung',
  '03_post_precheck': 'Kiểm tra điều kiện đăng',
  '04_upload_cdn': 'Tải video lên Shopee',
  '05_publish': 'Đăng video',
  dry_run_payload_built: 'Sẵn sàng đăng',
  dry_run_ok: 'Chạy thử OK',
  published: 'Đã đăng thành công',
  failed: 'Đăng lỗi',
  outcome_unknown: 'Chưa rõ kết quả',
  cancelled: 'Đã hủy',
  rescheduled: 'Đã đổi lịch',
  reconciled_published: 'Đã xác nhận đã đăng',
  reconciled_failed: 'Đã đánh dấu chưa đăng',
}

export function formatPublishStepLabel(step?: string | null): string {
  const raw = String(step || '').trim()
  if (!raw) return ''
  return PUBLISH_STEP_LABELS[raw.toLowerCase()] ?? raw
}

export function fmtTargetDate(dateStr?: string | null): string {
  const raw = String(dateStr || '').trim()
  const m = raw.match(/^(\d{4})-(\d{2})-(\d{2})$/)
  if (m) return `${m[3]}/${m[2]}/${m[1]}`
  return raw
}

export function resolvePublishedPostUrl(job: PublishJobResponse): string {
  const safeUrl = safeExternalHttpUrl(job.published_post_url)
  if (safeUrl) return safeUrl
  if (job.status === 'PUBLISHED' && job.published_post_id) {
    return `https://sv.shopee.vn/share-video?pid=${encodeURIComponent(job.published_post_id)}`
  }
  return ''
}

export function formatErrorCodeHint(errorCode?: string): string {
  switch (String(errorCode || '').toUpperCase()) {
    case 'PLAN_EXPIRED':
      return 'Gói dịch vụ đã hết hạn. Vui lòng gia hạn gói trước khi tiếp tục đăng bài.'
    case 'NO_CART_BLOCKED':
      return 'Tài khoản chưa có quyền giỏ hàng và đang đặt Không đăng.'
    case 'PUBLISH_QUOTA_EXCEEDED':
      return 'Tài khoản đã hết lượt đăng trong ngày.'
    case 'COOKIE_EXPIRED':
    case 'SESSION_EXPIRED':
      return 'Cookie Shopee đã hết hạn hoặc thiếu SPC_ST. Cập nhật lại Cookie trong Tài khoản Shopee.'
    case 'DESKTOP_OFFLINE':
      return 'App máy tính đang mất kết nối, không thể đọc file video.'
    default:
      return ''
  }
}
