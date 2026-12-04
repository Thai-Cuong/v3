import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { CheckCircle2, Plus, RefreshCw, Sparkles } from 'lucide-react'
import {
  usePublishingOverview,
  type PublishJobResponse,
  type PublishJobTransitionItem,
} from '@/api/queries/publishing'
import { useSettingsValues } from '@/api/queries/system'
import { useCustomerAuth } from '@/apps/customer/shell/CustomerAuthProvider'
import { useShellUI } from '@/apps/customer/shell/ShellUIProvider'
import { DEFAULT_CAPTION_TEMPLATE, DEFAULT_HASHTAGS } from '@/shared/caption'
import { readLocationQuery } from '@/shared/router'
import { Button, ConfirmDialog, PageHeader, SegmentedControl } from '@/shared/ui'
import { CalendarTab } from './CalendarTab'
import { CampaignModal } from './CampaignModal'
import { CampaignsTab } from './CampaignsTab'
import { CreateJobModal } from './CreateJobModal'
import { OutcomeReviewModal, RescheduleModal } from './JobActionModals'
import PublishJobDetailSheet from './JobDetailSheet'
import { JobsTab } from './JobsTab'
import SheetImportTab from './SheetImportTab'
import {
  PENDING_STATUSES,
  buildIsoForVnDateAndTime,
  formatApiErrorMessage,
  formatPublishStepLabel,
  next7VnDays,
  vnYmd,
  type JobStatusFilter,
  type PubTab,
} from './publishingHelpers'
import { useCampaignModal } from './useCampaignModal'
import { useCreateJobModal } from './useCreateJobModal'
import { usePublishingJobActions } from './usePublishingJobActions'

export default function PublishingPage() {
  const {
    desktopOnline: ctxDesktopOnline,
    previewToken: ctxPreviewToken,
    previewAddr: ctxPreviewAddr,
  } = useCustomerAuth()
  const { pushToast, openVideoPreview } = useShellUI()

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
    for (const v of readyVideos) map.set(v.video_id, v)
    return map
  }, [readyVideos])

  const [calendarAccountId, setCalendarAccountId] = useState<string>('')
  const [draggingJobId, setDraggingJobId] = useState<string | null>(null)
  const [dragOverYmd, setDragOverYmd] = useState<string | null>(null)

  const [detailJobId, setDetailJobId] = useState<string | null>(null)
  const [transitionsByJobId, setTransitionsByJobId] = useState<
    Record<string, PublishJobTransitionItem[]>
  >({})

  const recordJobTransitions = useCallback((job: PublishJobResponse | null | undefined) => {
    if (job && Array.isArray(job.transitions) && job.transitions.length > 0) {
      setTransitionsByJobId((prev) => ({ ...prev, [job.id]: job.transitions! }))
    }
  }, [])

  const resolveAccountPolicy = useCallback(
    (accId: string): 'block' | 'post_without_cart' => {
      const found = accounts.find((a) => a.id === accId)
      if (found?.no_cart_policy === 'block') return 'block'
      if (found?.no_cart_policy === 'post_without_cart') return 'post_without_cart'
      return effectiveDefaultNoCartPolicy
    },
    [accounts, effectiveDefaultNoCartPolicy]
  )

  const jobActions = usePublishingJobActions({
    detailJobId,
    setDetailJobId,
    pushToast,
    recordJobTransitions,
  })

  const createJobCtrl = useCreateJobModal({
    accounts,
    readyVideos,
    effectiveDefaultHashtags,
    effectiveDefaultWindowStart,
    effectiveDefaultWindowEnd,
    effectiveCaptionTemplate,
    resolveAccountPolicy,
    ctxDesktopOnline,
    ctxPreviewToken,
    ctxPreviewAddr,
    pushToast,
    recordJobTransitions,
  })

  const campaignCtrl = useCampaignModal({
    accounts,
    channels,
    effectiveDefaultHashtags,
    effectiveDefaultDailyQuota,
    effectiveDefaultWindowStart,
    effectiveDefaultWindowEnd,
    effectiveCaptionTemplate,
    resolveAccountPolicy,
    pushToast,
  })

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
    if (firstWithJobs) setCalendarAccountId(firstWithJobs.id)
    else if (accounts.length > 0) setCalendarAccountId('ALL')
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

  const handleCalendarDrop = async (targetYmd: string, jobId: string) => {
    setDraggingJobId(null)
    setDragOverYmd(null)
    const job = jobs.find((j) => j.id === jobId)
    if (!job) return
    const currentYmd = job.target_date || (job.scheduled_at ? vnYmd(new Date(job.scheduled_at)) : '')
    if (currentYmd === targetYmd) return
    const nextIso = buildIsoForVnDateAndTime(targetYmd, job.scheduled_at)
    try {
      const updated = await jobActions.rescheduleMut.mutateAsync({
        jobId: job.id,
        body: { scheduled_at: nextIso },
      })
      recordJobTransitions(updated)
      pushToast('success', `Đã dời lịch bài đăng sang ngày ${targetYmd}.`)
    } catch (err) {
      pushToast('error', formatApiErrorMessage(err))
    }
  }

  return (
    <div className="flex flex-col gap-5 pb-10">
      <PageHeader
        title="Lịch đăng"
        subtitle="Quản lý bài đăng, hẹn giờ tự động và nhập lịch từ Excel / Google Sheets."
        actions={
          <>
            <Button variant="secondary" onClick={() => campaignCtrl.openCampaignModal()}>
              <Sparkles className="h-3.5 w-3.5" /> Tạo lịch tự động
            </Button>
            <Button variant="primary" onClick={createJobCtrl.openCreateJobModal}>
              <Plus className="h-3.5 w-3.5" /> Tạo bài đăng
            </Button>
          </>
        }
      />

      {campaignCtrl.scheduleFeedback && (
        <div className="flex items-center justify-between gap-3 rounded-xl border border-blue-200 bg-blue-50/70 px-4 py-3 text-[13px] text-blue-900">
          <span>{campaignCtrl.scheduleFeedback}</span>
          <Button size="sm" variant="ghost" onClick={() => campaignCtrl.setScheduleFeedback(null)}>
            Đóng
          </Button>
        </div>
      )}

      {jobActions.dryRunReport && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-blue-200 bg-blue-50/75 px-4 py-3 text-[13px] text-blue-900">
          <div className="flex items-center gap-2">
            <CheckCircle2 className="h-4 w-4 shrink-0 text-blue-600" />
            <span>
              <strong>Chạy thử OK</strong> — Đã kiểm tra:{' '}
              <span className="text-[12.5px]">
                {jobActions.dryRunReport.steps.map((s) => formatPublishStepLabel(s)).join(' → ') ||
                  'Sẵn sàng đăng'}
              </span>
            </span>
          </div>
          <Button size="sm" variant="ghost" onClick={() => jobActions.setDryRunReport(null)}>
            Ẩn
          </Button>
        </div>
      )}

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
              loading={campaignCtrl.scheduleAllPending}
              onClick={() => void campaignCtrl.handleScheduleAll()}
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

      {tab === 'jobs' && (
        <JobsTab
          jobs={filteredJobs}
          loading={overviewQuery.isLoading}
          accounts={accounts}
          readyVideoById={readyVideoById}
          counts={counts}
          search={search}
          onSearchChange={setSearch}
          statusFilter={statusFilter}
          onStatusFilterChange={setStatusFilter}
          accountFilter={accountFilter}
          onAccountFilterChange={setAccountFilter}
          onResetFilters={() => {
            setStatusFilter('ALL')
            setAccountFilter('ALL')
            setSearch('')
          }}
          executePending={jobActions.executePending}
          onRowClick={(j) => setDetailJobId(j.id)}
          onPreviewVideo={openVideoPreview}
          onExecuteJob={(job, dryRun) => void jobActions.handleExecuteJob(job, dryRun)}
          onOpenReschedule={jobActions.openRescheduleModal}
          onOpenOutcomeReview={jobActions.openOutcomeReviewModal}
          onRequestDeleteJob={(j) =>
            jobActions.setDeleteTarget({
              kind: 'job',
              id: j.id,
              label: `#${j.video_id || j.id.slice(0, 8)}`,
            })
          }
        />
      )}

      {tab === 'campaigns' && (
        <CampaignsTab
          campaigns={campaigns}
          onOpenModal={campaignCtrl.openCampaignModal}
          onToggleCampaign={(camp, next) => void campaignCtrl.handleToggleCampaign(camp, next)}
          onRequestDeleteCampaign={(camp) =>
            jobActions.setDeleteTarget({ kind: 'campaign', id: camp.id, label: camp.name })
          }
          onScheduleCampaign={(camp) => void campaignCtrl.handleScheduleCampaign(camp)}
        />
      )}

      {tab === 'calendar' && (
        <CalendarTab
          accounts={accounts}
          calendarAccountJobCounts={calendarAccountJobCounts}
          effectiveCalendarAccount={effectiveCalendarAccount}
          onCalendarAccountChange={setCalendarAccountId}
          calendarDays={calendarDays}
          draggingJobId={draggingJobId}
          dragOverYmd={dragOverYmd}
          onSetDraggingJobId={setDraggingJobId}
          onSetDragOverYmd={setDragOverYmd}
          onDropJob={(ymd, id) => void handleCalendarDrop(ymd, id)}
          onOpenReschedule={jobActions.openRescheduleModal}
          onOpenDetail={setDetailJobId}
        />
      )}

      {tab === 'sheets' && <SheetImportTab />}

      <PublishJobDetailSheet
        job={detailJob}
        account={detailAccount}
        readyVideo={detailJob?.video_id ? readyVideoById.get(detailJob.video_id) : null}
        busy={jobActions.sheetBusy}
        lastDryRunSteps={
          jobActions.dryRunReport?.jobId === detailJob?.id
            ? jobActions.dryRunReport?.steps
            : undefined
        }
        onClose={() => setDetailJobId(null)}
        onExecute={(job, dryRun) => void jobActions.handleExecuteJob(job, dryRun)}
        onOpenReschedule={jobActions.openRescheduleModal}
        onOpenOutcomeReview={jobActions.openOutcomeReviewModal}
        onRequestDelete={(job) =>
          jobActions.setDeleteTarget({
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

      <CreateJobModal {...createJobCtrl.modalProps} />
      <RescheduleModal {...jobActions.rescheduleModalProps} />
      <OutcomeReviewModal {...jobActions.outcomeModalProps} />
      <CampaignModal {...campaignCtrl.modalProps} />

      <ConfirmDialog
        open={Boolean(jobActions.deleteTarget)}
        onOpenChange={(open) => {
          if (!open) jobActions.setDeleteTarget(null)
        }}
        title={
          jobActions.deleteTarget?.kind === 'campaign'
            ? 'Xóa lịch tự động?'
            : 'Xóa / Hủy bài đăng?'
        }
        description={
          jobActions.deleteTarget?.kind === 'campaign'
            ? `Bạn có chắc muốn xóa lịch tự động "${jobActions.deleteTarget.label}"? Các bài đã lên lịch trước đó vẫn giữ nguyên.`
            : `Bạn có chắc muốn xóa hoặc hủy bài đăng ${jobActions.deleteTarget?.label ?? ''}?`
        }
        confirmLabel="Xác nhận xóa"
        danger
        loading={jobActions.deletePending}
        onConfirm={jobActions.handleConfirmDelete}
      />
    </div>
  )
}
