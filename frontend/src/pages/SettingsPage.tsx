import React, { useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  BellRing,
  CalendarClock,
  CheckCircle2,
  Cpu,
  EyeOff,
  Gauge,
  HardDrive,
  RefreshCw,
  RotateCcw,
  Save,
  Search,
  Share2,
  Sparkles,
  Trash2,
} from 'lucide-react'
import { ApiError } from '@/api/client'
import {
  useCleanupStorage,
  usePatchSettings,
  useRefreshSystemDiagnostics,
  useSettingsSchema,
  useSettingsValues,
  useSystemDiagnostics,
  useTestWebhook,
  type SettingSchemaItem,
} from '@/api/queries/system'
import { CaptionVariableChips } from '@/components/CaptionVariableChips'
import {
  DEFAULT_CAPTION_TEMPLATE,
  DEFAULT_HASHTAGS,
  SHOPEE_CAPTION_MAX_LEN,
  formatShopeeCaption,
} from '@/shared/caption'
import { useStudio } from '@/shared/context'
import { cn, fmtBytes, fmtInt } from '@/shared/format'
import {
  Button,
  ConfirmDialog,
  EmptyState,
  Input,
  KeyValueGrid,
  PageHeader,
  SectionPanel,
  Select,
  StatusText,
  Switch,
  Textarea,
} from '@/components/ui'

type SettingVal = string | number | boolean

const FFMPEG_TAB = 'Tối ưu FFmpeg'
const FLOW_TAB = 'Luồng chạy & Tự động'
const SYSTEM_TAB = 'Hệ thống & Bộ nhớ'

function normalizeSectionName(section: string): string {
  if (section === 'Mix video' || section === 'Video Mix & FFmpeg' || section === 'Hiệu suất & FFmpeg') {
    return FFMPEG_TAB
  }
  if (section === 'Tốc độ & Tự động' || section === 'Hiệu năng & Tự động hóa') {
    return FLOW_TAB
  }
  if (section === 'Thu thập TikTok') return 'Quét kênh TikTok'
  if (section === 'Đối sánh Shopee' || section === 'Đối sánh sản phẩm') return 'Ghép sản phẩm'
  if (section === 'Đăng & Lịch Shopee' || section === 'Đăng & Lịch' || section === 'Lịch đăng' || section === 'Tài khoản Shopee') {
    return 'Lịch đăng & Tài khoản'
  }
  if (section === 'Lưu trữ & Cảnh báo' || section === 'Bộ nhớ & Thông báo') {
    return SYSTEM_TAB
  }
  return section
}

function cleanSettingText(raw?: string): string {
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

const SECTION_ICONS: Record<string, React.ReactNode> = {
  [FFMPEG_TAB]: <Cpu className="h-4 w-4" />,
  [FLOW_TAB]: <Gauge className="h-4 w-4" />,
  'Quét kênh TikTok': <Share2 className="h-4 w-4" />,
  'Ghép sản phẩm': <Search className="h-4 w-4" />,
  'Lịch đăng & Tài khoản': <CalendarClock className="h-4 w-4" />,
  [SYSTEM_TAB]: <HardDrive className="h-4 w-4" />,
}

const FLOW_SUBGROUPS: Array<{ title: string; keys: string[] }> = [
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

const ENUM_OPTION_LABELS: Record<string, Record<string, string>> = {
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

const SETTING_FRIENDLY_LABELS: Record<string, string> = {
  'storage.retention_days': 'Xóa bản Mix cũ sau (ngày)',
}

const ENCODER_BADGE_LABELS: Record<string, string> = {
  h264_nvenc: 'NVIDIA NVENC',
  h264_qsv: 'Intel QSV',
  h264_amf: 'AMD AMF',
  libx264: 'CPU x264',
}

export default function SettingsPage() {
  const { pushToast, openDesktopModal, privacyMode, setPrivacyMode, togglePrivacyMode } =
    useStudio()
  const schemaQuery = useSettingsSchema()
  const valuesQuery = useSettingsValues()
  const diagQuery = useSystemDiagnostics()
  const refreshDiagMut = useRefreshSystemDiagnostics()
  const patchMut = usePatchSettings()
  const cleanupMut = useCleanupStorage()
  const webhookMut = useTestWebhook()

  const captionTextareaRef = useRef<HTMLTextAreaElement | null>(null)
  const versionClickTimesRef = useRef<number[]>([])
  const [secretOpen, setSecretOpen] = useState(false)

  const schemaItems = useMemo(
    () =>
      (schemaQuery.data?.items ?? []).map((item) => ({
        ...item,
        section: normalizeSectionName(item.section),
        label: SETTING_FRIENDLY_LABELS[item.key] ?? cleanSettingText(item.label),
        effect: cleanSettingText(item.effect),
      })),
    [schemaQuery.data?.items]
  )

  const sections = useMemo(() => {
    const rawFromApi = (schemaQuery.data?.sections ?? []).map(normalizeSectionName)
    const order: string[] = []
    for (const sec of rawFromApi) {
      if (!order.includes(sec)) order.push(sec)
    }
    for (const item of schemaItems) {
      if (!order.includes(item.section)) order.push(item.section)
    }
    return order
  }, [schemaQuery.data?.sections, schemaItems])

  const savedValues = useMemo(
    () => (valuesQuery.data?.values ?? {}) as Record<string, SettingVal>,
    [valuesQuery.data?.values]
  )
  const revision = valuesQuery.data?.revision ?? 1

  const [activeSection, setActiveSection] = useState('')
  const [draftOverrides, setDraftOverrides] = useState<Record<string, SettingVal>>({})
  const [rawNumDrafts, setRawNumDrafts] = useState<Record<string, string>>({})
  const [conflictMsg, setConflictMsg] = useState('')
  const [webhookFeedback, setWebhookFeedback] = useState<{
    ok: boolean
    message: string
  } | null>(null)
  const [confirmCleanupOpen, setConfirmCleanupOpen] = useState(false)

  useEffect(() => {
    if (sections.length > 0 && (!activeSection || !sections.includes(activeSection))) {
      setActiveSection(sections[0]!)
    }
  }, [sections, activeSection])

  const handleVersionTriggerClick = (e: React.MouseEvent) => {
    const now = Date.now()
    const recent = versionClickTimesRef.current.filter((t) => now - t < 900)
    recent.push(now)
    versionClickTimesRef.current = recent
    if (e.detail >= 3 || recent.length >= 3) {
      versionClickTimesRef.current = []
      const next = !privacyMode
      togglePrivacyMode()
      setSecretOpen(true)
      if (sections.includes(SYSTEM_TAB)) {
        setActiveSection(SYSTEM_TAB)
      }
      pushToast(
        'info',
        next ? 'Đã bật chế độ ẩn doanh thu.' : 'Đã tắt chế độ ẩn doanh thu.'
      )
    }
  }

  const getValue = (item: SettingSchemaItem): SettingVal => {
    if (item.key in draftOverrides) return draftOverrides[item.key]!
    if (item.key in savedValues) return savedValues[item.key]!
    return item.default as SettingVal
  }

  const dirtyKeys = useMemo(() => {
    return Object.keys(draftOverrides).filter((k) => {
      const baseVal =
        k in savedValues
          ? savedValues[k]
          : schemaItems.find((s) => s.key === k)?.default
      return draftOverrides[k] !== baseVal
    })
  }, [draftOverrides, savedValues, schemaItems])

  const currentItems = useMemo(
    () => schemaItems.filter((item) => item.section === activeSection),
    [schemaItems, activeSection]
  )

  const setDraftValue = (key: string, nextVal: SettingVal) => {
    setConflictMsg('')
    setDraftOverrides((prev) => ({ ...prev, [key]: nextVal }))
  }

  const handleReset = () => {
    setDraftOverrides({})
    setRawNumDrafts({})
    setConflictMsg('')
  }

  const clampSettingNumber = (item: SettingSchemaItem | undefined, num: number): number => {
    let clamped = num
    if (item && Array.isArray(item.bounds) && item.bounds.length >= 2) {
      const lo = Number(item.bounds[0])
      const hi = Number(item.bounds[1])
      if (Number.isFinite(lo)) clamped = Math.max(lo, clamped)
      if (Number.isFinite(hi)) clamped = Math.min(hi, clamped)
    }
    return item?.type === 'integer' ? Math.round(clamped) : clamped
  }

  const handleSave = async () => {
    if (dirtyKeys.length === 0) return
    setConflictMsg('')
    const changes: Record<string, SettingVal> = {}
    for (const k of dirtyKeys) {
      const item = schemaItems.find((s) => s.key === k)
      let valToSave = draftOverrides[k]!
      if (item && (item.type === 'integer' || item.type === 'number')) {
        const rawDraft = rawNumDrafts[k]
        if (rawDraft !== undefined) {
          const parsed =
            item.type === 'integer' ? parseInt(rawDraft.trim(), 10) : parseFloat(rawDraft.trim())
          if (!Number.isNaN(parsed)) {
            valToSave = parsed
          }
        }
        if (typeof valToSave === 'number' && Number.isFinite(valToSave)) {
          valToSave = clampSettingNumber(item, valToSave)
        }
      }
      const baseVal = k in savedValues ? savedValues[k] : item?.default
      if (valToSave !== baseVal) {
        changes[k] = valToSave
      }
    }
    const changeKeys = Object.keys(changes)
    if (changeKeys.length === 0) {
      setDraftOverrides({})
      setRawNumDrafts({})
      return
    }
    try {
      await patchMut.mutateAsync({
        base_revision: revision,
        changes,
      })
      setDraftOverrides({})
      setRawNumDrafts({})
      pushToast('success', `Đã lưu ${changeKeys.length} thay đổi cài đặt.`)
    } catch (err) {
      const msg = err instanceof ApiError ? err.message : String(err)
      if (
        (err instanceof ApiError && (err.status === 409 || err.code === 'REVISION_CONFLICT')) ||
        msg.includes('409') ||
        msg.includes('REVISION_CONFLICT')
      ) {
        setConflictMsg(
          'Dữ liệu vừa thay đổi ở phiên khác, vui lòng tải lại cài đặt mới nhất trước khi lưu.'
        )
      }
      pushToast('error', msg)
    }
  }

  const currentRetentionDays = useMemo(() => {
    const retentionItem = schemaItems.find((s) => s.key === 'storage.retention_days')
    const raw = Number(
      draftOverrides['storage.retention_days'] ?? savedValues['storage.retention_days'] ?? 14
    )
    if (!Number.isFinite(raw) || raw < 0) return 14
    return clampSettingNumber(retentionItem, Math.round(raw))
  }, [draftOverrides, savedValues, schemaItems])

  const handleCleanupStorage = async () => {
    try {
      const res = await cleanupMut.mutateAsync({ retentionDays: currentRetentionDays })
      pushToast(
        res.ok ? 'success' : 'warning',
        res.message ||
          `Đã dọn ${res.parts_removed} file tạm, ${res.renders_removed} bản Mix cũ (${fmtBytes(res.freed_bytes)}).`
      )
      setConfirmCleanupOpen(false)
    } catch (err) {
      pushToast('error', err instanceof ApiError ? err.message : String(err))
    }
  }

  const handleTestWebhook = async () => {
    setWebhookFeedback(null)
    const rawUrl = String(
      draftOverrides['alerts.webhook_url'] ?? savedValues['alerts.webhook_url'] ?? ''
    ).trim()
    try {
      const res = await webhookMut.mutateAsync(rawUrl ? { webhook_url: rawUrl } : {})
      if (res.ok) {
        const msg = `Gửi thử Webhook thành công (${res.detail}).`
        setWebhookFeedback({ ok: true, message: msg })
        pushToast('success', msg)
      } else {
        const msg = res.detail || 'Webhook phản hồi lỗi.'
        setWebhookFeedback({ ok: false, message: msg })
        pushToast('error', msg)
      }
    } catch (err) {
      const msg = err instanceof ApiError ? err.message : String(err)
      setWebhookFeedback({ ok: false, message: msg })
      pushToast('error', msg)
    }
  }

  const diag = diagQuery.data
  const hw = diag?.hardware ?? null
  const hwRec = hw?.recommended ?? null

  const handleApplyHardwareRecommendation = () => {
    if (!hwRec) return
    setConflictMsg('')
    setRawNumDrafts({})
    setDraftOverrides((prev) => ({
      ...prev,
      'ffmpeg.hw_accel': hwRec.hw_accel,
      'ffmpeg.preset': hwRec.preset,
      'ffmpeg.threads': hwRec.threads,
      'mix.max_concurrency': hwRec.mix_concurrency,
      'download.max_concurrency': hwRec.download_concurrency,
    }))
    pushToast(
      'info',
      'Đã điền cấu hình tối ưu cho FFmpeg & Luồng chạy — bấm "Lưu thay đổi" để áp dụng.'
    )
  }

  const captionVal = String(
    draftOverrides['publish.caption_template'] ??
      savedValues['publish.caption_template'] ??
      DEFAULT_CAPTION_TEMPLATE
  )
  const hashtagsVal = String(
    draftOverrides['publish.default_hashtags'] ??
      savedValues['publish.default_hashtags'] ??
      DEFAULT_HASHTAGS
  )
  const samplePreview = useMemo(
    () =>
      formatShopeeCaption({
        template: captionVal,
        productTitle:
          '[ 𝐌𝐓𝐌 𝐒𝐓𝐎𝐑𝐄 ] Bộ 6 Hộp Bảo Quản Thực Phẩm Tủ Lạnh Nhựa PET Nắp Khóa Kín Khí Freeship Xtra (Đủ size) SP092',
        videoCaption: 'Mẹo sắp xếp tủ lạnh cực gọn với bộ 6 hộp đựng thực phẩm trong suốt #fyp #xuhuong',
        defaultHashtags: hashtagsVal,
        maxLength: SHOPEE_CAPTION_MAX_LEN,
      }),
    [captionVal, hashtagsVal]
  )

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
                  setWebhookFeedback(null)
                  setDraftValue(item.key, e.target.value)
                }}
              />
              <Button
                size="sm"
                variant="secondary"
                data-testid="settings-test-webhook-btn"
                loading={webhookMut.isPending}
                onClick={() => void handleTestWebhook()}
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

  return (
    <div className="flex flex-col gap-5 pb-10">
      <PageHeader
        title="Cài đặt"
        subtitle="Tối ưu hiệu suất máy tính, quét kênh TikTok, ghép sản phẩm, lịch đăng và bộ nhớ."
        actions={
          <>
            <button
              type="button"
              data-testid="settings-version-trigger"
              onClick={handleVersionTriggerClick}
              className="mr-1 cursor-default select-none font-mono text-[12px] text-ink-muted tabular-nums transition-colors hover:text-ink-secondary"
              title="Bản lưu cài đặt"
            >
              Bản lưu #{revision}
              {privacyMode ? ' · Ẩn doanh thu' : ''}
            </button>
            <Button
              variant="secondary"
              disabled={dirtyKeys.length === 0 || patchMut.isPending}
              onClick={handleReset}
              className="min-w-[116px]"
            >
              <RotateCcw className="h-3.5 w-3.5" />
              Hoàn tác{dirtyKeys.length > 0 ? ` (${dirtyKeys.length})` : ''}
            </Button>
            <Button
              variant="primary"
              loading={patchMut.isPending}
              disabled={dirtyKeys.length === 0}
              onClick={() => void handleSave()}
            >
              <Save className="h-3.5 w-3.5" /> Lưu thay đổi
              {dirtyKeys.length > 0 ? ` (${dirtyKeys.length})` : ''}
            </Button>
          </>
        }
      />

      {conflictMsg && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50/80 px-4 py-3 text-[13px] text-red-900"
        >
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0 text-red-600" />
            <span>{conflictMsg}</span>
          </div>
          <Button
            size="sm"
            variant="secondary"
            onClick={() => {
              setDraftOverrides({})
              setRawNumDrafts({})
              setConflictMsg('')
              void valuesQuery.refetch()
            }}
          >
            <RefreshCw className="h-3.5 w-3.5" /> Tải lại cài đặt
          </Button>
        </div>
      )}

      <div className="grid grid-cols-1 gap-5 lg:grid-cols-[248px_1fr] lg:items-start">
        {/* Left Category Navigation */}
        <nav
          role="tablist"
          aria-label="Nhóm cài đặt"
          className="flex flex-row gap-1 overflow-x-auto rounded-xl border border-line bg-surface p-2 lg:flex-col"
        >
          {sections.map((sec) => {
            const active = activeSection === sec
            const changedInSec = schemaItems.filter(
              (i) => i.section === sec && dirtyKeys.includes(i.key)
            ).length
            return (
              <button
                key={sec}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => setActiveSection(sec)}
                className={cn(
                  'flex shrink-0 items-center justify-between gap-2.5 rounded-lg px-3 py-2.5 text-left text-[13px] font-medium transition-colors',
                  active
                    ? 'bg-brand-soft font-semibold text-brand'
                    : 'text-ink-secondary hover:bg-surface-subtle hover:text-ink'
                )}
              >
                <span className="flex items-center gap-2.5 whitespace-nowrap">
                  <span className={active ? 'text-brand' : 'text-ink-muted'}>
                    {SECTION_ICONS[sec] || <HardDrive className="h-4 w-4" />}
                  </span>
                  <span>{sec}</span>
                </span>
                {changedInSec > 0 && (
                  <span className="font-mono text-[11px] font-semibold text-brand">
                    ({changedInSec})
                  </span>
                )}
              </button>
            )
          })}
        </nav>

        {/* Right Unified Form Panel */}
        <div className="flex flex-col gap-5">
          <SectionPanel
            title={activeSection || 'Cài đặt'}
            subtitle={
              activeSection === FFMPEG_TAB
                ? 'Tối ưu bộ nén FFmpeg, ưu tiên card đồ họa (VGA), khung hình và chất lượng xuất video.'
                : activeSection === FLOW_TAB
                  ? 'Điều chỉnh số luồng chạy song song và tự động tải/Mix video để cân bằng tốc độ máy.'
                  : activeSection === 'Ghép sản phẩm'
                    ? 'Ghi nhớ sản phẩm đã duyệt luôn tự động bật cho mọi kênh và mọi video trùng sản phẩm.'
                    : activeSection === SYSTEM_TAB
                      ? 'Quản lý dọn bộ nhớ, cảnh báo Webhook và trạng thái máy tính.'
                      : 'Áp dụng cho các thao tác mới sau khi bấm Lưu thay đổi.'
            }
          >
            {/* Hardware Auto-Recommend Strip inside Tab 1 (Tối ưu FFmpeg) */}
            {activeSection === FFMPEG_TAB && (
              <div
                data-testid="hardware-recommend-card"
                className="border-b border-line-subtle bg-surface-subtle/45 px-5 py-4"
              >
                {hw && hwRec ? (
                  <div className="flex flex-col gap-3">
                    <div className="flex flex-wrap items-start justify-between gap-3">
                      <div className="min-w-0">
                        <div className="flex items-center gap-2 text-[13px] font-semibold text-ink">
                          <Sparkles className="h-4 w-4 text-brand" />
                          <span>Gợi ý tự động từ ShopeeVideo.exe</span>
                        </div>
                        <p className="mt-1 text-[12.5px] text-ink-secondary">{hwRec.reason}</p>
                      </div>
                      <div className="flex items-center gap-2">
                        <Button
                          size="sm"
                          variant="secondary"
                          data-testid="hardware-redetect-btn"
                          loading={diagQuery.isFetching || refreshDiagMut.isPending}
                          onClick={() => void refreshDiagMut.mutateAsync()}
                        >
                          <RefreshCw className="h-3.5 w-3.5" /> Dò lại
                        </Button>
                        <Button
                          size="sm"
                          variant="primary"
                          data-testid="apply-hardware-recommend-btn"
                          onClick={handleApplyHardwareRecommendation}
                        >
                          <Sparkles className="h-3.5 w-3.5" /> Áp dụng gợi ý
                        </Button>
                      </div>
                    </div>

                    <div className="grid grid-cols-1 gap-2 text-[12px] sm:grid-cols-3">
                      <div className="rounded-lg border border-line-subtle bg-surface px-3 py-2">
                        <div className="text-ink-muted">CPU &amp; RAM</div>
                        <div className="mt-0.5 truncate font-medium text-ink" title={hw.cpu_model || ''}>
                          {hw.cpu_cores || 0} luồng · {hw.ram_gb ? `${hw.ram_gb} GB RAM` : '—'}
                        </div>
                      </div>
                      <div className="rounded-lg border border-line-subtle bg-surface px-3 py-2">
                        <div className="text-ink-muted">Card đồ họa (VGA)</div>
                        <div className="mt-0.5 truncate font-medium text-ink" title={hw.gpu_name || ''}>
                          {hw.gpu_name || 'Chưa phát hiện VGA rời'}
                        </div>
                      </div>
                      <div className="rounded-lg border border-line-subtle bg-surface px-3 py-2">
                        <div className="text-ink-muted">Bộ mã hóa hỗ trợ</div>
                        <div className="mt-0.5 truncate font-mono text-[11.5px] font-medium text-ink">
                          {(hw.available_encoders ?? []).length > 0
                            ? (hw.available_encoders ?? [])
                                .map((e) => ENCODER_BADGE_LABELS[e] || e)
                                .join(' · ')
                            : 'CPU x264'}
                        </div>
                      </div>
                    </div>
                  </div>
                ) : (
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="text-[12.5px] text-ink-muted">
                      {diag?.desktop_online
                        ? 'App máy tính phiên bản cũ chưa hỗ trợ dò cấu hình VGA. Hãy cập nhật ShopeeVideo.exe mới nhất để nhận gợi ý tự động.'
                        : 'Mở ShopeeVideo.exe trên máy tính để tự động dò CPU / VGA và gợi ý cấu hình Mix nhanh nhất.'}
                    </div>
                    <Button size="sm" variant="secondary" onClick={openDesktopModal}>
                      App máy tính
                    </Button>
                  </div>
                )}
              </div>
            )}

            {schemaQuery.isLoading ? (
              <div className="flex flex-col gap-4 p-5">
                {[1, 2, 3].map((i) => (
                  <div key={i} className="h-14 rounded-lg svs-skeleton" />
                ))}
              </div>
            ) : currentItems.length === 0 ? (
              <EmptyState
                icon={<HardDrive className="h-5 w-5" />}
                title="Chưa có thông số cấu hình"
                detail="Nhóm cài đặt hiện tại chưa có mục nào để hiển thị."
              />
            ) : activeSection === FLOW_TAB ? (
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
                {/* Any extra items in FLOW_TAB not listed in FLOW_SUBGROUPS */}
                {(() => {
                  const listed = new Set(FLOW_SUBGROUPS.flatMap((g) => g.keys))
                  const extras = currentItems.filter((i) => !listed.has(i.key))
                  if (extras.length === 0) return null
                  return (
                    <div className="divide-y divide-line-subtle border-t border-line-subtle">
                      {extras.map(renderSettingRow)}
                    </div>
                  )
                })()}
              </div>
            ) : (
              <div className="divide-y divide-line-subtle">
                {currentItems.map(renderSettingRow)}
              </div>
            )}

            {/* Unified Diagnostics & Storage section directly inside Hệ thống & Bộ nhớ */}
            {activeSection === SYSTEM_TAB && (
              <div
                data-testid="system-storage-diagnostics"
                className="border-t border-line-subtle"
              >
                <div className="flex flex-wrap items-center justify-between gap-3 bg-surface-subtle/50 px-5 py-3">
                  <div>
                    <div className="text-[13px] font-semibold text-ink">
                      Trạng thái máy tính &amp; Bộ nhớ
                    </div>
                    <p className="text-[12px] text-ink-muted">
                      Kiểm tra kết nối ShopeeVideo.exe, dung lượng video và dọn file tạm.
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <Button
                      size="sm"
                      variant="secondary"
                      data-testid="system-recheck-btn"
                      loading={diagQuery.isFetching || refreshDiagMut.isPending}
                      onClick={() => void refreshDiagMut.mutateAsync()}
                    >
                      <RefreshCw className="h-3.5 w-3.5" /> Kiểm tra lại
                    </Button>
                    <Button size="sm" variant="secondary" onClick={openDesktopModal}>
                      App máy tính
                    </Button>
                    <Button
                      size="sm"
                      variant="danger"
                      loading={cleanupMut.isPending}
                      onClick={() => setConfirmCleanupOpen(true)}
                    >
                      <Trash2 className="h-3.5 w-3.5" /> Dọn bộ nhớ
                    </Button>
                  </div>
                </div>

                <div className="p-5">
                  <KeyValueGrid
                    cols={3}
                    items={[
                      {
                        label: 'App máy tính',
                        value: (
                          <StatusText tone={diag?.desktop_online ? 'success' : 'warning'}>
                            {diag?.desktop_online
                              ? `Đã kết nối (${diag.desktop_online_count ?? 1} máy)`
                              : 'Mất kết nối'}
                          </StatusText>
                        ),
                      },
                      {
                        label: 'Thư mục lưu',
                        value: diag?.storage?.data_dir || 'Chưa kết nối',
                        mono: true,
                      },
                      {
                        label: 'Máy chủ',
                        value: (
                          <StatusText
                            tone={
                              diag?.postgres_ok && diag?.redis_queue_ok && diag?.signer_ok
                                ? 'success'
                                : 'warning'
                            }
                          >
                            {diag?.postgres_ok && diag?.redis_queue_ok && diag?.signer_ok
                              ? 'Hoạt động ổn định'
                              : 'Đang kiểm tra'}
                          </StatusText>
                        ),
                      },
                      {
                        label: 'Video gốc',
                        value: fmtBytes(diag?.storage?.media_bytes ?? 0),
                        mono: true,
                      },
                      {
                        label: 'Video đã Mix',
                        value: fmtBytes(diag?.storage?.renders_bytes ?? 0),
                        mono: true,
                      },
                      {
                        label: 'File tạm / Nhật ký',
                        value: `${fmtInt(diag?.storage?.orphan_parts_count ?? 0)} file · ${fmtInt(diag?.storage?.events_count ?? 0)} dòng`,
                        mono: true,
                      },
                    ]}
                  />
                </div>
              </div>
            )}

            {/* Privacy Mode scoped STRICTLY inside Hệ thống & Bộ nhớ (never floats over other tabs!) */}
            {activeSection === SYSTEM_TAB && secretOpen && (
              <div
                data-testid="settings-privacy-panel"
                className="border-t border-line-subtle bg-brand-soft/15"
              >
                <div className="flex flex-wrap items-center justify-between gap-4 px-5 py-4">
                  <div className="min-w-0">
                    <div className="flex items-center gap-2 text-[13.5px] font-semibold text-ink">
                      <EyeOff className="h-4 w-4 text-brand" />
                      <span>Chế độ ẩn doanh thu</span>
                    </div>
                    <p className="mt-0.5 text-[12.5px] text-ink-muted">
                      Ẩn toàn bộ cột/thẻ hoa hồng, doanh số, đơn hàng và tab video trên kênh tài khoản Shopee (bấm 3 lần vào Bản lưu hoặc Ctrl + Shift + H để bật/tắt nhanh).
                    </p>
                  </div>
                  <div className="flex items-center gap-3">
                    <Switch
                      checked={privacyMode}
                      label="Ẩn hoa hồng, đơn hàng và video trên kênh"
                      onChange={(next) => {
                        setPrivacyMode(next)
                        pushToast(
                          'info',
                          next
                            ? 'Đã bật chế độ ẩn doanh thu.'
                            : 'Đã tắt chế độ ẩn doanh thu.'
                        )
                      }}
                    />
                    <Button size="sm" variant="ghost" onClick={() => setSecretOpen(false)}>
                      Thu gọn
                    </Button>
                  </div>
                </div>
              </div>
            )}
          </SectionPanel>
        </div>
      </div>

      <ConfirmDialog
        open={confirmCleanupOpen}
        onOpenChange={setConfirmCleanupOpen}
        title="Dọn bộ nhớ máy tính?"
        description={
          currentRetentionDays === 0
            ? 'Chỉ dọn các file tải dở (.part) trên máy tính và giữ nguyên toàn bộ bản Mix đã xuất.'
            : `Xóa file tải dở và các bản Mix cũ quá ${currentRetentionDays} ngày trên máy tính. Các video đang có lịch đăng sẽ được giữ nguyên.`
        }
        confirmLabel="Dọn ngay"
        loading={cleanupMut.isPending}
        onConfirm={handleCleanupStorage}
      />
    </div>
  )
}
