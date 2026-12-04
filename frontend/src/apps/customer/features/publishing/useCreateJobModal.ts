import type React from 'react'
import { useEffect, useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { ACCOUNTS_QUERY_KEYS } from '@/api/queries/accounts'
import {
  useBatchCreatePublishJobs,
  useCreatePublishJob,
  type PublishJobResponse,
  type PublishingAccountSummary,
  type PublishingReadyVideo,
} from '@/api/queries/publishing'
import { apiRequest } from '@/shared/api/httpClient'
import {
  DEFAULT_CAPTION_TEMPLATE,
  SHOPEE_CAPTION_MAX_LEN,
  formatShopeeCaption,
} from '@/shared/caption'
import { toDatetimeLocalValue } from '@/shared/format'
import { todayYmd } from '@/shared/schedule'
import type { CreateJobModalProps } from './CreateJobModal'
import { formatApiErrorMessage } from './publishingHelpers'
import { useLocalMp4Upload } from './useLocalMp4Upload'
import { usePublishSlotPreview } from './usePublishSlotPreview'

export interface UseCreateJobModalOptions {
  accounts: PublishingAccountSummary[]
  readyVideos: PublishingReadyVideo[]
  effectiveDefaultHashtags: string
  effectiveDefaultWindowStart: string
  effectiveDefaultWindowEnd: string
  effectiveCaptionTemplate: string
  resolveAccountPolicy: (accId: string) => 'block' | 'post_without_cart'
  ctxDesktopOnline: boolean
  ctxPreviewToken: string
  ctxPreviewAddr: string
  pushToast: (tone: 'success' | 'warning' | 'error' | 'info', msg: string) => void
  recordJobTransitions: (job: PublishJobResponse | null | undefined) => void
}

export function useCreateJobModal({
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
}: UseCreateJobModalOptions) {
  const qc = useQueryClient()
  const createJobMut = useCreatePublishJob()
  const batchCreateJobsMut = useBatchCreatePublishJobs()

  const [jobModalOpen, setJobModalOpen] = useState(false)
  const [jobAccountId, setJobAccountId] = useState('')
  const [jobVideoId, setJobVideoId] = useState('')
  const [jobBatchVideoIds, setJobBatchVideoIds] = useState<string[]>([])
  const [jobBatchDate, setJobBatchDate] = useState(() => todayYmd())
  const [jobBatchStart, setJobBatchStart] = useState('08:00')
  const [jobBatchEnd, setJobBatchEnd] = useState('22:00')
  const [jobBatchJitter, setJobBatchJitter] = useState('15')
  const [jobBatchSeed, setJobBatchSeed] = useState(1)
  const [jobLocalAssetId, setJobLocalAssetId] = useState('')
  const [jobCaption, setJobCaption] = useState(DEFAULT_CAPTION_TEMPLATE)
  const [jobCaptionDirty, setJobCaptionDirty] = useState(false)
  const [jobScheduleMode, setJobScheduleMode] = useState<'schedule' | 'now'>('schedule')
  const [jobScheduledAt, setJobScheduledAt] = useState('')
  const [jobAttachCart, setJobAttachCart] = useState(true)
  const [jobNoCartPolicy, setJobNoCartPolicy] = useState<'block' | 'post_without_cart'>('block')
  const [jobNoCartDirty, setJobNoCartDirty] = useState(false)
  const [jobFormError, setJobFormError] = useState('')

  const localMp4 = useLocalMp4Upload({
    enabled: jobModalOpen,
    ctxDesktopOnline,
    ctxPreviewToken,
    ctxPreviewAddr,
    pushToast,
    onUploaded: (info) => {
      setJobLocalAssetId(info.asset_id)
      setJobVideoId('')
    },
  })

  const selectedReadyVideo = useMemo(
    () => readyVideos.find((v) => v.video_id === jobVideoId) ?? null,
    [readyVideos, jobVideoId]
  )

  useEffect(() => {
    if (jobModalOpen && !jobCaptionDirty) setJobCaption(effectiveCaptionTemplate)
  }, [jobModalOpen, jobCaptionDirty, effectiveCaptionTemplate])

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

  const batchCountNum = jobBatchVideoIds.length
  const batchJitterNum = Math.max(0, Math.min(60, Number(jobBatchJitter) || 0))
  const batchSlotPreview = usePublishSlotPreview({
    enabled: jobModalOpen && batchCountNum > 1,
    targetDate: jobBatchDate || todayYmd(),
    count: batchCountNum,
    startTime: jobBatchStart,
    endTime: jobBatchEnd,
    jitterMinutes: batchJitterNum,
    seed: jobBatchSeed,
  })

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
    batchSlotPreview.clearRemotePreview()
    setJobLocalAssetId('')
    localMp4.resetLocalUpload()
    setJobCaption(effectiveCaptionTemplate)
    setJobCaptionDirty(false)
    setJobScheduleMode('schedule')
    setJobScheduledAt(toDatetimeLocalValue(new Date(Date.now() + 3600_000).toISOString()))
    setJobAttachCart(true)
    setJobNoCartPolicy(resolveAccountPolicy(defaultAcc?.id || ''))
    setJobNoCartDirty(false)
    setJobFormError('')
    setJobModalOpen(true)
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
          scheduled_slots: batchSlotPreview.slotsIso,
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
        if (!Number.isNaN(parsed.getTime())) scheduledIso = parsed.toISOString()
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
          jobLocalAssetId.trim() && localMp4.localUploadInfo?.machine_id
            ? localMp4.localUploadInfo.machine_id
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

  const modalProps: CreateJobModalProps = {
    open: jobModalOpen,
    onOpenChange: setJobModalOpen,
    accounts,
    readyVideos,
    selectedReadyVideo,
    accountId: jobAccountId,
    onAccountChange: (nextId) => {
      setJobAccountId(nextId)
      setJobNoCartPolicy(resolveAccountPolicy(nextId))
      setJobNoCartDirty(false)
    },
    videoId: jobVideoId,
    onVideoChange: (nextVid) => {
      setJobVideoId(nextVid)
      if (nextVid) {
        setJobBatchVideoIds([])
        setJobLocalAssetId('')
        localMp4.setLocalUploadInfo(null)
        localMp4.setLocalUploadError('')
      }
    },
    batchVideoIds: jobBatchVideoIds,
    onBatchVideoIdsChange: setJobBatchVideoIds,
    batchDate: jobBatchDate,
    onBatchDateChange: setJobBatchDate,
    batchStart: jobBatchStart,
    onBatchStartChange: setJobBatchStart,
    batchEnd: jobBatchEnd,
    onBatchEndChange: setJobBatchEnd,
    batchJitter: jobBatchJitter,
    onBatchJitterChange: setJobBatchJitter,
    batchPreviewDisplayTimes: batchSlotPreview.displayTimes,
    batchTooDense: batchSlotPreview.tooDense,
    batchSummaryMessage: batchSlotPreview.summaryMessage,
    onRegenerateBatchPreview: () => setJobBatchSeed((s) => s + 1),
    localAssetId: jobLocalAssetId,
    onLocalAssetIdChange: (nextAsset) => {
      setJobLocalAssetId(nextAsset)
      if (localMp4.localUploadInfo && nextAsset.trim() !== localMp4.localUploadInfo.asset_id) {
        localMp4.setLocalUploadInfo(null)
      }
    },
    uploadingLocalMp4: localMp4.uploadingLocalMp4,
    localUploadInfo: localMp4.localUploadInfo,
    localUploadError: localMp4.localUploadError,
    onLocalMp4Pick: (e) => void localMp4.handleLocalMp4Pick(e),
    noCartPolicy: jobNoCartPolicy,
    onNoCartPolicyChange: (v) => {
      setJobNoCartPolicy(v)
      setJobNoCartDirty(true)
    },
    scheduleMode: jobScheduleMode,
    onScheduleModeChange: setJobScheduleMode,
    scheduledAt: jobScheduledAt,
    onScheduledAtChange: setJobScheduledAt,
    caption: jobCaption,
    onCaptionChange: (next) => {
      setJobCaption(next)
      setJobCaptionDirty(true)
    },
    captionPlaceholder: effectiveCaptionTemplate,
    captionPreview,
    attachCart: jobAttachCart,
    onAttachCartChange: setJobAttachCart,
    formError: jobFormError,
    submitting: createJobMut.isPending || batchCreateJobsMut.isPending,
    onSubmit: (e) => void handleCreateJobSubmit(e),
  }

  return { openCreateJobModal, modalProps }
}
