import React, { useEffect, useMemo, useState } from 'react'
import {
  Bell,
  CheckCheck,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Copy,
  Film,
  Lock,
  RefreshCw,
  ShieldCheck,
  Smartphone,
  Trash2,
  TrendingUp,
  XCircle,
} from 'lucide-react'
import {
  fetchAccountVideosPage,
  useAccountCookie,
  useAccountDetail,
  useAccountNotifications,
  useAccountPerformance,
  useAccountVideos,
  useBulkDeleteAccountVideos,
  useDeleteAccountVideo,
  useFullPrecheckAccount,
  useMarkNotificationsRead,
  useMcnReply,
  useRefreshAccountNotifications,
  useSyncAccount,
  type AccountPerfRange,
  type AccountVideosResponse,
} from '@/api/queries/accounts'
import { useAuth } from '@/shared/authContext'
import { cn, fmtCompact, fmtInt, fmtShortDateTime, fmtVndFull } from '@/shared/format'
import {
  Button,
  ConfirmDialog,
  KeyValueGrid,
  MediaThumb,
  SegmentedControl,
  SideSheet,
  StatusText,
} from '@/components/ui'
import { formatAccountApiError } from './AccountFormModal'

type DrawerTab = 'overview' | 'performance' | 'notifications' | 'videos' | 'device'

interface ParsedMcnInvite {
  mcn_id: string
  mcn_name: string
  request_id: string
  request_type: string
  fee_rate?: number
  message?: string
}

function statusLabelPaymentTax(status: string | undefined, isPayment: boolean): string {
  switch (status) {
    case 'APPROVED':
      return 'Đã duyệt'
    case 'PENDING':
      return 'Đang chờ duyệt'
    case 'REJECTED':
      return 'Bị từ chối'
    case 'UNSUBMITTED':
      return isPayment ? 'Chưa nộp hồ sơ' : 'Chưa nộp'
    default:
      return 'Chưa kiểm tra'
  }
}

function cookieStatusLabel(status: string | undefined): { label: string; tone: 'success' | 'danger' | 'warning' | 'neutral' } {
  switch (status) {
    case 'LIVE':
      return { label: 'Sống', tone: 'success' }
    case 'EXPIRED':
      return { label: 'Hết hạn', tone: 'danger' }
    case 'NO_SPC_ST':
      return { label: 'Thiếu SPC_ST', tone: 'danger' }
    case 'ERROR':
      return { label: 'Lỗi kiểm tra', tone: 'danger' }
    case 'UNVERIFIED':
      return { label: 'Chưa kiểm tra', tone: 'warning' }
    default:
      return { label: 'Chưa kiểm tra', tone: 'neutral' }
  }
}

const DIGITS_ONLY_RE = /^\d+$/

function extractMcnInvites(
  finance?: Record<string, unknown>,
  permissions?: Record<string, unknown>
): ParsedMcnInvite[] {
  const rawList =
    (Array.isArray(finance?.mcn_pending) ? finance.mcn_pending : null) ??
    (Array.isArray(permissions?.mcn_pending) ? permissions.mcn_pending : null) ??
    []

  const parsed: ParsedMcnInvite[] = []
  for (const item of rawList) {
    if (!item || typeof item !== 'object') continue
    const rec = item as Record<string, unknown>
    const basic = (rec.mcnBasicInfo as Record<string, unknown> | undefined) ?? {}
    const detail = (rec.invitationDetail as Record<string, unknown> | undefined) ?? {}
    const mcnId = String(rec.mcn_id ?? basic.mcnId ?? '').trim()
    const requestId = String(rec.request_id ?? detail.requestId ?? '').trim()
    if (!DIGITS_ONLY_RE.test(mcnId) || !DIGITS_ONLY_RE.test(requestId)) continue
    parsed.push({
      mcn_id: mcnId,
      mcn_name: String(rec.mcn_name ?? basic.mcnName ?? `MCN #${mcnId}`),
      request_id: requestId,
      request_type: String(rec.request_type ?? detail.requestType ?? '1').trim() || '1',
      fee_rate:
        typeof rec.fee_rate === 'number'
          ? rec.fee_rate
          : typeof detail.feeRate === 'number'
            ? detail.feeRate
            : undefined,
      message: typeof rec.message === 'string' ? rec.message : undefined,
    })
  }

  return parsed
}

export default function AccountDetailDrawer({
  accountId,
  open,
  onOpenChange,
}: {
  accountId: string | null
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const { pushToast, privacyMode } = useAuth()
  const [tab, setTab] = useState<DrawerTab>('overview')
  const [range, setRange] = useState<AccountPerfRange>('30d')
  const [deletePostId, setDeletePostId] = useState<string | null>(null)
  const [selectedPostIds, setSelectedPostIds] = useState<string[]>([])
  const [bulkDeleteConfirmOpen, setBulkDeleteConfirmOpen] = useState(false)
  const [videoPageStack, setVideoPageStack] = useState<AccountVideosResponse[]>([])
  const [loadingVideoPage, setLoadingVideoPage] = useState(false)

  useEffect(() => {
    if (open && accountId) {
      setTab('overview')
      setDeletePostId(null)
      setSelectedPostIds([])
      setBulkDeleteConfirmOpen(false)
      setVideoPageStack([])
    }
  }, [open, accountId])

  useEffect(() => {
    if (privacyMode && (tab === 'performance' || tab === 'videos')) {
      setTab('overview')
    }
  }, [privacyMode, tab])

  const detailQuery = useAccountDetail(accountId, open)
  const perfQuery = useAccountPerformance(
    accountId,
    range,
    open && tab === 'performance' && !privacyMode
  )
  const notificationsQuery = useAccountNotifications(accountId, open && tab === 'notifications')
  const videosQuery = useAccountVideos(
    accountId,
    { pageContext: '', limit: 50, refresh: false },
    open && tab === 'videos' && !privacyMode
  )

  const copyCookieMutation = useAccountCookie()
  const fullPrecheckMutation = useFullPrecheckAccount()
  const syncMutation = useSyncAccount()
  const mcnReplyMutation = useMcnReply()
  const refreshNotificationsMutation = useRefreshAccountNotifications()
  const markReadMutation = useMarkNotificationsRead()
  const deleteVideoMutation = useDeleteAccountVideo()
  const bulkDeleteVideosMutation = useBulkDeleteAccountVideos()

  const activeVideosPage: AccountVideosResponse | undefined =
    videoPageStack.length > 0 ? videoPageStack[videoPageStack.length - 1] : videosQuery.data
  const videoItems = activeVideosPage?.items ?? []
  const currentVideoPageNum = Math.max(1, videoPageStack.length > 0 ? videoPageStack.length : 1)
  const hasMoreVideos = Boolean(activeVideosPage?.has_more && activeVideosPage?.page_context)

  const detail = detailQuery.data
  const acc = detail?.account
  const device = detail?.device

  useEffect(() => {
    if (acc?.perf_range) {
      setRange(acc.perf_range)
    }
  }, [acc?.perf_range])

  const mcnInvites = useMemo(
    () => extractMcnInvites(detail?.finance, detail?.permissions),
    [detail?.finance, detail?.permissions]
  )

  const handleCopyCookie = async () => {
    if (!accountId) return
    try {
      const res = await copyCookieMutation.mutateAsync(accountId)
      const value = res.cookie_raw || res.cookie_whitelist || ''
      if (!value) {
        pushToast('warning', 'Tài khoản này chưa có chuỗi Cookie để sao chép.')
        return
      }
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(value)
      }
      pushToast('success', `Đã sao chép Cookie của UID ${res.spc_u}`)
    } catch (err) {
      pushToast('error', formatAccountApiError(err))
    }
  }

  const handleFullPrecheck = async () => {
    if (!accountId) return
    try {
      const res = await fullPrecheckMutation.mutateAsync(accountId)
      pushToast(
        res.cookie_status === 'LIVE' ? 'success' : 'warning',
        `Kiểm tra toàn diện hoàn tất: ${cookieStatusLabel(res.cookie_status).label}`
      )
    } catch (err) {
      pushToast('error', formatAccountApiError(err))
    }
  }

  const handleSync = async () => {
    if (!accountId) return
    try {
      const res = await syncMutation.mutateAsync(accountId)
      pushToast(
        res.cookie_status === 'LIVE' ? 'success' : 'warning',
        `Đã đồng bộ tài khoản (${cookieStatusLabel(res.cookie_status).label})`
      )
    } catch (err) {
      pushToast('error', formatAccountApiError(err))
    }
  }

  const handleMcnReply = async (invite: ParsedMcnInvite, isAccept: boolean) => {
    if (!accountId) return
    try {
      await mcnReplyMutation.mutateAsync({
        accountId,
        body: {
          mcn_id: invite.mcn_id,
          request_id: invite.request_id,
          request_type: invite.request_type,
          is_accept: isAccept,
        },
      })
      pushToast(
        'success',
        isAccept ? `Đã đồng ý lời mời MCN "${invite.mcn_name}"` : `Đã từ chối lời mời MCN "${invite.mcn_name}"`
      )
    } catch (err) {
      pushToast('error', formatAccountApiError(err))
    }
  }

  const handleRefreshNotifications = async () => {
    if (!accountId) return
    try {
      const res = await refreshNotificationsMutation.mutateAsync(accountId)
      pushToast(
        'success',
        `Đã tải mới ${res.items?.length ?? 0} thông báo (${res.unread_count} chưa đọc).`
      )
    } catch (err) {
      pushToast('error', formatAccountApiError(err))
    }
  }

  const handleMarkNotificationsRead = async () => {
    if (!accountId) return
    try {
      const res = await markReadMutation.mutateAsync({ accountId, body: {} })
      pushToast('success', `Đã đánh dấu ${res.marked_count} thông báo là đã đọc.`)
    } catch (err) {
      pushToast('error', formatAccountApiError(err))
    }
  }

  const handleConfirmDeleteVideo = async () => {
    if (!accountId || !deletePostId) return
    try {
      await deleteVideoMutation.mutateAsync({ accountId, postId: deletePostId })
      setVideoPageStack((prev) =>
        prev.map((pg) => ({
          ...pg,
          items: (pg.items ?? []).filter((it) => it.post_id !== deletePostId),
        }))
      )
      setSelectedPostIds((prev) => prev.filter((id) => id !== deletePostId))
      pushToast('success', 'Đã xóa video khỏi kênh Shopee.')
      setDeletePostId(null)
    } catch (err) {
      pushToast('error', formatAccountApiError(err))
    }
  }

  const handleRefreshVideos = async () => {
    if (!accountId) return
    setLoadingVideoPage(true)
    try {
      const fresh = await fetchAccountVideosPage(accountId, {
        limit: 50,
        refresh: true,
        pageContext: '',
      })
      setVideoPageStack([fresh])
      setSelectedPostIds([])
      pushToast('success', `Đã làm mới ${fresh.items?.length ?? 0} video từ kênh Shopee.`)
    } catch (err) {
      pushToast('error', formatAccountApiError(err))
    } finally {
      setLoadingVideoPage(false)
    }
  }

  const handleNextVideosPage = async () => {
    if (!accountId || !activeVideosPage?.page_context) return
    setLoadingVideoPage(true)
    try {
      const nextPage = await fetchAccountVideosPage(accountId, {
        limit: 50,
        refresh: true,
        pageContext: activeVideosPage.page_context,
      })
      setVideoPageStack((prev) => {
        const base = prev.length > 0 ? prev : videosQuery.data ? [videosQuery.data] : []
        return [...base, nextPage]
      })
      setSelectedPostIds([])
    } catch (err) {
      pushToast('error', formatAccountApiError(err))
    } finally {
      setLoadingVideoPage(false)
    }
  }

  const handlePrevVideosPage = () => {
    if (videoPageStack.length <= 1) return
    setVideoPageStack((prev) => prev.slice(0, -1))
    setSelectedPostIds([])
  }

  const toggleSelectVideo = (postId: string) => {
    setSelectedPostIds((prev) =>
      prev.includes(postId) ? prev.filter((id) => id !== postId) : [...prev, postId]
    )
  }

  const allOnPageSelected =
    videoItems.length > 0 && videoItems.every((v) => selectedPostIds.includes(v.post_id))

  const toggleSelectAllOnPage = () => {
    if (allOnPageSelected) {
      setSelectedPostIds([])
    } else {
      setSelectedPostIds(videoItems.map((v) => v.post_id))
    }
  }

  const handleConfirmBulkDeleteVideos = async () => {
    if (!accountId || selectedPostIds.length === 0) return
    try {
      const res = await bulkDeleteVideosMutation.mutateAsync({
        accountId,
        body: { post_ids: selectedPostIds },
      })
      const deletedSet = new Set(res.deleted)
      if (deletedSet.size > 0) {
        setVideoPageStack((prev) =>
          prev.map((pg) => ({
            ...pg,
            items: (pg.items ?? []).filter((it) => !deletedSet.has(it.post_id)),
          }))
        )
      }
      setSelectedPostIds([])
      setBulkDeleteConfirmOpen(false)
      if (res.failed_count > 0) {
        pushToast(
          'warning',
          `Đã xóa ${res.deleted_count} video, ${res.failed_count} video xóa thất bại.`
        )
      } else {
        pushToast('success', `Đã xóa ${res.deleted_count} video khỏi kênh Shopee.`)
      }
    } catch (err) {
      pushToast('error', formatAccountApiError(err))
    }
  }

  const tabs = useMemo<{ id: DrawerTab; label: string; icon: typeof ShieldCheck }[]>(() => {
    const allTabs: { id: DrawerTab; label: string; icon: typeof ShieldCheck }[] = [
      { id: 'overview', label: 'Tổng quan & Quyền', icon: ShieldCheck },
      { id: 'performance', label: 'Hiệu suất', icon: TrendingUp },
      { id: 'notifications', label: 'Thông báo', icon: Bell },
      { id: 'videos', label: 'Video trên kênh', icon: Film },
      { id: 'device', label: 'Thiết bị', icon: Smartphone },
    ]
    if (privacyMode) {
      return allTabs.filter((t) => t.id !== 'performance' && t.id !== 'videos')
    }
    return allTabs
  }, [privacyMode])

  const cookieInfo = cookieStatusLabel(acc?.cookie_status)

  return (
    <>
      <SideSheet
        open={open}
        onOpenChange={onOpenChange}
        title={acc ? acc.name || acc.username || `UID ${acc.spc_u}` : 'Chi tiết tài khoản Shopee'}
        subtitle={
          acc
            ? `UID: ${acc.spc_u}${acc.username ? ` · @${acc.username}` : ''}${acc.group_name ? ` · Nhóm: ${acc.group_name}` : ''}`
            : undefined
        }
        width="xl"
        actions={
          acc && (
            <StatusText tone={cookieInfo.tone}>{cookieInfo.label}</StatusText>
          )
        }
      >
        <div className="flex flex-col gap-4" data-testid="account-detail-drawer">
          {/* 5 Drawer Tabs */}
          <div className="flex flex-wrap items-center gap-1 border-b border-line pb-2.5">
            {tabs.map((t) => {
              const Icon = t.icon
              const active = tab === t.id
              return (
                <button
                  key={t.id}
                  type="button"
                  data-testid={`drawer-tab-${t.id}`}
                  onClick={() => setTab(t.id)}
                  className={cn(
                    'inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-[12.5px] font-medium transition-colors',
                    active
                      ? 'bg-brand-soft font-semibold text-brand'
                      : 'text-ink-secondary hover:bg-surface-subtle hover:text-ink'
                  )}
                >
                  <Icon className="h-3.5 w-3.5" />
                  <span>{t.label}</span>
                  {t.id === 'notifications' && (acc?.unread_notifications ?? 0) > 0 && (
                    <span className="rounded-full bg-brand px-1.5 py-0.5 font-mono text-[10px] font-bold text-white">
                      {acc?.unread_notifications}
                    </span>
                  )}
                </button>
              )
            })}
          </div>

          {detailQuery.isPending ? (
            <div className="space-y-3 py-6">
              <div className="h-16 rounded-xl svs-skeleton" />
              <div className="h-24 rounded-xl svs-skeleton" />
            </div>
          ) : !acc ? (
            <div className="py-8 text-center text-[13px] text-ink-muted">
              Không tải được thông tin tài khoản Shopee.
            </div>
          ) : (
            <>
              {/* TAB 1: Tổng quan & Quyền */}
              {tab === 'overview' && (
                <div className="flex flex-col gap-4" data-testid="drawer-panel-overview">
                  <div className="flex flex-wrap items-center gap-2 rounded-xl border border-line bg-surface-subtle/50 p-3">
                    <Button
                      size="sm"
                      variant="secondary"
                      data-testid="copy-cookie"
                      loading={copyCookieMutation.isPending}
                      onClick={() => void handleCopyCookie()}
                    >
                      <Copy className="h-3.5 w-3.5" />
                      Sao chép Cookie
                    </Button>
                    <Button
                      size="sm"
                      variant="secondary"
                      data-testid="full-precheck"
                      loading={fullPrecheckMutation.isPending}
                      onClick={() => void handleFullPrecheck()}
                    >
                      <ShieldCheck className="h-3.5 w-3.5" />
                      Kiểm tra toàn diện
                    </Button>
                    <Button
                      size="sm"
                      variant="primary"
                      data-testid="drawer-sync"
                      loading={syncMutation.isPending}
                      onClick={() => void handleSync()}
                    >
                      <RefreshCw className="h-3.5 w-3.5" />
                      Đồng bộ
                    </Button>
                  </div>

                  {/* Permissions & Cart */}
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                    <div className="rounded-xl border border-line bg-surface p-3.5">
                      <div className="text-[11.5px] text-ink-muted">Quyền gắn sản phẩm</div>
                      <div className="mt-1.5 flex items-center gap-1.5 text-[13.5px] font-semibold">
                        {acc.can_attach_cart === true ? (
                          <span className="inline-flex items-center gap-1 text-emerald-700">
                            <CheckCircle2 className="h-4 w-4" /> Giỏ hàng
                          </span>
                        ) : acc.can_attach_cart === false ? (
                          <span className="inline-flex items-center gap-1 text-red-600">
                            <XCircle className="h-4 w-4" /> Khóa giỏ
                          </span>
                        ) : (
                          <span className="text-ink-muted">Chưa kiểm tra</span>
                        )}
                      </div>
                    </div>

                    <div className="rounded-xl border border-line bg-surface p-3.5">
                      <div className="text-[11.5px] text-ink-muted">Quyền đăng Video</div>
                      <div className="mt-1.5 text-[13.5px] font-semibold text-ink">
                        {acc.can_post_video === true
                          ? 'Được phép đăng'
                          : acc.can_post_video === false
                            ? 'Bị hạn chế'
                            : 'Chưa kiểm tra'}
                      </div>
                    </div>

                    <div className="rounded-xl border border-line bg-surface p-3.5">
                      <div className="text-[11.5px] text-ink-muted">Lượt đăng hôm nay</div>
                      <div className="mt-1.5 font-mono text-[14px] font-bold text-ink tabular-nums">
                        {fmtInt(acc.published_today)} / {fmtInt(acc.daily_quota)}
                      </div>
                    </div>
                  </div>

                  <KeyValueGrid
                    items={[
                      { label: 'UID Shopee (SPC_U)', value: acc.spc_u, mono: true },
                      { label: 'Shop ID / Affiliate ID', value: acc.affiliate_id || acc.shop_id || '—', mono: true },
                      { label: 'Trạng thái Thuế', value: `${statusLabelPaymentTax(acc.tax_status, false)}${acc.tax_code_tin ? ` (${acc.tax_code_tin})` : ''}` },
                      { label: 'Thanh toán / Ngân hàng', value: `${statusLabelPaymentTax(acc.payment_status, true)}${acc.bank_account_name ? ` · ${acc.bank_account_name}` : ''}` },
                      { label: 'Chế độ mạng', value: acc.egress_mode === 'proxy' ? `Proxy (${acc.proxy_ip || acc.proxy_status})` : 'PC Tunnel' },
                      { label: 'Kiểm tra gần nhất', value: fmtShortDateTime(acc.last_checked_at) },
                    ]}
                  />

                  {/* MCN Invitations */}
                  <div className="rounded-xl border border-line bg-surface p-4" data-testid="drawer-mcn-section">
                    <div className="text-[13px] font-semibold text-ink">
                      MCN &amp; Lời mời liên kết ({mcnInvites.length})
                    </div>
                    {acc.mcn_name && acc.mcn_status !== 'none' && (
                      <div className="mt-1 text-[12px] text-ink-secondary">
                        Đang liên kết: <strong>{acc.mcn_name}</strong> ({acc.mcn_status})
                        {acc.mcn_fee_rate > 0 ? ` · Phí ${acc.mcn_fee_rate}%` : ''}
                      </div>
                    )}
                    {mcnInvites.length === 0 ? (
                      <p className="mt-1.5 text-[12px] text-ink-muted">
                        Không có lời mời MCN nào đang chờ phản hồi.
                      </p>
                    ) : (
                      <div className="mt-3 space-y-2">
                        {mcnInvites.map((inv) => (
                          <div
                            key={`${inv.mcn_id}_${inv.request_id}`}
                            data-testid="mcn-invite-item"
                            className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-surface-subtle/60 px-3 py-2.5"
                          >
                            <div className="min-w-0">
                              <div className="text-[13px] font-semibold text-ink">{inv.mcn_name}</div>
                              <div className="text-[11.5px] text-ink-muted">
                                MCN ID: {inv.mcn_id} · Request: {inv.request_id}
                                {inv.fee_rate !== undefined ? ` · Phí ${inv.fee_rate}%` : ''}
                              </div>
                            </div>
                            <div className="flex items-center gap-2">
                              <Button
                                size="sm"
                                variant="primary"
                                data-testid="mcn-reply-accept"
                                loading={mcnReplyMutation.isPending}
                                onClick={() => void handleMcnReply(inv, true)}
                              >
                                Đồng ý MCN
                              </Button>
                              <Button
                                size="sm"
                                variant="secondary"
                                data-testid="mcn-reply-reject"
                                loading={mcnReplyMutation.isPending}
                                onClick={() => void handleMcnReply(inv, false)}
                              >
                                Từ chối
                              </Button>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              )}

              {/* TAB 2: Hiệu suất */}
              {tab === 'performance' && (
                <div className="flex flex-col gap-4" data-testid="drawer-panel-performance">
                  <div className="flex items-center justify-between">
                    <div className="text-[13px] font-semibold text-ink">Khoảng thời gian thống kê</div>
                    <SegmentedControl
                      value={range}
                      onChange={(val) => setRange(val)}
                      options={[
                        { value: 'yesterday', label: 'Hôm qua' },
                        { value: '7d', label: '7 ngày' },
                        { value: '30d', label: '30 ngày' },
                      ]}
                    />
                  </div>

                  {perfQuery.isPending ? (
                    <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
                      {[1, 2, 3, 4, 5].map((i) => (
                        <div key={i} className="h-20 rounded-xl svs-skeleton" />
                      ))}
                    </div>
                  ) : (
                    <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
                      <div className="rounded-xl border border-line bg-surface p-4">
                        <div className="text-[12px] text-ink-muted">Đơn hàng</div>
                        <div className="mt-1 font-mono text-[20px] font-bold text-ink tabular-nums" data-testid="perf-orders">
                          {fmtInt(perfQuery.data?.orders ?? acc.orders_30d)}
                        </div>
                      </div>
                      <div className="rounded-xl border border-line bg-surface p-4">
                        <div className="text-[12px] text-ink-muted">Lượt nhấp (Clicks)</div>
                        <div className="mt-1 font-mono text-[20px] font-bold text-ink tabular-nums">
                          {fmtInt(perfQuery.data?.clicks ?? acc.clicks_30d)}
                        </div>
                      </div>
                      <div className="rounded-xl border border-line bg-surface p-4">
                        <div className="text-[12px] text-ink-muted">Doanh thu (GMV)</div>
                        <div className="mt-1 font-mono text-[18px] font-bold text-ink tabular-nums">
                          {fmtVndFull(perfQuery.data?.gmv ?? acc.gmv_30d)}
                        </div>
                      </div>
                      <div className="rounded-xl border border-line bg-surface p-4">
                        <div className="text-[12px] text-ink-muted">Hoa hồng ước tính</div>
                        <div className="mt-1 font-mono text-[18px] font-bold text-brand tabular-nums">
                          {fmtVndFull(perfQuery.data?.est_commission ?? acc.est_commission_30d)}
                        </div>
                      </div>
                      <div className="rounded-xl border border-line bg-surface p-4">
                        <div className="text-[12px] text-ink-muted">Hoa hồng thực nhận</div>
                        <div className="mt-1 font-mono text-[18px] font-bold text-emerald-700 tabular-nums" data-testid="perf-net-commission">
                          {fmtVndFull(perfQuery.data?.net_commission ?? acc.net_commission_30d)}
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              )}

              {/* TAB 3: Thông báo */}
              {tab === 'notifications' && (
                <div className="flex flex-col gap-3" data-testid="drawer-panel-notifications">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="text-[13px] font-semibold text-ink">
                      Thông báo từ Shopee ({notificationsQuery.data?.unread_count ?? 0} chưa đọc)
                    </div>
                    <div className="flex items-center gap-2">
                      <Button
                        size="sm"
                        variant="ghost"
                        data-testid="refresh-notifications"
                        loading={refreshNotificationsMutation.isPending}
                        onClick={() => void handleRefreshNotifications()}
                      >
                        <RefreshCw className="h-3.5 w-3.5" />
                        Làm mới
                      </Button>
                      <Button
                        size="sm"
                        variant="secondary"
                        data-testid="mark-notifications-read"
                        loading={markReadMutation.isPending}
                        onClick={() => void handleMarkNotificationsRead()}
                      >
                        <CheckCheck className="h-3.5 w-3.5" />
                        Đánh dấu tất cả đã đọc
                      </Button>
                    </div>
                  </div>

                  {notificationsQuery.isPending ? (
                    <div className="h-24 rounded-xl svs-skeleton" />
                  ) : (notificationsQuery.data?.items ?? []).length === 0 ? (
                    <div className="rounded-xl border border-line bg-surface-subtle/50 py-10 text-center text-[13px] text-ink-muted">
                      Chưa có thông báo nào cho tài khoản này.
                    </div>
                  ) : (
                    <div className="divide-y divide-line-subtle overflow-hidden rounded-xl border border-line">
                      {(notificationsQuery.data?.items ?? []).map((n) => (
                        <div
                          key={n.action_id}
                          className={cn(
                            'px-4 py-3',
                            n.is_unread ? 'bg-brand-soft/30' : 'bg-surface'
                          )}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <div className="text-[13px] font-semibold text-ink">{n.title || 'Thông báo Shopee'}</div>
                            <span className="shrink-0 font-mono text-[11px] text-ink-muted">
                              {fmtShortDateTime(n.createtime)}
                            </span>
                          </div>
                          {n.content && (
                            <p className="mt-1 text-[12.5px] leading-relaxed text-ink-secondary">{n.content}</p>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {/* TAB 4: Video trên kênh */}
              {tab === 'videos' && !privacyMode && (
                <div className="flex flex-col gap-3" data-testid="drawer-panel-videos">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-3">
                      <label className="inline-flex cursor-pointer items-center gap-2 text-[12.5px] font-medium text-ink-secondary">
                        <input
                          type="checkbox"
                          data-testid="drawer-videos-select-all"
                          checked={allOnPageSelected}
                          onChange={toggleSelectAllOnPage}
                          disabled={videoItems.length === 0}
                          className="h-4 w-4 rounded border-line text-brand focus:ring-brand"
                        />
                        <span>Chọn tất cả trên trang này</span>
                      </label>
                      <span className="text-[13px] font-semibold text-ink">
                        ({videoItems.length} video · Trang {currentVideoPageNum})
                      </span>
                    </div>
                    <Button
                      size="sm"
                      variant="secondary"
                      data-testid="drawer-videos-refresh"
                      loading={loadingVideoPage || videosQuery.isFetching}
                      onClick={() => void handleRefreshVideos()}
                    >
                      <RefreshCw className="h-3.5 w-3.5" />
                      Làm mới
                    </Button>
                  </div>

                  {selectedPostIds.length > 0 && (
                    <div
                      data-testid="drawer-videos-bulk-bar"
                      className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-red-200 bg-red-50/80 px-3.5 py-2.5"
                    >
                      <span className="text-[12.5px] font-semibold text-red-900">
                        Đã chọn {selectedPostIds.length} video
                      </span>
                      <div className="flex items-center gap-2">
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={() => setSelectedPostIds([])}
                        >
                          Bỏ chọn
                        </Button>
                        <Button
                          size="sm"
                          variant="danger"
                          data-testid="drawer-videos-bulk-delete-btn"
                          loading={bulkDeleteVideosMutation.isPending}
                          onClick={() => setBulkDeleteConfirmOpen(true)}
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                          Xóa {selectedPostIds.length} video đã chọn
                        </Button>
                      </div>
                    </div>
                  )}

                  {videosQuery.isPending && videoItems.length === 0 ? (
                    <div className="h-24 rounded-xl svs-skeleton" />
                  ) : videoItems.length === 0 ? (
                    <div className="rounded-xl border border-line bg-surface-subtle/50 py-10 text-center text-[13px] text-ink-muted">
                      Chưa có video nào trên kênh Shopee này.
                    </div>
                  ) : (
                    <div className="divide-y divide-line-subtle overflow-hidden rounded-xl border border-line">
                      {videoItems.map((v) => {
                        const checked = selectedPostIds.includes(v.post_id)
                        return (
                          <div
                            key={v.post_id}
                            data-testid={`drawer-video-row-${v.post_id}`}
                            className={cn(
                              'flex items-center justify-between gap-3 px-3.5 py-3 transition-colors',
                              checked ? 'bg-brand-soft/25' : 'bg-surface'
                            )}
                          >
                            <div className="flex min-w-0 items-center gap-3">
                              <input
                                type="checkbox"
                                aria-label={`Chọn video ${v.post_id}`}
                                data-testid={`select-video-${v.post_id}`}
                                checked={checked}
                                onChange={() => toggleSelectVideo(v.post_id)}
                                className="h-4 w-4 shrink-0 rounded border-line text-brand focus:ring-brand"
                              />
                              <MediaThumb src={v.cover_url} alt={v.caption || v.post_id} />
                              <div className="min-w-0">
                                <div className="line-clamp-2 text-[13px] font-medium text-ink">
                                  {v.caption || `Video #${v.post_id}`}
                                </div>
                                <div className="mt-1 flex flex-wrap items-center gap-2 font-mono text-[11.5px] text-ink-muted">
                                  <span>{fmtCompact(v.views)} xem</span>
                                  <span>· {fmtCompact(v.likes)} thích</span>
                                  <span>· {fmtInt(v.products_count)} SP</span>
                                  {v.create_time > 0 && <span>· {fmtShortDateTime(v.create_time)}</span>}
                                </div>
                              </div>
                            </div>
                            <Button
                              size="sm"
                              variant="ghost"
                              data-testid={`delete-video-${v.post_id}`}
                              onClick={() => setDeletePostId(v.post_id)}
                              className="text-red-600 hover:bg-red-50 hover:text-red-700"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                              Xóa
                            </Button>
                          </div>
                        )
                      })}
                    </div>
                  )}

                  {/* Pagination Footer */}
                  <div
                    data-testid="drawer-videos-pagination"
                    className="flex items-center justify-between border-t border-line pt-3"
                  >
                    <Button
                      size="sm"
                      variant="secondary"
                      data-testid="drawer-videos-prev-page"
                      disabled={videoPageStack.length <= 1 || loadingVideoPage}
                      onClick={handlePrevVideosPage}
                    >
                      <ChevronLeft className="h-3.5 w-3.5" />
                      Trang trước
                    </Button>
                    <span className="font-mono text-[12px] font-medium text-ink-secondary">
                      Trang {currentVideoPageNum}
                    </span>
                    <Button
                      size="sm"
                      variant="secondary"
                      data-testid="drawer-videos-next-page"
                      disabled={!hasMoreVideos || loadingVideoPage}
                      loading={loadingVideoPage}
                      onClick={() => void handleNextVideosPage()}
                    >
                      Trang sau
                      <ChevronRight className="h-3.5 w-3.5" />
                    </Button>
                  </div>
                </div>
              )}

              {/* TAB 5: Thiết bị (BẮT BUỘC CHỈ ĐỌC — READ-ONLY) */}
              {tab === 'device' && (
                <div className="flex flex-col gap-4" data-testid="device-tab-readonly">
                  <div className="flex items-start gap-3 rounded-xl border border-emerald-200 bg-emerald-50/80 px-4 py-3 text-[12.5px] text-emerald-900">
                    <Lock className="mt-0.5 h-4 w-4 shrink-0 text-emerald-700" />
                    <div>
                      <div className="font-semibold">
                        Chế độ chỉ đọc — Khóa cứng 1 UID Shopee ↔ 1 Hồ sơ Thiết bị 3-Layer 76B
                      </div>
                      <p className="mt-0.5 leading-relaxed text-emerald-800">
                        Hồ sơ thiết bị được hệ thống cấp cố định ngay khi thêm tài khoản và không cho phép tự tạo mới
                        hay chuyển đổi để bảo vệ tài khoản khỏi cơ chế quét đổi thiết bị của Shopee.
                      </p>
                    </div>
                  </div>

                  <KeyValueGrid
                    items={[
                      {
                        label: 'Tên hồ sơ thiết bị (Profile)',
                        value: device?.profile_name || acc.device_profile || '—',
                        mono: true,
                      },
                      {
                        label: 'Dòng máy (Hardware Model)',
                        value: device?.hw_model || acc.device_model || '—',
                      },
                      {
                        label: 'Android ID cố định',
                        value: device?.android_id || acc.device_android_id || '—',
                        mono: true,
                      },
                      {
                        label: 'Độ dài chữ ký 3-Layer (b1_len)',
                        value: `${device?.b1_len ?? 76} bytes (${device?.is_3layer_76b !== false ? 'Chuẩn 3-Layer 76B' : 'Không hợp lệ'})`,
                        mono: true,
                      },
                      {
                        label: 'Quyền chỉnh sửa',
                        value: 'Chỉ đọc (Read-Only)',
                      },
                    ]}
                  />
                </div>
              )}
            </>
          )}
        </div>
      </SideSheet>

      <ConfirmDialog
        open={Boolean(deletePostId)}
        onOpenChange={(openState) => {
          if (!openState) setDeletePostId(null)
        }}
        title="Xóa video khỏi kênh Shopee?"
        description="Video đã xóa khỏi kênh Shopee sẽ không thể khôi phục."
        confirmLabel="Xóa video"
        danger
        loading={deleteVideoMutation.isPending}
        onConfirm={handleConfirmDeleteVideo}
      />

      <ConfirmDialog
        open={bulkDeleteConfirmOpen}
        onOpenChange={setBulkDeleteConfirmOpen}
        title={`Xóa ${selectedPostIds.length} video khỏi kênh Shopee?`}
        description="Video đã xóa khỏi kênh Shopee sẽ không thể khôi phục."
        confirmLabel={`Xóa ${selectedPostIds.length} video`}
        danger
        loading={bulkDeleteVideosMutation.isPending}
        onConfirm={handleConfirmBulkDeleteVideos}
      />
    </>
  )
}
