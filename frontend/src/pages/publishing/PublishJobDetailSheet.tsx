import React, { useMemo } from 'react'
import {
  AlertTriangle,
  CalendarClock,
  CheckCircle2,
  Clock,
  Copy,
  ExternalLink,
  Film,
  Hash,
  Send,
  ShieldAlert,
  ShieldCheck,
  ShoppingBag,
  Trash2,
  User,
} from 'lucide-react'
import type {
  PublishJobResponse,
  PublishJobStatus,
  PublishingAccountSummary,
} from '@/api/queries/publishing'
import { SHOPEE_CAPTION_MAX_LEN } from '@/shared/caption'
import { useAuth } from '@/shared/authContext'
import { fmtShortDateTime, fmtVndFull } from '@/shared/format'
import { safeExternalHttpUrl } from '@/shared/url'
import type { SemanticTone } from '@/shared/types'
import { Button, SideSheet, StatusText } from '@/components/ui'

export function publishStatusMeta(
  status: PublishJobStatus | string
): { label: string; tone: SemanticTone } {
  switch (String(status || '').toUpperCase()) {
    case 'PUBLISHED':
      return { label: 'Đã đăng', tone: 'success' }
    case 'DRYRUN_OK':
      return { label: 'Chạy thử hợp lệ (DRYRUN_OK)', tone: 'info' }
    case 'FAILED':
      return { label: 'Thất bại', tone: 'danger' }
    case 'OUTCOME_UNKNOWN':
      return { label: 'Chưa rõ kết quả', tone: 'warning' }
    case 'RUNNING':
      return { label: 'Đang đăng', tone: 'info' }
    case 'RETRY_WAIT':
      return { label: 'Chờ thử lại', tone: 'warning' }
    case 'PREPARING_MIX':
      return { label: 'Đang chuẩn bị Mix', tone: 'info' }
    case 'READY':
      return { label: 'Sẵn sàng', tone: 'info' }
    case 'CANCELLED':
      return { label: 'Đã hủy', tone: 'neutral' }
    case 'QUEUED':
      return { label: 'Đang chờ', tone: 'neutral' }
    case 'SCHEDULED':
    default:
      return { label: 'Hẹn giờ', tone: 'warning' }
  }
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
      return 'Tài khoản Shopee chưa có quyền gắn giỏ hàng và chính sách đang đặt là Chặn đăng.'
    case 'PUBLISH_QUOTA_EXCEEDED':
      return 'Tài khoản đã đạt giới hạn đăng bài trong ngày mục tiêu (Day-D quota).'
    case 'COOKIE_EXPIRED':
    case 'SESSION_EXPIRED':
      return 'Cookie phiên Shopee đã hết hạn hoặc thiếu SPC_ST. Cập nhật lại Cookie trong Tài khoản Shopee.'
    case 'DESKTOP_OFFLINE':
      return 'Ứng dụng máy tính ShopeeVideo.exe đang ngoại tuyến, không thể đọc tệp video cục bộ.'
    default:
      return ''
  }
}

export interface PublishJobDetailSheetProps {
  job: PublishJobResponse | null
  account: PublishingAccountSummary | null
  busy: boolean
  lastDryRunSteps?: string[]
  onClose: () => void
  onExecute: (job: PublishJobResponse, dryRun: boolean) => void
  onOpenReschedule: (job: PublishJobResponse) => void
  onOpenOutcomeReview: (job: PublishJobResponse) => void
  onRequestDelete: (job: PublishJobResponse) => void
}

export default function PublishJobDetailSheet({
  job,
  account,
  busy,
  lastDryRunSteps,
  onClose,
  onExecute,
  onOpenReschedule,
  onOpenOutcomeReview,
  onRequestDelete,
}: PublishJobDetailSheetProps) {
  const { pushToast } = useAuth()

  const parsed = useMemo(() => {
    if (!job) return null
    const rawCaption = job.caption || ''
    const hashtags = Array.from(new Set(rawCaption.match(/#[\p{L}\p{N}_]+/gu) || []))
    const description = rawCaption.replace(/#[\p{L}\p{N}_]+/gu, '').replace(/\s{2,}/g, ' ').trim()
    const products = Array.isArray(job.products) ? job.products : []
    const transitions = Array.isArray(job.transitions) ? job.transitions : []
    const postUrl = resolvePublishedPostUrl(job)
    return { description, hashtags, products, transitions, postUrl }
  }, [job])

  const copyText = (text: string, label: string) => {
    void navigator.clipboard?.writeText(text)
    pushToast('info', `Đã sao chép ${label}`)
  }

  const canReschedule =
    Boolean(job) &&
    ['QUEUED', 'SCHEDULED', 'READY', 'RETRY_WAIT', 'FAILED'].includes(job?.status ?? '')
  const canExecute =
    Boolean(job) &&
    !['PUBLISHED', 'RUNNING', 'OUTCOME_UNKNOWN', 'CANCELLED'].includes(job?.status ?? '')

  return (
    <SideSheet
      open={Boolean(job)}
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      title={job ? `Chi tiết bài đăng #${job.video_id || job.id.slice(0, 8)}` : ''}
      subtitle={
        job
          ? `${job.account_name || account?.name || 'Tài khoản Shopee'} · ${
              job.status === 'PUBLISHED' && job.executed_at
                ? `Đã đăng lúc ${fmtShortDateTime(job.executed_at)}`
                : job.scheduled_at
                  ? `Giờ hẹn ${fmtShortDateTime(job.scheduled_at)}`
                  : `Ngày mục tiêu ${job.target_date}`
            }`
          : ''
      }
      width="lg"
      footer={
        job && parsed ? (
          <div className="flex w-full flex-wrap items-center justify-between gap-2">
            <Button
              variant="danger"
              size="sm"
              disabled={busy}
              onClick={() => onRequestDelete(job)}
            >
              <Trash2 className="h-3.5 w-3.5" /> Xóa / Hủy
            </Button>
            <div className="flex flex-wrap items-center gap-2">
              {(() => {
                const safePostUrl = job.status === 'PUBLISHED' ? safeExternalHttpUrl(parsed.postUrl) : undefined
                return safePostUrl ? (
                  <a
                    href={safePostUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex h-9 items-center justify-center gap-1.5 rounded-lg bg-brand px-3.5 text-[13px] font-medium text-white transition-colors hover:bg-brand-hover"
                  >
                    <ExternalLink className="h-3.5 w-3.5" /> Mở xem trên Shopee
                  </a>
                ) : null
              })()}

              {job.status === 'OUTCOME_UNKNOWN' && (
                <Button
                  variant="primary"
                  disabled={busy}
                  onClick={() => onOpenOutcomeReview(job)}
                >
                  <ShieldAlert className="h-3.5 w-3.5" /> Đối soát kết quả
                </Button>
              )}

              {canReschedule && (
                <Button
                  variant="secondary"
                  disabled={busy}
                  onClick={() => onOpenReschedule(job)}
                >
                  <CalendarClock className="h-3.5 w-3.5" /> Đổi lịch
                </Button>
              )}

              {canExecute && (
                <>
                  <Button
                    variant="secondary"
                    disabled={busy}
                    onClick={() => onExecute(job, true)}
                  >
                    <ShieldCheck className="h-3.5 w-3.5" /> Chạy thử (Dry-run)
                  </Button>
                  <Button
                    variant="primary"
                    loading={busy}
                    onClick={() => onExecute(job, false)}
                  >
                    <Send className="h-3.5 w-3.5" /> Đăng ngay
                  </Button>
                </>
              )}
            </div>
          </div>
        ) : null
      }
    >
      {job && parsed && (
        <div className="flex flex-col gap-5">
          {/* Status & Metadata Strip */}
          <div className="grid grid-cols-1 gap-3 rounded-xl border border-line bg-surface-subtle/50 p-4 sm:grid-cols-2">
            <div className="space-y-1.5">
              <div className="text-[11.5px] font-medium text-ink-muted">Trạng thái hiện tại</div>
              <div className="flex flex-wrap items-center gap-2">
                <StatusText tone={publishStatusMeta(job.status).tone}>
                  {publishStatusMeta(job.status).label}
                </StatusText>
                {job.checkpoint && (
                  <span className="rounded bg-surface px-1.5 py-0.5 font-mono text-[11px] text-ink-muted border border-line">
                    {job.checkpoint}
                  </span>
                )}
              </div>
              <div className="text-[12px] text-ink-muted">
                Số lần thử: <span className="font-mono text-ink">{job.attempt_count ?? 0}</span> · Ngày mục tiêu:{' '}
                <span className="font-mono text-ink">{job.target_date}</span>
              </div>
            </div>

            <div className="space-y-1.5">
              <div className="flex items-center gap-1.5 text-[11.5px] font-medium text-ink-muted">
                <User className="h-3.5 w-3.5" /> Tài khoản &amp; Nguồn video
              </div>
              <div className="text-[13px] font-semibold text-ink">
                {job.account_name || account?.name || job.account_id}
              </div>
              <div className="flex flex-wrap items-center gap-2 text-[12px] text-ink-muted">
                {job.video_id && (
                  <span className="inline-flex items-center gap-1 font-mono">
                    <Film className="h-3 w-3" /> Video #{job.video_id}
                  </span>
                )}
                {job.local_asset_id && (
                  <span className="font-mono text-[11.5px] text-ink-secondary">
                    Asset: {job.local_asset_id}
                  </span>
                )}
              </div>
            </div>
          </div>

          {/* Error / Outcome Alert */}
          {(job.error_code || job.error_message || job.status === 'OUTCOME_UNKNOWN') && (
            <div className="rounded-xl border border-red-200 bg-red-50/70 p-4">
              <div className="flex items-start gap-2.5">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red-600" />
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-[13px] font-semibold text-red-900">
                      {job.status === 'OUTCOME_UNKNOWN'
                        ? 'Cần đối soát kết quả thủ công'
                        : 'Chi tiết lỗi thực thi'}
                    </span>
                    {job.error_code && (
                      <span className="rounded bg-red-100 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-red-800">
                        {job.error_code}
                      </span>
                    )}
                    {job.response_code != null && (
                      <span className="font-mono text-[11px] text-red-700">
                        HTTP/Code: {job.response_code}
                      </span>
                    )}
                  </div>
                  {job.error_message && (
                    <p className="text-[12.5px] text-red-800">{job.error_message}</p>
                  )}
                  {formatErrorCodeHint(job.error_code) && (
                    <p className="text-[12px] text-red-700/90">
                      Gợi ý: {formatErrorCodeHint(job.error_code)}
                    </p>
                  )}
                </div>
              </div>
            </div>
          )}

          {/* Dry-run steps report if available */}
          {lastDryRunSteps && lastDryRunSteps.length > 0 && (
            <div className="rounded-xl border border-blue-200 bg-blue-50/60 p-4">
              <div className="flex items-center gap-2 text-[13px] font-semibold text-blue-900">
                <CheckCircle2 className="h-4 w-4 text-blue-600" />
                Báo cáo Chạy thử (Dry-run)
              </div>
              <ul className="mt-2 space-y-1 text-[12.5px] text-blue-800">
                {lastDryRunSteps.map((step, idx) => (
                  <li key={idx} className="flex items-center gap-2 font-mono text-[12px]">
                    <span className="h-1.5 w-1.5 rounded-full bg-blue-500" />
                    {step}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {/* Published Post Info */}
          {job.published_post_id && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-200 bg-emerald-50/60 px-4 py-3">
              <div className="text-[12.5px] text-emerald-900">
                Mã bài đăng Shopee:{' '}
                <span className="font-mono font-semibold">{job.published_post_id}</span>
              </div>
              <Button
                size="sm"
                variant="secondary"
                onClick={() => copyText(job.published_post_id || '', 'Mã bài đăng')}
              >
                <Copy className="h-3.5 w-3.5" /> Sao chép ID
              </Button>
            </div>
          )}

          {/* Caption & Hashtags */}
          <div className="space-y-2 rounded-xl border border-line bg-surface p-4">
            <div className="flex items-center justify-between gap-2">
              <div className="text-[13px] font-semibold text-ink">Nội dung Caption</div>
              <div className="flex items-center gap-2">
                <span className="font-mono text-[11.5px] text-ink-muted">
                  {(job.caption || '').length}/{SHOPEE_CAPTION_MAX_LEN} ký tự
                </span>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => copyText(job.caption || '', 'caption')}
                >
                  <Copy className="h-3.5 w-3.5" /> Sao chép
                </Button>
              </div>
            </div>
            <p className="whitespace-pre-wrap text-[13px] leading-relaxed text-ink-secondary">
              {parsed.description || job.caption || '(Chưa có caption)'}
            </p>
            {parsed.hashtags.length > 0 && (
              <div className="flex flex-wrap gap-1.5 pt-1">
                {parsed.hashtags.map((tag) => (
                  <span
                    key={tag}
                    className="inline-flex items-center gap-1 rounded-md bg-surface-subtle px-2 py-0.5 text-[11.5px] font-medium text-brand"
                  >
                    <Hash className="h-3 w-3" />
                    {tag.replace(/^#/, '')}
                  </span>
                ))}
              </div>
            )}
          </div>

          {/* Attached Cart Products */}
          <div className="space-y-2.5 rounded-xl border border-line bg-surface p-4">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-1.5 text-[13px] font-semibold text-ink">
                <ShoppingBag className="h-4 w-4 text-brand" />
                Sản phẩm gắn giỏ hàng ({parsed.products.length}/5)
              </div>
            </div>
            {parsed.products.length === 0 ? (
              <p className="text-[12.5px] text-ink-muted">
                Bài đăng này không gắn sản phẩm giỏ hàng (đăng video thường).
              </p>
            ) : (
              <div className="divide-y divide-line-subtle">
                {parsed.products.map((prod) => (
                  <div key={`${prod.shop_id}:${prod.item_id}`} className="flex items-center gap-3 py-2.5">
                    {prod.image_url ? (
                      <img
                        src={prod.image_url}
                        alt={prod.title || prod.item_id}
                        className="h-11 w-11 shrink-0 rounded-lg border border-line object-cover"
                      />
                    ) : (
                      <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-lg border border-line bg-surface-subtle text-ink-muted">
                        <ShoppingBag className="h-4 w-4" />
                      </div>
                    )}
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-[13px] font-medium text-ink">
                        {prod.custom_name || prod.title || `SP #${prod.item_id}`}
                      </div>
                      <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[11.5px] text-ink-muted">
                        <span className="font-mono">
                          {prod.shop_id ? `${prod.shop_id}:` : ''}
                          {prod.item_id}
                        </span>
                        {prod.price_vnd ? (
                          <span className="font-mono text-ink-secondary">
                            {fmtVndFull(prod.price_vnd)}
                          </span>
                        ) : null}
                        {prod.comm_rate ? (
                          <span className="text-emerald-700">HH {prod.comm_rate}%</span>
                        ) : null}
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Transitions Audit Trail */}
          {parsed.transitions.length > 0 && (
            <div className="space-y-2 rounded-xl border border-line bg-surface p-4">
              <div className="flex items-center gap-1.5 text-[13px] font-semibold text-ink">
                <Clock className="h-4 w-4 text-ink-muted" />
                Lịch sử chuyển trạng thái ({parsed.transitions.length})
              </div>
              <div className="divide-y divide-line-subtle">
                {parsed.transitions.map((tr) => (
                  <div
                    key={tr.id}
                    className="flex flex-wrap items-center justify-between gap-2 py-2 text-[12px]"
                  >
                    <div className="min-w-0 flex-1">
                      <span className="font-mono text-ink-muted">{tr.from_status || 'INIT'}</span>
                      <span className="mx-1.5 text-ink-faint">→</span>
                      <span className="font-mono font-semibold text-ink">{tr.to_status}</span>
                      {tr.checkpoint && (
                        <span className="ml-2 rounded bg-surface-subtle px-1.5 py-0.5 font-mono text-[11px] text-ink-muted">
                          {tr.checkpoint}
                        </span>
                      )}
                      {tr.note && <div className="mt-0.5 text-ink-muted">{tr.note}</div>}
                    </div>
                    <span className="font-mono text-[11.5px] text-ink-muted">
                      {fmtShortDateTime(tr.created_at)}
                    </span>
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
