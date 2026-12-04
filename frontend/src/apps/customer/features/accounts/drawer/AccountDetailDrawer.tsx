import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { RefreshCw } from 'lucide-react'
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
import { useCustomerAuth } from '@/apps/customer/shell/CustomerAuthProvider'
import { useShellUI } from '@/apps/customer/shell/ShellUIProvider'
import { cn } from '@/shared/format'
import { Button, ConfirmDialog, ShopeeVideoPreviewModal, SideSheet, type ShopeeChannelVideoPreview } from '@/shared/ui'
import { cookieStatusLabel, formatAccountApiError } from '../CookieProxySection'
import { FinanceTab, extractMcnInvites, type ParsedMcnInvite } from './FinanceTab'
import { NotificationsTab } from './NotificationsTab'
import { OverviewTab } from './OverviewTab'
import { PermissionsTab, type LiveIpState } from './PermissionsTab'
import { TimelineTab } from './TimelineTab'

type DrawerTab = 'performance' | 'videos' | 'finance' | 'overview' | 'notifications'

export default function AccountDetailDrawer({
  accountId,
  open,
  onOpenChange,
}: {
  accountId: string | null
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const { desktopOnline } = useCustomerAuth()
  const { pushToast, privacyMode } = useShellUI()
  const [tab, setTab] = useState<DrawerTab>(() => (privacyMode ? 'overview' : 'performance'))
  const [range, setRange] = useState<AccountPerfRange>('30d')
  const [quickCookie, setQuickCookie] = useState('')
  const [deletePostId, setDeletePostId] = useState<string | null>(null)
  const [previewVideo, setPreviewVideo] = useState<ShopeeChannelVideoPreview | null>(null)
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
      setPreviewVideo(null)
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
              {tab === 'performance' && !privacyMode && (
                <OverviewTab
                  acc={acc}
                  range={range}
                  onRangeChange={setRange}
                  perfLoading={perfQuery.isPending}
                  perfData={perfQuery.data}
                />
              )}

              {tab === 'videos' && !privacyMode && (
                <TimelineTab
                  videoItems={videoItems}
                  currentVideoPageNum={currentVideoPageNum}
                  canPrevPage={videoPageStack.length > 1}
                  hasMoreVideos={hasMoreVideos}
                  loading={videosQuery.isPending}
                  fetching={loadingVideoPage || videosQuery.isFetching}
                  bulkDeleting={bulkDeleteVideosMutation.isPending}
                  selectedPostIds={selectedPostIds}
                  allOnPageSelected={allOnPageSelected}
                  onToggleSelectAll={toggleSelectAllOnPage}
                  onToggleSelectVideo={toggleSelectVideo}
                  onClearSelection={() => setSelectedPostIds([])}
                  onRefreshVideos={() => void handleRefreshVideos()}
                  onPreviewVideo={setPreviewVideo}
                  onRequestDeleteSingle={setDeletePostId}
                  onRequestBulkDelete={() => setBulkDeleteConfirmOpen(true)}
                  onPrevPage={handlePrevVideosPage}
                  onNextPage={() => void handleNextVideosPage()}
                />
              )}

              {tab === 'finance' && (
                <FinanceTab
                  acc={acc}
                  mcnInvites={mcnInvites}
                  replyPending={mcnReplyMutation.isPending}
                  onMcnReply={(inv, accept) => void handleMcnReply(inv, accept)}
                />
              )}

              {tab === 'overview' && (
                <PermissionsTab
                  acc={acc}
                  desktopOnline={desktopOnline}
                  liveIp={liveIp}
                  checkingIp={checkIpMutation.isPending}
                  quickCookie={quickCookie}
                  onQuickCookieChange={setQuickCookie}
                  savingCookie={updateAccountMutation.isPending || syncMutation.isPending}
                  copyingCookie={copyCookieMutation.isPending}
                  prechecking={fullPrecheckMutation.isPending}
                  onRefreshIp={() => void runLiveIpCheck(acc.id, acc.egress_mode)}
                  onCopyProxy={() => void handleCopyProxy()}
                  onSaveQuickCookie={() => void handleUpdateQuickCookie()}
                  onCopyCookie={() => void handleCopyCookie()}
                  onFullPrecheck={() => void handleFullPrecheck()}
                />
              )}

              {tab === 'notifications' && (
                <NotificationsTab
                  data={notificationsQuery.data}
                  loading={notificationsQuery.isPending}
                  refreshing={refreshNotificationsMutation.isPending}
                  markingRead={markReadMutation.isPending}
                  onRefresh={() => void handleRefreshNotifications()}
                  onMarkRead={() => void handleMarkNotificationsRead()}
                />
              )}
            </div>
          )}
        </div>
      </SideSheet>

      <ShopeeVideoPreviewModal
        video={previewVideo}
        open={Boolean(previewVideo)}
        onOpenChange={(openState) => {
          if (!openState) setPreviewVideo(null)
        }}
      />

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
