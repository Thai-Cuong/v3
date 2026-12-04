import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  CheckCheck,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Copy,
  RefreshCw,
  ShieldCheck,
  Trash2,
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
  useCheckAccountIp,
  useDeleteAccountVideo,
  useFullPrecheckAccount,
  useMarkNotificationsRead,
  useMcnReply,
  useRefreshAccountNotifications,
  useSyncAccount,
  useUpdateAccount,
  type AccountPerfRange,
  type AccountVideosResponse,
} from '@/api/queries/accounts'
import { useAuth } from '@/shared/authContext'
import { cn, fmtCompact, fmtInt, fmtShortDateTime, fmtVndFull } from '@/shared/format'
import {
  Button,
  ConfirmDialog,
  FormField,
  KeyValueGrid,
  MediaThumb,
  SideSheet,
  SegmentedControl,
  Textarea,
} from '@/components/ui'
import { formatAccountApiError, SHOPEE_WHITELIST_KEYS } from './AccountFormModal'

type DrawerTab = 'performance' | 'videos' | 'finance' | 'overview' | 'notifications'

interface ParsedMcnInvite {
  mcn_id: string
  mcn_name: string
  request_id: string
  request_type: string
  fee_rate?: number
  message?: string
}

interface LiveIpState {
  status: 'idle' | 'loading' | 'ok' | 'offline' | 'error'
  ip: string
  isp: string
  country: string
  error: string
}

function statusLabelPaymentTax(status: string | undefined, isPayment: boolean): string {
  switch (status) {
    case 'APPROVED':
      return 'Đã duyệt'
    case 'PENDING':
      return 'Chờ duyệt'
    case 'REJECTED':
      return 'Từ chối'
    case 'UNSUBMITTED':
      return isPayment ? 'Chưa nộp hồ sơ' : 'Chưa nộp'
    default:
      return 'Chưa kiểm tra'
  }
}

function cookieStatusLabel(status: string | undefined): {
  label: string
  tone: 'success' | 'danger' | 'warning' | 'neutral'
} {
  switch (status) {
    case 'LIVE':
      return { label: 'Hoạt động', tone: 'success' }
    case 'EXPIRED':
      return { label: 'Hết hạn', tone: 'danger' }
    case 'NO_SPC_ST':
      return { label: 'Thiếu SPC_ST', tone: 'danger' }
    case 'ERROR':
      return { label: 'Lỗi', tone: 'danger' }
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
  const { pushToast, privacyMode, desktopOnline } = useAuth()
  const [tab, setTab] = useState<DrawerTab>(() => (privacyMode ? 'overview' : 'performance'))
  const [range, setRange] = useState<AccountPerfRange>('30d')
  const [quickCookie, setQuickCookie] = useState('')
  const [deletePostId, setDeletePostId] = useState<string | null>(null)
  const [selectedPostIds, setSelectedPostIds] = useState<string[]>([])
  const [bulkDeleteConfirmOpen, setBulkDeleteConfirmOpen] = useState(false)
  const [videoPageStack, setVideoPageStack] = useState<AccountVideosResponse[]>([])
  const [loadingVideoPage, setLoadingVideoPage] = useState(false)
  const [liveIp, setLiveIp] = useState<LiveIpState>({
    status: 'idle',
    ip: '',
    isp: '',
    country: '',
    error: '',
  })
  const lastAutoIpKeyRef = useRef<string>('')

  useEffect(() => {
    if (open && accountId) {
      setTab(privacyMode ? 'overview' : 'performance')
      setQuickCookie('')
      setDeletePostId(null)
      setSelectedPostIds([])
      setBulkDeleteConfirmOpen(false)
      setVideoPageStack([])
      setLiveIp({ status: 'idle', ip: '', isp: '', country: '', error: '' })
      lastAutoIpKeyRef.current = ''
    }
  }, [open, accountId, privacyMode])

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
  const checkIpMutation = useCheckAccountIp()
  const updateAccountMutation = useUpdateAccount()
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

  useEffect(() => {
    if (acc?.perf_range) {
      setRange(acc.perf_range === 'yesterday' ? '2d' : acc.perf_range)
    }
  }, [acc?.perf_range])

  const runLiveIpCheck = useCallback(
    async (targetAccountId: string, egressMode: 'pc_tunnel' | 'proxy') => {
      if (egressMode === 'pc_tunnel' && !desktopOnline) {
        setLiveIp({
          status: 'offline',
          ip: '',
          isp: '',
          country: '',
          error: 'Chưa kết nối App máy tính',
        })
        return
      }
      setLiveIp((prev) => ({ ...prev, status: 'loading', error: '' }))
      try {
        const res = await checkIpMutation.mutateAsync(targetAccountId)
        if (res.desktop_offline) {
          setLiveIp({
            status: 'offline',
            ip: '',
            isp: '',
            country: '',
            error: res.error || 'Chưa kết nối App máy tính',
          })
        } else if (res.ok && res.ip) {
          setLiveIp({
            status: 'ok',
            ip: res.ip,
            isp: res.isp || '',
            country: res.country || '',
            error: '',
          })
        } else {
          setLiveIp({
            status: 'error',
            ip: '',
            isp: '',
            country: '',
            error: res.error || 'Không lấy được IP',
          })
        }
      } catch (err) {
        setLiveIp({
          status: 'error',
          ip: '',
          isp: '',
          country: '',
          error: formatAccountApiError(err),
        })
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [desktopOnline]
  )

  // Auto-query live IP when viewing Cookie & Proxy tab (strictly skips if No proxy & ShopeeVideo.exe is offline)
  useEffect(() => {
    if (!open || tab !== 'overview' || !acc) return
    const key = `${acc.id}|${acc.egress_mode}|${acc.proxy_url || ''}|${desktopOnline ? '1' : '0'}`
    if (lastAutoIpKeyRef.current === key) return
    lastAutoIpKeyRef.current = key
    if (acc.egress_mode === 'pc_tunnel' && !desktopOnline) {
      setLiveIp({
        status: 'offline',
        ip: '',
        isp: '',
        country: '',
        error: 'Chưa kết nối App máy tính',
      })
      return
    }
    void runLiveIpCheck(acc.id, acc.egress_mode)
  }, [open, tab, acc, desktopOnline, runLiveIpCheck])

  const mcnInvites = useMemo(
    () => extractMcnInvites(detail?.finance, detail?.permissions),
    [detail?.finance, detail?.permissions]
  )

  const handleCopyProxy = async () => {
    if (!acc?.proxy_url) return
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(acc.proxy_url)
      }
      pushToast('success', 'Đã sao chép Proxy.')
    } catch {
      pushToast('error', 'Không thể sao chép Proxy.')
    }
  }

  const handleCopyCookie = async () => {
    if (!accountId) return
    try {
      const res = await copyCookieMutation.mutateAsync(accountId)
      const value = res.cookie_raw || res.cookie_whitelist || ''
      if (!value) {
        pushToast('warning', 'Tài khoản này chưa có Cookie để sao chép.')
        return
      }
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(value)
      }
      pushToast('success', 'Đã sao chép Cookie.')
    } catch (err) {
      pushToast('error', formatAccountApiError(err))
    }
  }

  const handleUpdateQuickCookie = async () => {
    if (!acc || !quickCookie.trim()) return
    try {
      await updateAccountMutation.mutateAsync({
        accountId: acc.id,
        body: { cookie: quickCookie.trim() },
      })
      setQuickCookie('')
      const res = await syncMutation.mutateAsync(acc.id)
      pushToast(
        res.cookie_status === 'LIVE' ? 'success' : 'warning',
        `Đã cập nhật Cookie (${cookieStatusLabel(res.cookie_status).label}).`
      )
      await detailQuery.refetch()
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
        `Kiểm tra xong: ${cookieStatusLabel(res.cookie_status).label}`
      )
      await detailQuery.refetch()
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
        `Đã đồng bộ "${acc?.name || acc?.username || 'tài khoản'}" (${cookieStatusLabel(res.cookie_status).label})`
      )
      await detailQuery.refetch()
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
      await detailQuery.refetch()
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
        `Đã tải ${res.items?.length ?? 0} thông báo (${res.unread_count} chưa đọc).`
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

  const tabOptions = useMemo(() => {
    const items: { id: DrawerTab; label: string; count?: number }[] = [
      ...(!privacyMode
        ? [
            { id: 'performance' as const, label: 'Hiệu suất' },
            {
              id: 'videos' as const,
              label: 'Video trên kênh',
              count: acc?.channel_video_count || undefined,
            },
          ]
        : []),
      { id: 'finance', label: 'Thuế & MCN', count: mcnInvites.length || undefined },
      { id: 'overview', label: 'Cookie & Proxy' },
      {
        id: 'notifications',
        label: 'Thông báo',
        count: acc?.unread_notifications || undefined,
      },
    ]
    return items
  }, [privacyMode, acc?.channel_video_count, acc?.unread_notifications, mcnInvites.length])

  const ordersVal = perfQuery.data?.orders ?? acc?.orders_30d ?? 0
  const clicksVal = perfQuery.data?.clicks ?? acc?.clicks_30d ?? 0
  const gmvVal = perfQuery.data?.gmv ?? acc?.gmv_30d ?? 0
  const estCommVal = perfQuery.data?.est_commission ?? acc?.est_commission_30d ?? 0
  const netCommVal = perfQuery.data?.net_commission ?? acc?.net_commission_30d ?? 0
  const latestDataDate = perfQuery.data?.latest_data_date || ''
  const convRate = clicksVal > 0 ? ((ordersVal / clicksVal) * 100).toFixed(2) : '0.00'

  const renderIpValue = () => {
    if (!acc) return '—'
    const isPcOffline = acc.egress_mode === 'pc_tunnel' && (!desktopOnline || liveIp.status === 'offline')
    const canRefresh = acc.egress_mode === 'proxy' || desktopOnline
    const isLoading = liveIp.status === 'loading' || checkIpMutation.isPending

    let textEl: React.ReactNode
    let titleText = ''
    if (isPcOffline) {
      textEl = <span className="font-sans text-[12.5px] font-normal text-ink-muted">Chưa kết nối App máy tính</span>
    } else if (isLoading) {
      textEl = <span className="font-sans text-[12.5px] font-normal text-ink-muted">Đang lấy IP...</span>
    } else if (liveIp.status === 'ok' && liveIp.ip) {
      titleText = [liveIp.ip, liveIp.isp, liveIp.country].filter(Boolean).join(' · ')
      textEl = <span data-testid="account-live-ip">{liveIp.ip}</span>
    } else if (liveIp.status === 'error') {
      titleText = liveIp.error
      textEl = <span className="font-sans text-[12.5px] font-normal text-red-600">Không lấy được IP</span>
    } else if (acc.proxy_ip && (acc.egress_mode === 'proxy' || desktopOnline)) {
      titleText = [acc.proxy_ip, acc.proxy_isp, acc.proxy_country].filter(Boolean).join(' · ')
      textEl = <span data-testid="account-live-ip">{acc.proxy_ip}</span>
    } else {
      textEl = <span className="text-ink-muted">—</span>
    }

    return (
      <div className="flex items-center justify-between gap-2" title={titleText || undefined}>
        <span className="min-w-0 truncate">{textEl}</span>
        {canRefresh && (
          <button
            type="button"
            data-testid="account-refresh-ip-btn"
            disabled={isLoading}
            onClick={() => void runLiveIpCheck(acc.id, acc.egress_mode)}
            title="Kiểm tra lại IP"
            aria-label="Kiểm tra lại IP"
            className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-ink-muted transition-colors hover:bg-surface-subtle hover:text-ink disabled:opacity-50"
          >
            <RefreshCw className={cn('h-3.5 w-3.5', isLoading && 'animate-spin')} />
          </button>
        )}
      </div>
    )
  }

  return (
    <>
      <SideSheet
        open={open}
        onOpenChange={onOpenChange}
        width="xl"
        title={acc?.name || acc?.username || 'Đang tải...'}
        subtitle={
          acc
            ? `@${acc.username || 'shopee'} · UID ${acc.spc_u}${acc.affiliate_id ? ` · Affiliate ID ${acc.affiliate_id}` : ''}`
            : undefined
        }
        actions={
          acc && (
            <Button
              size="sm"
              variant="secondary"
              data-testid="drawer-sync"
              loading={syncMutation.isPending}
              onClick={() => void handleSync()}
            >
              <RefreshCw className="h-3.5 w-3.5" /> Đồng bộ
            </Button>
          )
        }
      >
        <div data-testid="account-detail-drawer" className="flex flex-col gap-5">
          {/* Sticky Segmented Tab Bar */}
          <div className="sticky -top-5 z-10 -mx-6 -mt-5 border-b border-line-subtle bg-surface px-6 py-3">
            <div
              role="tablist"
              className="inline-flex flex-wrap items-center gap-1 rounded-lg border border-line bg-surface-subtle p-1"
            >
              {tabOptions.map((opt) => {
                const active = tab === opt.id
                return (
                  <button
                    key={opt.id}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    data-testid={`drawer-tab-${opt.id}`}
                    onClick={() => setTab(opt.id)}
                    className={cn(
                      'inline-flex h-7 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-md px-2.5 text-[12.5px] font-medium transition-colors',
                      active
                        ? 'bg-surface font-semibold text-ink shadow-[0_1px_2px_rgba(15,23,42,0.08)]'
                        : 'text-ink-muted hover:text-ink'
                    )}
                  >
                    <span>{opt.label}</span>
                    {opt.count !== undefined && opt.count > 0 && (
                      <span
                        className={cn(
                          'font-mono text-[11px] tabular-nums',
                          active ? 'font-semibold text-brand' : 'text-ink-faint'
                        )}
                      >
                        {opt.count}
                      </span>
                    )}
                  </button>
                )
              })}
            </div>
          </div>

          {detailQuery.isPending || !acc || !detail ? (
            <div className="flex flex-col gap-3">
              <div className="grid grid-cols-2 gap-3">
                {[1, 2, 3, 4, 5, 6].map((i) => (
                  <div key={i} className="h-16 rounded-lg svs-skeleton" />
                ))}
              </div>
            </div>
          ) : (
            <div className="flex flex-col gap-5">

              {/* TAB 1: Hiệu suất */}
              {tab === 'performance' && !privacyMode && (
                <div className="flex flex-col gap-4" data-testid="drawer-panel-performance">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <SegmentedControl
                      value={range}
                      onChange={setRange}
                      options={[
                        { value: '2d', label: '2 ngày gần nhất' },
                        { value: '7d', label: '7 ngày' },
                        { value: '30d', label: '30 ngày' },
                      ]}
                    />
                    <div className="flex flex-wrap items-center gap-3 font-mono text-[12px] text-ink-muted tabular-nums">
                      {latestDataDate && (
                        <span>
                          Dữ liệu mới nhất: <strong className="text-ink">{latestDataDate}</strong>
                        </span>
                      )}
                      <span>
                        Tổng lượt xem kênh:{' '}
                        <strong className="text-ink">{fmtCompact(acc.channel_total_views)}</strong>
                      </span>
                    </div>
                  </div>

                  {perfQuery.isPending ? (
                    <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3">
                      {[1, 2, 3, 4, 5, 6].map((i) => (
                        <div key={i} className="h-16 rounded-lg svs-skeleton" />
                      ))}
                    </div>
                  ) : (
                    <KeyValueGrid
                      cols={3}
                      items={[
                        { label: 'Hoa hồng ước tính', value: fmtVndFull(estCommVal), mono: true },
                        {
                          label: 'Hoa hồng thực nhận',
                          value: (
                            <span className="text-emerald-700" data-testid="perf-net-commission">
                              {fmtVndFull(netCommVal)}
                            </span>
                          ),
                          mono: true,
                        },
                        { label: 'Doanh số (GMV)', value: fmtVndFull(gmvVal), mono: true },
                        {
                          label: 'Số đơn hàng',
                          value: <span data-testid="perf-orders">{fmtInt(ordersVal)} đơn</span>,
                          mono: true,
                        },
                        { label: 'Lượt bấm giỏ', value: `${fmtInt(clicksVal)} lượt`, mono: true },
                        { label: 'Tỷ lệ chuyển đổi', value: `${convRate}%`, mono: true },
                      ]}
                    />
                  )}
                </div>
              )}

              {/* TAB 2: Video trên kênh */}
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
                          className="h-4 w-4 rounded border-line-strong accent-brand"
                        />
                        <span>Chọn tất cả</span>
                      </label>
                      <span className="font-mono text-[12px] text-ink-muted tabular-nums">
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
                      <RefreshCw className="h-3.5 w-3.5" /> Làm mới
                    </Button>
                  </div>

                  {selectedPostIds.length > 0 && (
                    <div
                      data-testid="drawer-videos-bulk-bar"
                      className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-brand-border bg-brand-soft px-3.5 py-2.5"
                    >
                      <span className="text-[12.5px] font-semibold text-brand">
                        Đã chọn <span className="font-mono tabular-nums">{selectedPostIds.length}</span> video
                      </span>
                      <div className="flex items-center gap-2">
                        <Button size="sm" variant="ghost" onClick={() => setSelectedPostIds([])}>
                          Bỏ chọn
                        </Button>
                        <Button
                          size="sm"
                          variant="danger"
                          data-testid="drawer-videos-bulk-delete-btn"
                          loading={bulkDeleteVideosMutation.isPending}
                          onClick={() => setBulkDeleteConfirmOpen(true)}
                        >
                          <Trash2 className="h-3.5 w-3.5" /> Xóa {selectedPostIds.length} video
                        </Button>
                      </div>
                    </div>
                  )}

                  {videosQuery.isPending && videoItems.length === 0 ? (
                    <div className="h-24 rounded-xl svs-skeleton" />
                  ) : videoItems.length === 0 ? (
                    <div className="rounded-xl border border-line-subtle bg-surface-subtle/50 py-10 text-center text-[13px] text-ink-muted">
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
                              'flex items-center justify-between gap-3.5 p-3.5 transition-colors',
                              checked ? 'bg-brand-soft/35' : 'bg-surface'
                            )}
                          >
                            <div className="flex min-w-0 items-center gap-3.5">
                              <input
                                type="checkbox"
                                aria-label={`Chọn video ${v.post_id}`}
                                data-testid={`select-video-${v.post_id}`}
                                checked={checked}
                                onChange={() => toggleSelectVideo(v.post_id)}
                                className="h-4 w-4 shrink-0 rounded border-line-strong accent-brand"
                              />
                              <MediaThumb
                                src={v.cover_url}
                                alt={v.caption || v.post_id}
                                className="h-16 w-12 shrink-0 rounded-md"
                              />
                              <div className="min-w-0 flex-1">
                                <div className="line-clamp-2 text-[13px] font-medium text-ink">
                                  {v.caption || `Video #${v.post_id}`}
                                </div>
                                <div className="mt-1 flex flex-wrap items-center gap-2 font-mono text-[11.5px] text-ink-muted tabular-nums">
                                  <span>{fmtCompact(v.views)} lượt xem</span>
                                  <span>·</span>
                                  <span>{fmtCompact(v.likes)} lượt thích</span>
                                  <span>·</span>
                                  <span>{fmtInt(v.products_count)} SP</span>
                                  {v.create_time > 0 && (
                                    <>
                                      <span>·</span>
                                      <span>{fmtShortDateTime(v.create_time)}</span>
                                    </>
                                  )}
                                </div>
                              </div>
                            </div>
                            <Button
                              size="sm"
                              variant="ghost"
                              data-testid={`delete-video-${v.post_id}`}
                              onClick={() => setDeletePostId(v.post_id)}
                              className="shrink-0 text-red-600 hover:bg-red-50 hover:text-red-700"
                            >
                              <Trash2 className="h-3.5 w-3.5" /> Xóa
                            </Button>
                          </div>
                        )
                      })}
                    </div>
                  )}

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
                      <ChevronLeft className="h-3.5 w-3.5" /> Trang trước
                    </Button>
                    <span className="font-mono text-[12px] font-medium text-ink-secondary tabular-nums">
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
                      Trang sau <ChevronRight className="h-3.5 w-3.5" />
                    </Button>
                  </div>
                </div>
              )}

              {/* TAB 3: Thuế & MCN */}
              {tab === 'finance' && (
                <div className="flex flex-col gap-4" data-testid="drawer-mcn-section">
                  {acc.affiliate_frozen_reason && (
                    <div className="rounded-xl border border-amber-200 bg-amber-50/80 px-4 py-3 text-[13px] text-amber-900">
                      <strong>Lưu ý hồ sơ Affiliate:</strong> {acc.affiliate_frozen_reason}
                    </div>
                  )}
                  <KeyValueGrid
                    items={[
                      {
                        label: 'Thanh toán',
                        value: statusLabelPaymentTax(acc.payment_status, true),
                      },
                      {
                        label: 'Thuế',
                        value: statusLabelPaymentTax(acc.tax_status, false),
                      },
                      {
                        label: 'Mã số thuế / CCCD',
                        value: acc.tax_code_tin || 'Chưa cập nhật',
                        mono: true,
                      },
                      {
                        label: 'Chủ tài khoản',
                        value: acc.bank_account_name || 'Chưa cập nhật',
                      },
                      {
                        label: 'MCN',
                        value:
                          acc.mcn_status === 'linked' && acc.mcn_name
                            ? acc.mcn_name
                            : 'Không liên kết',
                      },
                      {
                        label: 'Phí MCN',
                        value:
                          acc.mcn_status === 'linked'
                            ? `${acc.mcn_fee_rate}%${acc.mcn_end_at ? ` · hết hạn ${acc.mcn_end_at}` : ''}`
                            : '0%',
                      },
                    ]}
                  />

                  {mcnInvites.length > 0 && (
                    <div className="rounded-xl border border-line bg-surface p-4">
                      <div className="text-[13px] font-semibold text-ink">
                        Lời mời liên kết MCN đang chờ ({mcnInvites.length})
                      </div>
                      <div className="mt-3 space-y-2">
                        {mcnInvites.map((inv) => (
                          <div
                            key={`${inv.mcn_id}_${inv.request_id}`}
                            data-testid="mcn-invite-item"
                            className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-surface-subtle/60 px-3.5 py-2.5"
                          >
                            <div className="min-w-0">
                              <div className="text-[13px] font-semibold text-ink">{inv.mcn_name}</div>
                              <div className="text-[11.5px] text-ink-muted">
                                Mã MCN: {inv.mcn_id}
                                {inv.fee_rate !== undefined ? ` · Phí chia sẻ ${inv.fee_rate}%` : ''}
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
                    </div>
                  )}
                </div>
              )}

              {/* TAB 4: Cookie & Proxy */}
              {tab === 'overview' && (
                <div className="flex flex-col gap-4" data-testid="drawer-panel-overview">
                  {acc.cookie_error && (
                    <div className="rounded-xl border border-red-200 bg-red-50/80 px-4 py-3 text-[13px] text-red-800">
                      {acc.cookie_error}
                    </div>
                  )}

                  <KeyValueGrid
                    items={[
                      {
                        label: 'Proxy',
                        value:
                          acc.egress_mode === 'proxy' && acc.proxy_url ? (
                            <div className="flex items-center justify-between gap-2">
                              <span
                                data-testid="account-proxy-display"
                                className="min-w-0 break-all font-mono text-[12.5px]"
                              >
                                {acc.proxy_url}
                              </span>
                              <button
                                type="button"
                                onClick={() => void handleCopyProxy()}
                                title="Sao chép Proxy"
                                aria-label="Sao chép Proxy"
                                className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-ink-muted transition-colors hover:bg-surface-subtle hover:text-ink"
                              >
                                <Copy className="h-3.5 w-3.5" />
                              </button>
                            </div>
                          ) : (
                            <span data-testid="account-proxy-display" className="text-ink-secondary">
                              No proxy
                            </span>
                          ),
                      },
                      {
                        label: 'IP',
                        value: renderIpValue(),
                        mono: true,
                      },
                      {
                        label: 'Quyền',
                        value: (
                          <div className="flex flex-wrap items-center gap-3 text-[12.5px]" data-testid="account-permissions-display">
                            <span
                              className={cn(
                                'font-medium',
                                acc.can_post_video ? 'text-emerald-700' : 'text-red-600'
                              )}
                            >
                              {acc.can_post_video ? '✓ Đăng video' : '✕ Đăng video'}
                            </span>
                            <span
                              className={cn(
                                'font-medium',
                                acc.can_attach_cart === true ? 'text-emerald-700' : 'text-red-600'
                              )}
                            >
                              {acc.can_attach_cart === true ? '✓ Giỏ hàng' : '✕ Giỏ hàng'}
                            </span>
                          </div>
                        ),
                      },
                      {
                        label: 'Đã đăng hôm nay',
                        value: `${fmtInt(acc.published_today)} / ${fmtInt(acc.daily_quota)} bài`,
                        mono: true,
                      },
                      {
                        label: 'Email / SĐT',
                        value:
                          acc.email_masked || acc.phone_masked
                            ? `${acc.email_masked || '—'} · ${acc.phone_masked || '—'}`
                            : 'Chưa đồng bộ',
                        span: 2,
                      },
                    ]}
                  />

                  <div>
                    <div className="mb-2 text-[12.5px] font-medium text-ink-secondary">
                      Các khóa Cookie
                    </div>
                    <div className="flex flex-wrap gap-3 text-[12.5px]">
                      {SHOPEE_WHITELIST_KEYS.map((k) => {
                        const has = (acc.cookie_keys || []).includes(k)
                        return (
                          <span
                            key={k}
                            className={cn(
                              'inline-flex items-center gap-1 font-mono text-[12px]',
                              has
                                ? 'font-medium text-emerald-700'
                                : k === 'SPC_ST'
                                  ? 'font-semibold text-red-600'
                                  : 'text-ink-faint'
                            )}
                          >
                            {has ? (
                              <CheckCircle2 className="h-3.5 w-3.5" />
                            ) : (
                              <XCircle className="h-3.5 w-3.5" />
                            )}
                            {k}
                          </span>
                        )
                      })}
                    </div>
                  </div>

                  <FormField label="Cập nhật Cookie mới">
                    <Textarea
                      rows={3}
                      value={quickCookie}
                      onChange={(e) => setQuickCookie(e.target.value)}
                      placeholder="Dán Cookie mới (có SPC_U và SPC_ST)..."
                      className="font-mono text-[12px]"
                    />
                  </FormField>

                  <div className="flex flex-wrap items-center gap-2">
                    <Button
                      variant="primary"
                      size="sm"
                      loading={updateAccountMutation.isPending || syncMutation.isPending}
                      disabled={!quickCookie.trim()}
                      onClick={() => void handleUpdateQuickCookie()}
                    >
                      Lưu &amp; Kiểm tra
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      data-testid="copy-cookie"
                      loading={copyCookieMutation.isPending}
                      onClick={() => void handleCopyCookie()}
                    >
                      <Copy className="h-3.5 w-3.5" /> Sao chép Cookie
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      data-testid="full-precheck"
                      loading={fullPrecheckMutation.isPending}
                      onClick={() => void handleFullPrecheck()}
                    >
                      <ShieldCheck className="h-3.5 w-3.5" /> Kiểm tra đầy đủ
                    </Button>
                  </div>
                </div>
              )}

              {/* TAB 5: Thông báo */}
              {tab === 'notifications' && (
                <div className="flex flex-col gap-3" data-testid="drawer-panel-notifications">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-[12.5px] font-medium text-ink-muted">
                      {notificationsQuery.data?.unread_count ?? 0} thông báo chưa đọc
                    </span>
                    <div className="flex items-center gap-2">
                      <Button
                        size="sm"
                        variant="secondary"
                        data-testid="refresh-notifications"
                        loading={refreshNotificationsMutation.isPending}
                        onClick={() => void handleRefreshNotifications()}
                      >
                        <RefreshCw className="h-3.5 w-3.5" /> Làm mới
                      </Button>
                      <Button
                        size="sm"
                        variant="secondary"
                        data-testid="mark-notifications-read"
                        loading={markReadMutation.isPending}
                        onClick={() => void handleMarkNotificationsRead()}
                      >
                        <CheckCheck className="h-3.5 w-3.5" /> Đánh dấu đã đọc
                      </Button>
                    </div>
                  </div>

                  {notificationsQuery.isPending ? (
                    <div className="h-24 rounded-xl svs-skeleton" />
                  ) : (notificationsQuery.data?.items ?? []).length === 0 ? (
                    <p className="rounded-xl border border-line-subtle bg-surface-subtle/50 px-4 py-6 text-center text-[13px] text-ink-muted">
                      Không có thông báo mới từ Shopee cho tài khoản này.
                    </p>
                  ) : (
                    <div className="flex flex-col gap-2.5">
                      {(notificationsQuery.data?.items ?? []).map((n) => (
                        <div
                          key={n.action_id}
                          className={cn(
                            'rounded-xl border border-line p-4',
                            n.is_unread ? 'bg-brand-soft/25' : 'bg-surface'
                          )}
                        >
                          <div className="flex items-baseline justify-between gap-2">
                            <span className="text-[13.5px] font-semibold text-ink">
                              {n.title || 'Thông báo Shopee'}
                            </span>
                            <span className="shrink-0 font-mono text-[11.5px] text-ink-muted tabular-nums">
                              {fmtShortDateTime(n.createtime)}
                            </span>
                          </div>
                          {n.content && (
                            <p className="mt-1 text-[13px] leading-relaxed text-ink-secondary">
                              {n.content}
                            </p>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </div>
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
        description="Các video đã chọn sẽ bị xóa vĩnh viễn khỏi kênh Shopee Video."
        confirmLabel={`Xóa ${selectedPostIds.length} video`}
        danger
        loading={bulkDeleteVideosMutation.isPending}
        onConfirm={handleConfirmBulkDeleteVideos}
      />
    </>
  )
}
