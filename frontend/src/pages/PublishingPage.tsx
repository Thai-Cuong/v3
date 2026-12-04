import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  CalendarClock,
  CheckCircle2,
  Clock,
  GripVertical,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  Send,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Trash2,
  Upload,
} from 'lucide-react'
import { ApiError, apiRequest } from '@/api/client'
import { ACCOUNTS_QUERY_KEYS } from '@/api/queries/accounts'
import { useDesktopDevices } from '@/api/queries/desktop'
import {
  useBatchCreatePublishJobs,
  useCreateCampaign,
  useCreatePublishJob,
  useDeleteCampaign,
  useDeletePublishJob,
  useExecutePublishJob,
  useOutcomeReviewPublishJob,
  usePreviewPublishSlots,
  usePublishingOverview,
  useReschedulePublishJob,
  useScheduleAllCampaigns,
  useScheduleCampaign,
  useToggleCampaign,
  useUpdateCampaign,
  type PreviewPublishSlotsResponse,
  type PublishCampaignResponse,
  type PublishJobResponse,
  type PublishJobTransitionItem,
} from '@/api/queries/publishing'
import { useSettingsValues } from '@/api/queries/system'
import { CaptionVariableChips } from '@/components/CaptionVariableChips'
import {
  DEFAULT_CAPTION_TEMPLATE,
  DEFAULT_HASHTAGS,
  SHOPEE_CAPTION_MAX_LEN,
  formatShopeeCaption,
} from '@/shared/caption'
import { useStudio } from '@/shared/context'
import {
  cn,
  fmtBytes,
  fmtDuration,
  fmtShortDateTime,
  toDatetimeLocalValue,
} from '@/shared/format'
import {
  DEFAULT_LOCAL_PREVIEW_BASE,
  normalizeBase,
  probeLocalDesktopHealth,
  uploadLocalVideo,
  type LocalImportResult,
} from '@/shared/localPreview'
import { readLocationQuery } from '@/shared/router'
import {
  generateAutoSchedulePreview,
  parseHhmmToMinutes,
  todayYmd,
} from '@/shared/schedule'
import {
  Button,
  Checkbox,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  FormField,
  Input,
  MediaThumb,
  PageHeader,
  RowActionMenu,
  SectionPanel,
  SegmentedControl,
  Select,
  StatusText,
  Switch,
  Textarea,
  type ColumnSpec,
} from '@/components/ui'
import PublishJobDetailSheet, {
  formatPublishStepLabel,
  publishStatusMeta,
} from './publishing/PublishJobDetailSheet'
import SheetImportTab from './publishing/SheetImportTab'

type PubTab = 'jobs' | 'campaigns' | 'calendar' | 'sheets'
type JobStatusFilter =
  | 'ALL'
  | 'PENDING'
  | 'PUBLISHED'
  | 'DRYRUN_OK'
  | 'FAILED'
  | 'OUTCOME_UNKNOWN'

const PENDING_STATUSES = new Set([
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

function vnYmd(dateObj: Date): string {
  return VN_DATE_FMT.format(dateObj)
}

function next7VnDays(): { ymd: string; label: string; sub: string; isToday: boolean }[] {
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

function formatApiErrorMessage(err: unknown): string {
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

function buildIsoForVnDateAndTime(targetYmd: string, sourceScheduledAt?: string | null): string {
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

export default function PublishingPage() {
  const {
    pushToast,
    openVideoPreview,
    desktopOnline: ctxDesktopOnline,
    previewToken: ctxPreviewToken,
    previewAddr: ctxPreviewAddr,
  } = useStudio()
  const qc = useQueryClient()

  const initialQuery = useMemo(
    () =>
      readLocationQuery(
        typeof window !== 'undefined' ? window.location.search : '',
        typeof window !== 'undefined' ? window.location.hash : ''
      ),
    []
  )

  const [tab, setTab] = useState<PubTab>(() => {
    const t = initialQuery.tab
    if (t === 'jobs' || t === 'campaigns' || t === 'calendar' || t === 'sheets') return t
    return 'jobs'
  })
  const [statusFilter, setStatusFilter] = useState<JobStatusFilter>(() => {
    const st = (initialQuery.status || '').toUpperCase()
    if (st === 'SCHEDULED' || st === 'PENDING') return 'PENDING'
    if (st === 'FAILED' || st === 'OUTCOME_UNKNOWN' || st === 'PUBLISHED' || st === 'DRYRUN_OK') {
      return st
    }
    return 'ALL'
  })
  const [accountFilter, setAccountFilter] = useState('ALL')
  const [search, setSearch] = useState(() => initialQuery.q || initialQuery.query || '')

  // Single overview GET + shared cached settings
  const overviewQuery = usePublishingOverview()
  const overview = overviewQuery.data
  const settingsQuery = useSettingsValues()

  const effectiveDefaultHashtags = useMemo(() => {
    const raw = settingsQuery.data?.values?.['publish.default_hashtags']
    return typeof raw === 'string' && raw.trim() ? raw.trim() : DEFAULT_HASHTAGS
  }, [settingsQuery.data?.values])

  const effectiveDefaultNoCartPolicy = useMemo<'block' | 'post_without_cart'>(() => {
    const raw = settingsQuery.data?.values?.['publish.no_cart_policy']
    return raw === 'block' ? 'block' : 'post_without_cart'
  }, [settingsQuery.data?.values])

  const effectiveDefaultDailyQuota = useMemo(() => {
    const raw = Number(settingsQuery.data?.values?.['publish.default_daily_quota'] ?? 50)
    return Number.isFinite(raw) && raw >= 1 ? Math.min(200, Math.round(raw)) : 50
  }, [settingsQuery.data?.values])

  const effectiveDefaultWindowStart = useMemo(() => {
    const raw = settingsQuery.data?.values?.['publish.default_window_start']
    return typeof raw === 'string' && /^\d{2}:\d{2}$/.test(raw.trim()) ? raw.trim() : '08:00'
  }, [settingsQuery.data?.values])

  const effectiveDefaultWindowEnd = useMemo(() => {
    const raw = settingsQuery.data?.values?.['publish.default_window_end']
    return typeof raw === 'string' && /^\d{2}:\d{2}$/.test(raw.trim()) ? raw.trim() : '22:00'
  }, [settingsQuery.data?.values])

  const effectiveCaptionTemplate = useMemo(() => {
    const raw = settingsQuery.data?.values?.['publish.caption_template']
    return typeof raw === 'string' && raw.trim() ? raw.trim() : DEFAULT_CAPTION_TEMPLATE
  }, [settingsQuery.data?.values])

  const jobs = useMemo(() => overview?.jobs ?? [], [overview?.jobs])
  const campaigns = useMemo(() => overview?.campaigns ?? [], [overview?.campaigns])
  const accounts = useMemo(() => overview?.accounts ?? [], [overview?.accounts])
  const channels = useMemo(() => overview?.channels ?? [], [overview?.channels])
  const readyVideos = useMemo(() => overview?.ready_videos ?? [], [overview?.ready_videos])

  const readyVideoById = useMemo(() => {
    const map = new Map<string, (typeof readyVideos)[number]>()
    for (const v of readyVideos) {
      map.set(v.video_id, v)
    }
    return map
  }, [readyVideos])

  // Mutations
  const createJobMut = useCreatePublishJob()
  const batchCreateJobsMut = useBatchCreatePublishJobs()
  const previewSlotsMut = usePreviewPublishSlots()
  const rescheduleMut = useReschedulePublishJob()
  const deleteJobMut = useDeletePublishJob()
  const executeJobMut = useExecutePublishJob()
  const outcomeReviewMut = useOutcomeReviewPublishJob()
  const createCampMut = useCreateCampaign()
  const updateCampMut = useUpdateCampaign()
  const deleteCampMut = useDeleteCampaign()
  const toggleCampMut = useToggleCampaign()
  const scheduleCampMut = useScheduleCampaign()
  const scheduleAllMut = useScheduleAllCampaigns()

  // Calendar account filter & drag-drop state
  const [calendarAccountId, setCalendarAccountId] = useState<string>('')
  const [draggingJobId, setDraggingJobId] = useState<string | null>(null)
  const [dragOverYmd, setDragOverYmd] = useState<string | null>(null)

  // Detail SideSheet
  const [detailJobId, setDetailJobId] = useState<string | null>(null)
  const [transitionsByJobId, setTransitionsByJobId] = useState<
    Record<string, PublishJobTransitionItem[]>
  >({})
  const [dryRunReport, setDryRunReport] = useState<{
    jobId: string
    steps: string[]
  } | null>(null)

  const recordJobTransitions = (job: PublishJobResponse | null | undefined) => {
    if (job && Array.isArray(job.transitions) && job.transitions.length > 0) {
      setTransitionsByJobId((prev) => ({ ...prev, [job.id]: job.transitions! }))
    }
  }

  // Create Job Modal (Single + Multi-video Batch)
  const [jobModalOpen, setJobModalOpen] = useState(false)
  const [jobAccountId, setJobAccountId] = useState('')
  const [jobVideoId, setJobVideoId] = useState('')
  const [jobBatchVideoIds, setJobBatchVideoIds] = useState<string[]>([])
  const [jobBatchDate, setJobBatchDate] = useState(() => todayYmd())
  const [jobBatchStart, setJobBatchStart] = useState('08:00')
  const [jobBatchEnd, setJobBatchEnd] = useState('22:00')
  const [jobBatchJitter, setJobBatchJitter] = useState('15')
  const [jobBatchSeed, setJobBatchSeed] = useState(1)
  const [jobBatchRemotePreview, setJobBatchRemotePreview] =
    useState<PreviewPublishSlotsResponse | null>(null)
  const [jobLocalAssetId, setJobLocalAssetId] = useState('')
  const [jobCaption, setJobCaption] = useState(DEFAULT_CAPTION_TEMPLATE)
  const [jobCaptionDirty, setJobCaptionDirty] = useState(false)
  const [jobScheduleMode, setJobScheduleMode] = useState<'schedule' | 'now'>('schedule')
  const [jobScheduledAt, setJobScheduledAt] = useState('')
  const [jobAttachCart, setJobAttachCart] = useState(true)
  const [jobNoCartPolicy, setJobNoCartPolicy] = useState<'block' | 'post_without_cart'>('block')
  const [jobNoCartDirty, setJobNoCartDirty] = useState(false)
  const [jobFormError, setJobFormError] = useState('')
  const jobCaptionRef = useRef<HTMLTextAreaElement | null>(null)

  // Local MP4 import
  const localMp4InputRef = useRef<HTMLInputElement | null>(null)
  const [uploadingLocalMp4, setUploadingLocalMp4] = useState(false)
  const [localUploadInfo, setLocalUploadInfo] = useState<
    (LocalImportResult & { file_name: string; machine_id?: string }) | null
  >(null)
  const [localUploadError, setLocalUploadError] = useState('')

  const desktopDevicesQuery = useDesktopDevices(jobModalOpen)
  const activeOnlineDevice = useMemo(
    () => (desktopDevicesQuery.data?.items ?? []).find((d) => d.online) ?? null,
    [desktopDevicesQuery.data?.items]
  )
  const localDesktopOnline = activeOnlineDevice !== null || ctxDesktopOnline
  const localPreviewToken = activeOnlineDevice?.preview_token || ctxPreviewToken
  const localPreviewAddr =
    activeOnlineDevice?.preview_addr || ctxPreviewAddr || DEFAULT_LOCAL_PREVIEW_BASE

  // Reschedule Modal (time + caption <= 150 chars)
  const [rescheduleTarget, setRescheduleTarget] = useState<PublishJobResponse | null>(null)
  const [rescheduleValue, setRescheduleValue] = useState('')
  const [rescheduleCaption, setRescheduleCaption] = useState('')
  const [rescheduleError, setRescheduleError] = useState('')
  const rescheduleCaptionRef = useRef<HTMLTextAreaElement | null>(null)

  // Outcome Review Modal (OUTCOME_UNKNOWN)
  const [outcomeTarget, setOutcomeTarget] = useState<PublishJobResponse | null>(null)
  const [outcomeDecision, setOutcomeDecision] = useState<'PUBLISHED' | 'FAILED'>('PUBLISHED')
  const [outcomePostId, setOutcomePostId] = useState('')
  const [outcomePostUrl, setOutcomePostUrl] = useState('')
  const [outcomeNote, setOutcomeNote] = useState('')
  const [outcomeError, setOutcomeError] = useState('')

  // Auto-Schedule Modal (Lịch tự động — ZERO "Chiến dịch")
  const [campModalOpen, setCampModalOpen] = useState(false)
  const [editingCamp, setEditingCamp] = useState<PublishCampaignResponse | null>(null)
  const [campName, setCampName] = useState('')
  const [campAccountId, setCampAccountId] = useState('')
  const [campChannels, setCampChannels] = useState<string[]>([])
  const [campDailyQuota, setCampDailyQuota] = useState('5')
  const [campStart, setCampStart] = useState('08:00')
  const [campEnd, setCampEnd] = useState('22:00')
  const [campJitter, setCampJitter] = useState('15')
  const [campPreviewSeed, setCampPreviewSeed] = useState(1)
  const [campRemotePreview, setCampRemotePreview] =
    useState<PreviewPublishSlotsResponse | null>(null)
  const [campCaption, setCampCaption] = useState(DEFAULT_CAPTION_TEMPLATE)
  const [campCaptionDirty, setCampCaptionDirty] = useState(false)
  const [campAutoAttach, setCampAutoAttach] = useState(true)
  const [campNoCartPolicy, setCampNoCartPolicy] = useState<'block' | 'post_without_cart'>('block')
  const [campNoCartDirty, setCampNoCartDirty] = useState(false)
  const [campEnabled, setCampEnabled] = useState(true)
  const [campError, setCampError] = useState('')
  const [scheduleFeedback, setScheduleFeedback] = useState<string | null>(null)
  const campCaptionRef = useRef<HTMLTextAreaElement | null>(null)

  // Delete Confirmation
  const [deleteTarget, setDeleteTarget] = useState<{
    kind: 'job' | 'campaign'
    id: string
    label: string
  } | null>(null)

  const detailJob = useMemo(() => {
    if (!detailJobId) return null
    const found = jobs.find((j) => j.id === detailJobId) ?? null
    if (!found) return null
    const cached = transitionsByJobId[found.id]
    if ((!found.transitions || found.transitions.length === 0) && cached && cached.length > 0) {
      return { ...found, transitions: cached }
    }
    return found
  }, [jobs, detailJobId, transitionsByJobId])

  const detailAccount = useMemo(
    () => (detailJob ? accounts.find((a) => a.id === detailJob.account_id) ?? null : null),
    [accounts, detailJob]
  )

  const selectedReadyVideo = useMemo(
    () => readyVideos.find((v) => v.video_id === jobVideoId) ?? null,
    [readyVideos, jobVideoId]
  )

  useEffect(() => {
    if (jobModalOpen && !jobCaptionDirty) {
      setJobCaption(effectiveCaptionTemplate)
    }
  }, [jobModalOpen, jobCaptionDirty, effectiveCaptionTemplate])

  useEffect(() => {
    if (campModalOpen && !editingCamp && !campCaptionDirty) {
      setCampCaption(effectiveCaptionTemplate)
    }
  }, [campModalOpen, editingCamp, campCaptionDirty, effectiveCaptionTemplate])

  const captionPreview = useMemo(() => {
    const firstProdTitle = selectedReadyVideo?.matched_products?.[0]?.title || ''
    return formatShopeeCaption({
      template: jobCaption,
      productTitle: firstProdTitle,
      videoCaption: selectedReadyVideo?.description || '',
      products: selectedReadyVideo?.matched_products,
      channelHandle: selectedReadyVideo?.channel_handle || '',
      defaultHashtags: effectiveDefaultHashtags,
      maxLength: SHOPEE_CAPTION_MAX_LEN,
    })
  }, [jobCaption, selectedReadyVideo, effectiveDefaultHashtags])

  const campCaptionPreview = useMemo(
    () =>
      formatShopeeCaption({
        template: campCaption,
        productTitle: 'Sản phẩm Shopee nổi bật',
        videoCaption: 'Video review sản phẩm',
        defaultHashtags: effectiveDefaultHashtags,
        maxLength: SHOPEE_CAPTION_MAX_LEN,
      }),
    [campCaption, effectiveDefaultHashtags]
  )

  const counts = useMemo(
    () => ({
      all: jobs.length,
      pending: jobs.filter((j) => PENDING_STATUSES.has(j.status)).length,
      published: jobs.filter((j) => j.status === 'PUBLISHED').length,
      dryrun: jobs.filter((j) => j.status === 'DRYRUN_OK').length,
      failed: jobs.filter((j) => j.status === 'FAILED').length,
      unknown: jobs.filter((j) => j.status === 'OUTCOME_UNKNOWN').length,
    }),
    [jobs]
  )

  const filteredJobs = useMemo(() => {
    const q = search.trim().toLowerCase()
    return jobs.filter((j) => {
      if (statusFilter === 'PENDING' && !PENDING_STATUSES.has(j.status)) return false
      if (statusFilter === 'PUBLISHED' && j.status !== 'PUBLISHED') return false
      if (statusFilter === 'DRYRUN_OK' && j.status !== 'DRYRUN_OK') return false
      if (statusFilter === 'FAILED' && j.status !== 'FAILED') return false
      if (statusFilter === 'OUTCOME_UNKNOWN' && j.status !== 'OUTCOME_UNKNOWN') return false
      if (accountFilter !== 'ALL' && j.account_id !== accountFilter) return false
      if (q) {
        const hay = `${j.account_name} ${j.caption} ${j.video_id || ''} ${j.error_code} ${j.published_post_id}`.toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
  }, [jobs, statusFilter, accountFilter, search])

  const calendarAccountJobCounts = useMemo(() => {
    const days = new Set(next7VnDays().map((d) => d.ymd))
    const map: Record<string, number> = {}
    for (const j of jobs) {
      const ymd = j.target_date || (j.scheduled_at ? vnYmd(new Date(j.scheduled_at)) : '')
      if (!days.has(ymd)) continue
      map[j.account_id] = (map[j.account_id] || 0) + 1
    }
    return map
  }, [jobs])

  useEffect(() => {
    if (calendarAccountId) return
    const firstWithJobs = accounts.find((a) => (calendarAccountJobCounts[a.id] || 0) > 0)
    if (firstWithJobs) {
      setCalendarAccountId(firstWithJobs.id)
    } else if (accounts.length > 0) {
      setCalendarAccountId('ALL')
    }
  }, [accounts, calendarAccountJobCounts, calendarAccountId])

  const effectiveCalendarAccount = calendarAccountId || 'ALL'

  const calendarDays = useMemo(() => {
    const days = next7VnDays()
    return days.map((day) => {
      const dayJobs = jobs
        .filter((j) => {
          if (effectiveCalendarAccount !== 'ALL' && j.account_id !== effectiveCalendarAccount) {
            return false
          }
          if (j.target_date) return j.target_date === day.ymd
          if (j.scheduled_at) return vnYmd(new Date(j.scheduled_at)) === day.ymd
          return false
        })
        .sort((a, b) => {
          const ta = a.scheduled_at ? new Date(a.scheduled_at).getTime() : 0
          const tb = b.scheduled_at ? new Date(b.scheduled_at).getTime() : 0
          return ta - tb
        })
      return { ...day, jobs: dayJobs }
    })
  }, [jobs, effectiveCalendarAccount])

  // Local + Backend preview slots for Lịch tự động modal
  const campCountNum = Math.max(1, Math.min(100, Number(campDailyQuota) || 5))
  const campJitterNum = Math.max(0, Math.min(60, Number(campJitter) || 0))
  const campLocalPreview = useMemo(
    () =>
      generateAutoSchedulePreview(
        todayYmd(),
        campCountNum,
        campStart || '08:00',
        campEnd || '22:00',
        campJitterNum,
        campPreviewSeed
      ),
    [campCountNum, campStart, campEnd, campJitterNum, campPreviewSeed]
  )

  const previewSlotsMutRef = useRef(previewSlotsMut.mutateAsync)
  previewSlotsMutRef.current = previewSlotsMut.mutateAsync

  useEffect(() => {
    if (!campModalOpen) return
    const startH = Math.floor(parseHhmmToMinutes(campStart || '08:00', 480) / 60)
    const rawEndH = Math.ceil(parseHhmmToMinutes(campEnd || '22:00', 1320) / 60)
    const endH = rawEndH > startH ? Math.min(24, rawEndH) : Math.min(24, startH + 1)
    let cancelled = false
    const timer = window.setTimeout(() => {
      void previewSlotsMutRef
        .current({
          target_date: todayYmd(),
          start_hour: startH,
          end_hour: endH,
          start_time_hhmm: campStart || '08:00',
          end_time_hhmm: campEnd || '22:00',
          count: campCountNum,
          jitter_minutes: campJitterNum,
          seed: campPreviewSeed,
        })
        .then((res) => {
          if (!cancelled) setCampRemotePreview(res)
        })
        .catch(() => {
          if (!cancelled) setCampRemotePreview(null)
        })
    }, 120)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [campModalOpen, campCountNum, campStart, campEnd, campJitterNum, campPreviewSeed])

  const campPreviewDisplayTimes =
    campRemotePreview && campRemotePreview.display_times.length > 0
      ? campRemotePreview.display_times
      : campLocalPreview.displayTimes
  const campTooDense = campRemotePreview
    ? campRemotePreview.too_dense
    : campLocalPreview.summary.tooDense
  const campSummaryMessage =
    campRemotePreview?.warning ||
    campRemotePreview?.summary_text ||
    campLocalPreview.summary.summaryText

  // Local + Backend preview slots for Batch Create Jobs modal
  const batchCountNum = jobBatchVideoIds.length
  const batchJitterNum = Math.max(0, Math.min(60, Number(jobBatchJitter) || 0))
  const jobBatchLocalPreview = useMemo(
    () =>
      generateAutoSchedulePreview(
        jobBatchDate || todayYmd(),
        batchCountNum,
        jobBatchStart || '08:00',
        jobBatchEnd || '22:00',
        batchJitterNum,
        jobBatchSeed
      ),
    [jobBatchDate, batchCountNum, jobBatchStart, jobBatchEnd, batchJitterNum, jobBatchSeed]
  )

  useEffect(() => {
    if (!jobModalOpen || batchCountNum <= 1) {
      setJobBatchRemotePreview(null)
      return
    }
    const startH = Math.floor(parseHhmmToMinutes(jobBatchStart || '08:00', 480) / 60)
    const rawEndH = Math.ceil(parseHhmmToMinutes(jobBatchEnd || '22:00', 1320) / 60)
    const endH = rawEndH > startH ? Math.min(24, rawEndH) : Math.min(24, startH + 1)
    let cancelled = false
    const timer = window.setTimeout(() => {
      void previewSlotsMutRef
        .current({
          target_date: jobBatchDate || todayYmd(),
          start_hour: startH,
          end_hour: endH,
          start_time_hhmm: jobBatchStart || '08:00',
          end_time_hhmm: jobBatchEnd || '22:00',
          count: batchCountNum,
          jitter_minutes: batchJitterNum,
          seed: jobBatchSeed,
        })
        .then((res) => {
          if (!cancelled) setJobBatchRemotePreview(res)
        })
        .catch(() => {
          if (!cancelled) setJobBatchRemotePreview(null)
        })
    }, 120)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [
    jobModalOpen,
    batchCountNum,
    jobBatchDate,
    jobBatchStart,
    jobBatchEnd,
    batchJitterNum,
    jobBatchSeed,
  ])

  const batchPreviewDisplayTimes =
    jobBatchRemotePreview && jobBatchRemotePreview.display_times.length > 0
      ? jobBatchRemotePreview.display_times
      : jobBatchLocalPreview.displayTimes
  const batchPreviewIsoSlots = useMemo(() => {
    if (jobBatchRemotePreview && jobBatchRemotePreview.slots.length === batchCountNum) {
      return jobBatchRemotePreview.slots.map((s) =>
        /^\d{1,2}:\d{2}$/.test(s)
          ? new Date(`${jobBatchDate || todayYmd()}T${s.padStart(5, '0')}:00+07:00`).toISOString()
          : s
      )
    }
    return jobBatchLocalPreview.slotsIso
  }, [jobBatchRemotePreview, batchCountNum, jobBatchDate, jobBatchLocalPreview.slotsIso])
  const batchTooDense = jobBatchRemotePreview
    ? jobBatchRemotePreview.too_dense
    : jobBatchLocalPreview.summary.tooDense
  const batchSummaryMessage =
    jobBatchRemotePreview?.warning ||
    jobBatchRemotePreview?.summary_text ||
    jobBatchLocalPreview.summary.summaryText

  const handleCalendarDrop = async (targetYmd: string, jobId: string) => {
    setDraggingJobId(null)
    setDragOverYmd(null)
    const job = jobs.find((j) => j.id === jobId)
    if (!job) return
    const currentYmd = job.target_date || (job.scheduled_at ? vnYmd(new Date(job.scheduled_at)) : '')
    if (currentYmd === targetYmd) return
    const nextIso = buildIsoForVnDateAndTime(targetYmd, job.scheduled_at)
    try {
      const updated = await rescheduleMut.mutateAsync({
        jobId: job.id,
        body: { scheduled_at: nextIso },
      })
      recordJobTransitions(updated)
      pushToast('success', `Đã dời lịch bài đăng sang ngày ${targetYmd}.`)
    } catch (err) {
      pushToast('error', formatApiErrorMessage(err))
    }
  }

  const resolveAccountPolicy = (accId: string): 'block' | 'post_without_cart' => {
    const found = accounts.find((a) => a.id === accId)
    if (found?.no_cart_policy === 'block') return 'block'
    if (found?.no_cart_policy === 'post_without_cart') return 'post_without_cart'
    return effectiveDefaultNoCartPolicy
  }

  const openCreateJobModal = () => {
    const defaultAcc = accounts[0]
    setJobAccountId(defaultAcc?.id || '')
    setJobVideoId(readyVideos[0]?.video_id || '')
    setJobBatchVideoIds([])
    setJobBatchDate(todayYmd())
    setJobBatchStart(effectiveDefaultWindowStart)
    setJobBatchEnd(effectiveDefaultWindowEnd)
    setJobBatchJitter('10')
    setJobBatchSeed((s) => s + 1)
    setJobBatchRemotePreview(null)
    setJobLocalAssetId('')
    setLocalUploadInfo(null)
    setLocalUploadError('')
    setUploadingLocalMp4(false)
    setJobCaption(effectiveCaptionTemplate)
    setJobCaptionDirty(false)
    setJobScheduleMode('schedule')
    const nextHour = new Date(Date.now() + 3600_000)
    setJobScheduledAt(toDatetimeLocalValue(nextHour.toISOString()))
    setJobAttachCart(true)
    setJobNoCartPolicy(resolveAccountPolicy(defaultAcc?.id || ''))
    setJobNoCartDirty(false)
    setJobFormError('')
    setJobModalOpen(true)
  }

  const handleLocalMp4Pick = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    setLocalUploadError('')
    if (!localDesktopOnline || !localPreviewToken) {
      const msg = 'Vui lòng mở App máy tính (ShopeeVideo.exe) trước khi tải file MP4 từ máy.'
      setLocalUploadError(msg)
      pushToast('warning', msg)
      return
    }
    setUploadingLocalMp4(true)
    try {
      const onlineDevices = (desktopDevicesQuery.data?.items ?? []).filter((d) => d.online)
      let uploadToken = localPreviewToken
      let uploadAddr = localPreviewAddr
      let uploadMachineId = activeOnlineDevice?.machine_id || ''

      // Trap #1 guard: auto-detect which PC's ShopeeVideo.exe is running locally on THIS browser machine
      if (onlineDevices.length > 0) {
        const candidateBases = Array.from(
          new Set([
            ...onlineDevices.map((d) => normalizeBase(d.preview_addr || DEFAULT_LOCAL_PREVIEW_BASE)),
            DEFAULT_LOCAL_PREVIEW_BASE,
          ])
        )
        let probedMachineId = ''
        let probedBase = ''
        for (const candidate of candidateBases) {
          const probe = await probeLocalDesktopHealth(candidate)
          if (probe.ok) {
            probedBase = probe.base
            probedMachineId = probe.machine_id
            break
          }
        }
        if (probedMachineId) {
          const matched = onlineDevices.find((d) => d.machine_id === probedMachineId)
          if (!matched || !matched.preview_token) {
            throw new Error(
              'App ShopeeVideo.exe trên máy tính này chưa kết nối với tài khoản hiện tại. Vui lòng ghép nối máy này trước khi tải MP4.'
            )
          }
          uploadToken = matched.preview_token
          uploadAddr = probedBase || matched.preview_addr || DEFAULT_LOCAL_PREVIEW_BASE
          uploadMachineId = matched.machine_id
        } else if (onlineDevices.length > 1) {
          throw new Error(
            'Bạn đang kết nối nhiều máy tính nhưng không nhận diện được ShopeeVideo.exe cục bộ trên máy này. Hãy cập nhật và mở ShopeeVideo.exe v3.0.0 trên máy này.'
          )
        }
      }

      const res = await uploadLocalVideo(file, uploadToken, uploadAddr)
      setLocalUploadInfo({ ...res, file_name: file.name, machine_id: uploadMachineId || undefined })
      setJobLocalAssetId(res.asset_id)
      setJobVideoId('')
      pushToast('success', `Đã tải "${file.name}" vào máy tính (${res.asset_id})`)
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err)
      setLocalUploadError(msg)
      pushToast('error', msg)
    } finally {
      setUploadingLocalMp4(false)
    }
  }

  const handleCreateJobSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setJobFormError('')
    if (!jobAccountId) {
      setJobFormError('Vui lòng chọn tài khoản Shopee.')
      return
    }
    const isBatch = jobBatchVideoIds.length > 1
    if (!isBatch && !jobVideoId && !jobLocalAssetId.trim()) {
      setJobFormError('Vui lòng chọn video hoặc tải file MP4 từ máy tính.')
      return
    }

    try {
      const selectedAcc = accounts.find((a) => a.id === jobAccountId)
      if (jobNoCartDirty && selectedAcc && selectedAcc.no_cart_policy !== jobNoCartPolicy) {
        await apiRequest(`/accounts/${encodeURIComponent(jobAccountId)}`, {
          method: 'PATCH',
          body: { no_cart_policy: jobNoCartPolicy },
        })
        void qc.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEYS.root })
      }

      if (isBatch) {
        const res = await batchCreateJobsMut.mutateAsync({
          account_id: jobAccountId,
          video_ids: jobBatchVideoIds,
          target_date: jobBatchDate || todayYmd(),
          start_time_hhmm: jobBatchStart || '08:00',
          end_time_hhmm: jobBatchEnd || '22:00',
          jitter_minutes: batchJitterNum,
          scheduled_slots: batchPreviewIsoSlots,
          caption_template: jobCaption.trim() || effectiveCaptionTemplate,
          auto_attach_product: jobAttachCart,
          no_cart_policy: jobNoCartPolicy,
        })
        pushToast(
          res.skipped_count > 0 ? 'warning' : 'success',
          `Đã tạo ${res.created_count} bài đăng${
            res.skipped_count > 0 ? ` (bỏ qua ${res.skipped_count})` : ''
          }.`
        )
        setJobModalOpen(false)
        return
      }

      const products =
        jobAttachCart && selectedReadyVideo?.matched_products
          ? selectedReadyVideo.matched_products.slice(0, 5).map((p) => ({
              item_id: p.item_id,
              shop_id: p.shop_id || '',
              title: p.title || '',
              custom_name: p.custom_name || '',
              image_url: p.image_url || '',
              price_vnd: p.price_vnd ?? 0,
              comm_rate: p.comm_rate ?? 0,
              shop_name: p.shop_name || '',
              offer_link: p.offer_link || '',
              source_tab: p.source_tab ?? 2,
              mcn_campaign_token: p.mcn_campaign_token || '',
            }))
          : []

      let scheduledIso: string | null = null
      if (jobScheduleMode === 'schedule' && jobScheduledAt) {
        const parsed = new Date(jobScheduledAt)
        if (!Number.isNaN(parsed.getTime())) {
          scheduledIso = parsed.toISOString()
        }
      }

      const created = await createJobMut.mutateAsync({
        account_id: jobAccountId,
        video_id: jobVideoId || null,
        local_asset_id:
          jobLocalAssetId.trim() ||
          selectedReadyVideo?.latest_render_asset_id ||
          selectedReadyVideo?.asset_id ||
          '',
        target_machine_id:
          jobLocalAssetId.trim() && localUploadInfo?.machine_id
            ? localUploadInfo.machine_id
            : undefined,
        caption: captionPreview.text || jobCaption,
        products,
        scheduled_at: scheduledIso,
      })
      recordJobTransitions(created)
      pushToast('success', `Đã tạo bài đăng #${created.video_id || created.id.slice(0, 8)}`)
      setJobModalOpen(false)
    } catch (err) {
      const msg = formatApiErrorMessage(err)
      setJobFormError(msg)
      pushToast('error', msg)
    }
  }

  const handleExecuteJob = useCallback(
    async (job: PublishJobResponse, dryRun: boolean) => {
      try {
        const res = await executeJobMut.mutateAsync({ jobId: job.id, dryRun })
        recordJobTransitions(res.job)
        if (dryRun) {
          const steps = res.steps_completed ?? []
          setDryRunReport({ jobId: job.id, steps })
          pushToast('success', `Chạy thử OK · Đã kiểm tra ${steps.length} bước.`)
        } else {
          pushToast(
            res.ok ? 'success' : 'warning',
            res.ok
              ? `Đã gửi đăng bài #${job.video_id || job.id.slice(0, 8)} thành công.`
              : `Tác vụ đăng kết thúc với trạng thái ${
                  publishStatusMeta(res.job?.status || 'FAILED').label
                }.`
          )
        }
      } catch (err) {
        pushToast('error', formatApiErrorMessage(err))
      }
    },
    [executeJobMut, pushToast]
  )

  const openRescheduleModal = useCallback((job: PublishJobResponse) => {
    setRescheduleTarget(job)
    setRescheduleValue(
      job.scheduled_at
        ? toDatetimeLocalValue(job.scheduled_at)
        : toDatetimeLocalValue(new Date(Date.now() + 3600_000).toISOString())
    )
    setRescheduleCaption(job.caption || '')
    setRescheduleError('')
  }, [])

  const handleRescheduleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!rescheduleTarget || !rescheduleValue) return
    setRescheduleError('')
    const dt = new Date(rescheduleValue)
    if (Number.isNaN(dt.getTime())) {
      setRescheduleError('Thời gian hẹn đăng không hợp lệ.')
      return
    }
    try {
      const updated = await rescheduleMut.mutateAsync({
        jobId: rescheduleTarget.id,
        body: {
          scheduled_at: dt.toISOString(),
          caption: rescheduleCaption.trim().slice(0, SHOPEE_CAPTION_MAX_LEN),
        },
      })
      recordJobTransitions(updated)
      pushToast('success', 'Đã cập nhật lịch đăng và mô tả thành công.')
      setRescheduleTarget(null)
    } catch (err) {
      const msg = formatApiErrorMessage(err)
      setRescheduleError(msg)
      pushToast('error', msg)
    }
  }

  const openOutcomeReviewModal = useCallback((job: PublishJobResponse) => {
    setOutcomeTarget(job)
    setOutcomeDecision('PUBLISHED')
    setOutcomePostId(job.published_post_id || '')
    setOutcomePostUrl(job.published_post_url || '')
    setOutcomeNote('')
    setOutcomeError('')
  }, [])

  const handleOutcomeReviewSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!outcomeTarget) return
    setOutcomeError('')
    if (outcomeDecision === 'PUBLISHED' && !outcomePostId.trim()) {
      setOutcomeError('Vui lòng nhập Mã bài đăng Shopee khi xác nhận Đã đăng.')
      return
    }
    try {
      const updated = await outcomeReviewMut.mutateAsync({
        jobId: outcomeTarget.id,
        body: {
          decision: outcomeDecision,
          post_id: outcomePostId.trim(),
          published_post_id: outcomePostId.trim(),
          published_post_url: outcomePostUrl.trim(),
          note: outcomeNote.trim(),
        },
      })
      recordJobTransitions(updated)
      pushToast(
        'success',
        outcomeDecision === 'PUBLISHED'
          ? 'Đã xác nhận bài đăng thành công trên Shopee.'
          : 'Đã chuyển sang trạng thái lỗi để thử lại.'
      )
      setOutcomeTarget(null)
    } catch (err) {
      const msg = formatApiErrorMessage(err)
      setOutcomeError(msg)
      pushToast('error', msg)
    }
  }

  const openCampaignModal = (camp?: PublishCampaignResponse) => {
    setCampError('')
    setCampNoCartDirty(false)
    setCampCaptionDirty(false)
    setCampRemotePreview(null)
    setCampPreviewSeed((s) => s + 1)
    if (camp) {
      setEditingCamp(camp)
      setCampName(camp.name)
      setCampAccountId(camp.account_id)
      setCampChannels(camp.channel_handles ?? [])
      setCampDailyQuota(String(camp.daily_quota ?? effectiveDefaultDailyQuota))
      setCampStart(camp.start_time_hhmm || effectiveDefaultWindowStart)
      setCampEnd(camp.end_time_hhmm || effectiveDefaultWindowEnd)
      setCampJitter(String(camp.jitter_minutes ?? 10))
      setCampCaption(camp.caption_template || effectiveCaptionTemplate)
      setCampAutoAttach(Boolean(camp.auto_attach_product))
      setCampNoCartPolicy(resolveAccountPolicy(camp.account_id))
      setCampEnabled(Boolean(camp.enabled))
    } else {
      const defaultAccId = accounts[0]?.id || ''
      setEditingCamp(null)
      setCampName('')
      setCampAccountId(defaultAccId)
      setCampChannels([])
      setCampDailyQuota(String(effectiveDefaultDailyQuota))
      setCampStart(effectiveDefaultWindowStart)
      setCampEnd(effectiveDefaultWindowEnd)
      setCampJitter('10')
      setCampCaption(effectiveCaptionTemplate)
      setCampAutoAttach(true)
      setCampNoCartPolicy(resolveAccountPolicy(defaultAccId))
      setCampEnabled(true)
    }
    setCampModalOpen(true)
  }

  const handleCampaignSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setCampError('')
    if (!campName.trim() || !campAccountId) {
      setCampError('Vui lòng nhập tên lịch tự động và chọn tài khoản Shopee.')
      return
    }
    const payload = {
      name: campName.trim(),
      account_id: campAccountId,
      channel_handles: campChannels,
      daily_quota: Math.max(1, Math.min(200, Number(campDailyQuota) || effectiveDefaultDailyQuota)),
      start_time_hhmm: campStart || effectiveDefaultWindowStart,
      end_time_hhmm: campEnd || effectiveDefaultWindowEnd,
      jitter_minutes: Math.max(0, Math.min(60, Number(campJitter) || 0)),
      caption_template: campCaption.trim() || effectiveCaptionTemplate,
      auto_attach_product: campAutoAttach,
      enabled: campEnabled,
      auto_schedule_today: campEnabled,
    }
    try {
      const selectedAcc = accounts.find((a) => a.id === campAccountId)
      if (campNoCartDirty && selectedAcc && selectedAcc.no_cart_policy !== campNoCartPolicy) {
        await apiRequest(`/accounts/${encodeURIComponent(campAccountId)}`, {
          method: 'PATCH',
          body: { no_cart_policy: campNoCartPolicy },
        })
        void qc.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEYS.root })
      }
      if (editingCamp) {
        await updateCampMut.mutateAsync({ campaignId: editingCamp.id, body: payload })
        pushToast('success', `Đã cập nhật lịch tự động "${payload.name}".`)
      } else {
        const created = await createCampMut.mutateAsync(payload)
        const scheduledNote =
          typeof created.last_scheduled_count === 'number' && created.last_scheduled_count > 0
            ? ` (tự động lên lịch ${created.last_scheduled_count} bài hôm nay)`
            : ''
        pushToast('success', `Đã tạo lịch tự động "${payload.name}"${scheduledNote}.`)
      }
      setCampModalOpen(false)
    } catch (err) {
      const msg = formatApiErrorMessage(err)
      setCampError(msg)
      pushToast('error', msg)
    }
  }

  const handleToggleCampaign = async (camp: PublishCampaignResponse, nextEnabled: boolean) => {
    try {
      await toggleCampMut.mutateAsync({
        campaignId: camp.id,
        body: { enabled: nextEnabled, auto_schedule_today: nextEnabled },
      })
      pushToast('success', `${nextEnabled ? 'Đã bật' : 'Đã tạm dừng'} lịch tự động "${camp.name}".`)
    } catch (err) {
      pushToast('error', formatApiErrorMessage(err))
    }
  }

  const handleScheduleCampaign = async (camp: PublishCampaignResponse) => {
    setScheduleFeedback(null)
    try {
      const res = await scheduleCampMut.mutateAsync({ campaignId: camp.id, body: {} })
      const summary = `Lịch tự động "${camp.name}" (${res.target_date}): tạo ${res.created_count} bài · bỏ qua ${res.skipped_count} · hết lượt đăng ngày ${res.quota_blocked_count}.`
      setScheduleFeedback(summary)
      pushToast(res.quota_blocked_count > 0 ? 'warning' : 'success', summary)
    } catch (err) {
      const msg = formatApiErrorMessage(err)
      setScheduleFeedback(msg)
      pushToast('error', msg)
    }
  }

  const handleScheduleAll = async () => {
    setScheduleFeedback(null)
    try {
      const res = await scheduleAllMut.mutateAsync({})
      const summary = `Lên lịch tất cả (${res.target_date}): xử lý ${res.campaigns_processed} lịch tự động · tạo mới ${res.total_created} bài · hết lượt đăng ngày ${res.total_quota_blocked}.`
      setScheduleFeedback(summary)
      pushToast(res.total_quota_blocked > 0 ? 'warning' : 'success', summary)
    } catch (err) {
      const msg = formatApiErrorMessage(err)
      setScheduleFeedback(msg)
      pushToast('error', msg)
    }
  }

  const handleConfirmDelete = async () => {
    if (!deleteTarget) return
    try {
      if (deleteTarget.kind === 'job') {
        await deleteJobMut.mutateAsync(deleteTarget.id)
        if (detailJobId === deleteTarget.id) setDetailJobId(null)
        pushToast('success', `Đã xóa bài đăng ${deleteTarget.label}.`)
      } else {
        await deleteCampMut.mutateAsync(deleteTarget.id)
        pushToast('success', `Đã xóa lịch tự động "${deleteTarget.label}".`)
      }
      setDeleteTarget(null)
    } catch (err) {
      pushToast('error', formatApiErrorMessage(err))
    }
  }

  const jobColumns = useMemo<ColumnSpec<PublishJobResponse>[]>(
    () => [
      {
        id: 'video',
        header: 'Video đăng',
        width: '26%',
        cell: (j) => {
          const readyVid = j.video_id ? readyVideoById.get(j.video_id) : undefined
          const thumbSrc = readyVid?.cover_url || j.products?.[0]?.image_url || ''
          return (
            <div className="flex min-w-0 items-center gap-3">
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation()
                  openVideoPreview({
                    videoId: j.video_id || j.id.slice(0, 8),
                    caption: j.caption || '',
                    handle: readyVid?.channel_handle || 'shopee',
                    thumbnailUrl: thumbSrc,
                    durationSeconds: readyVid?.duration_sec || 0,
                    productTitle: j.products?.[0]?.title,
                    localAssetId: j.local_asset_id || undefined,
                  })
                }}
                className="group relative h-14 w-10 shrink-0 overflow-hidden rounded-md border border-line bg-slate-900"
                title="Xem trước video"
              >
                <MediaThumb src={thumbSrc} alt={j.video_id || j.id} className="h-full w-full" />
                <span className="absolute inset-0 flex items-center justify-center bg-black/35 opacity-0 transition-opacity group-hover:opacity-100">
                  <Play className="h-3.5 w-3.5 text-white" />
                </span>
              </button>
              <div className="min-w-0" title={`ID: ${j.video_id || j.id}`}>
                <div className="line-clamp-2 text-[13px] font-semibold text-ink">
                  {j.caption || `Video #${j.video_id || j.id.slice(0, 8)}`}
                </div>
                <div className="mt-0.5 truncate font-mono text-[11.5px] text-ink-muted">
                  #{j.video_id || j.local_asset_id || j.id.slice(0, 8)}
                </div>
              </div>
            </div>
          )
        },
      },
      {
        id: 'account',
        header: 'Tài khoản & Giỏ',
        width: '21%',
        sortValue: (j) => j.account_name || '',
        cell: (j) => {
          const prods = j.products ?? []
          const firstProd = prods[0]
          const extra = prods.length > 1 ? prods.length - 1 : 0
          return (
            <div className="min-w-0">
              <div className="truncate font-semibold text-ink">{j.account_name || '—'}</div>
              <div className="flex items-center gap-1.5 text-[11.5px] text-ink-muted">
                <span className="truncate" title={firstProd?.title || undefined}>
                  {firstProd ? firstProd.title || `SP #${firstProd.item_id}` : 'Không gắn giỏ'}
                </span>
                {extra > 0 && (
                  <span className="shrink-0 font-mono text-[11px] font-semibold text-brand">
                    +{extra} SP
                  </span>
                )}
              </div>
            </div>
          )
        },
      },
      {
        id: 'schedule',
        header: 'Giờ đăng',
        width: '14%',
        sortValue: (j) => (j.scheduled_at ? new Date(j.scheduled_at).getTime() : 0),
        cell: (j) => (
          <div className="font-mono text-[12px] tabular-nums">
            <div className="font-semibold text-ink">
              {j.scheduled_at ? fmtShortDateTime(j.scheduled_at) : 'Đăng ngay'}
            </div>
            {j.published_post_id ? (
              <div className="truncate text-[11px] text-emerald-700">#{j.published_post_id}</div>
            ) : (
              <div className="text-[11px] text-ink-muted">{j.target_date}</div>
            )}
          </div>
        ),
      },
      {
        id: 'status',
        header: 'Trạng thái',
        width: '26%',
        sortValue: (j) => j.status,
        cell: (j) => {
          const meta = publishStatusMeta(j.status)
          return (
            <div className="min-w-0">
              <StatusText tone={meta.tone}>{meta.label}</StatusText>
              {j.error_message && (
                <div
                  className="mt-0.5 line-clamp-2 text-[11.5px] text-red-700"
                  title={j.error_message}
                >
                  {j.error_message}
                </div>
              )}
              {j.status === 'OUTCOME_UNKNOWN' && (
                <div className="mt-1.5" onClick={(e) => e.stopPropagation()}>
                  <Button
                    size="sm"
                    variant="primary"
                    onClick={() => openOutcomeReviewModal(j)}
                  >
                    <ShieldAlert className="h-3 w-3" /> Xác nhận kết quả
                  </Button>
                </div>
              )}
            </div>
          )
        },
      },
      {
        id: 'actions',
        header: 'Thao tác',
        align: 'center',
        width: '144px',
        cell: (j) => {
          const canExec = !['PUBLISHED', 'RUNNING', 'OUTCOME_UNKNOWN', 'CANCELLED'].includes(
            j.status
          )
          const canResched = [
            'QUEUED',
            'SCHEDULED',
            'READY',
            'DRYRUN_OK',
            'RETRY_WAIT',
            'FAILED',
          ].includes(j.status)

          return (
            <div
              className="flex items-center justify-end gap-1"
              onClick={(e) => e.stopPropagation()}
            >
              {j.status === 'PUBLISHED' ? (
                <Button size="sm" variant="ghost" disabled className="min-w-[96px]">
                  <CheckCircle2 className="h-3.5 w-3.5" /> Đã đăng
                </Button>
              ) : j.status === 'OUTCOME_UNKNOWN' ? (
                <Button
                  size="sm"
                  variant="ghost"
                  className="min-w-[96px]"
                  onClick={() => openOutcomeReviewModal(j)}
                >
                  <ShieldAlert className="h-3.5 w-3.5" /> Xác nhận kết quả
                </Button>
              ) : (
                <Button
                  size="sm"
                  variant="ghost"
                  className="min-w-[96px]"
                  disabled={!canExec || executeJobMut.isPending}
                  onClick={() => void handleExecuteJob(j, false)}
                >
                  <Send className="h-3.5 w-3.5" /> Đăng ngay
                </Button>
              )}

              <RowActionMenu
                items={[
                  {
                    label: 'Chạy thử',
                    icon: <ShieldCheck className="h-3.5 w-3.5" />,
                    disabled: !canExec || executeJobMut.isPending,
                    onClick: () => void handleExecuteJob(j, true),
                  },
                  {
                    label: 'Sửa lịch & mô tả',
                    icon: <Clock className="h-3.5 w-3.5" />,
                    disabled: !canResched,
                    onClick: () => openRescheduleModal(j),
                  },
                  ...(j.status === 'OUTCOME_UNKNOWN'
                    ? [
                        {
                          label: 'Xác nhận kết quả',
                          icon: <ShieldAlert className="h-3.5 w-3.5" />,
                          onClick: () => openOutcomeReviewModal(j),
                        },
                      ]
                    : []),
                  {
                    label: 'Xóa bài đăng',
                    icon: <Trash2 className="h-3.5 w-3.5" />,
                    danger: true,
                    onClick: () =>
                      setDeleteTarget({
                        kind: 'job',
                        id: j.id,
                        label: `#${j.video_id || j.id.slice(0, 8)}`,
                      }),
                  },
                ]}
              />
            </div>
          )
        },
      },
    ],
    [
      executeJobMut.isPending,
      handleExecuteJob,
      openOutcomeReviewModal,
      openRescheduleModal,
      openVideoPreview,
      readyVideoById,
    ]
  )

  return (
    <div className="flex flex-col gap-5 pb-10">
      <PageHeader
        title="Lịch đăng"
        subtitle="Quản lý bài đăng, hẹn giờ tự động và nhập lịch từ Excel / Google Sheets."
        actions={
          <>
            <Button variant="secondary" onClick={() => openCampaignModal()}>
              <Sparkles className="h-3.5 w-3.5" /> Tạo lịch tự động
            </Button>
            <Button variant="primary" onClick={openCreateJobModal}>
              <Plus className="h-3.5 w-3.5" /> Tạo bài đăng
            </Button>
          </>
        }
      />

      {scheduleFeedback && (
        <div className="flex items-center justify-between gap-3 rounded-xl border border-blue-200 bg-blue-50/70 px-4 py-3 text-[13px] text-blue-900">
          <span>{scheduleFeedback}</span>
          <Button size="sm" variant="ghost" onClick={() => setScheduleFeedback(null)}>
            Đóng
          </Button>
        </div>
      )}

      {dryRunReport && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-blue-200 bg-blue-50/75 px-4 py-3 text-[13px] text-blue-900">
          <div className="flex items-center gap-2">
            <CheckCircle2 className="h-4 w-4 shrink-0 text-blue-600" />
            <span>
              <strong>Chạy thử OK</strong> — Đã kiểm tra:{' '}
              <span className="text-[12.5px]">
                {dryRunReport.steps.map((s) => formatPublishStepLabel(s)).join(' → ') ||
                  'Sẵn sàng đăng'}
              </span>
            </span>
          </div>
          <Button size="sm" variant="ghost" onClick={() => setDryRunReport(null)}>
            Ẩn
          </Button>
        </div>
      )}

      {/* 4 Tabs + Refresh (1:1 V2) */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <SegmentedControl
          value={tab}
          onChange={setTab}
          options={[
            { value: 'jobs', label: 'Bài đăng', count: jobs.length },
            { value: 'campaigns', label: 'Lịch tự động', count: campaigns.length },
            { value: 'calendar', label: 'Lịch 7 ngày' },
            { value: 'sheets', label: 'Nhập Excel / Sheets' },
          ]}
        />
        <div className="flex items-center gap-2">
          {tab === 'campaigns' && campaigns.length > 0 && (
            <Button
              size="sm"
              variant="secondary"
              loading={scheduleAllMut.isPending}
              onClick={() => void handleScheduleAll()}
            >
              <Sparkles className="h-3.5 w-3.5" /> Lên lịch tất cả
            </Button>
          )}
          <Button
            size="sm"
            variant="secondary"
            loading={overviewQuery.isFetching}
            onClick={() => void overviewQuery.refetch()}
          >
            <RefreshCw className="h-3.5 w-3.5" /> Làm mới
          </Button>
        </div>
      </div>

      {/* TAB 1: BÀI ĐĂNG */}
      {tab === 'jobs' && (
        <SectionPanel
          toolbar={
            <div className="flex w-full flex-wrap items-center gap-2 lg:flex-nowrap">
              <div className="relative min-w-[200px] flex-1">
                <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-muted" />
                <Input
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Tìm tài khoản, mô tả, Video ID..."
                  className="pl-9"
                />
              </div>

              <Select
                aria-label="Lọc theo trạng thái bài đăng"
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value as JobStatusFilter)}
                className="w-40 shrink-0"
              >
                <option value="ALL">Tất cả ({counts.all})</option>
                <option value="PENDING">Chờ đăng ({counts.pending})</option>
                <option value="PUBLISHED">Đã đăng ({counts.published})</option>
                <option value="DRYRUN_OK">Chạy thử OK ({counts.dryrun})</option>
                <option value="OUTCOME_UNKNOWN">Chưa rõ kết quả ({counts.unknown})</option>
                <option value="FAILED">Lỗi ({counts.failed})</option>
              </Select>

              <Select
                aria-label="Lọc theo tài khoản Shopee"
                value={accountFilter}
                onChange={(e) => setAccountFilter(e.target.value)}
                className="w-48 shrink-0"
              >
                <option value="ALL">Tài khoản ({accounts.length})</option>
                {accounts.map((acc) => (
                  <option key={acc.id} value={acc.id}>
                    {acc.name}
                  </option>
                ))}
              </Select>

              <Button
                variant="secondary"
                disabled={statusFilter === 'ALL' && accountFilter === 'ALL' && search.trim() === ''}
                onClick={() => {
                  setStatusFilter('ALL')
                  setAccountFilter('ALL')
                  setSearch('')
                }}
                className="shrink-0"
              >
                <RotateCcw className="h-3.5 w-3.5" /> Đặt lại
              </Button>
            </div>
          }
        >
          <DataTable
            columns={jobColumns}
            data={filteredJobs}
            getRowId={(j) => j.id}
            loading={overviewQuery.isLoading}
            minWidth="940px"
            onRowClick={(j) => setDetailJobId(j.id)}
            emptyIcon={<CalendarClock className="h-5 w-5" />}
            emptyTitle="Chưa có bài đăng nào"
            emptyDetail="Bấm Tạo bài đăng hoặc thiết lập Lịch tự động để bắt đầu."
          />
        </SectionPanel>
      )}

      {/* TAB 2: LỊCH TỰ ĐỘNG (1:1 V2 2-column card grid, ZERO "Lên lịch" button next to "Sửa") */}
      {tab === 'campaigns' &&
        (campaigns.length === 0 ? (
          <SectionPanel>
            <EmptyState
              icon={<Sparkles className="h-5 w-5" />}
              title="Chưa có lịch tự động nào"
              detail="Tạo lịch tự động để hệ thống tự chọn video đã Mix và rải đều trong khung giờ mỗi ngày."
              action={
                <Button size="sm" variant="primary" onClick={() => openCampaignModal()}>
                  <Plus className="h-3.5 w-3.5" /> Tạo lịch tự động
                </Button>
              }
            />
          </SectionPanel>
        ) : (
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            {campaigns.map((camp) => {
              const pct = Math.min(
                100,
                Math.round((camp.published_today / Math.max(1, camp.daily_quota)) * 100)
              )
              return (
                <div
                  key={camp.id}
                  data-testid={`auto-schedule-card-${camp.id}`}
                  className="flex flex-col justify-between gap-4 rounded-xl border border-line bg-surface p-5"
                >
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="text-[15px] font-semibold text-ink">{camp.name}</div>
                      <div className="mt-0.5 text-[12.5px] text-ink-muted">
                        Tài khoản:{' '}
                        <strong className="text-ink-secondary">
                          {camp.account_name || camp.account_id}
                        </strong>{' '}
                        · Khung giờ{' '}
                        <span className="font-mono">
                          {camp.start_time_hhmm}–{camp.end_time_hhmm}
                        </span>
                      </div>
                    </div>
                    <Switch
                      checked={camp.enabled}
                      label={`Bật/Tắt lịch tự động ${camp.name}`}
                      onChange={(next) => void handleToggleCampaign(camp, next)}
                    />
                  </div>

                  <div className="flex flex-col gap-2 text-[12.5px] text-ink-secondary">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-ink-muted">Kênh nguồn:</span>
                      {(camp.channel_handles ?? []).length > 0 ? (
                        (camp.channel_handles ?? []).map((h) => (
                          <span key={h} className="font-mono text-[12px] font-medium text-ink">
                            @{h}
                          </span>
                        ))
                      ) : (
                        <span className="text-ink">Tất cả kênh</span>
                      )}
                      <span className="text-ink-faint">·</span>
                      <span className="text-ink-muted">
                        Lệch ngẫu nhiên ±{camp.jitter_minutes} phút
                      </span>
                    </div>
                    <div className="truncate text-[12px] text-ink-muted">
                      Mẫu mô tả: <span className="text-ink-secondary">{camp.caption_template}</span>
                    </div>
                  </div>

                  <div>
                    <div className="mb-1.5 flex items-center justify-between text-[12px]">
                      <span className="text-ink-muted">Hôm nay</span>
                      <span className="font-mono font-semibold text-ink tabular-nums">
                        {camp.published_today}/{camp.daily_quota} đã đăng · {camp.scheduled_count}{' '}
                        chờ đăng
                      </span>
                    </div>
                    <div className="h-2 w-full overflow-hidden rounded-full bg-surface-hover">
                      <div
                        className="h-full rounded-full bg-brand transition-all"
                        style={{ width: `${pct}%` }}
                      />
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line-subtle pt-3.5">
                    <StatusText tone={camp.enabled ? 'success' : 'neutral'}>
                      {camp.enabled ? 'Đang bật' : 'Tạm dừng'}
                    </StatusText>
                    <div className="flex items-center gap-1.5">
                      <Button
                        size="sm"
                        variant="secondary"
                        onClick={() => openCampaignModal(camp)}
                      >
                        Sửa
                      </Button>
                      <Button
                        size="icon-sm"
                        variant="ghost"
                        title="Xóa lịch tự động"
                        aria-label={`Xóa lịch tự động ${camp.name}`}
                        onClick={() =>
                          setDeleteTarget({ kind: 'campaign', id: camp.id, label: camp.name })
                        }
                      >
                        <Trash2 className="h-3.5 w-3.5 text-red-600" />
                      </Button>
                      <RowActionMenu
                        items={[
                          {
                            label: 'Tạo thêm bài hôm nay',
                            icon: <CalendarClock className="h-3.5 w-3.5" />,
                            onClick: () => void handleScheduleCampaign(camp),
                          },
                        ]}
                      />
                    </div>
                  </div>
                </div>
              )
            })}
          </div>
        ))}

      {/* TAB 3: LỊCH 7 NGÀY (Wide Shopee Account Filter + Drag & Drop, ZERO < 60p warning) */}
      {tab === 'calendar' && (
        <SectionPanel
          title="Lịch đăng 7 ngày"
          subtitle="Kéo thả thẻ giữa các ngày để đổi lịch nhanh, hoặc bấm vào thẻ để chỉnh giờ và mô tả."
          actions={
            <Select
              aria-label="Lọc lịch 7 ngày theo tài khoản Shopee"
              data-testid="calendar-account-filter"
              value={effectiveCalendarAccount}
              onChange={(e) => setCalendarAccountId(e.target.value)}
              className="min-w-[240px] w-auto"
            >
              <option value="ALL">
                Tất cả tài khoản (
                {Object.values(calendarAccountJobCounts).reduce((a, b) => a + b, 0)} bài)
              </option>
              {accounts.map((acc) => (
                <option key={acc.id} value={acc.id}>
                  {acc.name} ({calendarAccountJobCounts[acc.id] || 0} bài)
                </option>
              ))}
            </Select>
          }
        >
          <div
            data-testid="publishing-calendar-tab"
            className="grid grid-cols-1 divide-y divide-line-subtle md:grid-cols-7 md:divide-x md:divide-y-0"
          >
            {calendarDays.map((day) => {
              const isDropTarget = dragOverYmd === day.ymd
              return (
                <div
                  key={day.ymd}
                  data-testid={`calendar-day-${day.ymd}`}
                  onDragOver={(e) => {
                    e.preventDefault()
                    if (dragOverYmd !== day.ymd) setDragOverYmd(day.ymd)
                  }}
                  onDragLeave={() => {
                    if (dragOverYmd === day.ymd) setDragOverYmd(null)
                  }}
                  onDrop={(e) => {
                    e.preventDefault()
                    const droppedJobId = e.dataTransfer.getData('text/plain') || draggingJobId
                    if (droppedJobId) {
                      void handleCalendarDrop(day.ymd, droppedJobId)
                    }
                  }}
                  className={cn(
                    'flex min-h-[340px] flex-col transition-colors',
                    isDropTarget && 'bg-brand-soft/45'
                  )}
                >
                  <div className="flex items-baseline justify-between border-b border-line-subtle bg-surface-subtle/60 px-3 py-2.5">
                    <span
                      className={cn(
                        'text-[12.5px] font-semibold',
                        day.isToday ? 'text-brand' : 'text-ink'
                      )}
                    >
                      {day.label}
                    </span>
                    <span className="font-mono text-[11.5px] text-ink-muted">{day.sub}</span>
                  </div>
                  <div className="flex flex-1 flex-col gap-2 p-2.5">
                    {day.jobs.length === 0 ? (
                      <div
                        className={cn(
                          'my-auto rounded-lg border border-dashed px-2 py-5 text-center text-[11.5px] transition-colors',
                          isDropTarget
                            ? 'border-brand bg-brand-soft/30 font-medium text-brand'
                            : 'border-transparent text-ink-faint'
                        )}
                      >
                        {isDropTarget ? 'Thả để chuyển sang ngày này' : 'Chưa có lịch'}
                      </div>
                    ) : (
                      day.jobs.map((job) => {
                        const hhmm = job.scheduled_at
                          ? fmtShortDateTime(job.scheduled_at).split(' ')[1] || '—'
                          : 'Ngay'
                        const draggable = [
                          'QUEUED',
                          'SCHEDULED',
                          'READY',
                          'RETRY_WAIT',
                          'FAILED',
                        ].includes(job.status)
                        return (
                          <div
                            key={job.id}
                            draggable={draggable}
                            data-testid={`calendar-job-${job.id}`}
                            onDragStart={(e) => {
                              if (!draggable) return
                              setDraggingJobId(job.id)
                              e.dataTransfer.setData('text/plain', job.id)
                              e.dataTransfer.effectAllowed = 'move'
                            }}
                            onDragEnd={() => {
                              setDraggingJobId(null)
                              setDragOverYmd(null)
                            }}
                            onClick={() => {
                              if (draggable) {
                                openRescheduleModal(job)
                              } else {
                                setDetailJobId(job.id)
                              }
                            }}
                            className={cn(
                              'group flex cursor-pointer flex-col gap-1 rounded-lg border border-line bg-surface p-2 text-left transition-all hover:border-brand/60 hover:bg-brand-soft/20',
                              draggingJobId === job.id && 'opacity-50'
                            )}
                          >
                            <div className="flex items-center justify-between gap-1 font-mono text-[11px]">
                              <div className="flex items-center gap-1">
                                {draggable && (
                                  <GripVertical className="h-3 w-3 shrink-0 cursor-grab text-ink-faint group-hover:text-ink-muted" />
                                )}
                                <span className="font-semibold text-ink">{hhmm}</span>
                              </div>
                              <span
                                className={cn(
                                  'font-sans text-[10.5px] font-semibold',
                                  job.status === 'PUBLISHED'
                                    ? 'text-emerald-700'
                                    : job.status === 'FAILED'
                                      ? 'text-red-600'
                                      : job.status === 'OUTCOME_UNKNOWN'
                                        ? 'text-amber-700'
                                        : 'text-amber-700'
                                )}
                              >
                                {job.status === 'PUBLISHED'
                                  ? 'Đã đăng'
                                  : job.status === 'FAILED'
                                    ? 'Lỗi'
                                    : job.status === 'OUTCOME_UNKNOWN'
                                      ? 'Chưa rõ'
                                      : 'Chờ đăng'}
                              </span>
                            </div>
                            <div className="truncate text-[11.5px] font-semibold text-ink">
                              {job.account_name}
                            </div>
                            <div className="line-clamp-2 text-[11px] leading-snug text-ink-muted">
                              {job.caption || `#${job.video_id || job.id.slice(0, 6)}`}
                            </div>
                          </div>
                        )
                      })
                    )}
                  </div>
                </div>
              )
            })}
          </div>
        </SectionPanel>
      )}

      {/* TAB 4: EXCEL / GOOGLE SHEETS */}
      {tab === 'sheets' && <SheetImportTab />}

      {/* DETAIL SIDESHEET */}
      <PublishJobDetailSheet
        job={detailJob}
        account={detailAccount}
        readyVideo={detailJob?.video_id ? readyVideoById.get(detailJob.video_id) : null}
        busy={executeJobMut.isPending || deleteJobMut.isPending}
        lastDryRunSteps={dryRunReport?.jobId === detailJob?.id ? dryRunReport?.steps : undefined}
        onClose={() => setDetailJobId(null)}
        onExecute={(job, dryRun) => void handleExecuteJob(job, dryRun)}
        onOpenReschedule={(job) => openRescheduleModal(job)}
        onOpenOutcomeReview={(job) => openOutcomeReviewModal(job)}
        onRequestDelete={(job) =>
          setDeleteTarget({
            kind: 'job',
            id: job.id,
            label: `#${job.video_id || job.id.slice(0, 8)}`,
          })
        }
        onPreviewVideo={(job) => {
          const rv = job.video_id ? readyVideoById.get(job.video_id) : undefined
          const thumbSrc = rv?.cover_url || job.products?.[0]?.image_url || ''
          openVideoPreview({
            videoId: job.video_id || job.id.slice(0, 8),
            caption: job.caption || '',
            handle: rv?.channel_handle || 'shopee',
            thumbnailUrl: thumbSrc,
            durationSeconds: rv?.duration_sec || 0,
            productTitle: job.products?.[0]?.title,
            localAssetId: job.local_asset_id || undefined,
          })
        }}
      />

      {/* CREATE JOB MODAL (SINGLE + BATCH MULTI-VIDEO WITH SLOT PREVIEW & RED < 5 MIN WARNING) */}
      <Dialog
        open={jobModalOpen}
        onOpenChange={setJobModalOpen}
        title="Tạo bài đăng Shopee Video"
        description="Chọn tài khoản Shopee, một hoặc nhiều video sẵn sàng và thiết lập lịch đăng rải đều."
        size="lg"
        footer={
          <>
            <Button variant="secondary" onClick={() => setJobModalOpen(false)}>
              Hủy
            </Button>
            <Button
              variant="primary"
              loading={createJobMut.isPending || batchCreateJobsMut.isPending}
              onClick={(e) => void handleCreateJobSubmit(e)}
            >
              <Plus className="h-3.5 w-3.5" />{' '}
              {jobBatchVideoIds.length > 1
                ? `Tạo ${jobBatchVideoIds.length} bài đăng`
                : 'Lưu bài đăng'}
            </Button>
          </>
        }
      >
        <form onSubmit={(e) => void handleCreateJobSubmit(e)} className="flex flex-col gap-4">
          {jobFormError && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-[12.5px] text-red-800"
            >
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red-600" />
              <span>{jobFormError}</span>
            </div>
          )}

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <FormField label="Tài khoản đăng" required>
              <Select
                aria-label="Chọn tài khoản Shopee"
                value={jobAccountId}
                onChange={(e) => {
                  const nextId = e.target.value
                  setJobAccountId(nextId)
                  setJobNoCartPolicy(resolveAccountPolicy(nextId))
                  setJobNoCartDirty(false)
                }}
              >
                <option value="">-- Chọn tài khoản --</option>
                {accounts.map((acc) => (
                  <option key={acc.id} value={acc.id}>
                    {acc.name} ({acc.published_today + acc.scheduled_pending}/{acc.daily_quota})
                  </option>
                ))}
              </Select>
            </FormField>

            <FormField label="Chọn từ Thư viện">
              <Select
                aria-label="Chọn từ Thư viện"
                value={jobVideoId}
                onChange={(e) => {
                  const nextVid = e.target.value
                  setJobVideoId(nextVid)
                  if (nextVid) {
                    setJobBatchVideoIds([])
                    setJobLocalAssetId('')
                    setLocalUploadInfo(null)
                    setLocalUploadError('')
                  }
                }}
              >
                <option value="">-- Hoặc tải file MP4 từ máy bên dưới --</option>
                {readyVideos.map((v) => (
                  <option key={v.video_id} value={v.video_id}>
                    #{v.video_id} · {(v.description || v.channel_handle || 'Video').slice(0, 42)}
                  </option>
                ))}
              </Select>
            </FormField>
          </div>

          {readyVideos.length > 1 && (
            <div className="rounded-xl border border-line bg-surface-subtle/40 p-3">
              <div className="mb-2 flex items-center justify-between text-[12px]">
                <span className="font-semibold text-ink">
                  Chọn nhiều video đăng hàng loạt ({jobBatchVideoIds.length} đã chọn)
                </span>
                {jobBatchVideoIds.length > 0 && (
                  <button
                    type="button"
                    onClick={() => setJobBatchVideoIds([])}
                    className="font-medium text-brand hover:underline"
                  >
                    Bỏ chọn tất cả
                  </button>
                )}
              </div>
              <div className="flex max-h-44 flex-col divide-y divide-line-subtle overflow-y-auto rounded-lg border border-line bg-surface">
                {readyVideos.slice(0, 50).map((v) => {
                  const checked = jobBatchVideoIds.includes(v.video_id)
                  return (
                    <label
                      key={v.video_id}
                      className="flex cursor-pointer items-center gap-3 px-3 py-2.5 hover:bg-surface-subtle/60"
                    >
                      <Checkbox
                        checked={checked}
                        onChange={(val) =>
                          setJobBatchVideoIds((prev) =>
                            val ? [...prev, v.video_id] : prev.filter((id) => id !== v.video_id)
                          )
                        }
                      />
                      <MediaThumb
                        src={v.cover_url}
                        alt={v.video_id}
                        className="h-10 w-8 shrink-0 rounded"
                      />
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-[12.5px] font-semibold text-ink">
                          {v.description || `Video #${v.video_id}`}
                        </div>
                        <div className="text-[11.5px] text-ink-muted">@{v.channel_handle}</div>
                      </div>
                    </label>
                  )
                })}
              </div>
            </div>
          )}

          {jobBatchVideoIds.length > 1 ? (
            <div className="space-y-3 rounded-xl border border-line bg-surface-subtle/40 p-3.5">
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <FormField label="Ngày đăng">
                  <Input
                    type="date"
                    value={jobBatchDate}
                    onChange={(e) => setJobBatchDate(e.target.value)}
                  />
                </FormField>
                <FormField label="Từ giờ">
                  <Input
                    type="time"
                    value={jobBatchStart}
                    onChange={(e) => setJobBatchStart(e.target.value)}
                  />
                </FormField>
                <FormField label="Đến giờ">
                  <Input
                    type="time"
                    value={jobBatchEnd}
                    onChange={(e) => setJobBatchEnd(e.target.value)}
                  />
                </FormField>
                <FormField label="Lệch giờ (± phút)">
                  <Input
                    type="number"
                    min={0}
                    max={60}
                    value={jobBatchJitter}
                    onChange={(e) => setJobBatchJitter(e.target.value)}
                    className="font-mono tabular-nums"
                  />
                </FormField>
              </div>

              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <span className="text-[12px] font-semibold text-ink">
                    Khung giờ dự kiến ({batchPreviewDisplayTimes.length} mốc)
                  </span>
                  <button
                    type="button"
                    onClick={() => setJobBatchSeed((s) => s + 1)}
                    className="inline-flex items-center gap-1 text-[11.5px] font-medium text-brand hover:underline"
                  >
                    <RefreshCw className="h-3 w-3" /> Đổi giờ ngẫu nhiên
                  </button>
                </div>
                <div className="flex max-h-[110px] flex-wrap gap-1.5 overflow-y-auto rounded-lg border border-line bg-surface p-2">
                  {batchPreviewDisplayTimes.map((t, idx) => (
                    <span
                      key={`${t}_${idx}`}
                      className="rounded-md border border-line bg-surface-subtle px-2 py-0.5 font-mono text-[11.5px] font-semibold text-ink"
                    >
                      {t}
                    </span>
                  ))}
                </div>
                <div
                  role={batchTooDense ? 'alert' : undefined}
                  className={cn(
                    'flex items-start gap-2 rounded-lg border px-3 py-2 text-[12px]',
                    batchTooDense
                      ? 'border-red-300 bg-red-50 font-medium text-red-800'
                      : 'border-line-subtle bg-surface text-ink-secondary'
                  )}
                >
                  {batchTooDense && (
                    <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-red-600" />
                  )}
                  <span>{batchSummaryMessage}</span>
                </div>
              </div>
            </div>
          ) : (
            <>
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <FormField
                  label="Hoặc tải file MP4 từ máy"
                  hint="Chọn file MP4 từ máy qua ShopeeVideo.exe hoặc nhập mã file."
                >
                  <div className="flex flex-col gap-2">
                    <div className="flex items-center gap-2">
                      <input
                        ref={localMp4InputRef}
                        type="file"
                        accept="video/mp4,video/*"
                        data-testid="publishing-local-mp4-input"
                        className="sr-only"
                        onChange={(e) => void handleLocalMp4Pick(e)}
                      />
                      <Button
                        type="button"
                        variant="secondary"
                        size="sm"
                        data-testid="publishing-local-mp4-btn"
                        loading={uploadingLocalMp4}
                        onClick={() => localMp4InputRef.current?.click()}
                      >
                        <Upload className="h-3.5 w-3.5" />
                        {uploadingLocalMp4 ? 'Đang tải MP4...' : 'Chọn file MP4'}
                      </Button>
                      <Input
                        value={jobLocalAssetId}
                        onChange={(e) => {
                          const nextAsset = e.target.value
                          setJobLocalAssetId(nextAsset)
                          if (localUploadInfo && nextAsset.trim() !== localUploadInfo.asset_id) {
                            setLocalUploadInfo(null)
                          }
                        }}
                        placeholder="Mã file video..."
                        className="flex-1 font-mono text-[12px]"
                      />
                    </div>
                    {localUploadInfo && (
                      <p
                        data-testid="publishing-local-mp4-info"
                        className="flex items-center gap-1.5 text-[11.5px] text-emerald-700"
                      >
                        <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
                        <span>
                          Đã tải <strong>{localUploadInfo.file_name}</strong> (
                          {localUploadInfo.asset_id}
                          {localUploadInfo.file_size
                            ? ` · ${fmtBytes(localUploadInfo.file_size)}`
                            : ''}
                          {localUploadInfo.duration_ms
                            ? ` · ${fmtDuration(localUploadInfo.duration_ms / 1000)}`
                            : ''}
                          )
                        </span>
                      </p>
                    )}
                    {localUploadError && (
                      <p
                        data-testid="publishing-local-mp4-error"
                        role="alert"
                        className="flex items-center gap-1.5 text-[11.5px] text-red-600"
                      >
                        <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                        <span>{localUploadError}</span>
                      </p>
                    )}
                  </div>
                </FormField>

                <FormField label="Khi không có giỏ">
                  <Select
                    aria-label="Khi không có giỏ"
                    value={jobNoCartPolicy}
                    onChange={(e) => {
                      setJobNoCartPolicy(e.target.value as 'block' | 'post_without_cart')
                      setJobNoCartDirty(true)
                    }}
                  >
                    <option value="block">Không đăng</option>
                    <option value="post_without_cart">Vẫn đăng (không giỏ)</option>
                  </Select>
                </FormField>
              </div>

              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <FormField label="Chế độ đăng">
                  <Select
                    aria-label="Chế độ hẹn giờ"
                    value={jobScheduleMode}
                    onChange={(e) => setJobScheduleMode(e.target.value as 'schedule' | 'now')}
                  >
                    <option value="schedule">Hẹn giờ đăng</option>
                    <option value="now">Đăng ngay</option>
                  </Select>
                </FormField>

                {jobScheduleMode === 'schedule' && (
                  <FormField label="Thời gian đăng">
                    <Input
                      type="datetime-local"
                      value={jobScheduledAt}
                      onChange={(e) => setJobScheduledAt(e.target.value)}
                    />
                  </FormField>
                )}
              </div>
            </>
          )}

          <FormField
            label={`Mô tả (tối đa ${SHOPEE_CAPTION_MAX_LEN} ký tự)`}
            hint={`Xem trước (${captionPreview.length}/${SHOPEE_CAPTION_MAX_LEN} ký tự): ${captionPreview.text}`}
          >
            <div className="flex flex-col gap-1.5">
              <CaptionVariableChips
                value={jobCaption}
                textareaRef={jobCaptionRef}
                onChange={(next) => {
                  setJobCaption(next)
                  setJobCaptionDirty(true)
                }}
              />
              <Textarea
                ref={jobCaptionRef}
                aria-label="Mô tả bài đăng"
                value={jobCaption}
                onChange={(e) => {
                  setJobCaption(e.target.value)
                  setJobCaptionDirty(true)
                }}
                rows={3}
                placeholder={effectiveCaptionTemplate}
              />
            </div>
          </FormField>

          <div className="flex flex-col gap-2.5 rounded-xl border border-line bg-surface-subtle/50 px-4 py-3">
            <div className="flex items-center justify-between gap-3">
              <div>
                <div className="text-[13px] font-medium text-ink">
                  Tự gắn sản phẩm đã ghép
                </div>
                <div className="text-[12px] text-ink-muted">
                  {selectedReadyVideo?.matched_products?.length
                    ? `Đã tìm thấy ${selectedReadyVideo.matched_products.length} sản phẩm đã ghép cho video này.`
                    : 'Video chưa ghép sản phẩm hoặc đang dùng file từ máy.'}
                </div>
              </div>
              <Switch
                checked={jobAttachCart}
                onChange={setJobAttachCart}
                label="Gắn sản phẩm giỏ hàng"
              />
            </div>

            {jobAttachCart && (selectedReadyVideo?.matched_products?.length ?? 0) > 0 && (
              <ul className="divide-y divide-line-subtle rounded-lg border border-line bg-surface px-3 py-1">
                {(selectedReadyVideo?.matched_products ?? []).slice(0, 5).map((p) => (
                  <li
                    key={`${p.shop_id}:${p.item_id}`}
                    className="flex items-center justify-between gap-2 py-1.5 text-[12px]"
                  >
                    <span className="truncate font-medium text-ink">
                      {p.custom_name || p.title || `SP #${p.item_id}`}
                    </span>
                    <span className="shrink-0 font-mono text-[11px] text-ink-muted">
                      {p.item_id}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </form>
      </Dialog>

      {/* RESCHEDULE MODAL (TIME + CAPTION <= 150 CHARS) */}
      <Dialog
        open={Boolean(rescheduleTarget)}
        onOpenChange={(open) => {
          if (!open) setRescheduleTarget(null)
        }}
        title="Sửa lịch & mô tả"
        size="sm"
        footer={
          <>
            <Button variant="secondary" onClick={() => setRescheduleTarget(null)}>
              Hủy
            </Button>
            <Button
              variant="primary"
              loading={rescheduleMut.isPending}
              onClick={(e) => void handleRescheduleSubmit(e)}
            >
              Lưu thay đổi
            </Button>
          </>
        }
      >
        <form onSubmit={(e) => void handleRescheduleSubmit(e)} className="flex flex-col gap-4">
          {rescheduleError && (
            <div
              role="alert"
              className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12.5px] text-red-800"
            >
              {rescheduleError}
            </div>
          )}
          <FormField label="Thời gian đăng" required>
            <Input
              type="datetime-local"
              value={rescheduleValue}
              onChange={(e) => setRescheduleValue(e.target.value)}
            />
          </FormField>
          <FormField
            label={`Mô tả bài đăng (${rescheduleCaption.length}/${SHOPEE_CAPTION_MAX_LEN} ký tự)`}
            hint={`Tối đa ${SHOPEE_CAPTION_MAX_LEN} ký tự theo quy định Shopee Video.`}
          >
            <div className="flex flex-col gap-1.5">
              <CaptionVariableChips
                value={rescheduleCaption}
                textareaRef={rescheduleCaptionRef}
                onChange={(next) => setRescheduleCaption(next.slice(0, SHOPEE_CAPTION_MAX_LEN))}
              />
              <Textarea
                ref={rescheduleCaptionRef}
                aria-label="Mô tả bài đăng"
                data-testid="reschedule-caption-input"
                maxLength={SHOPEE_CAPTION_MAX_LEN}
                rows={3}
                value={rescheduleCaption}
                onChange={(e) => setRescheduleCaption(e.target.value)}
                placeholder="Nhập mô tả hiển thị trên Shopee Video..."
              />
            </div>
          </FormField>
        </form>
      </Dialog>

      {/* OUTCOME REVIEW MODAL (CẦN KIỂM TRA KẾT QUẢ) */}
      <Dialog
        open={Boolean(outcomeTarget)}
        onOpenChange={(open) => {
          if (!open) setOutcomeTarget(null)
        }}
        title="Xác nhận kết quả đăng"
        description="Kiểm tra trên ứng dụng Shopee Video rồi xác nhận bài đã lên kênh hoặc chưa lên để thử lại."
        size="md"
        footer={
          <>
            <Button variant="secondary" onClick={() => setOutcomeTarget(null)}>
              Hủy
            </Button>
            <Button
              variant="primary"
              loading={outcomeReviewMut.isPending}
              onClick={(e) => void handleOutcomeReviewSubmit(e)}
            >
              Xác nhận kết quả
            </Button>
          </>
        }
      >
        <form onSubmit={(e) => void handleOutcomeReviewSubmit(e)} className="flex flex-col gap-4">
          {outcomeError && (
            <div
              role="alert"
              className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12.5px] text-red-800"
            >
              {outcomeError}
            </div>
          )}
          <FormField label="Kết quả kiểm tra" required>
            <Select
              aria-label="Kết quả xác minh"
              value={outcomeDecision}
              onChange={(e) => setOutcomeDecision(e.target.value as 'PUBLISHED' | 'FAILED')}
            >
              <option value="PUBLISHED">Đã lên kênh Shopee</option>
              <option value="FAILED">Chưa lên — thử lại</option>
            </Select>
          </FormField>

          {outcomeDecision === 'PUBLISHED' && (
            <>
              <FormField label="Mã bài đăng Shopee" required>
                <Input
                  value={outcomePostId}
                  onChange={(e) => setOutcomePostId(e.target.value)}
                  placeholder="Nhập mã bài đăng thực tế từ Shopee Video..."
                />
              </FormField>
              <FormField label="Link bài đăng (tùy chọn)">
                <Input
                  value={outcomePostUrl}
                  onChange={(e) => setOutcomePostUrl(e.target.value)}
                  placeholder="https://sv.shopee.vn/share-video?pid=..."
                />
              </FormField>
            </>
          )}

          <FormField label="Ghi chú kiểm tra">
            <Textarea
              value={outcomeNote}
              onChange={(e) => setOutcomeNote(e.target.value)}
              rows={2}
              placeholder="Ghi chú kiểm tra thủ công..."
            />
          </FormField>
        </form>
      </Dialog>

      {/* CREATE / EDIT LỊCH TỰ ĐỘNG MODAL (ZERO "Chiến dịch") */}
      <Dialog
        open={campModalOpen}
        onOpenChange={setCampModalOpen}
        title={editingCamp ? `Chỉnh sửa lịch tự động — ${editingCamp.name}` : 'Tạo lịch tự động'}
        description="Hệ thống tự chọn video đã Mix từ các kênh nguồn và rải đều trong khung giờ đăng mỗi ngày."
        size="md"
        footer={
          <>
            <Button variant="secondary" onClick={() => setCampModalOpen(false)}>
              Hủy
            </Button>
            <Button
              variant="primary"
              loading={createCampMut.isPending || updateCampMut.isPending}
              onClick={(e) => void handleCampaignSubmit(e)}
            >
              {editingCamp ? 'Lưu thay đổi' : 'Tạo lịch tự động'}
            </Button>
          </>
        }
      >
        <form onSubmit={(e) => void handleCampaignSubmit(e)} className="flex flex-col gap-4">
          {campError && (
            <div
              role="alert"
              className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12.5px] text-red-800"
            >
              {campError}
            </div>
          )}

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <FormField label="Tên lịch tự động" required>
              <Input
                value={campName}
                onChange={(e) => setCampName(e.target.value)}
                placeholder="VD: Gia dụng hằng ngày 08:00–22:00"
              />
            </FormField>
            <FormField label="Tài khoản đăng" required>
              <Select
                aria-label="Tài khoản lịch tự động"
                value={campAccountId}
                onChange={(e) => {
                  const nextId = e.target.value
                  setCampAccountId(nextId)
                  setCampNoCartPolicy(resolveAccountPolicy(nextId))
                  setCampNoCartDirty(false)
                }}
              >
                <option value="">-- Chọn tài khoản --</option>
                {accounts.map((acc) => (
                  <option key={acc.id} value={acc.id}>
                    {acc.name}
                  </option>
                ))}
              </Select>
            </FormField>
          </div>

          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <FormField label="Số bài / ngày">
              <Input
                type="number"
                aria-label="Số bài / ngày"
                data-testid="auto-schedule-daily-quota"
                min={1}
                max={100}
                value={campDailyQuota}
                onChange={(e) => setCampDailyQuota(e.target.value)}
                className="font-mono tabular-nums"
              />
            </FormField>
            <FormField label="Từ giờ">
              <Input
                type="time"
                aria-label="Từ giờ"
                data-testid="auto-schedule-start-time"
                value={campStart}
                onChange={(e) => setCampStart(e.target.value)}
              />
            </FormField>
            <FormField label="Đến giờ">
              <Input
                type="time"
                aria-label="Đến giờ"
                data-testid="auto-schedule-end-time"
                value={campEnd}
                onChange={(e) => setCampEnd(e.target.value)}
              />
            </FormField>
            <FormField label="Lệch giờ (± phút)">
              <Input
                type="number"
                aria-label="Lệch giờ (± phút)"
                data-testid="auto-schedule-jitter"
                min={0}
                max={60}
                value={campJitter}
                onChange={(e) => setCampJitter(e.target.value)}
                className="font-mono tabular-nums"
              />
            </FormField>
          </div>

          {/* Preview Time-Slot Pills + Red < 5 min/video Warning */}
          <div className="space-y-2 rounded-xl border border-line bg-surface-subtle/40 p-3">
            <div className="flex items-center justify-between gap-2">
              <span className="text-[12px] font-semibold text-ink">
                Khung giờ dự kiến ({campPreviewDisplayTimes.length} mốc)
              </span>
              <button
                type="button"
                data-testid="regenerate-preview-slots"
                onClick={() => setCampPreviewSeed((s) => s + 1)}
                className="inline-flex items-center gap-1 text-[11.5px] font-medium text-brand hover:underline"
              >
                <RefreshCw className="h-3 w-3" /> Đổi giờ ngẫu nhiên
              </button>
            </div>
            <div
              data-testid="preview-slots-container"
              className="flex max-h-[110px] flex-wrap gap-1.5 overflow-y-auto rounded-lg border border-line bg-surface p-2"
            >
              {campPreviewDisplayTimes.map((t, idx) => (
                <span
                  key={`${t}_${idx}`}
                  data-testid="preview-slot-pill"
                  className="rounded-md border border-line bg-surface-subtle px-2 py-0.5 font-mono text-[11.5px] font-semibold text-ink"
                >
                  {t}
                </span>
              ))}
            </div>
            <div
              role={campTooDense ? 'alert' : undefined}
              data-testid={campTooDense ? 'too-dense-warning' : 'schedule-density-summary'}
              className={cn(
                'flex items-start gap-2 rounded-lg border px-3 py-2 text-[12px]',
                campTooDense
                  ? 'border-red-300 bg-red-50 font-medium text-red-800'
                  : 'border-line-subtle bg-surface text-ink-secondary'
              )}
            >
              {campTooDense && (
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-red-600" />
              )}
              <span>{campSummaryMessage}</span>
            </div>
          </div>

          {channels.length > 0 && (
            <FormField label="Kênh TikTok (bỏ trống = lấy tất cả)">
              <div className="flex flex-wrap gap-2">
                {channels.map((ch) => {
                  const selected = campChannels.includes(ch.handle)
                  return (
                    <button
                      key={ch.id}
                      type="button"
                      onClick={() =>
                        setCampChannels((prev) =>
                          selected ? prev.filter((x) => x !== ch.handle) : [...prev, ch.handle]
                        )
                      }
                      className={cn(
                        'rounded-lg border px-2.5 py-1 text-[12px] font-medium transition-colors',
                        selected
                          ? 'border-brand bg-brand-soft text-brand'
                          : 'border-line bg-surface text-ink-secondary hover:border-line-strong'
                      )}
                    >
                      @{ch.handle}
                    </button>
                  )
                })}
              </div>
            </FormField>
          )}

          <FormField
            label="Mẫu mô tả"
            hint={`Xem trước (${campCaptionPreview.length}/${SHOPEE_CAPTION_MAX_LEN} ký tự): ${campCaptionPreview.text}`}
          >
            <div className="flex flex-col gap-1.5">
              <CaptionVariableChips
                value={campCaption}
                textareaRef={campCaptionRef}
                onChange={(next) => {
                  setCampCaption(next)
                  setCampCaptionDirty(true)
                }}
              />
              <Textarea
                ref={campCaptionRef}
                aria-label="Mẫu mô tả lịch tự động"
                value={campCaption}
                onChange={(e) => {
                  setCampCaption(e.target.value)
                  setCampCaptionDirty(true)
                }}
                rows={2}
              />
            </div>
          </FormField>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <FormField label="Khi không có giỏ">
              <Select
                aria-label="Khi không có giỏ"
                value={campNoCartPolicy}
                onChange={(e) => {
                  setCampNoCartPolicy(e.target.value as 'block' | 'post_without_cart')
                  setCampNoCartDirty(true)
                }}
              >
                <option value="block">Không đăng</option>
                <option value="post_without_cart">Vẫn đăng (không giỏ)</option>
              </Select>
            </FormField>

            <div className="flex flex-col justify-center gap-2 pt-2">
              <label className="flex items-center justify-between text-[13px] text-ink">
                <span>Tự gắn sản phẩm giỏ hàng</span>
                <Switch
                  checked={campAutoAttach}
                  onChange={setCampAutoAttach}
                  label="Tự gắn sản phẩm giỏ hàng"
                />
              </label>
              <label className="flex items-center justify-between text-[13px] text-ink">
                <span>Bật lịch tự động</span>
                <Switch
                  checked={campEnabled}
                  onChange={setCampEnabled}
                  label="Bật lịch tự động"
                />
              </label>
            </div>
          </div>
        </form>
      </Dialog>

      {/* DELETE CONFIRM DIALOG */}
      <ConfirmDialog
        open={Boolean(deleteTarget)}
        onOpenChange={(open) => {
          if (!open) setDeleteTarget(null)
        }}
        title={deleteTarget?.kind === 'campaign' ? 'Xóa lịch tự động?' : 'Xóa / Hủy bài đăng?'}
        description={
          deleteTarget?.kind === 'campaign'
            ? `Bạn có chắc muốn xóa lịch tự động "${deleteTarget.label}"? Các bài đã lên lịch trước đó vẫn giữ nguyên.`
            : `Bạn có chắc muốn xóa hoặc hủy bài đăng ${deleteTarget?.label ?? ''}?`
        }
        confirmLabel="Xác nhận xóa"
        danger
        loading={deleteJobMut.isPending || deleteCampMut.isPending}
        onConfirm={handleConfirmDelete}
      />
    </div>
  )
}
