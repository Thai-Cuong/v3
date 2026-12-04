import type React from 'react'
import { useEffect, useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { ACCOUNTS_QUERY_KEYS } from '@/api/queries/accounts'
import {
  useCreateCampaign,
  useScheduleAllCampaigns,
  useScheduleCampaign,
  useToggleCampaign,
  useUpdateCampaign,
  type PublishCampaignResponse,
  type PublishingAccountSummary,
  type PublishingChannelSummary,
} from '@/api/queries/publishing'
import { apiRequest } from '@/shared/api/httpClient'
import {
  DEFAULT_CAPTION_TEMPLATE,
  SHOPEE_CAPTION_MAX_LEN,
  formatShopeeCaption,
} from '@/shared/caption'
import { todayYmd } from '@/shared/schedule'
import type { CampaignModalProps } from './CampaignModal'
import { formatApiErrorMessage } from './publishingHelpers'
import { usePublishSlotPreview } from './usePublishSlotPreview'

export interface UseCampaignModalOptions {
  accounts: PublishingAccountSummary[]
  channels: PublishingChannelSummary[]
  effectiveDefaultHashtags: string
  effectiveDefaultDailyQuota: number
  effectiveDefaultWindowStart: string
  effectiveDefaultWindowEnd: string
  effectiveCaptionTemplate: string
  resolveAccountPolicy: (accId: string) => 'block' | 'post_without_cart'
  pushToast: (tone: 'success' | 'warning' | 'error' | 'info', msg: string) => void
}

export function useCampaignModal({
  accounts,
  channels,
  effectiveDefaultHashtags,
  effectiveDefaultDailyQuota,
  effectiveDefaultWindowStart,
  effectiveDefaultWindowEnd,
  effectiveCaptionTemplate,
  resolveAccountPolicy,
  pushToast,
}: UseCampaignModalOptions) {
  const qc = useQueryClient()
  const createCampMut = useCreateCampaign()
  const updateCampMut = useUpdateCampaign()
  const toggleCampMut = useToggleCampaign()
  const scheduleCampMut = useScheduleCampaign()
  const scheduleAllMut = useScheduleAllCampaigns()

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
  const [campCaption, setCampCaption] = useState(DEFAULT_CAPTION_TEMPLATE)
  const [campCaptionDirty, setCampCaptionDirty] = useState(false)
  const [campAutoAttach, setCampAutoAttach] = useState(true)
  const [campNoCartPolicy, setCampNoCartPolicy] = useState<'block' | 'post_without_cart'>('block')
  const [campNoCartDirty, setCampNoCartDirty] = useState(false)
  const [campEnabled, setCampEnabled] = useState(true)
  const [campError, setCampError] = useState('')
  const [scheduleFeedback, setScheduleFeedback] = useState<string | null>(null)

  useEffect(() => {
    if (campModalOpen && !editingCamp && !campCaptionDirty) setCampCaption(effectiveCaptionTemplate)
  }, [campModalOpen, editingCamp, campCaptionDirty, effectiveCaptionTemplate])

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

  const campCountNum = Math.max(1, Math.min(100, Number(campDailyQuota) || 5))
  const campJitterNum = Math.max(0, Math.min(60, Number(campJitter) || 0))
  const campSlotPreview = usePublishSlotPreview({
    enabled: campModalOpen,
    targetDate: todayYmd(),
    count: campCountNum,
    startTime: campStart,
    endTime: campEnd,
    jitterMinutes: campJitterNum,
    seed: campPreviewSeed,
  })

  const openCampaignModal = (camp?: PublishCampaignResponse) => {
    setCampError('')
    setCampNoCartDirty(false)
    setCampCaptionDirty(false)
    campSlotPreview.clearRemotePreview()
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

  const modalProps: CampaignModalProps = {
    open: campModalOpen,
    onOpenChange: setCampModalOpen,
    editingCamp,
    accounts,
    channels,
    name: campName,
    onNameChange: setCampName,
    accountId: campAccountId,
    onAccountChange: (nextId) => {
      setCampAccountId(nextId)
      setCampNoCartPolicy(resolveAccountPolicy(nextId))
      setCampNoCartDirty(false)
    },
    selectedChannels: campChannels,
    onToggleChannel: (handle) =>
      setCampChannels((prev) =>
        prev.includes(handle) ? prev.filter((x) => x !== handle) : [...prev, handle]
      ),
    dailyQuota: campDailyQuota,
    onDailyQuotaChange: setCampDailyQuota,
    startTime: campStart,
    onStartTimeChange: setCampStart,
    endTime: campEnd,
    onEndTimeChange: setCampEnd,
    jitter: campJitter,
    onJitterChange: setCampJitter,
    previewDisplayTimes: campSlotPreview.displayTimes,
    tooDense: campSlotPreview.tooDense,
    summaryMessage: campSlotPreview.summaryMessage,
    onRegeneratePreview: () => setCampPreviewSeed((s) => s + 1),
    caption: campCaption,
    onCaptionChange: (next) => {
      setCampCaption(next)
      setCampCaptionDirty(true)
    },
    captionPreview: campCaptionPreview,
    noCartPolicy: campNoCartPolicy,
    onNoCartPolicyChange: (v) => {
      setCampNoCartPolicy(v)
      setCampNoCartDirty(true)
    },
    autoAttach: campAutoAttach,
    onAutoAttachChange: setCampAutoAttach,
    enabled: campEnabled,
    onEnabledChange: setCampEnabled,
    error: campError,
    loading: createCampMut.isPending || updateCampMut.isPending,
    onSubmit: (e) => void handleCampaignSubmit(e),
  }

  return {
    openCampaignModal,
    handleToggleCampaign,
    handleScheduleCampaign,
    handleScheduleAll,
    scheduleAllPending: scheduleAllMut.isPending,
    scheduleFeedback,
    setScheduleFeedback,
    modalProps,
  }
}
