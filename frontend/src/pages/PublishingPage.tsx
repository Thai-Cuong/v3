import React, { useEffect, useMemo, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  CalendarClock,
  CheckCircle2,
  Eye,
  FileSpreadsheet,
  Pencil,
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
import { useAuth } from '@/shared/authContext'
import { cn, fmtBytes, fmtDuration, fmtShortDateTime, toDatetimeLocalValue } from '@/shared/format'
import {
  DEFAULT_LOCAL_PREVIEW_BASE,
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
  ConfirmDialog,
  Dialog,
  EmptyState,
  FormField,
  Input,
  KpiStrip,
  PageHeader,
  RowActionMenu,
  SectionPanel,
  SegmentedControl,
  Select,
  StatusText,
  Switch,
  Textarea,
} from '@/components/ui'
import PublishJobDetailSheet, { publishStatusMeta } from './publishing/PublishJobDetailSheet'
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

const VN_WEEKDAY_FMT = new Intl.DateTimeFormat('vi-VN', {
  timeZone: 'Asia/Ho_Chi_Minh',
  weekday: 'short',
  day: '2-digit',
  month: '2-digit',
})

function vnYmd(dateObj: Date): string {
  return VN_DATE_FMT.format(dateObj)
}

function next7VnDays(): { ymd: string; label: string; isToday: boolean }[] {
  const now = new Date()
  const todayStr = vnYmd(now)
  return Array.from({ length: 7 }).map((_, i) => {
    const d = new Date(now.getTime() + i * 86_400_000)
    const ymd = vnYmd(d)
    return {
      ymd,
      label: VN_WEEKDAY_FMT.format(d),
      isToday: ymd === todayStr,
    }
  })
}

function formatApiErrorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 429 || err.code === 'PUBLISH_QUOTA_EXCEEDED') {
      return `Tài khoản đã hết hạn mức đăng trong ngày: ${err.message}`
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
    desktopOnline: ctxDesktopOnline,
    previewToken: ctxPreviewToken,
    previewAddr: ctxPreviewAddr,
  } = useAuth()
  const qc = useQueryClient()
  const initialParams = useMemo(
    () => new URLSearchParams(typeof window !== 'undefined' ? window.location.search : ''),
    []
  )
  const initialQuery = useMemo(
    () =>
      readLocationQuery(
        typeof window !== 'undefined' ? window.location.search : '',
        typeof window !== 'undefined' ? window.location.hash : ''
      ),
    []
  )

  const [tab, setTab] = useState<PubTab>(() => {
    const t = initialParams.get('tab')
    if (t === 'jobs' || t === 'campaigns' || t === 'calendar' || t === 'sheets') return t
    return 'jobs'
  })
  const [statusFilter, setStatusFilter] = useState<JobStatusFilter>(() => {
    const st = (initialParams.get('status') || '').toUpperCase()
    if (st === 'FAILED' || st === 'OUTCOME_UNKNOWN' || st === 'PUBLISHED' || st === 'DRYRUN_OK') {
      return st
    }
    return 'ALL'
  })
  const [accountFilter, setAccountFilter] = useState('ALL')
  const [search, setSearch] = useState(() => initialQuery.q || '')

  // Overview query (1 single GET) + cached settings values (shared with SettingsPage via TanStack Query)
  const overviewQuery = usePublishingOverview()
  const overview = overviewQuery.data
  const settingsQuery = useSettingsValues()

  const effectiveDefaultHashtags = useMemo(() => {
    const raw = settingsQuery.data?.values?.['publish.default_hashtags']
    return typeof raw === 'string' && raw.trim() ? raw.trim() : DEFAULT_HASHTAGS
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
  const dailyQuotas = useMemo(
    () => overview?.daily_quota_by_account ?? [],
    [overview?.daily_quota_by_account]
  )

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

  // Calendar account filter & drag-drop state (W7-5)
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
  const [localUploadInfo, setLocalUploadInfo] = useState<(LocalImportResult & { file_name: string }) | null>(null)
  const [localUploadError, setLocalUploadError] = useState('')

  const desktopDevicesQuery = useDesktopDevices(jobModalOpen)
  const activeOnlineDevice = useMemo(
    () => (desktopDevicesQuery.data?.items ?? []).find((d) => d.online) ?? null,
    [desktopDevicesQuery.data?.items]
  )
  const localDesktopOnline = activeOnlineDevice !== null || ctxDesktopOnline
  const localPreviewToken = activeOnlineDevice?.preview_token || ctxPreviewToken
  const localPreviewAddr = activeOnlineDevice?.preview_addr || ctxPreviewAddr || DEFAULT_LOCAL_PREVIEW_BASE

  // Reschedule Modal (time + caption)
  const [rescheduleTarget, setRescheduleTarget] = useState<PublishJobResponse | null>(null)
  const [rescheduleValue, setRescheduleValue] = useState('')
  const [rescheduleCaption, setRescheduleCaption] = useState('')
  const [rescheduleError, setRescheduleError] = useState('')
  const rescheduleCaptionRef = useRef<HTMLTextAreaElement | null>(null)

  // Outcome Review Modal
  const [outcomeTarget, setOutcomeTarget] = useState<PublishJobResponse | null>(null)
  const [outcomeDecision, setOutcomeDecision] = useState<'PUBLISHED' | 'FAILED'>('PUBLISHED')
  const [outcomePostId, setOutcomePostId] = useState('')
  const [outcomePostUrl, setOutcomePostUrl] = useState('')
  const [outcomeNote, setOutcomeNote] = useState('')
  const [outcomeError, setOutcomeError] = useState('')

  // Auto-Schedule Modal (Lịch tự động)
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

  // Default calendar filter to first account with scheduled jobs in 7-day window (or 'ALL')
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
      const dayJobs = jobs.filter((j) => {
        if (effectiveCalendarAccount !== 'ALL' && j.account_id !== effectiveCalendarAccount) {
          return false
        }
        if (j.target_date) return j.target_date === day.ymd
        if (j.scheduled_at) return vnYmd(new Date(j.scheduled_at)) === day.ymd
        return false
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
    }, 150)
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
    }, 150)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [jobModalOpen, batchCountNum, jobBatchDate, jobBatchStart, jobBatchEnd, batchJitterNum, jobBatchSeed])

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

  // Handlers
  const resolveAccountPolicy = (accId: string): 'block' | 'post_without_cart' => {
    const found = accounts.find((a) => a.id === accId)
    return found?.no_cart_policy === 'post_without_cart' ? 'post_without_cart' : 'block'
  }

  const openCreateJobModal = () => {
    const defaultAcc = accounts[0]
    setJobAccountId(defaultAcc?.id || '')
    setJobVideoId(readyVideos[0]?.video_id || '')
    setJobBatchVideoIds([])
    setJobBatchDate(todayYmd())
    setJobBatchStart('08:00')
    setJobBatchEnd('22:00')
    setJobBatchJitter('15')
    setJobBatchSeed((s) => s + 1)
    setJobBatchRemotePreview(null)
    setJobLocalAssetId('')
    setLocalUploadInfo(null)
    setLocalUploadError('')
    setUploadingLocalMp4(false)
    setJobCaption(effectiveCaptionTemplate)
    setJobCaptionDirty(false)
    setJobScheduleMode('schedule')
    const tomorrow = new Date(Date.now() + 3600_000)
    setJobScheduledAt(toDatetimeLocalValue(tomorrow.toISOString()))
    setJobAttachCart(true)
    setJobNoCartPolicy(
      defaultAcc?.no_cart_policy === 'post_without_cart' ? 'post_without_cart' : 'block'
    )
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
      const msg = 'Vui lòng bật ứng dụng máy tính ShopeeVideo.exe trước khi tải video MP4 cục bộ.'
      setLocalUploadError(msg)
      pushToast('warning', msg)
      return
    }
    setUploadingLocalMp4(true)
    try {
      const res = await uploadLocalVideo(file, localPreviewToken, localPreviewAddr)
      setLocalUploadInfo({ ...res, file_name: file.name })
      setJobLocalAssetId(res.asset_id)
      setJobVideoId('')
      pushToast('success', `Đã nạp video "${file.name}" vào máy trạm (${res.asset_id})`)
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
      setJobFormError('Vui lòng chọn video sẵn sàng hoặc chọn tệp video từ máy tính.')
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
          hashtags: effectiveDefaultHashtags,
          auto_attach_product: jobAttachCart,
          no_cart_policy: jobNoCartPolicy,
        })
        pushToast(
          res.skipped_count > 0 ? 'warning' : 'success',
          `Đã tạo ${res.created_count} bài đăng${res.skipped_count > 0 ? ` (bỏ qua ${res.skipped_count})` : ''}.`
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

  const handleExecuteJob = async (job: PublishJobResponse, dryRun: boolean) => {
    try {
      const res = await executeJobMut.mutateAsync({ jobId: job.id, dryRun })
      recordJobTransitions(res.job)
      if (dryRun) {
        const steps = res.steps_completed ?? []
        setDryRunReport({ jobId: job.id, steps })
        pushToast('success', `Chạy thử hợp lệ · Hoàn tất ${steps.length} bước kiểm tra.`)
      } else {
        pushToast(
          res.ok ? 'success' : 'warning',
          res.ok
            ? `Đã gửi đăng bài #${job.video_id || job.id.slice(0, 8)} thành công.`
            : `Tác vụ đăng kết thúc với trạng thái ${publishStatusMeta(res.job?.status || 'FAILED').label}.`
        )
      }
    } catch (err) {
      pushToast('error', formatApiErrorMessage(err))
    }
  }

  const openRescheduleModal = (job: PublishJobResponse) => {
    setRescheduleTarget(job)
    setRescheduleValue(
      job.scheduled_at
        ? toDatetimeLocalValue(job.scheduled_at)
        : toDatetimeLocalValue(new Date(Date.now() + 3600_000).toISOString())
    )
    setRescheduleCaption(job.caption || '')
    setRescheduleError('')
  }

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

  const openOutcomeReviewModal = (job: PublishJobResponse) => {
    setOutcomeTarget(job)
    setOutcomeDecision('PUBLISHED')
    setOutcomePostId(job.published_post_id || '')
    setOutcomePostUrl(job.published_post_url || '')
    setOutcomeNote('')
    setOutcomeError('')
  }

  const handleOutcomeReviewSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!outcomeTarget) return
    setOutcomeError('')
    if (outcomeDecision === 'PUBLISHED' && !outcomePostId.trim()) {
      setOutcomeError('Vui lòng nhập Mã bài đăng Shopee (post_id) khi xác nhận Đã đăng.')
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
          : 'Đã đánh dấu chưa lên để xếp hàng thử lại.'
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
      setCampDailyQuota(String(camp.daily_quota ?? 5))
      setCampStart(camp.start_time_hhmm || '08:00')
      setCampEnd(camp.end_time_hhmm || '22:00')
      setCampJitter(String(camp.jitter_minutes ?? 15))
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
      setCampDailyQuota('5')
      setCampStart('08:00')
      setCampEnd('22:00')
      setCampJitter('15')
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
      daily_quota: Math.max(1, Math.min(50, Number(campDailyQuota) || 5)),
      start_time_hhmm: campStart || '08:00',
      end_time_hhmm: campEnd || '22:00',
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
      pushToast(
        'success',
        `${nextEnabled ? 'Đã bật' : 'Đã tắt'} lịch tự động "${camp.name}".`
      )
    } catch (err) {
      pushToast('error', formatApiErrorMessage(err))
    }
  }

  const handleScheduleCampaign = async (camp: PublishCampaignResponse) => {
    setScheduleFeedback(null)
    try {
      const res = await scheduleCampMut.mutateAsync({ campaignId: camp.id, body: {} })
      const summary = `Lịch tự động "${camp.name}" (${res.target_date}): tạo ${res.created_count} bài · bỏ qua ${res.skipped_count} · chặn hạn mức ngày ${res.quota_blocked_count}.`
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
      const summary = `Rải lịch tất cả (${res.target_date}): xử lý ${res.campaigns_processed} lịch tự động · tạo mới ${res.total_created} bài · chặn hạn mức ngày ${res.total_quota_blocked}.`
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
        pushToast('success', `Đã xóa/hủy bài đăng ${deleteTarget.label}.`)
      } else {
        await deleteCampMut.mutateAsync(deleteTarget.id)
        pushToast('success', `Đã xóa lịch tự động "${deleteTarget.label}".`)
      }
      setDeleteTarget(null)
    } catch (err) {
      pushToast('error', formatApiErrorMessage(err))
    }
  }

  return (
    <div className="flex flex-col gap-5 pb-10">
      <PageHeader
        title="Đăng & Lịch"
        count={jobs.length}
        subtitle="Quản lý hàng đợi đăng Shopee Video, Lịch tự động, lịch 7 ngày GMT+7 và nhập/xuất Excel hoặc Google Sheets."
        actions={
          <>
            <Button
              variant="secondary"
              loading={overviewQuery.isFetching}
              onClick={() => void overviewQuery.refetch()}
            >
              <RefreshCw className="h-3.5 w-3.5" /> Làm mới
            </Button>
            <Button
              variant="secondary"
              loading={scheduleAllMut.isPending}
              onClick={() => void handleScheduleAll()}
            >
              <Sparkles className="h-3.5 w-3.5" /> Rải lịch tất cả
            </Button>
            <Button variant="primary" onClick={openCreateJobModal}>
              <Plus className="h-3.5 w-3.5" /> Tạo bài đăng
            </Button>
          </>
        }
      />

      <KpiStrip
        cols={4}
        items={[
          {
            label: 'Chờ đăng / Hẹn giờ',
            value: counts.pending,
            sub: `${campaigns.filter((c) => c.enabled).length} lịch tự động đang bật`,
            tone: 'warning',
            active: tab === 'jobs' && statusFilter === 'PENDING',
            onClick: () => {
              setTab('jobs')
              setStatusFilter(statusFilter === 'PENDING' ? 'ALL' : 'PENDING')
            },
          },
          {
            label: 'Đã đăng thành công',
            value: counts.published,
            sub: `${counts.dryrun} chạy thử hợp lệ`,
            tone: 'success',
            active: tab === 'jobs' && statusFilter === 'PUBLISHED',
            onClick: () => {
              setTab('jobs')
              setStatusFilter(statusFilter === 'PUBLISHED' ? 'ALL' : 'PUBLISHED')
            },
          },
          {
            label: 'Cần kiểm tra kết quả',
            value: counts.unknown,
            sub: 'Xác nhận bài đã lên kênh chưa',
            tone: counts.unknown > 0 ? 'warning' : 'neutral',
            active: tab === 'jobs' && statusFilter === 'OUTCOME_UNKNOWN',
            onClick: () => {
              setTab('jobs')
              setStatusFilter(statusFilter === 'OUTCOME_UNKNOWN' ? 'ALL' : 'OUTCOME_UNKNOWN')
            },
          },
          {
            label: 'Bài đăng thất bại',
            value: counts.failed,
            sub: `${readyVideos.length} video sẵn sàng đăng`,
            tone: counts.failed > 0 ? 'danger' : 'neutral',
            active: tab === 'jobs' && statusFilter === 'FAILED',
            onClick: () => {
              setTab('jobs')
              setStatusFilter(statusFilter === 'FAILED' ? 'ALL' : 'FAILED')
            },
          },
        ]}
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
              <strong>Chạy thử hợp lệ</strong> — Hoàn tất kiểm tra:{' '}
              <span className="font-mono text-[12px]">
                {dryRunReport.steps.join(' → ') || 'Kiểm tra sẵn sàng'}
              </span>
            </span>
          </div>
          <Button size="sm" variant="ghost" onClick={() => setDryRunReport(null)}>
            Ẩn
          </Button>
        </div>
      )}

      {/* 4 Tabs */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <SegmentedControl
          value={tab}
          onChange={setTab}
          options={[
            { value: 'jobs', label: 'Bài đăng', count: jobs.length },
            { value: 'campaigns', label: 'Lịch tự động', count: campaigns.length },
            { value: 'calendar', label: 'Lịch 7 ngày' },
            { value: 'sheets', label: 'Nhập Excel/Sheets' },
          ]}
        />
      </div>

      {/* TAB 1: JOBS */}
      {tab === 'jobs' && (
        <SectionPanel
          toolbar={
            <div className="flex w-full flex-wrap items-center gap-2 lg:flex-nowrap">
              <div className="relative min-w-[200px] flex-1">
                <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-muted" />
                <Input
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Tìm tài khoản, caption, Video ID, mã lỗi..."
                  className="pl-9"
                />
              </div>

              <Select
                aria-label="Lọc theo trạng thái bài đăng"
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value as JobStatusFilter)}
                className="w-48 shrink-0"
              >
                <option value="ALL">Tất cả trạng thái ({counts.all})</option>
                <option value="PENDING">Chờ đăng / Hẹn giờ ({counts.pending})</option>
                <option value="PUBLISHED">Đã đăng ({counts.published})</option>
                <option value="DRYRUN_OK">Chạy thử hợp lệ ({counts.dryrun})</option>
                <option value="OUTCOME_UNKNOWN">Cần kiểm tra kết quả ({counts.unknown})</option>
                <option value="FAILED">Thất bại ({counts.failed})</option>
              </Select>

              <Select
                aria-label="Lọc theo tài khoản Shopee"
                value={accountFilter}
                onChange={(e) => setAccountFilter(e.target.value)}
                className="w-44 shrink-0"
              >
                <option value="ALL">Tất cả tài khoản</option>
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
              >
                <RotateCcw className="h-3.5 w-3.5" /> Đặt lại
              </Button>
            </div>
          }
        >
          {filteredJobs.length === 0 ? (
            <EmptyState
              icon={<CalendarClock className="h-5 w-5" />}
              title="Chưa có bài đăng nào"
              detail="Nhấn 'Tạo bài đăng' hoặc chạy 'Rải lịch tất cả' để bắt đầu lên lịch đăng Shopee Video."
              action={
                <Button variant="primary" size="sm" onClick={openCreateJobModal}>
                  <Plus className="h-3.5 w-3.5" /> Tạo bài đăng
                </Button>
              }
            />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[920px] border-collapse text-left text-[13px]">
                <thead>
                  <tr className="border-b border-line bg-surface-subtle/60 text-[12px] font-semibold text-ink-muted">
                    <th className="px-4 py-2.5">Video &amp; Caption</th>
                    <th className="px-4 py-2.5">Tài khoản</th>
                    <th className="px-4 py-2.5">Giỏ hàng</th>
                    <th className="px-4 py-2.5">Lịch hẹn</th>
                    <th className="px-4 py-2.5">Trạng thái</th>
                    <th className="px-4 py-2.5 text-right">Thao tác</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line-subtle bg-surface">
                  {filteredJobs.map((job) => {
                    const meta = publishStatusMeta(job.status)
                    const canExec = !['PUBLISHED', 'RUNNING', 'OUTCOME_UNKNOWN', 'CANCELLED'].includes(
                      job.status
                    )
                    const canResched = [
                      'QUEUED',
                      'SCHEDULED',
                      'READY',
                      'RETRY_WAIT',
                      'FAILED',
                    ].includes(job.status)
                    return (
                      <tr key={job.id} className="hover:bg-surface-subtle/40">
                        <td className="max-w-[300px] px-4 py-3">
                          <button
                            type="button"
                            onClick={() => setDetailJobId(job.id)}
                            className="w-full text-left"
                          >
                            <div className="truncate font-medium text-ink hover:text-brand">
                              {job.caption || `Video #${job.video_id || job.id.slice(0, 8)}`}
                            </div>
                            <div className="mt-0.5 flex flex-wrap items-center gap-2 font-mono text-[11.5px] text-ink-muted">
                              <span>#{job.video_id || job.local_asset_id || job.id.slice(0, 8)}</span>
                              {job.published_post_id && (
                                <span className="text-emerald-700">
                                  Post: {job.published_post_id}
                                </span>
                              )}
                              {job.error_code && (
                                <span className="text-red-700">{job.error_code}</span>
                              )}
                            </div>
                          </button>
                        </td>
                        <td className="px-4 py-3 text-[12.5px] font-medium text-ink-secondary">
                          {job.account_name || '—'}
                        </td>
                        <td className="px-4 py-3 text-[12px] text-ink-muted">
                          {(job.products?.length ?? 0) > 0
                            ? `${job.products?.length ?? 0} sản phẩm`
                            : 'Không gắn SP'}
                        </td>
                        <td className="px-4 py-3 font-mono text-[12px] text-ink-secondary">
                          <div>{job.scheduled_at ? fmtShortDateTime(job.scheduled_at) : 'Đăng ngay'}</div>
                          <div className="text-[11px] text-ink-muted">{job.target_date}</div>
                        </td>
                        <td className="px-4 py-3">
                          <StatusText tone={meta.tone}>{meta.label}</StatusText>
                          {job.error_message && (
                            <div
                              className="mt-0.5 max-w-[180px] truncate text-[11px] text-red-700"
                              title={job.error_message}
                            >
                              {job.error_message}
                            </div>
                          )}
                        </td>
                        <td className="px-4 py-3 text-right">
                          <div className="flex flex-wrap items-center justify-end gap-1.5">
                            {job.status === 'OUTCOME_UNKNOWN' && (
                              <Button
                                size="sm"
                                variant="primary"
                                onClick={() => openOutcomeReviewModal(job)}
                              >
                                <ShieldAlert className="h-3.5 w-3.5" /> Đối soát kết quả
                              </Button>
                            )}
                            {canExec && (
                              <>
                                <Button
                                  size="sm"
                                  variant="secondary"
                                  disabled={executeJobMut.isPending}
                                  onClick={() => void handleExecuteJob(job, true)}
                                >
                                  <ShieldCheck className="h-3.5 w-3.5" /> Chạy thử
                                </Button>
                                <Button
                                  size="sm"
                                  variant="primary"
                                  disabled={executeJobMut.isPending}
                                  onClick={() => void handleExecuteJob(job, false)}
                                >
                                  <Send className="h-3.5 w-3.5" /> Đăng ngay
                                </Button>
                              </>
                            )}
                            {canResched && (
                              <Button
                                size="sm"
                                variant="ghost"
                                onClick={() => openRescheduleModal(job)}
                              >
                                Đổi lịch
                              </Button>
                            )}
                            <Button
                              size="sm"
                              variant="ghost"
                              aria-label="Xem chi tiết bài đăng"
                              onClick={() => setDetailJobId(job.id)}
                            >
                              <Eye className="h-3.5 w-3.5" />
                            </Button>
                            <Button
                              size="sm"
                              variant="ghost"
                              aria-label="Xóa bài đăng"
                              onClick={() =>
                                setDeleteTarget({
                                  kind: 'job',
                                  id: job.id,
                                  label: `#${job.video_id || job.id.slice(0, 8)}`,
                                })
                              }
                            >
                              <Trash2 className="h-3.5 w-3.5 text-red-600" />
                            </Button>
                          </div>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
        </SectionPanel>
      )}

      {/* TAB 2: LỊCH TỰ ĐỘNG */}
      {tab === 'campaigns' && (
        <SectionPanel
          title="Lịch tự động"
          subtitle="Tự động nhặt video đã Mix từ đúng kênh TikTok đã gắn và rải lịch đều trong khung giờ mỗi ngày."
          actions={
            <>
              <Button
                size="sm"
                variant="secondary"
                loading={scheduleAllMut.isPending}
                onClick={() => void handleScheduleAll()}
              >
                <Sparkles className="h-3.5 w-3.5" /> Rải lịch tất cả
              </Button>
              <Button size="sm" variant="primary" onClick={() => openCampaignModal()}>
                <Plus className="h-3.5 w-3.5" /> Tạo lịch tự động
              </Button>
            </>
          }
        >
          {campaigns.length === 0 ? (
            <EmptyState
              icon={<Sparkles className="h-5 w-5" />}
              title="Chưa có lịch tự động nào"
              detail="Tạo lịch tự động để hệ thống tự rải lịch video theo tài khoản, khung giờ và hạn mức mỗi ngày."
              action={
                <Button size="sm" variant="primary" onClick={() => openCampaignModal()}>
                  <Plus className="h-3.5 w-3.5" /> Tạo lịch tự động
                </Button>
              }
            />
          ) : (
            <div className="divide-y divide-line-subtle">
              {campaigns.map((camp) => (
                <div
                  key={camp.id}
                  data-testid={`auto-schedule-card-${camp.id}`}
                  className="flex flex-wrap items-center justify-between gap-4 px-5 py-4"
                >
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-2.5">
                      <Switch
                        checked={camp.enabled}
                        label={`Bật/Tắt lịch tự động ${camp.name}`}
                        onChange={(next) => void handleToggleCampaign(camp, next)}
                      />
                      <span className="text-[14px] font-semibold text-ink">{camp.name}</span>
                      <StatusText tone={camp.enabled ? 'success' : 'neutral'}>
                        {camp.enabled ? 'Đang bật' : 'Tạm dừng'}
                      </StatusText>
                    </div>
                    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[12.5px] text-ink-muted">
                      <span>
                        Tài khoản: <strong className="text-ink">{camp.account_name || camp.account_id}</strong>
                      </span>
                      <span>
                        Khung giờ:{' '}
                        <strong className="font-mono text-ink">
                          {camp.start_time_hhmm} – {camp.end_time_hhmm}
                        </strong>{' '}
                        (±{camp.jitter_minutes}p)
                      </span>
                      <span>
                        Hạn mức: <strong className="font-mono text-ink">{camp.daily_quota}/ngày</strong>
                      </span>
                      <span>
                        Hôm nay: <strong className="font-mono text-ink">{camp.published_today}</strong> đã đăng ·{' '}
                        <strong className="font-mono text-ink">{camp.scheduled_count}</strong> chờ đăng
                      </span>
                    </div>
                    {(camp.channel_handles?.length ?? 0) > 0 && (
                      <div className="text-[12px] text-ink-muted">
                        Kênh nguồn: {(camp.channel_handles ?? []).map((h) => `@${h}`).join(', ')}
                      </div>
                    )}
                  </div>

                  <div className="flex shrink-0 flex-wrap items-center gap-2">
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => openCampaignModal(camp)}
                    >
                      <Pencil className="h-3.5 w-3.5" /> Sửa
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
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
                          label: 'Bổ sung lịch hôm nay',
                          icon: <CalendarClock className="h-3.5 w-3.5" />,
                          onClick: () => void handleScheduleCampaign(camp),
                        },
                      ]}
                    />
                  </div>
                </div>
              ))}
            </div>
          )}
        </SectionPanel>
      )}

      {/* TAB 3: 7-DAY CALENDAR (GMT+7) */}
      {tab === 'calendar' && (
        <div className="flex flex-col gap-4" data-testid="publishing-calendar-tab">
          {dailyQuotas.length > 0 && (
            <SectionPanel
              title="Hạn mức đăng bài theo tài khoản (GMT+7)"
              subtitle="Theo dõi số bài đã đăng và giữ chỗ trong ngày mục tiêu."
            >
              <div className="grid grid-cols-1 gap-3 p-4 sm:grid-cols-2 lg:grid-cols-4">
                {dailyQuotas.map((q) => (
                  <div
                    key={`${q.account_id}_${q.target_date}`}
                    className="rounded-xl border border-line bg-surface-subtle/40 px-3.5 py-3"
                  >
                    <div className="truncate text-[13px] font-semibold text-ink">
                      {q.account_name}
                    </div>
                    <div className="mt-1 font-mono text-[12px] text-ink-secondary">
                      Đã dùng/giữ chỗ:{' '}
                      <strong>
                        {q.used_or_reserved}/{q.effective_limit}
                      </strong>
                    </div>
                    <div className="mt-0.5 text-[11.5px] text-ink-muted">
                      Còn lại: {q.remaining} · Ngày {q.target_date}
                    </div>
                  </div>
                ))}
              </div>
            </SectionPanel>
          )}

          <SectionPanel
            title="Lịch đăng 7 ngày tới (GMT+7)"
            subtitle="Kéo-thả bài đăng sang ngày khác để đổi lịch nhanh, hoặc nhấp vào thẻ để xem chi tiết & sửa mô tả."
            actions={
              <div className="flex flex-wrap items-center gap-2">
                <Select
                  aria-label="Lọc lịch 7 ngày theo tài khoản Shopee"
                  data-testid="calendar-account-filter"
                  value={effectiveCalendarAccount}
                  onChange={(e) => setCalendarAccountId(e.target.value)}
                  className="w-56"
                >
                  <option value="ALL">
                    Tất cả tài khoản ({Object.values(calendarAccountJobCounts).reduce((a, b) => a + b, 0)})
                  </option>
                  {accounts.map((acc) => (
                    <option key={acc.id} value={acc.id}>
                      {acc.name} ({calendarAccountJobCounts[acc.id] || 0} bài)
                    </option>
                  ))}
                </Select>
              </div>
            }
          >
            <div className="grid grid-cols-1 divide-y divide-line-subtle md:grid-cols-7 md:divide-x md:divide-y-0">
              {calendarDays.map((day) => (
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
                    const droppedJobId =
                      e.dataTransfer.getData('text/plain') || draggingJobId
                    if (droppedJobId) {
                      void handleCalendarDrop(day.ymd, droppedJobId)
                    }
                  }}
                  className={cn(
                    'flex min-h-[220px] flex-col p-3 transition-colors',
                    dragOverYmd === day.ymd && 'bg-brand-soft/30'
                  )}
                >
                  <div className="mb-2.5 flex items-center justify-between border-b border-line-subtle pb-2">
                    <span
                      className={cn(
                        'text-[12.5px] font-semibold',
                        day.isToday ? 'text-brand' : 'text-ink'
                      )}
                    >
                      {day.label}
                    </span>
                    <span className="font-mono text-[11px] text-ink-muted">
                      {day.jobs.length}
                    </span>
                  </div>
                  <div className="flex flex-1 flex-col gap-2">
                    {day.jobs.length === 0 ? (
                      <div className="py-6 text-center text-[11.5px] text-ink-faint">
                        Trống lịch
                      </div>
                    ) : (
                      day.jobs.map((job) => {
                        const meta = publishStatusMeta(job.status)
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
                              setDraggingJobId(job.id)
                              e.dataTransfer.setData('text/plain', job.id)
                            }}
                            onDragEnd={() => {
                              setDraggingJobId(null)
                              setDragOverYmd(null)
                            }}
                            onClick={() => openRescheduleModal(job)}
                            className={cn(
                              'cursor-pointer rounded-lg border border-line bg-surface-subtle/50 p-2 text-left transition-colors hover:border-brand/50 hover:bg-surface',
                              draggable && 'cursor-grab active:cursor-grabbing'
                            )}
                          >
                            <div className="flex items-center justify-between gap-1">
                              <span className="font-mono text-[11px] font-semibold text-ink-secondary">
                                {job.scheduled_at
                                  ? fmtShortDateTime(job.scheduled_at).split(' ')[1] || '—'
                                  : 'Ngay'}
                              </span>
                              <StatusText tone={meta.tone}>{meta.label}</StatusText>
                            </div>
                            <div className="mt-1 truncate text-[12px] font-medium text-ink">
                              {job.caption || `#${job.video_id || job.id.slice(0, 6)}`}
                            </div>
                            <div className="mt-0.5 truncate text-[11px] text-ink-muted">
                              {job.account_name}
                            </div>
                          </div>
                        )
                      })
                    )}
                  </div>
                </div>
              ))}
            </div>
          </SectionPanel>
        </div>
      )}

      {/* TAB 4: EXCEL / GOOGLE SHEETS */}
      {tab === 'sheets' && <SheetImportTab />}

      {/* DETAIL SIDESHEET */}
      <PublishJobDetailSheet
        job={detailJob}
        account={detailAccount}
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
      />

      {/* CREATE JOB MODAL (SINGLE + BATCH MULTI-VIDEO) */}
      <Dialog
        open={jobModalOpen}
        onOpenChange={setJobModalOpen}
        title="Tạo bài đăng Shopee Video"
        description="Chọn 1 hoặc nhiều video đã sẵn sàng, cấu hình lịch rải giờ và mô tả ≤ 150 ký tự."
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
            <FormField label="Tài khoản Shopee" required>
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

            <FormField label="Video sẵn sàng (đã tải / đã Mix)">
              <Select
                aria-label="Chọn video sẵn sàng"
                value={jobVideoId}
                onChange={(e) => {
                  setJobVideoId(e.target.value)
                  if (e.target.value) setJobBatchVideoIds([])
                }}
              >
                <option value="">-- Hoặc chọn tệp video trên máy bên dưới --</option>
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
              <div className="grid max-h-[108px] grid-cols-1 gap-1.5 overflow-y-auto sm:grid-cols-2">
                {readyVideos.slice(0, 50).map((v) => {
                  const checked = jobBatchVideoIds.includes(v.video_id)
                  return (
                    <label
                      key={v.video_id}
                      className={cn(
                        'flex cursor-pointer items-center gap-2 rounded-lg border px-2.5 py-1.5 text-[12px]',
                        checked ? 'border-brand bg-brand-soft/30 text-ink' : 'border-line bg-surface text-ink-secondary'
                      )}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() =>
                          setJobBatchVideoIds((prev) =>
                            checked
                              ? prev.filter((id) => id !== v.video_id)
                              : [...prev, v.video_id]
                          )
                        }
                        className="h-3.5 w-3.5 rounded border-line text-brand focus:ring-brand"
                      />
                      <span className="truncate">
                        #{v.video_id.slice(-6)} · {v.description || v.channel_handle || 'Video'}
                      </span>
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
                  />
                </FormField>
              </div>

              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <span className="text-[12px] font-semibold text-ink">
                    Xem trước các mốc giờ đăng ({batchPreviewDisplayTimes.length} mốc)
                  </span>
                  <button
                    type="button"
                    onClick={() => setJobBatchSeed((s) => s + 1)}
                    className="inline-flex items-center gap-1 text-[11.5px] font-medium text-brand hover:underline"
                  >
                    <RefreshCw className="h-3 w-3" /> Tạo lại mốc giờ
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
                    'rounded-lg border px-3 py-2 text-[12px]',
                    batchTooDense
                      ? 'border-red-300 bg-red-50 font-medium text-red-800'
                      : 'border-amber-200 bg-amber-50/70 text-amber-900'
                  )}
                >
                  {batchSummaryMessage}
                </div>
              </div>
            </div>
          ) : (
            <>
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <FormField
                  label="Tệp video trên máy (tùy chọn)"
                  hint="Chọn tệp .mp4 từ máy tính qua ứng dụng ShopeeVideo hoặc nhập mã tệp."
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
                        {uploadingLocalMp4 ? 'Đang nạp MP4...' : 'Chọn tệp .mp4 từ máy tính'}
                      </Button>
                      <Input
                        value={jobLocalAssetId}
                        onChange={(e) => setJobLocalAssetId(e.target.value)}
                        placeholder="Mã tệp video..."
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
                          Đã nạp <strong>{localUploadInfo.file_name}</strong> ({localUploadInfo.asset_id}
                          {localUploadInfo.file_size ? ` · ${fmtBytes(localUploadInfo.file_size)}` : ''}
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

                <FormField label="Chính sách không có quyền giỏ hàng">
                  <Select
                    aria-label="Chính sách không có giỏ hàng"
                    value={jobNoCartPolicy}
                    onChange={(e) => {
                      setJobNoCartPolicy(e.target.value as 'block' | 'post_without_cart')
                      setJobNoCartDirty(true)
                    }}
                  >
                    <option value="block">Chặn đăng</option>
                    <option value="post_without_cart">Vẫn đăng video thường</option>
                  </Select>
                </FormField>
              </div>

              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <FormField label="Chế độ hẹn giờ">
                  <Select
                    aria-label="Chế độ hẹn giờ"
                    value={jobScheduleMode}
                    onChange={(e) => setJobScheduleMode(e.target.value as 'schedule' | 'now')}
                  >
                    <option value="schedule">Hẹn giờ đăng</option>
                    <option value="now">Đưa vào hàng đợi đăng ngay</option>
                  </Select>
                </FormField>

                {jobScheduleMode === 'schedule' && (
                  <FormField label="Thời điểm đăng (GMT+7)">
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
            label="Mô tả bài đăng"
            hint={`Xem trước chuẩn Shopee (${captionPreview.length}/${SHOPEE_CAPTION_MAX_LEN} ký tự): ${captionPreview.text}`}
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
                  Tự động gắn giỏ hàng sản phẩm Shopee đã khớp
                </div>
                <div className="text-[12px] text-ink-muted">
                  {selectedReadyVideo?.matched_products?.length
                    ? `Đã tìm thấy ${selectedReadyVideo.matched_products.length} sản phẩm đã xác nhận cho video này.`
                    : 'Video chưa có sản phẩm khớp hoặc đang dùng tệp cục bộ.'}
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

      {/* RESCHEDULE MODAL (TIME + CAPTION) */}
      <Dialog
        open={Boolean(rescheduleTarget)}
        onOpenChange={(open) => {
          if (!open) setRescheduleTarget(null)
        }}
        title="Đổi lịch & sửa mô tả bài đăng"
        description={
          rescheduleTarget
            ? `Bài đăng #${rescheduleTarget.video_id || rescheduleTarget.id.slice(0, 8)} · ${rescheduleTarget.account_name}`
            : ''
        }
        size="md"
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
        <form onSubmit={(e) => void handleRescheduleSubmit(e)} className="flex flex-col gap-3.5">
          {rescheduleError && (
            <div
              role="alert"
              className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12.5px] text-red-800"
            >
              {rescheduleError}
            </div>
          )}
          <FormField label="Giờ hẹn mới (GMT+7)" required>
            <Input
              type="datetime-local"
              value={rescheduleValue}
              onChange={(e) => setRescheduleValue(e.target.value)}
            />
          </FormField>
          <FormField
            label={`Mô tả bài đăng (tối đa ${SHOPEE_CAPTION_MAX_LEN} ký tự)`}
            hint={`${rescheduleCaption.length}/${SHOPEE_CAPTION_MAX_LEN} ký tự`}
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

      {/* OUTCOME REVIEW MODAL */}
      <Dialog
        open={Boolean(outcomeTarget)}
        onOpenChange={(open) => {
          if (!open) setOutcomeTarget(null)
        }}
        title="Cần kiểm tra kết quả đăng bài"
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
              <FormField label="Liên kết bài đăng (tùy chọn)">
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

      {/* AUTO-SCHEDULE CRUD MODAL (LỊCH TỰ ĐỘNG) */}
      <Dialog
        open={campModalOpen}
        onOpenChange={setCampModalOpen}
        title={editingCamp ? 'Chỉnh sửa lịch tự động' : 'Tạo lịch tự động'}
        size="lg"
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
                placeholder="VD: Gia dụng 08:00-22:00"
              />
            </FormField>
            <FormField label="Tài khoản Shopee" required>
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

          <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
            <FormField label="Số bài / ngày">
              <Input
                type="number"
                aria-label="Số bài / ngày"
                data-testid="auto-schedule-daily-quota"
                min={1}
                max={100}
                value={campDailyQuota}
                onChange={(e) => setCampDailyQuota(e.target.value)}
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
              />
            </FormField>
          </div>

          {/* Preview Time-Slot Pills + Density Warning (W7-5) */}
          <div className="space-y-2 rounded-xl border border-line bg-surface-subtle/40 p-3">
            <div className="flex items-center justify-between gap-2">
              <span className="text-[12px] font-semibold text-ink">
                Xem trước các mốc giờ đăng ({campPreviewDisplayTimes.length} mốc)
              </span>
              <button
                type="button"
                data-testid="regenerate-preview-slots"
                onClick={() => setCampPreviewSeed((s) => s + 1)}
                className="inline-flex items-center gap-1 text-[11.5px] font-medium text-brand hover:underline"
              >
                <RefreshCw className="h-3 w-3" /> Tạo lại mốc giờ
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
                  : 'border-amber-200 bg-amber-50/75 text-amber-900'
              )}
            >
              {campTooDense && (
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-red-600" />
              )}
              <span>{campSummaryMessage}</span>
            </div>
          </div>

          {channels.length > 0 && (
            <FormField label="Kênh TikTok nguồn (bỏ trống = lấy tất cả kênh)">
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
            label="Mẫu mô tả lịch tự động"
            hint={`Xem trước chuẩn Shopee (${campCaptionPreview.length}/${SHOPEE_CAPTION_MAX_LEN} ký tự): ${campCaptionPreview.text}`}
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
            <FormField label="Chính sách không có giỏ hàng">
              <Select
                aria-label="Chính sách giỏ hàng lịch tự động"
                value={campNoCartPolicy}
                onChange={(e) => {
                  setCampNoCartPolicy(e.target.value as 'block' | 'post_without_cart')
                  setCampNoCartDirty(true)
                }}
              >
                <option value="block">Chặn đăng</option>
                <option value="post_without_cart">Vẫn đăng video thường</option>
              </Select>
            </FormField>

            <div className="flex flex-col justify-center gap-2 pt-2">
              <label className="flex items-center justify-between text-[13px] text-ink">
                <span>Tự động gắn sản phẩm giỏ hàng</span>
                <Switch
                  checked={campAutoAttach}
                  onChange={setCampAutoAttach}
                  label="Tự động gắn sản phẩm"
                />
              </label>
              <label className="flex items-center justify-between text-[13px] text-ink">
                <span>Kích hoạt lịch tự động</span>
                <Switch checked={campEnabled} onChange={setCampEnabled} label="Kích hoạt lịch tự động" />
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
            ? `Lịch tự động "${deleteTarget.label}" sẽ bị xóa vĩnh viễn.`
            : `Bài đăng ${deleteTarget?.label || ''} sẽ bị hủy hoặc xóa khỏi hàng đợi.`
        }
        confirmLabel="Xác nhận xóa"
        loading={deleteJobMut.isPending || deleteCampMut.isPending}
        onConfirm={handleConfirmDelete}
      />
    </div>
  )
}
