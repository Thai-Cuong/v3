import React, { useEffect, useMemo, useRef, useState } from 'react'
import { AlertTriangle, HardDrive, RefreshCw, RotateCcw, Save } from 'lucide-react'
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
import { useShellUI } from '@/apps/customer/shell/ShellUIProvider'
import { ApiError } from '@/shared/api/httpClient'
import {
  DEFAULT_CAPTION_TEMPLATE,
  DEFAULT_HASHTAGS,
  SHOPEE_CAPTION_MAX_LEN,
  formatShopeeCaption,
} from '@/shared/caption'
import { cn, fmtBytes } from '@/shared/format'
import { Button, ConfirmDialog, PageHeader, SectionPanel } from '@/shared/ui'
import { DiagnosticsPanel, HardwareRecommendCard } from './DiagnosticsPanel'
import {
  FFMPEG_TAB,
  FLOW_TAB,
  SECTION_ICONS,
  SETTING_FRIENDLY_LABELS,
  SYSTEM_TAB,
  SettingsFormSections,
  clampSettingNumber,
  cleanSettingText,
  normalizeSectionName,
  type SettingVal,
} from './SettingsFormSections'

export default function SettingsPage() {
  const { pushToast, openDesktopModal, privacyMode, setPrivacyMode, togglePrivacyMode } =
    useShellUI()
  const schemaQuery = useSettingsSchema()
  const valuesQuery = useSettingsValues()
  const diagQuery = useSystemDiagnostics()
  const refreshDiagMut = useRefreshSystemDiagnostics()
  const patchMut = usePatchSettings()
  const cleanupMut = useCleanupStorage()
  const webhookMut = useTestWebhook()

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
  const hwRec = diag?.hardware?.recommended ?? null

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
            {activeSection === FFMPEG_TAB && (
              <HardwareRecommendCard
                diag={diag}
                refreshing={diagQuery.isFetching || refreshDiagMut.isPending}
                onRedetect={() => void refreshDiagMut.mutateAsync()}
                onApplyRecommendation={handleApplyHardwareRecommendation}
                onOpenDesktopModal={openDesktopModal}
              />
            )}

            <SettingsFormSections
              loading={schemaQuery.isLoading}
              activeSection={activeSection}
              currentItems={currentItems}
              dirtyKeys={dirtyKeys}
              rawNumDrafts={rawNumDrafts}
              samplePreview={samplePreview}
              webhookPending={webhookMut.isPending}
              webhookFeedback={webhookFeedback}
              getValue={getValue}
              setDraftValue={setDraftValue}
              setRawNumDrafts={setRawNumDrafts}
              setDraftOverrides={setDraftOverrides}
              onClearWebhookFeedback={() => setWebhookFeedback(null)}
              onTestWebhook={() => void handleTestWebhook()}
            />

            {activeSection === SYSTEM_TAB && (
              <DiagnosticsPanel
                diag={diag}
                refreshing={diagQuery.isFetching || refreshDiagMut.isPending}
                cleanupPending={cleanupMut.isPending}
                privacyMode={privacyMode}
                secretOpen={secretOpen}
                onRecheck={() => void refreshDiagMut.mutateAsync()}
                onOpenDesktopModal={openDesktopModal}
                onRequestCleanup={() => setConfirmCleanupOpen(true)}
                onPrivacyChange={(next) => {
                  setPrivacyMode(next)
                  pushToast(
                    'info',
                    next ? 'Đã bật chế độ ẩn doanh thu.' : 'Đã tắt chế độ ẩn doanh thu.'
                  )
                }}
                onCloseSecret={() => setSecretOpen(false)}
              />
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
