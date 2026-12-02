import React, { useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  BellRing,
  CalendarClock,
  CheckCircle2,
  Clapperboard,
  Cpu,
  HardDrive,
  RefreshCw,
  RotateCcw,
  Save,
  Search,
  Share2,
  Trash2,
  Users,
} from 'lucide-react'
import { ApiError } from '@/api/client'
import {
  useCleanupStorage,
  usePatchSettings,
  useSettingsSchema,
  useSettingsValues,
  useSystemDiagnostics,
  useTestWebhook,
  type SettingSchemaItem,
} from '@/api/queries/system'
import { CaptionVariableChips } from '@/components/CaptionVariableChips'
import { DEFAULT_HASHTAGS, SHOPEE_CAPTION_MAX_LEN, formatShopeeCaption } from '@/shared/caption'
import { useAuth } from '@/shared/authContext'
import { cn, fmtBytes, fmtInt } from '@/shared/format'
import {
  Button,
  ConfirmDialog,
  EmptyState,
  Input,
  PageHeader,
  SectionPanel,
  Select,
  StatusText,
  Switch,
  Textarea,
} from '@/components/ui'

type SettingVal = string | number | boolean

function normalizeSectionName(section: string): string {
  if (section === 'Đối sánh Shopee' || section === 'Đối sánh sản phẩm') {
    return 'Ghép sản phẩm'
  }
  return section
}

const SECTION_ICONS: Record<string, React.ReactNode> = {
  'Thu thập TikTok': <Share2 className="h-4 w-4" />,
  'Ghép sản phẩm': <Search className="h-4 w-4" />,
  'Video Mix & FFmpeg': <Clapperboard className="h-4 w-4" />,
  'Đăng & Lịch Shopee': <CalendarClock className="h-4 w-4" />,
  'Tài khoản Shopee': <Users className="h-4 w-4" />,
  'Lưu trữ & Cảnh báo': <HardDrive className="h-4 w-4" />,
  'Hiệu năng & Tự động hóa': <Cpu className="h-4 w-4" />,
}

const CONCURRENCY_KEYS = new Set([
  'download.max_concurrency',
  'mix.max_concurrency',
  'publish.max_concurrency',
  'sync.max_concurrency',
])

const SETTING_FRIENDLY_LABELS: Record<string, { label: string; effect?: string }> = {
  'download.max_concurrency': {
    label: 'Số luồng tải video MP4 song song',
    effect: 'Giới hạn số video tải đồng thời (1–8). Tăng quá cao trên máy cấu hình yếu có thể làm chậm CPU/mạng.',
  },
  'mix.max_concurrency': {
    label: 'Số luồng Mix video song song',
    effect: 'Giới hạn số video xử lý Mix đồng thời trên máy tính (1–6). Tăng quá cao trên máy cấu hình yếu có thể làm chậm CPU/mạng.',
  },
  'publish.max_concurrency': {
    label: 'Số tài khoản Shopee đăng bài song song',
    effect: 'Số tài khoản khác nhau được đăng cùng lúc (1–4). Mỗi tài khoản luôn chỉ đăng tuần tự từng bài một.',
  },
  'sync.max_concurrency': {
    label: 'Số luồng quét kênh & đồng bộ song song',
    effect: 'Số kênh TikTok hoặc tài khoản Shopee đồng bộ đồng thời (1–4).',
  },
  'pipeline.auto_prepare_on_match': {
    label: 'Tự động tải & Mix video sau khi khóa sản phẩm',
    effect: 'Khi xác nhận sản phẩm Shopee ở trang Ghép sản phẩm, tự động tải MP4 và Mix sẵn trên máy tính.',
  },
  'pipeline.auto_prepare_no_cart_videos': {
    label: 'Tự chuẩn bị cả video không gắn giỏ hàng',
    effect: 'Mở rộng luồng tự động tải và Mix cho cả video thường không có sản phẩm gắn giỏ.',
  },
}

const ENUM_OPTION_LABELS: Record<string, Record<string, string>> = {
  'matching.default_mode': {
    HYBRID: 'Kết hợp ảnh + tên (HYBRID)',
    IMAGE: 'Tìm theo hình ảnh (IMAGE)',
    TEXT: 'Tìm theo tên sản phẩm (TEXT)',
  },
  'studio.default_resolution': {
    '1080x1920': '1080×1920 (Full HD dọc 9:16)',
    '720x1280': '720×1280 (HD dọc 9:16)',
    '1280x720': '1280×720 (HD ngang 16:9)',
    '1920x1080': '1920×1080 (Full HD ngang 16:9)',
  },
  'ffmpeg.video_codec': {
    h264: 'H.264 (Khuyên dùng · Chuẩn Android)',
    hevc: 'H.265 / HEVC (Dung lượng nhỏ)',
  },
  'mix.fit': {
    cover: 'Phủ kín màn hình (cover)',
    contain: 'Giữ nguyên tỷ lệ (contain)',
  },
  'mix.text_position': {
    bottom_safe: 'Vùng an toàn phía dưới',
    top: 'Phía trên',
    center: 'Giữa khung hình',
  },
  'publish.no_cart_policy': {
    block: 'Chặn đăng khi không có quyền giỏ hàng',
    post_without_cart: 'Vẫn đăng video thường (không gắn giỏ)',
  },
  'accounts.default_perf_range': {
    yesterday: 'Hôm qua',
    '7d': '7 ngày gần nhất',
    '30d': '30 ngày gần nhất',
  },
}

export default function SettingsPage() {
  const { pushToast, privacyMode, togglePrivacyMode } = useAuth()
  const schemaQuery = useSettingsSchema()
  const valuesQuery = useSettingsValues()
  const diagQuery = useSystemDiagnostics()
  const patchMut = usePatchSettings()
  const cleanupMut = useCleanupStorage()
  const webhookMut = useTestWebhook()

  const captionTextareaRef = useRef<HTMLTextAreaElement | null>(null)
  const versionClickTimesRef = useRef<number[]>([])

  const schemaItems = useMemo(
    () =>
      (schemaQuery.data?.items ?? []).map((item) => {
        const friendly = SETTING_FRIENDLY_LABELS[item.key]
        return {
          ...item,
          section: normalizeSectionName(item.section),
          label: friendly?.label ?? item.label.replace(/Đối sánh Shopee/gi, 'Ghép sản phẩm').replace(/Chiến dịch/gi, 'Lịch tự động'),
          effect: friendly?.effect ?? item.effect?.replace(/Đối sánh Shopee/gi, 'Ghép sản phẩm').replace(/Chiến dịch/gi, 'Lịch tự động'),
        }
      }),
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

  const handleVersionClick = (e: React.MouseEvent) => {
    const now = Date.now()
    const recent = versionClickTimesRef.current.filter((t) => now - t < 900)
    recent.push(now)
    versionClickTimesRef.current = recent
    if (e.detail >= 3 || recent.length >= 3) {
      versionClickTimesRef.current = []
      const next = !privacyMode
      togglePrivacyMode()
      pushToast(
        'info',
        next ? 'Đã bật Chế độ Riêng tư (ẩn doanh thu & hoa hồng).' : 'Đã tắt Chế độ Riêng tư.'
      )
    }
  }

  const savedValues = useMemo(
    () => (valuesQuery.data?.values ?? {}) as Record<string, SettingVal>,
    [valuesQuery.data?.values]
  )
  const revision = valuesQuery.data?.revision ?? 1

  const [activeSection, setActiveSection] = useState('')
  const [draftOverrides, setDraftOverrides] = useState<Record<string, SettingVal>>({})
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
    setConflictMsg('')
  }

  const handleSave = async () => {
    if (dirtyKeys.length === 0) return
    setConflictMsg('')
    const changes: Record<string, SettingVal> = {}
    for (const k of dirtyKeys) {
      changes[k] = draftOverrides[k]!
    }
    try {
      await patchMut.mutateAsync({
        base_revision: revision,
        changes,
      })
      setDraftOverrides({})
      pushToast('success', `Đã lưu ${dirtyKeys.length} thay đổi cài đặt.`)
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

  const handleCleanupStorage = async () => {
    try {
      const rawRet = Number(
        draftOverrides['storage.retention_days'] ?? savedValues['storage.retention_days'] ?? 14
      )
      const retentionDays = Number.isFinite(rawRet) && rawRet > 0 ? Math.round(rawRet) : 14
      const res = await cleanupMut.mutateAsync({ retentionDays })
      pushToast(
        res.ok ? 'success' : 'warning',
        res.message ||
          `Đã dọn ${res.parts_removed} tệp tạm, ${res.renders_removed} bản Mix cũ (${fmtBytes(res.freed_bytes)}).`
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
  const captionVal = String(
    draftOverrides['publish.caption_template'] ??
      savedValues['publish.caption_template'] ??
      '{product_title} — xem ngay giỏ hàng góc trái {hashtags}'
  )
  const hashtagsVal = String(
    draftOverrides['publish.default_hashtags'] ??
      savedValues['publish.default_hashtags'] ??
      DEFAULT_HASHTAGS
  )
  const captionPreview = useMemo(
    () =>
      formatShopeeCaption({
        template: captionVal,
        productTitle: 'Máy sấy tóc ion âm gấp gọn siêu êm',
        videoCaption: 'Review nhanh máy sấy tóc cực êm',
        defaultHashtags: hashtagsVal,
        maxLength: SHOPEE_CAPTION_MAX_LEN,
      }),
    [captionVal, hashtagsVal]
  )

  return (
    <div className="flex flex-col gap-5 pb-10">
      <PageHeader
        title="Cài đặt"
        count={schemaItems.length || undefined}
        subtitle="Cấu hình thông số vận hành, giới hạn luồng song song, tự chuẩn bị video và kiểm tra hệ thống."
        actions={
          <>
            <Button
              variant="secondary"
              disabled={dirtyKeys.length === 0}
              onClick={handleReset}
            >
              <RotateCcw className="h-3.5 w-3.5" /> Hoàn tác ({dirtyKeys.length})
            </Button>
            <Button
              variant="primary"
              disabled={dirtyKeys.length === 0}
              loading={patchMut.isPending}
              onClick={() => void handleSave()}
            >
              <Save className="h-3.5 w-3.5" /> Lưu thay đổi ({dirtyKeys.length})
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
              setConflictMsg('')
              void valuesQuery.refetch()
            }}
          >
            <RefreshCw className="h-3.5 w-3.5" /> Tải lại cài đặt
          </Button>
        </div>
      )}

      {/* Dynamic 6-Group Settings Editor */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-[240px_1fr]">
        <SectionPanel title="Nhóm cài đặt">
          <div className="flex flex-col gap-1 p-2" role="tablist" aria-label="Nhóm cài đặt">
            {sections.length === 0 ? (
              <div className="px-3 py-4 text-[12.5px] text-ink-muted">
                Chưa có nhóm cài đặt nào.
              </div>
            ) : (
              sections.map((sec) => {
                const secItems = schemaItems.filter((s) => s.section === sec)
                const secDirty = secItems.filter((s) => dirtyKeys.includes(s.key)).length
                const active = activeSection === sec
                return (
                  <button
                    key={sec}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    onClick={() => setActiveSection(sec)}
                    className={cn(
                      'flex items-center justify-between gap-2 rounded-lg px-3 py-2.5 text-left text-[13px] font-medium transition-colors',
                      active
                        ? 'bg-brand-soft text-brand'
                        : 'text-ink-secondary hover:bg-surface-subtle hover:text-ink'
                    )}
                  >
                    <span className="flex min-w-0 items-center gap-2">
                      {SECTION_ICONS[sec] ?? <HardDrive className="h-4 w-4" />}
                      <span className="truncate">{sec}</span>
                    </span>
                    <span className="shrink-0 font-mono text-[11px] opacity-80">
                      {secDirty > 0 ? `*${secDirty}` : secItems.length}
                    </span>
                  </button>
                )
              })
            )}
          </div>
        </SectionPanel>

        <SectionPanel
          title={activeSection || 'Danh sách thông số'}
          subtitle={`Phiên bản cấu hình #${revision} · ${currentItems.length} thông số trong nhóm này`}
        >
          {currentItems.length === 0 ? (
            <EmptyState
              icon={<HardDrive className="h-5 w-5" />}
              title="Chưa có thông số cấu hình"
              detail="Schema cài đặt chưa được tải hoặc nhóm hiện tại trống."
            />
          ) : (
            <div className="divide-y divide-line-subtle">
              {currentItems.map((item) => {
                const val = getValue(item)
                const isDirty = dirtyKeys.includes(item.key)
                const isTime =
                  item.key === 'publish.default_window_start' ||
                  item.key === 'publish.default_window_end'
                const isCaptionTemplate = item.key === 'publish.caption_template'

                return (
                  <div
                    key={item.key}
                    className={cn(
                      'flex flex-col gap-3 px-5 py-4 sm:flex-row sm:items-start sm:justify-between',
                      isDirty && 'bg-brand-soft/20'
                    )}
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <label
                          htmlFor={`setting-${item.key}`}
                          className="text-[13.5px] font-semibold text-ink"
                        >
                          {item.label}
                        </label>
                        {isDirty && (
                          <span className="rounded bg-brand-soft px-1.5 py-0.5 text-[10.5px] font-semibold text-brand">
                            Đã sửa
                          </span>
                        )}
                      </div>
                      {item.effect && (
                        <p className="mt-0.5 text-[12.5px] text-ink-muted">{item.effect}</p>
                      )}

                      {isCaptionTemplate && (
                        <div className="mt-2 space-y-2">
                          <CaptionVariableChips
                            value={String(val)}
                            textareaRef={captionTextareaRef}
                            disabled={!item.editable}
                            onChange={(next) => setDraftValue(item.key, next)}
                          />
                          <div className="rounded-lg border border-line bg-surface-subtle/50 px-3 py-2 text-[12px] text-ink-secondary">
                            Xem trước ({captionPreview.length}/{SHOPEE_CAPTION_MAX_LEN}):{' '}
                            <span className="font-medium text-ink">{captionPreview.text}</span>
                          </div>
                        </div>
                      )}
                    </div>

                    <div className="w-full shrink-0 sm:w-64">
                      {item.type === 'boolean' ? (
                        <div className="flex justify-end pt-1">
                          <Switch
                            checked={Boolean(val)}
                            disabled={!item.editable}
                            label={item.label}
                            onChange={(next) => setDraftValue(item.key, next)}
                          />
                        </div>
                      ) : item.type === 'enum' && Array.isArray(item.options) ? (
                        <Select
                          id={`setting-${item.key}`}
                          aria-label={item.label}
                          disabled={!item.editable}
                          value={String(val)}
                          onChange={(e) => setDraftValue(item.key, e.target.value)}
                        >
                          {item.options.map((opt) => (
                            <option key={opt} value={opt}>
                              {ENUM_OPTION_LABELS[item.key]?.[opt] ?? opt}
                            </option>
                          ))}
                        </Select>
                      ) : item.type === 'integer' || item.type === 'number' ? (
                        CONCURRENCY_KEYS.has(item.key) ? (
                          <div className="flex items-center gap-3">
                            <input
                              type="range"
                              aria-label={item.label}
                              disabled={!item.editable}
                              min={item.bounds?.[0] ?? 1}
                              max={item.bounds?.[1] ?? 8}
                              step={1}
                              value={Number(val)}
                              onChange={(e) => {
                                const num = parseInt(e.target.value, 10)
                                if (!Number.isNaN(num)) setDraftValue(item.key, num)
                              }}
                              className="h-2 flex-1 cursor-pointer accent-brand"
                            />
                            <Input
                              id={`setting-${item.key}`}
                              type="number"
                              disabled={!item.editable}
                              step={1}
                              min={item.bounds?.[0] ?? 1}
                              max={item.bounds?.[1] ?? 8}
                              value={String(val)}
                              onChange={(e) => {
                                const num = parseInt(e.target.value, 10)
                                if (!Number.isNaN(num)) setDraftValue(item.key, num)
                              }}
                              className="w-16 text-center font-mono"
                            />
                          </div>
                        ) : (
                          <Input
                            id={`setting-${item.key}`}
                            type="number"
                            disabled={!item.editable}
                            step={item.step ?? (item.type === 'integer' ? 1 : 0.01)}
                            min={item.bounds?.[0]}
                            max={item.bounds?.[1]}
                            value={String(val)}
                            onChange={(e) => {
                              const num =
                                item.type === 'integer'
                                  ? parseInt(e.target.value, 10)
                                  : parseFloat(e.target.value)
                              if (!Number.isNaN(num)) {
                                setDraftValue(item.key, num)
                              }
                            }}
                          />
                        )
                      ) : isCaptionTemplate ? (
                        <Textarea
                          ref={captionTextareaRef}
                          id={`setting-${item.key}`}
                          disabled={!item.editable}
                          rows={3}
                          value={String(val)}
                          onChange={(e) => setDraftValue(item.key, e.target.value)}
                        />
                      ) : (
                        <Input
                          id={`setting-${item.key}`}
                          type={isTime ? 'time' : 'text'}
                          disabled={!item.editable}
                          value={String(val)}
                          onChange={(e) => setDraftValue(item.key, e.target.value)}
                        />
                      )}
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </SectionPanel>
      </div>

      {/* System Diagnostics & Maintenance Card */}
      <SectionPanel
        title="Chẩn đoán hệ thống & Bảo trì"
        subtitle={
          diag
            ? `Phiên bản ${diag.version} · Kiểm tra gần nhất`
            : 'Kiểm tra sức khỏe cơ sở dữ liệu, hàng đợi Redis, Signer Pool và ứng dụng máy tính.'
        }
        actions={
          <>
            <Button
              size="sm"
              variant="secondary"
              loading={diagQuery.isFetching}
              onClick={() => void diagQuery.refetch()}
            >
              <RefreshCw className="h-3.5 w-3.5" /> Kiểm tra lại
            </Button>
            <Button
              size="sm"
              variant="secondary"
              loading={webhookMut.isPending}
              onClick={() => void handleTestWebhook()}
            >
              <BellRing className="h-3.5 w-3.5" /> Gửi thử Webhook
            </Button>
            <Button
              size="sm"
              variant="danger"
              loading={cleanupMut.isPending}
              onClick={() => setConfirmCleanupOpen(true)}
            >
              <Trash2 className="h-3.5 w-3.5" /> Dọn tệp tạm & Mix cũ PC
            </Button>
          </>
        }
      >
        <div className="flex flex-col gap-4 p-5">
          {webhookFeedback && (
            <div
              role="alert"
              className={cn(
                'flex items-start gap-2 rounded-xl border px-4 py-3 text-[13px]',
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

          {/* Service Health Pills */}
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
            {[
              { label: 'PostgreSQL', ok: Boolean(diag?.postgres_ok) },
              { label: 'Redis Queue', ok: Boolean(diag?.redis_queue_ok) },
              { label: 'Redis Cache', ok: Boolean(diag?.redis_cache_ok) },
              { label: 'Signer Pool', ok: Boolean(diag?.signer_ok) },
              {
                label: 'Desktop Companion',
                ok: Boolean(diag?.desktop_online),
                sub: `${diag?.desktop_online_count ?? 0} online`,
              },
              {
                label: 'FFmpeg / FFprobe',
                ok: Boolean(diag?.ffmpeg_ok && diag?.ffprobe_ok),
                sub: diag?.ffmpeg_path || (diag?.desktop_online ? 'Đang kiểm tra' : 'Chưa kết nối PC'),
              },
            ].map((svc) => (
              <div
                key={svc.label}
                className="rounded-xl border border-line bg-surface-subtle/40 px-3.5 py-3"
              >
                <div className="text-[12px] font-medium text-ink-muted">{svc.label}</div>
                <div className="mt-1.5">
                  <StatusText tone={svc.ok ? 'success' : 'warning'}>
                    {svc.ok ? 'Hoạt động' : 'Ngoại tuyến'}
                  </StatusText>
                </div>
                {svc.sub && (
                  <div className="mt-1 truncate text-[11px] text-ink-muted" title={svc.sub}>
                    {svc.sub}
                  </div>
                )}
              </div>
            ))}
          </div>

          {/* Storage Metrics */}
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <div className="rounded-xl border border-line bg-surface px-4 py-3">
              <div className="text-[12px] text-ink-muted">Dung lượng video gốc</div>
              <div className="mt-1 font-mono text-[16px] font-bold text-ink">
                {fmtBytes(diag?.storage?.media_bytes ?? 0)}
              </div>
            </div>
            <div className="rounded-xl border border-line bg-surface px-4 py-3">
              <div className="text-[12px] text-ink-muted">Dung lượng bản Mix</div>
              <div className="mt-1 font-mono text-[16px] font-bold text-ink">
                {fmtBytes(diag?.storage?.renders_bytes ?? 0)}
              </div>
            </div>
            <div className="rounded-xl border border-line bg-surface px-4 py-3">
              <div className="text-[12px] text-ink-muted">Tệp tạm (.part) tồn đọng</div>
              <div className="mt-1 font-mono text-[16px] font-bold text-ink">
                {fmtInt(diag?.storage?.orphan_parts_count ?? 0)}
              </div>
            </div>
            <div className="rounded-xl border border-line bg-surface px-4 py-3">
              <div className="text-[12px] text-ink-muted">Số dòng nhật ký</div>
              <div className="mt-1 font-mono text-[16px] font-bold text-ink">
                {fmtInt(diag?.storage?.events_count ?? 0)}
              </div>
            </div>
          </div>
        </div>
      </SectionPanel>

      <ConfirmDialog
        open={confirmCleanupOpen}
        onOpenChange={setConfirmCleanupOpen}
        title="Dọn tệp tạm & Mix cũ trên máy tính (PC)?"
        description="Gửi lệnh dọn các tệp tải dở (.part) và bản Mix cũ tới ShopeeVideo.exe. Giữ an toàn toàn bộ video đang có lịch hẹn đăng bài; tự đồng bộ lại trạng thái thư viện sau khi dọn."
        confirmLabel="Dọn ngay"
        loading={cleanupMut.isPending}
        onConfirm={handleCleanupStorage}
      />

      <div className="flex items-center justify-end px-1 text-[11.5px] text-ink-faint">
        <button
          type="button"
          data-testid="settings-version-trigger"
          onClick={handleVersionClick}
          className="cursor-default select-none font-mono transition-colors hover:text-ink-muted"
          title="Phiên bản ứng dụng"
        >
          Shopee Video Studio {diag?.version ? `v${diag.version}` : 'v3.0'}
          {privacyMode ? ' · Riêng tư' : ''}
        </button>
      </div>
    </div>
  )
}
