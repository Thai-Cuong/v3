import type { SemanticTone } from '@/shared/types'

export interface StatusMeta {
  label: string
  tone: SemanticTone
}

export const ACCOUNT_COOKIE_STATUS_META: Record<string, StatusMeta> = {
  LIVE: { label: 'Hoạt động', tone: 'success' },
  EXPIRED: { label: 'Hết hạn', tone: 'danger' },
  INVALID: { label: 'Cookie lỗi', tone: 'danger' },
  UNKNOWN: { label: 'Chưa kiểm tra', tone: 'neutral' },
}

export const DOWNLOAD_STATUS_META: Record<string, StatusMeta> = {
  REMOTE: { label: 'Chưa tải', tone: 'neutral' },
  QUEUED: { label: 'Đang chờ tải', tone: 'warning' },
  DOWNLOADING: { label: 'Đang tải', tone: 'info' },
  DOWNLOADED: { label: 'Đã tải', tone: 'success' },
  FAILED: { label: 'Lỗi tải', tone: 'danger' },
}

export const PUBLISH_JOB_STATUS_META: Record<string, StatusMeta> = {
  SCHEDULED: { label: 'Đã lên lịch', tone: 'info' },
  QUEUED: { label: 'Đang chờ', tone: 'info' },
  MIXING: { label: 'Đang Mix', tone: 'info' },
  UPLOADING: { label: 'Đang tải lên', tone: 'info' },
  PUBLISHING: { label: 'Đang đăng', tone: 'info' },
  RETRY_WAIT: { label: 'Chờ thử lại', tone: 'warning' },
  PUBLISHED: { label: 'Đã đăng', tone: 'success' },
  DRYRUN_OK: { label: 'Chạy thử OK', tone: 'success' },
  OUTCOME_UNKNOWN: { label: 'Cần kiểm tra', tone: 'warning' },
  FAILED: { label: 'Thất bại', tone: 'danger' },
  CANCELLED: { label: 'Đã hủy', tone: 'neutral' },
}

export const MATCH_ROW_STATUS_META: Record<string, StatusMeta> = {
  CONFIRMED: { label: 'Đã ghép', tone: 'success' },
  REVIEW: { label: 'Chờ duyệt', tone: 'warning' },
  UNMATCHED: { label: 'Chưa ghép', tone: 'neutral' },
}

export function getStatusMeta(
  table: Record<string, StatusMeta>,
  status: string | null | undefined,
  fallback?: string
): StatusMeta {
  const key = String(status || '').toUpperCase()
  return table[key] ?? { label: fallback || key || '—', tone: 'neutral' }
}
