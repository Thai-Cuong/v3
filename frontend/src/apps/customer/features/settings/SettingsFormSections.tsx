import React, { useRef } from 'react'
import {
  AlertTriangle,
  BellRing,
  CalendarClock,
  CheckCircle2,
  Cpu,
  Gauge,
  HardDrive,
  Search,
  Share2,
} from 'lucide-react'
import type { SettingSchemaItem } from '@/api/queries/system'
import { SHOPEE_CAPTION_MAX_LEN } from '@/shared/caption'
import { cn } from '@/shared/format'
import { Button, CaptionVariableChips, EmptyState, Input, Select, Switch, Textarea } from '@/shared/ui'

export type SettingVal = string | number | boolean

export const FFMPEG_TAB = 'Tối ưu FFmpeg'
export const FLOW_TAB = 'Luồng chạy & Tự động'
export const SYSTEM_TAB = 'Hệ thống & Bộ nhớ'

export function normalizeSectionName(section: string): string {
  if (section === 'Mix video' || section === 'Video Mix & FFmpeg' || section === 'Hiệu suất & FFmpeg') {
    return FFMPEG_TAB
  }
  if (section === 'Tốc độ & Tự động' || section === 'Hiệu năng & Tự động hóa') {
    return FLOW_TAB
  }
  if (section === 'Thu thập TikTok') return 'Quét kênh TikTok'
  if (section === 'Đối sánh Shopee' || section === 'Đối sánh sản phẩm') return 'Ghép sản phẩm'
  if (
    section === 'Đăng & Lịch Shopee' ||
    section === 'Đăng & Lịch' ||
    section === 'Lịch đăng' ||
    section === 'Tài khoản Shopee'
  ) {
    return 'Lịch đăng & Tài khoản'
  }
  if (section === 'Lưu trữ & Cảnh báo' || section === 'Bộ nhớ & Thông báo') {
    return SYSTEM_TAB
  }
  return section
}

export function cleanSettingText(raw?: string): string {
  if (!raw) return ''
  return raw
    .replace(/Đối sánh Shopee/gi, 'Ghép sản phẩm')
    .replace(/Quy tắc đăng tự động/gi, 'Lịch tự động')
    .replace(/Chiến dịch/gi, 'Lịch tự động')
    .replace(/\(Matching Memory\)/gi, '')
    .replace(/\(Chuẩn Android-Clean\)/gi, '')
    .replace(/\s{2,}/g, ' ')
    .trim()
}

export const SECTION_ICONS: Record<string, React.ReactNode> = {
  [FFMPEG_TAB]: <Cpu className="h-4 w-4" />,
  [FLOW_TAB]: <Gauge className="h-4 w-4" />,
  'Quét kênh TikTok': <Share2 className="h-4 w-4" />,
  'Ghép sản phẩm': <Search className="h-4 w-4" />,
  'Lịch đăng & Tài khoản': <CalendarClock className="h-4 w-4" />,
  [SYSTEM_TAB]: <HardDrive className="h-4 w-4" />,
}

export const FLOW_SUBGROUPS: Array<{ title: string; keys: string[] }> = [
  {
    title: 'Luồng xử lý song song',
    keys: [
      'download.max_concurrency',
      'mix.max_concurrency',
      'matching.max_concurrency',
      'publish.max_concurrency',
      'tiktok.sync_max_concurrency',
      'shopee.sync_max_concurrency',
    ],
  },
  {
    title: 'Tự động hóa xử lý video',
    keys: ['pipeline.auto_prepare_on_match', 'pipeline.auto_prepare_no_cart_videos'],
  },
]

export const ENUM_OPTION_LABELS: Record<string, Record<string, string>> = {
  'ffmpeg.hw_accel': {
    auto: 'Tự động ưu tiên VGA (Khuyên dùng)',
    nvenc: 'Card NVIDIA (NVENC)',
    qsv: 'Intel Quick Sync (QSV)',
    amf: 'Card AMD (AMF)',
    cpu: 'Chỉ dùng CPU (x264)',
  },
  'ffmpeg.preset': {
    superfast: 'Siêu nhanh (máy yếu)',
    veryfast: 'Rất nhanh (Khuyên dùng)',
    fast: 'Nhanh (nét hơn)',
    medium: 'Cân bằng (file nhỏ)',
  },
  'matching.default_mode': {
    HYBRID: 'Kết hợp ảnh + từ khóa',
    IMAGE: 'Chỉ tìm theo hình ảnh',
    TEXT: 'Chỉ tìm theo từ khóa',
  },
  'publish.no_cart_policy': {
    post_without_cart: 'Vẫn đăng (không giỏ)',
    block: 'Không đăng',
  },
  'accounts.default_perf_range': {
    '2d': '2 ngày gần nhất',
    yesterday: 'Hôm qua',
    '7d': '7 ngày',
    '30d': '30 ngày',
  },
}

export const SETTING_FRIENDLY_LABELS: Record<string, string> = {
  'storage.retention_days': 'Xóa bản Mix cũ sau (ngày)',
}

export const ENCODER_BADGE_LABELS: Record<string, string> = {
  h264_nvenc: 'NVIDIA NVENC',
  h264_qsv: 'Intel QSV',
  h264_amf: 'AMD AMF',
  libx264: 'CPU x264',
}

export function clampSettingNumber(item: SettingSchemaItem | undefined, num: number): number {
  let clamped = num
  if (item && Array.isArray(item.bounds) && item.bounds.length >= 2) {
    const lo = Number(item.bounds[0])
    const hi = Number(item.bounds[1])
    if (Number.isFinite(lo)) clamped = Math.max(lo, clamped)
    if (Number.isFinite(hi)) clamped = Math.min(hi, clamped)
  }
  return item?.type === 'integer' ? Math.round(clamped) : clamped
}

export interface SettingsFormSectionsProps {
  loading: boolean
  activeSection: string
  currentItems: SettingSchemaItem[]
  dirtyKeys: string[]
  rawNumDrafts: Record<string, string>
  samplePreview: { text: string; length: number }
  webhookPending: boolean
  webhookFeedback: { ok: boolean; message: string } | null
  getValue: (item: SettingSchemaItem) => SettingVal
  setDraftValue: (key: string, nextVal: SettingVal) => void
  setRawNumDrafts: React.Dispatch<React.SetStateAction<Record<string, string>>>
  setDraftOverrides: React.Dispatch<React.SetStateAction<Record<string, SettingVal>>>
  onClearWebhookFeedback: () => void
  onTestWebhook: () => void
}

export function SettingsFormSections({
  loading,
  activeSection,
  currentItems,
  dirtyKeys,
  rawNumDrafts,
  samplePreview,
  webhookPending,
  webhookFeedback,
  getValue,
  setDraftValue,
  setRawNumDrafts,
  setDraftOverrides,
  onClearWebhookFeedback,
  onTestWebhook,
}: SettingsFormSectionsProps) {
  const captionTextareaRef = useRef<HTMLTextAreaElement | null>(null)

  const renderSettingRow = (item: SettingSchemaItem) => {
    const val = getValue(item)
    const isDirty = dirtyKeys.includes(item.key)
    const isTime =
      item.key === 'publish.default_window_start' ||
      item.key === 'publish.default_window_end'
    const isCaptionTemplate = item.key === 'publish.caption_template'
    const isWebhookUrl = item.key === 'alerts.webhook_url'

    if (item.type === 'boolean') {
      return (
        <div
          key={item.key}
          className={cn(
            'flex items-center justify-between gap-6 px-5 py-4',
            isDirty && 'bg-brand-soft/15'
          )}
        >
          <div className="min-w-0">
            <div className="flex items-center gap-2 text-[13.5px] font-semibold text-ink">
              <span>{item.label}</span>
              {isDirty && (
                <span className="text-[11.5px] font-medium text-brand">· Đã sửa</span>
              )}
            </div>
            {item.effect && (
              <p className="mt-0.5 text-[12.5px] text-ink-muted">{item.effect}</p>
            )}
          </div>
          <Switch
            checked={Boolean(val)}
            disabled={!item.editable}
            label={item.label}
            onChange={(next) => setDraftValue(item.key, next)}
          />
        </div>
      )
    }

    if (isCaptionTemplate) {
      const tplStr = String(val ?? '')
      return (
        <div
          key={item.key}
          className={cn(
            'flex flex-col gap-3 px-5 py-4',
            isDirty && 'bg-brand-soft/15'
          )}
        >
          <div className="min-w-0">
            <div className="flex items-center gap-2 text-[13.5px] font-semibold text-ink">
              <label htmlFor={`setting-${item.key}`}>{item.label}</label>
              {isDirty && (
                <span className="text-[11.5px] font-medium text-brand">· Đã sửa</span>
              )}
            </div>
            {item.effect && (
              <p className="mt-0.5 text-[12.5px] text-ink-muted">{item.effect}</p>
            )}
          </div>

          <CaptionVariableChips
            value={tplStr}
            textareaRef={captionTextareaRef}
            disabled={!item.editable}
            onChange={(next) => setDraftValue(item.key, next)}
          />

          <Textarea
            ref={captionTextareaRef}
            id={`setting-${item.key}`}
            aria-label={item.label}
            disabled={!item.editable}
            rows={3}
            value={tplStr}
            onChange={(e) => setDraftValue(item.key, e.target.value)}
          />

          <div className="rounded-lg border border-line-subtle bg-surface-subtle/60 px-3.5 py-2.5">
            <div className="flex items-center justify-between gap-2 text-[11.5px]">
              <span className="font-medium text-ink-secondary">
                Xem trước sau khi lọc rác &amp; co gọn (tối đa {SHOPEE_CAPTION_MAX_LEN} ký tự)
              </span>
              <span
                className={cn(
                  'font-mono font-semibold tabular-nums',
                  samplePreview.length >= SHOPEE_CAPTION_MAX_LEN
                    ? 'text-amber-700'
                    : 'text-ink-muted'
                )}
              >
                {samplePreview.length}/{SHOPEE_CAPTION_MAX_LEN} ký tự
              </span>
            </div>
            <p className="mt-1.5 text-[12.5px] leading-relaxed text-ink">
              {samplePreview.text || '—'}
            </p>
          </div>
        </div>
      )
    }

    if (isWebhookUrl) {
      return (
        <div
          key={item.key}
          className={cn(
            'flex flex-col gap-3 px-5 py-4',
            isDirty && 'bg-brand-soft/15'
          )}
        >
          <div className="grid grid-cols-1 gap-3 md:grid-cols-[1fr_360px] md:items-center">
            <div className="min-w-0">
              <div className="flex items-center gap-2 text-[13.5px] font-semibold text-ink">
                <label htmlFor={`setting-${item.key}`}>{item.label}</label>
                {isDirty && (
                  <span className="text-[11.5px] font-medium text-brand">· Đã sửa</span>
                )}
              </div>
              {item.effect && (
                <p className="mt-0.5 text-[12.5px] text-ink-muted">{item.effect}</p>
              )}
            </div>

            <div className="flex items-center gap-2">
              <Input
                id={`setting-${item.key}`}
                type="url"
                disabled={!item.editable}
                placeholder="https://discord.com/api/webhooks/..."
                value={String(val)}
                onChange={(e) => {
                  onClearWebhookFeedback()
                  setDraftValue(item.key, e.target.value)
                }}
              />
              <Button
                size="sm"
                variant="secondary"
                data-testid="settings-test-webhook-btn"
                loading={webhookPending}
                onClick={onTestWebhook}
                className="shrink-0"
              >
                <BellRing className="h-3.5 w-3.5" /> Thử Webhook
              </Button>
            </div>
          </div>

          {webhookFeedback && (
            <div
              role="alert"
              className={cn(
                'flex items-start gap-2 rounded-lg border px-3.5 py-2.5 text-[12.5px]',
                webhookFeedback.ok
                  ? 'border-emerald-200 bg-emerald-50/75 text-emerald-900'
                  : 'border-red-200 bg-red-50/75 text-red-800'
              )}
            >
              {webhookFeedback.ok ? (
                <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
              ) : (
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red-600" />
              )}
              <span>{webhookFeedback.message}</span>
            </div>
          )}
        </div>
      )
    }

    return (
      <div
        key={item.key}
        className={cn(
          'grid grid-cols-1 gap-3 px-5 py-4 md:grid-cols-[1fr_280px] md:items-center',
          isDirty && 'bg-brand-soft/15'
        )}
      >
        <div className="min-w-0">
          <div className="flex items-center gap-2 text-[13.5px] font-semibold text-ink">
            <label htmlFor={`setting-${item.key}`}>{item.label}</label>
            {isDirty && (
              <span className="text-[11.5px] font-medium text-brand">· Đã sửa</span>
            )}
          </div>
          {item.effect && (
            <p className="mt-0.5 text-[12.5px] text-ink-muted">{item.effect}</p>
          )}
        </div>

        <div>
          {item.type === 'enum' && Array.isArray(item.options) ? (
            <Select
              id={`setting-${item.key}`}
              aria-label={item.label}
              disabled={!item.editable}
              value={String(val)}
              onChange={(e) => setDraftValue(item.key, e.target.value)}
            >
              {item.options.map((opt) => (
                <option key={opt} value={opt}>
                  {ENUM_OPTION_LABELS[item.key]?.[opt] ?? cleanSettingText(opt)}
                </option>
              ))}
            </Select>
          ) : item.type === 'integer' || item.type === 'number' ? (
            <Input
              id={`setting-${item.key}`}
              type="number"
              disabled={!item.editable}
              step={item.step ?? (item.type === 'integer' ? 1 : 0.01)}
              min={item.bounds?.[0]}
              max={item.bounds?.[1]}
              value={item.key in rawNumDrafts ? rawNumDrafts[item.key]! : String(val)}
              onChange={(e) => {
                const raw = e.target.value
                setRawNumDrafts((prev) => ({ ...prev, [item.key]: raw }))
                if (raw.trim() === '' || raw === '-' || raw === '.') return
                const num =
                  item.type === 'integer'
                    ? parseInt(raw, 10)
                    : parseFloat(raw)
                if (!Number.isNaN(num)) {
                  setDraftValue(item.key, num)
                }
              }}
              onBlur={() => {
                const raw = rawNumDrafts[item.key]
                if (raw === undefined) return
                setRawNumDrafts((prev) => {
                  const next = { ...prev }
                  delete next[item.key]
                  return next
                })
                const parsed =
                  item.type === 'integer'
                    ? parseInt(raw.trim(), 10)
                    : parseFloat(raw.trim())
                if (raw.trim() === '' || Number.isNaN(parsed)) {
                  setDraftOverrides((prev) => {
                    if (!(item.key in prev)) return prev
                    const next = { ...prev }
                    delete next[item.key]
                    return next
                  })
                  return
                }
                setDraftValue(item.key, clampSettingNumber(item, parsed))
              }}
              className="font-mono tabular-nums"
            />
          ) : (
            <Input
              id={`setting-${item.key}`}
              type={isTime ? 'time' : 'text'}
              disabled={!item.editable}
              value={String(val)}
              onChange={(e) => setDraftValue(item.key, e.target.value)}
              className={isTime ? 'font-mono tabular-nums' : undefined}
            />
          )}
        </div>
      </div>
    )
  }

  if (loading) {
    return (
      <div className="flex flex-col gap-4 p-5">
        {[1, 2, 3].map((i) => (
          <div key={i} className="h-14 rounded-lg svs-skeleton" />
        ))}
      </div>
    )
  }

  if (currentItems.length === 0) {
    return (
      <EmptyState
        icon={<HardDrive className="h-5 w-5" />}
        title="Chưa có thông số cấu hình"
        detail="Nhóm cài đặt hiện tại chưa có mục nào để hiển thị."
      />
    )
  }

  if (activeSection === FLOW_TAB) {
    const listed = new Set(FLOW_SUBGROUPS.flatMap((g) => g.keys))
    const extras = currentItems.filter((i) => !listed.has(i.key))
    return (
      <div>
        {FLOW_SUBGROUPS.map((group) => {
          const groupItems = group.keys
            .map((k) => currentItems.find((i) => i.key === k))
            .filter((i): i is SettingSchemaItem => Boolean(i))
          if (groupItems.length === 0) return null
          return (
            <div key={group.title} className="border-b border-line-subtle last:border-b-0">
              <div className="bg-surface-subtle/50 px-5 py-2 text-[11.5px] font-semibold uppercase tracking-wide text-ink-muted">
                {group.title}
              </div>
              <div className="divide-y divide-line-subtle">
                {groupItems.map(renderSettingRow)}
              </div>
            </div>
          )
        })}
        {extras.length > 0 && (
          <div className="divide-y divide-line-subtle border-t border-line-subtle">
            {extras.map(renderSettingRow)}
          </div>
        )}
      </div>
    )
  }

  return <div className="divide-y divide-line-subtle">{currentItems.map(renderSettingRow)}</div>
}
