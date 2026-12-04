import type React from 'react'
import { useCallback, useState } from 'react'
import {
  useDeleteCampaign,
  useDeletePublishJob,
  useExecutePublishJob,
  useOutcomeReviewPublishJob,
  useReschedulePublishJob,
  type PublishJobResponse,
} from '@/api/queries/publishing'
import { SHOPEE_CAPTION_MAX_LEN } from '@/shared/caption'
import { toDatetimeLocalValue } from '@/shared/format'
import { formatApiErrorMessage, publishStatusMeta } from './publishingHelpers'

export type DeleteTarget = {
  kind: 'job' | 'campaign'
  id: string
  label: string
}

export function usePublishingJobActions({
  detailJobId,
  setDetailJobId,
  pushToast,
  recordJobTransitions,
}: {
  detailJobId: string | null
  setDetailJobId: (id: string | null) => void
  pushToast: (tone: 'success' | 'warning' | 'error' | 'info', msg: string) => void
  recordJobTransitions: (job: PublishJobResponse | null | undefined) => void
}) {
  const rescheduleMut = useReschedulePublishJob()
  const deleteJobMut = useDeletePublishJob()
  const executeJobMut = useExecutePublishJob()
  const outcomeReviewMut = useOutcomeReviewPublishJob()
  const deleteCampMut = useDeleteCampaign()

  const [dryRunReport, setDryRunReport] = useState<{ jobId: string; steps: string[] } | null>(null)
  const [rescheduleTarget, setRescheduleTarget] = useState<PublishJobResponse | null>(null)
  const [rescheduleValue, setRescheduleValue] = useState('')
  const [rescheduleCaption, setRescheduleCaption] = useState('')
  const [rescheduleError, setRescheduleError] = useState('')

  const [outcomeTarget, setOutcomeTarget] = useState<PublishJobResponse | null>(null)
  const [outcomeDecision, setOutcomeDecision] = useState<'PUBLISHED' | 'FAILED'>('PUBLISHED')
  const [outcomePostId, setOutcomePostId] = useState('')
  const [outcomePostUrl, setOutcomePostUrl] = useState('')
  const [outcomeNote, setOutcomeNote] = useState('')
  const [outcomeError, setOutcomeError] = useState('')

  const [deleteTarget, setDeleteTarget] = useState<DeleteTarget | null>(null)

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
    [executeJobMut, pushToast, recordJobTransitions]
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

  return {
    rescheduleMut,
    executePending: executeJobMut.isPending,
    deletePending: deleteJobMut.isPending || deleteCampMut.isPending,
    sheetBusy: executeJobMut.isPending || deleteJobMut.isPending,
    dryRunReport,
    setDryRunReport,
    handleExecuteJob,
    openRescheduleModal,
    openOutcomeReviewModal,
    deleteTarget,
    setDeleteTarget,
    handleConfirmDelete,
    rescheduleModalProps: {
      target: rescheduleTarget,
      scheduledValue: rescheduleValue,
      onScheduledValueChange: setRescheduleValue,
      caption: rescheduleCaption,
      onCaptionChange: setRescheduleCaption,
      error: rescheduleError,
      loading: rescheduleMut.isPending,
      onClose: () => setRescheduleTarget(null),
      onSubmit: (e: React.FormEvent) => void handleRescheduleSubmit(e),
    },
    outcomeModalProps: {
      target: outcomeTarget,
      decision: outcomeDecision,
      onDecisionChange: setOutcomeDecision,
      postId: outcomePostId,
      onPostIdChange: setOutcomePostId,
      postUrl: outcomePostUrl,
      onPostUrlChange: setOutcomePostUrl,
      note: outcomeNote,
      onNoteChange: setOutcomeNote,
      error: outcomeError,
      loading: outcomeReviewMut.isPending,
      onClose: () => setOutcomeTarget(null),
      onSubmit: (e: React.FormEvent) => void handleOutcomeReviewSubmit(e),
    },
  }
}
