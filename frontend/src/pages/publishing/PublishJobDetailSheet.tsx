import React, { useMemo } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Copy,
  Edit3,
  ExternalLink,
  Film,
  Hash,
  Link2,
  Play,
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
  PublishingReadyVideo,
} from '@/api/queries/publishing'
import { SHOPEE_CAPTION_MAX_LEN } from '@/shared/caption'
import { useAuth } from '@/shared/authContext'
import { fmtDuration, fmtShortDateTime, fmtVndFull } from '@/shared/format'
import { safeExternalHttpUrl } from '@/shared/url'
import type { SemanticTone } from '@/shared/types'
import { Button, MediaThumb, SideSheet, StatusText } from '@/components/ui'

export function publishStatusMeta(
  status: PublishJobStatus | string
): { label: string; tone: SemanticTone } {
  switch (String(status || '').toUpperCase()) {
    case 'PUBLISHED':
      return { label: 'Đã đăng', tone: 'success' }
    case 'DRYRUN_OK':
      return { label: 'Chạy thử OK', tone: 'info' }
    case 'FAILED':
      return { label: 'Lỗi', tone: 'danger' }
    case 'OUTCOME_UNKNOWN':
      return { label: 'Chưa rõ kết quả', tone: 'warning' }
    case 'RUNNING':
      return { label: 'Đang đăng', tone: 'info' }
    case 'RETRY_WAIT':
      return { label: 'Chờ thử lại', tone: 'warning' }
    case 'PREPARING_MIX':
      return { label: 'Đang Mix', tone: 'info' }
    case 'READY':
      return { label: 'Sẵn sàng', tone: 'info' }
    case 'CANCELLED':
      return { label: 'Đã hủy', tone: 'neutral' }
    case 'QUEUED':
      return { label: 'Chờ đăng', tone: 'neutral' }
    case 'SCHEDULED':
    default:
      return { label: 'Chờ đăng', tone: 'warning' }
  }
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

function fmtTargetDate(dateStr?: string | null): string {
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

export interface PublishJobDetailSheetProps {
  job: PublishJobResponse | null
  account: PublishingAccountSummary | null
  readyVideo?: PublishingReadyVideo | null
  busy: boolean
  lastDryRunSteps?: string[]
  onClose: () => void
  onExecute: (job: PublishJobResponse, dryRun: boolean) => void
  onOpenReschedule: (job: PublishJobResponse) => void
  onOpenOutcomeReview: (job: PublishJobResponse) => void
  onRequestDelete: (job: PublishJobResponse) => void
  onPreviewVideo?: (job: PublishJobResponse) => void
}

export default function PublishJobDetailSheet({
  job,
  account,
  readyVideo,
  busy,
  lastDryRunSteps,
  onClose,
  onExecute,
  onOpenReschedule,
  onOpenOutcomeReview,
  onRequestDelete,
  onPreviewVideo,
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
    const coverUrl = readyVideo?.cover_url || products[0]?.image_url || ''
    return { description, hashtags, products, transitions, postUrl, coverUrl }
  }, [job, readyVideo])

  const copyText = (text: string, label: string) => {
    void navigator.clipboard?.writeText(text)
    pushToast('info', `Đã sao chép ${label}`)
  }

  const canReschedule =
    Boolean(job) &&
    ['QUEUED', 'SCHEDULED', 'READY', 'DRYRUN_OK', 'RETRY_WAIT', 'FAILED'].includes(
      job?.status ?? ''
    )
  const canExecute =
    Boolean(job) &&
    !['PUBLISHED', 'RUNNING', 'OUTCOME_UNKNOWN', 'CANCELLED'].includes(job?.status ?? '')

  const safePostUrl =
    job && parsed && job.status === 'PUBLISHED' ? safeExternalHttpUrl(parsed.postUrl) : undefined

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
                ? `Đăng lúc ${fmtShortDateTime(job.executed_at)}`
                : job.scheduled_at
                  ? `Giờ đăng ${fmtShortDateTime(job.scheduled_at)}`
                  : `Ngày ${fmtTargetDate(job.target_date)}`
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
              {safePostUrl ? (
                <a
                  href={safePostUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex h-9 items-center justify-center gap-1.5 rounded-lg bg-brand px-3.5 text-[13px] font-medium text-white transition-colors hover:bg-brand-hover"
                >
                  <ExternalLink className="h-3.5 w-3.5" /> Mở xem trên Shopee
                </a>
              ) : (
                <>
                  {job.status === 'OUTCOME_UNKNOWN' && (
                    <Button
                      variant="primary"
                      disabled={busy}
                      onClick={() => onOpenOutcomeReview(job)}
                    >
                      <ShieldAlert className="h-3.5 w-3.5" /> Xác nhận kết quả
                    </Button>
                  )}
                  {canExecute && (
                    <>
                      <Button
                        variant="primary"
                        loading={busy}
                        onClick={() => onExecute(job, false)}
                      >
                        <Send className="h-3.5 w-3.5" /> Đăng ngay
                      </Button>
                      <Button
                        variant="secondary"
                        disabled={busy}
                        onClick={() => onExecute(job, true)}
                      >
                        <ShieldCheck className="h-3.5 w-3.5" /> Chạy thử
                      </Button>
                    </>
                  )}
                  {canReschedule && (
                    <Button
                      variant="secondary"
                      disabled={busy}
                      onClick={() => onOpenReschedule(job)}
                    >
                      <Edit3 className="h-3.5 w-3.5" /> Sửa lịch &amp; mô tả
                    </Button>
                  )}
                </>
              )}
            </div>
          </div>
        ) : null
      }
    >
      {job && parsed && (
        <div className="flex flex-col gap-5">
          {/* Published Link Banner */}
          {job.status === 'PUBLISHED' && (
            <div className="rounded-xl border border-emerald-200 bg-emerald-50/70 p-4">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-[13px] font-semibold text-emerald-900">
                  <CheckCircle2 className="h-4 w-4 text-emerald-600" />
                  <span>Đã đăng lên Shopee Video</span>
                </div>
                {job.published_post_id && (
                  <span className="font-mono text-[11.5px] font-medium text-emerald-800">
                    #{job.published_post_id}
                  </span>
                )}
              </div>
              {safePostUrl && (
                <div className="mt-2.5 flex flex-wrap items-center gap-2 rounded-lg border border-emerald-200/80 bg-surface px-3 py-2">
                  <Link2 className="h-3.5 w-3.5 shrink-0 text-emerald-700" />
                  <a
                    href={safePostUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="min-w-0 flex-1 truncate font-mono text-[12px] font-medium text-emerald-800 underline decoration-emerald-300 underline-offset-2 hover:text-emerald-950"
                  >
                    {safePostUrl}
                  </a>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => copyText(safePostUrl, 'link bài đăng Shopee')}
                  >
                    <Copy className="h-3.5 w-3.5" /> Sao chép
                  </Button>
                  <a
                    href={safePostUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex h-7 items-center gap-1 rounded-md border border-emerald-300 bg-emerald-50 px-2.5 text-[12px] font-medium text-emerald-800 transition-colors hover:bg-emerald-100"
                  >
                    <ExternalLink className="h-3 w-3" /> Xem bài
                  </a>
                </div>
              )}
              {job.executed_at && (
                <div className="mt-2 text-[11.5px] text-emerald-800/80">
                  Đăng lúc: {fmtShortDateTime(job.executed_at)}
                </div>
              )}
            </div>
          )}

          {/* Failed / Outcome Alert Banner */}
          {(job.status === 'FAILED' ||
            job.status === 'OUTCOME_UNKNOWN' ||
            job.error_code ||
            job.error_message) && (
            <div className="rounded-xl border border-red-200 bg-red-50/75 p-4">
              <div className="flex items-center justify-between gap-2 text-[13px] font-semibold text-red-800">
                <span className="inline-flex items-center gap-1.5">
                  <AlertTriangle className="h-4 w-4 text-red-600" />
                  {job.status === 'OUTCOME_UNKNOWN'
                    ? 'Chưa rõ kết quả đăng'
                    : 'Đăng bài lỗi'}
                </span>
                {job.error_code && (
                  <span className="font-mono text-[11.5px] text-red-700">{job.error_code}</span>
                )}
              </div>
              {job.error_message && (
                <p className="mt-1.5 text-[12.5px] text-red-700">{job.error_message}</p>
              )}
              {formatErrorCodeHint(job.error_code) && (
                <p className="mt-1 text-[12px] text-red-700/90">
                  Gợi ý: {formatErrorCodeHint(job.error_code)}
                </p>
              )}
            </div>
          )}

          {/* Dry-run steps report if available */}
          {lastDryRunSteps && lastDryRunSteps.length > 0 && (
            <div className="rounded-xl border border-blue-200 bg-blue-50/60 p-4">
              <div className="flex items-center gap-2 text-[13px] font-semibold text-blue-900">
                <CheckCircle2 className="h-4 w-4 text-blue-600" />
                Báo cáo Chạy thử
              </div>
              <ul className="mt-2 space-y-1 text-[12.5px] text-blue-800">
                {lastDryRunSteps.map((step, idx) => (
                  <li key={idx} className="flex items-center gap-2 text-[12.5px]">
                    <span className="h-1.5 w-1.5 rounded-full bg-blue-500" />
                    {formatPublishStepLabel(step)}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {/* SECTION 1: VIDEO & COVER PREVIEW */}
          <div className="grid grid-cols-1 gap-4 rounded-xl border border-line bg-surface p-4 sm:grid-cols-[140px_1fr]">
            <div className="flex flex-col gap-1.5">
              <button
                type="button"
                onClick={() => onPreviewVideo?.(job)}
                className="group relative aspect-[9/16] w-full overflow-hidden rounded-lg border border-line bg-slate-900"
              >
                <MediaThumb
                  src={parsed.coverUrl}
                  alt={`Ảnh bìa #${job.video_id || job.id.slice(0, 8)}`}
                  className="h-full w-full"
                />
                <span className="absolute left-1.5 top-1.5 rounded bg-black/70 px-1.5 py-0.5 text-[10px] font-medium text-white">
                  Ảnh bìa
                </span>
                {readyVideo?.duration_sec ? (
                  <span className="absolute bottom-1.5 right-1.5 rounded bg-black/70 px-1.5 py-0.5 font-mono text-[10.5px] text-white tabular-nums">
                    {fmtDuration(readyVideo.duration_sec)}
                  </span>
                ) : null}
                <span className="absolute inset-0 flex items-center justify-center bg-black/35 opacity-0 transition-opacity group-hover:opacity-100">
                  <span className="flex h-9 w-9 items-center justify-center rounded-full bg-white/95 text-ink shadow">
                    <Play className="h-4 w-4 translate-x-0.5" />
                  </span>
                </span>
              </button>
              <span className="text-center text-[11px] text-ink-muted">
                Bấm ảnh bìa để xem video
              </span>
            </div>

            <div className="flex min-w-0 flex-col justify-between gap-3">
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="inline-flex items-center gap-1 text-[12px] font-semibold text-ink-muted">
                    <Film className="h-3.5 w-3.5" /> Thông tin video
                  </span>
                  <StatusText tone={publishStatusMeta(job.status).tone} className="text-[12px]">
                    {publishStatusMeta(job.status).label}
                  </StatusText>
                </div>
                <div className="mt-1.5 text-[13.5px] font-semibold leading-snug text-ink">
                  {readyVideo?.description || job.caption || `Video #${job.video_id || job.id.slice(0, 8)}`}
                </div>
              </div>

              <dl className="grid grid-cols-2 gap-x-4 gap-y-2 border-t border-line-subtle pt-3 text-[12px]">
                <div>
                  <dt className="text-ink-muted">Mã Video</dt>
                  <dd className="font-mono font-medium text-ink">
                    #{job.video_id || job.id.slice(0, 8)}
                  </dd>
                </div>
                <div>
                  <dt className="text-ink-muted">Kênh TikTok</dt>
                  <dd className="truncate font-medium text-ink">
                    {readyVideo?.channel_handle ? `@${readyVideo.channel_handle}` : '—'}
                  </dd>
                </div>
                <div className="col-span-2">
                  <dt className="text-ink-muted">Tiến độ</dt>
                  <dd className="truncate font-medium text-ink">
                    {job.checkpoint
                      ? `${formatPublishStepLabel(job.checkpoint)} · Đã thử ${job.attempt_count ?? 0} lần`
                      : `Đã thử ${job.attempt_count ?? 0} lần · Ngày ${fmtTargetDate(job.target_date)}`}
                  </dd>
                </div>
                <div className="col-span-2">
                  <dt className="text-ink-muted">File MP4</dt>
                  <dd
                    className="truncate font-mono text-[11.5px] text-ink-secondary"
                    title={job.local_asset_id || undefined}
                  >
                    {job.local_asset_id || readyVideo?.latest_render_asset_id || 'Chưa có'}
                  </dd>
                </div>
              </dl>
            </div>
          </div>

          {/* SECTION 2: TARGET SHOPEE ACCOUNT */}
          <div className="rounded-xl border border-line bg-surface p-4">
            <div className="flex items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1.5 text-[12.5px] font-semibold text-ink">
                <User className="h-3.5 w-3.5 text-ink-muted" /> Tài khoản đăng
              </span>
              {account && (
                <StatusText
                  tone={account.cookie_status === 'LIVE' ? 'success' : 'danger'}
                  className="text-[12px]"
                >
                  {account.cookie_status === 'LIVE' ? 'Cookie hoạt động' : 'Cookie hết hạn'}
                </StatusText>
              )}
            </div>
            <div className="mt-2.5 grid grid-cols-2 gap-3 text-[12.5px] sm:grid-cols-3">
              <div>
                <div className="text-[11.5px] text-ink-muted">Tên tài khoản</div>
                <div className="font-semibold text-ink">
                  {job.account_name || account?.name || job.account_id}
                </div>
                {account?.username && (
                  <div className="text-[11.5px] text-ink-muted">@{account.username}</div>
                )}
              </div>
              <div>
                <div className="text-[11.5px] text-ink-muted">Khi không có giỏ</div>
                <div className="font-medium text-ink">
                  {account
                    ? account.no_cart_policy === 'post_without_cart'
                      ? 'Vẫn đăng (không giỏ)'
                      : 'Không đăng'
                    : '—'}
                </div>
              </div>
              <div>
                <div className="text-[11.5px] text-ink-muted">Giờ đăng</div>
                <div className="font-mono font-semibold text-ink tabular-nums">
                  {job.scheduled_at ? fmtShortDateTime(job.scheduled_at) : 'Đăng ngay'}
                </div>
                {account && (
                  <div className="font-mono text-[11.5px] text-ink-muted tabular-nums">
                    Hôm nay: {account.published_today}/{account.daily_quota} bài
                  </div>
                )}
              </div>
            </div>
          </div>

          {/* SECTION 3: DESCRIPTION & HASHTAGS */}
          <div className="rounded-xl border border-line bg-surface p-4">
            <div className="flex items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1.5 text-[12.5px] font-semibold text-ink">
                <Hash className="h-3.5 w-3.5 text-ink-muted" /> Mô tả &amp; Hashtag
                <span className="font-mono text-[11px] font-normal text-ink-muted tabular-nums">
                  ({(job.caption || '').length}/{SHOPEE_CAPTION_MAX_LEN} ký tự)
                </span>
              </span>
              <div className="flex items-center gap-1">
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => copyText(job.caption || '', 'mô tả & hashtag')}
                >
                  <Copy className="h-3.5 w-3.5" /> Sao chép
                </Button>
                {canReschedule && (
                  <Button size="sm" variant="secondary" onClick={() => onOpenReschedule(job)}>
                    <Edit3 className="h-3.5 w-3.5" /> Chỉnh sửa
                  </Button>
                )}
              </div>
            </div>

            <div className="mt-2.5 space-y-3">
              <div>
                <div className="text-[11.5px] font-medium text-ink-muted">Nội dung mô tả</div>
                <div className="mt-1 rounded-lg border border-line-subtle bg-surface-subtle/50 px-3 py-2.5 text-[13px] leading-relaxed text-ink">
                  {parsed.description || (
                    <span className="text-ink-faint">Không có nội dung mô tả</span>
                  )}
                </div>
              </div>

              <div>
                <div className="text-[11.5px] font-medium text-ink-muted">
                  Hashtag ({parsed.hashtags.length})
                </div>
                {parsed.hashtags.length > 0 ? (
                  <div className="mt-1.5 flex flex-wrap gap-1.5">
                    {parsed.hashtags.map((tag) => (
                      <span
                        key={tag}
                        className="inline-flex items-center rounded-md border border-brand/25 bg-brand-soft/60 px-2 py-0.5 font-mono text-[12px] font-medium text-brand"
                      >
                        {tag}
                      </span>
                    ))}
                  </div>
                ) : (
                  <div className="mt-1 text-[12px] text-ink-faint">Chưa gắn hashtag nào</div>
                )}
              </div>
            </div>
          </div>

          {/* SECTION 4: LINKED SHOPEE PRODUCTS */}
          <div className="rounded-xl border border-line bg-surface p-4">
            <div className="flex items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1.5 text-[12.5px] font-semibold text-ink">
                <ShoppingBag className="h-3.5 w-3.5 text-ink-muted" />
                Sản phẩm gắn giỏ ({parsed.products.length})
              </span>
              {parsed.products.length > 0 && (
                <span className="text-[11.5px] text-ink-muted">
                  Hiển thị trong giỏ Shopee Video
                </span>
              )}
            </div>

            {parsed.products.length === 0 ? (
              <div className="mt-2.5 rounded-lg border border-dashed border-line bg-surface-subtle/40 px-3.5 py-4 text-center text-[12.5px] text-ink-muted">
                Bài này không gắn sản phẩm giỏ hàng.
              </div>
            ) : (
              <div className="mt-3 divide-y divide-line-subtle rounded-lg border border-line-subtle">
                {parsed.products.map((prod, idx) => {
                  const price = prod.price_vnd ?? 0
                  const commRate = prod.comm_rate ?? 0
                  const estComm = Math.round((price * commRate) / 100)
                  const safeProdLink = safeExternalHttpUrl(prod.offer_link)
                  return (
                    <div
                      key={`${prod.shop_id}:${prod.item_id}_${idx}`}
                      className="flex items-center gap-3 p-3"
                    >
                      <div className="relative h-14 w-14 shrink-0 overflow-hidden rounded-lg border border-line">
                        <MediaThumb
                          src={prod.image_url || ''}
                          alt={prod.title || prod.item_id}
                          className="h-full w-full"
                        />
                        <span className="absolute left-0 top-0 rounded-br bg-black/70 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-white">
                          #{idx + 1}
                        </span>
                      </div>
                      <div className="min-w-0 flex-1">
                        <div className="line-clamp-2 text-[13px] font-semibold leading-snug text-ink">
                          {prod.custom_name || prod.title || `SP #${prod.item_id}`}
                        </div>
                        <div className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-0.5 text-[11.5px] text-ink-muted">
                          {prod.shop_name && <span>{prod.shop_name}</span>}
                          {prod.item_id && (
                            <span className="font-mono text-ink-faint">ID #{prod.item_id}</span>
                          )}
                        </div>
                        <div className="mt-1 flex flex-wrap items-center gap-3 font-mono text-[12px] tabular-nums">
                          {price > 0 && (
                            <span className="font-semibold text-ink">{fmtVndFull(price)}</span>
                          )}
                          {commRate > 0 && (
                            <span className="font-semibold text-emerald-700">
                              HH {commRate}%
                              {estComm > 0 ? ` (~${fmtVndFull(estComm)})` : ''}
                            </span>
                          )}
                        </div>
                      </div>
                      {safeProdLink && (
                        <button
                          type="button"
                          title="Mở sản phẩm trên Shopee"
                          onClick={() => window.open(safeProdLink, '_blank', 'noopener,noreferrer')}
                          className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-line text-ink-muted transition-colors hover:bg-surface-subtle hover:text-brand"
                        >
                          <ExternalLink className="h-3.5 w-3.5" />
                        </button>
                      )}
                    </div>
                  )
                })}
              </div>
            )}
          </div>

          {/* Transitions Audit Trail */}
          {parsed.transitions.length > 0 && (
            <div className="rounded-xl border border-line bg-surface p-4">
              <div className="flex items-center gap-1.5 text-[12.5px] font-semibold text-ink">
                <Clock className="h-3.5 w-3.5 text-ink-muted" />
                Lịch sử trạng thái ({parsed.transitions.length})
              </div>
              <div className="mt-2 divide-y divide-line-subtle">
                {parsed.transitions.map((tr) => (
                  <div
                    key={tr.id}
                    className="flex flex-wrap items-center justify-between gap-2 py-2 text-[12px]"
                  >
                    <div className="min-w-0 flex-1">
                      <span className="text-ink-muted">
                        {tr.from_status ? publishStatusMeta(tr.from_status).label : 'Tạo mới'}
                      </span>
                      <span className="mx-1.5 text-ink-faint">→</span>
                      <span className="font-semibold text-ink">
                        {publishStatusMeta(tr.to_status).label}
                      </span>
                      {tr.checkpoint && (
                        <span className="ml-2 rounded bg-surface-subtle px-1.5 py-0.5 text-[11px] text-ink-muted">
                          {formatPublishStepLabel(tr.checkpoint)}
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
