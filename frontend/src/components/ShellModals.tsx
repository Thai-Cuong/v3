import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import {
  AlertCircle,
  AlertTriangle,
  ArrowRight,
  CalendarClock,
  Check,
  Clapperboard,
  Copy,
  Download,
  EyeOff,
  Film,
  KeyRound,
  Laptop,
  LayoutDashboard,
  Link2,
  LoaderCircle,
  Plus,
  RefreshCw,
  ScrollText,
  Search,
  Settings,
  Share2,
  Shield,
  ShieldCheck,
  Sparkles,
  Trash2,
  Users,
} from 'lucide-react'
import { ApiError } from '@/api/client'
import { useChangePasswordMutation } from '@/api/queries/auth'
import {
  DESKTOP_QUERY_KEYS,
  useCreatePairCode,
  useDesktopDevices,
  useDesktopDownloadInfo,
  useRevokeDesktopDevice,
} from '@/api/queries/desktop'
import { useCommandSearch } from '@/api/queries/system'
import { useAuth } from '@/shared/authContext'
import { cn, fmtDateOnly, fmtInt, fmtRelativeTime } from '@/shared/format'
import { normalizeQuota, type DesktopDeviceInfo, type NavRoute } from '@/shared/types'
import { Button, ConfirmDialog, Dialog, FormField, Input, StatusText } from '@/components/ui'

interface QuickNavItem {
  id: NavRoute
  label: string
  description: string
  icon: typeof LayoutDashboard
  adminOnly?: boolean
}

const QUICK_NAV_ITEMS: QuickNavItem[] = [
  { id: 'dashboard', label: 'Tổng quan', description: 'Tiến độ vận hành và cảnh báo cần xử lý', icon: LayoutDashboard },
  { id: 'accounts', label: 'Tài khoản Shopee', description: 'Quản lý Cookie, quyền giỏ hàng và mạng Proxy', icon: Users },
  { id: 'channels', label: 'Kênh TikTok', description: 'Quản lý kênh nguồn TikTok và lịch quét video', icon: Share2 },
  { id: 'library', label: 'Thư viện video', description: 'Kho video TikTok đã thu thập và trạng thái MP4', icon: Film },
  { id: 'matching', label: 'Ghép sản phẩm', description: 'Tìm sản phẩm Shopee bằng ảnh tự bắt khung và từ khóa', icon: Search },
  { id: 'studio', label: 'Video Mix Studio', description: 'Xử lý chống trùng video và so sánh trực tiếp trên máy tính', icon: Clapperboard },
  { id: 'publishing', label: 'Đăng & Lịch', description: 'Lên lịch đăng, Lịch tự động và nhập Excel/Sheets', icon: CalendarClock },
  { id: 'logs', label: 'Nhật ký', description: 'Nhật ký hoạt động và theo dõi lỗi hệ thống', icon: ScrollText },
  { id: 'settings', label: 'Cài đặt', description: 'Cấu hình vận hành, luồng song song và tự chuẩn bị video', icon: Settings },
  { id: 'admin', label: 'Quản trị', description: 'Quản lý người dùng, gói VIP và hạn mức hệ thống', icon: Shield, adminOnly: true },
]

interface PaletteEntry {
  id: string
  group: string
  title: string
  subtitle: string
  badge?: string
  icon: typeof Search
  action: () => void
}

export function GlobalCommandPalette() {
  const {
    commandOpen,
    setCommandOpen,
    navigate,
    user,
    openDesktopModal,
    openQuotaModal,
    privacyMode,
    togglePrivacyMode,
  } = useAuth()
  const [query, setQuery] = useState('')
  const [debouncedQuery, setDebouncedQuery] = useState('')
  const [activeIdx, setActiveIdx] = useState(0)

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null
      const isInput =
        target &&
        (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable)
      if (!isInput && e.key === '/') {
        e.preventDefault()
        setCommandOpen(true)
      } else if ((e.ctrlKey || e.metaKey || e.altKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setCommandOpen((v) => !v)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [setCommandOpen])

  useEffect(() => {
    if (!commandOpen) {
      setDebouncedQuery('')
      setActiveIdx(0)
      return
    }
    const timer = window.setTimeout(() => {
      setDebouncedQuery(query.trim())
    }, 250)
    return () => window.clearTimeout(timer)
  }, [query, commandOpen])

  const searchQuery = useCommandSearch(debouncedQuery, commandOpen)
  const remoteResults = searchQuery.data

  const closeAndReset = useCallback(() => {
    setCommandOpen(false)
    setQuery('')
    setDebouncedQuery('')
    setActiveIdx(0)
  }, [setCommandOpen])

  const entries = useMemo<PaletteEntry[]>(() => {
    const q = query.trim().toLowerCase()
    const list: PaletteEntry[] = []

    QUICK_NAV_ITEMS.forEach((item) => {
      if (item.adminOnly && user?.role !== 'admin') return
      if (!q || item.label.toLowerCase().includes(q) || item.description.toLowerCase().includes(q)) {
        list.push({
          id: `page_${item.id}`,
          group: 'Điều hướng trang',
          title: item.label,
          subtitle: item.description,
          icon: item.icon,
          action: () => {
            navigate(item.id)
            closeAndReset()
          },
        })
      }
    })

    const quickActions: PaletteEntry[] = [
      {
        id: 'act_desktop',
        group: 'Thao tác nhanh',
        title: 'Kiểm tra kết nối máy tính (ShopeeVideo.exe)',
        subtitle: 'Xem thiết bị đang kết nối hoặc ghép nối máy tính mới',
        icon: Laptop,
        action: () => {
          closeAndReset()
          openDesktopModal()
        },
      },
      {
        id: 'act_quota',
        group: 'Thao tác nhanh',
        title: 'Xem hạn mức hôm nay & gói dịch vụ',
        subtitle: 'Kiểm tra hạn mức quét TikTok và đăng Shopee trong ngày',
        icon: ShieldCheck,
        action: () => {
          closeAndReset()
          openQuotaModal()
        },
      },
      {
        id: 'act_new_auto_schedule',
        group: 'Thao tác nhanh',
        title: 'Tạo lịch tự động mới',
        subtitle: 'Mở trang Đăng & Lịch để thiết lập lịch tự động theo khung giờ',
        icon: Sparkles,
        action: () => {
          navigate('publishing', { q: '' })
          closeAndReset()
        },
      },
      {
        id: 'act_privacy',
        group: 'Thao tác nhanh',
        title: privacyMode ? 'Tắt chế độ Riêng tư' : 'Bật chế độ Riêng tư (Ctrl+Shift+H)',
        subtitle: 'Che mờ hoa hồng, doanh thu và ẩn các tab nhạy cảm',
        icon: EyeOff,
        action: () => {
          togglePrivacyMode()
          closeAndReset()
        },
      },
    ]

    quickActions.forEach((act) => {
      if (!q || act.title.toLowerCase().includes(q) || act.subtitle.toLowerCase().includes(q)) {
        list.push(act)
      }
    })

    if (debouncedQuery.length > 0 && remoteResults) {
      remoteResults.accounts.forEach((acc) => {
        list.push({
          id: `acc_${acc.id}`,
          group: `Tài khoản Shopee (${remoteResults.accounts.length})`,
          title: acc.name,
          subtitle: `${acc.username ? `@${acc.username} · ` : ''}UID: ${acc.spc_u || '—'}`,
          badge: acc.cookie_status === 'LIVE' ? 'Sống' : acc.cookie_status,
          icon: Users,
          action: () => {
            navigate('accounts', { q: acc.spc_u || acc.name })
            closeAndReset()
          },
        })
      })
      remoteResults.channels.forEach((ch) => {
        list.push({
          id: `ch_${ch.id}`,
          group: `Kênh TikTok (${remoteResults.channels.length})`,
          title: ch.display_name || `@${ch.handle}`,
          subtitle: `@${ch.handle} · ${fmtInt(ch.video_count)} video`,
          icon: Share2,
          action: () => {
            navigate('channels', { q: ch.handle })
            closeAndReset()
          },
        })
      })
      remoteResults.videos.forEach((v) => {
        list.push({
          id: `vid_${v.video_id}`,
          group: `Thư viện video (${remoteResults.videos.length})`,
          title: v.caption || v.video_id,
          subtitle: `@${v.handle || '—'} · ${v.local_status === 'MIXED' ? 'Đã Mix' : v.local_status === 'DOWNLOADED' ? 'Đã tải' : 'Chưa tải'}`,
          icon: Film,
          action: () => {
            navigate('library', { q: v.video_id })
            closeAndReset()
          },
        })
      })
      remoteResults.matching_rows.forEach((m) => {
        list.push({
          id: `mr_${m.product_id}`,
          group: `Ghép sản phẩm (${remoteResults.matching_rows.length})`,
          title: m.title || m.product_id,
          subtitle: m.row_status === 'CONFIRMED' ? 'Đã ghép' : 'Chờ duyệt',
          icon: Search,
          action: () => {
            navigate('matching', { q: m.title || m.product_id })
            closeAndReset()
          },
        })
      })
      remoteResults.publish_jobs.forEach((job) => {
        list.push({
          id: `job_${job.id}`,
          group: `Lịch đăng bài (${remoteResults.publish_jobs.length})`,
          title: job.caption || job.video_id || job.id,
          subtitle: `${job.account_name || '—'} · ${job.target_date}`,
          icon: CalendarClock,
          action: () => {
            navigate('publishing', { q: job.account_name || job.video_id })
            closeAndReset()
          },
        })
      })
    }

    return list
  }, [
    query,
    user?.role,
    debouncedQuery,
    remoteResults,
    privacyMode,
    navigate,
    closeAndReset,
    openDesktopModal,
    openQuotaModal,
    togglePrivacyMode,
  ])

  useEffect(() => {
    setActiveIdx(0)
  }, [query, debouncedQuery])

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      e.preventDefault()
      closeAndReset()
    } else if (e.key === 'ArrowDown') {
      e.preventDefault()
      setActiveIdx((prev) => (entries.length > 0 ? (prev + 1) % entries.length : 0))
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setActiveIdx((prev) => (entries.length > 0 ? (prev - 1 + entries.length) % entries.length : 0))
    } else if (e.key === 'Enter' && entries[activeIdx]) {
      e.preventDefault()
      entries[activeIdx].action()
    }
  }

  return (
    <Dialog
      open={commandOpen}
      onOpenChange={(open) => {
        if (!open) closeAndReset()
        else setCommandOpen(true)
      }}
      title="Tìm kiếm & Điều hướng nhanh"
      description="Chuyển nhanh tới bất kỳ chức năng hoặc tìm tài khoản, kênh, video, sản phẩm (hỗ trợ không dấu)."
      size="md"
    >
      <div className="flex flex-col gap-3" data-testid="command-palette" onKeyDown={handleKeyDown}>
        <div className="relative">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-faint" />
          <input
            type="text"
            autoFocus
            data-testid="command-palette-input"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Nhập tên trang, tài khoản Shopee, kênh TikTok hoặc video..."
            className="h-10 w-full rounded-lg border border-line bg-surface pl-9 pr-8 text-[13.5px] text-ink placeholder:text-ink-faint focus:border-brand focus:outline-none"
          />
          {searchQuery.isFetching && (
            <LoaderCircle className="absolute right-3 top-1/2 h-4 w-4 -translate-y-1/2 animate-spin text-ink-faint" />
          )}
        </div>

        <div className="flex max-h-80 flex-col gap-0.5 overflow-y-auto" data-testid="command-palette-results">
          {entries.length === 0 && !searchQuery.isFetching ? (
            <div className="py-6 text-center text-[12.5px] text-ink-muted">
              Không tìm thấy mục phù hợp với &ldquo;{query}&rdquo;.
            </div>
          ) : (
            entries.map((entry, idx) => {
              const showHeader = idx === 0 || entries[idx - 1].group !== entry.group
              const isActive = idx === activeIdx
              const Icon = entry.icon
              return (
                <React.Fragment key={entry.id}>
                  {showHeader && (
                    <div className="mt-2 px-2 py-1 text-[11px] font-semibold uppercase tracking-wide text-ink-muted first:mt-0">
                      {entry.group}
                    </div>
                  )}
                  <button
                    type="button"
                    data-testid={`command-item-${entry.id}`}
                    data-active={isActive ? 'true' : 'false'}
                    onMouseEnter={() => setActiveIdx(idx)}
                    onClick={entry.action}
                    className={cn(
                      'flex w-full items-center justify-between gap-3 rounded-lg px-3 py-2 text-left transition-colors',
                      isActive
                        ? 'bg-brand-soft/75 text-ink'
                        : 'text-ink-secondary hover:bg-surface-subtle'
                    )}
                  >
                    <div className="flex min-w-0 items-center gap-2.5">
                      <Icon className={cn('h-4 w-4 shrink-0', isActive ? 'text-brand' : 'text-ink-muted')} />
                      <div className="min-w-0">
                        <div className="truncate text-[13px] font-semibold text-ink">{entry.title}</div>
                        <div className="truncate text-[11.5px] text-ink-muted">{entry.subtitle}</div>
                      </div>
                    </div>
                    <div className="flex shrink-0 items-center gap-2">
                      {entry.badge && (
                        <StatusText tone={entry.badge === 'Sống' ? 'success' : 'warning'}>
                          {entry.badge}
                        </StatusText>
                      )}
                      <ArrowRight
                        className={cn(
                          'h-3.5 w-3.5 shrink-0 transition-opacity',
                          isActive ? 'text-brand opacity-100' : 'opacity-0'
                        )}
                      />
                    </div>
                  </button>
                </React.Fragment>
              )
            })
          )}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line pt-2 text-[11.5px] text-ink-muted">
          <div className="flex items-center gap-3">
            <span>
              <kbd className="rounded border border-line bg-surface-subtle px-1 py-0.5 font-mono text-[10.5px]">↑↓</kbd> chọn
            </span>
            <span>
              <kbd className="rounded border border-line bg-surface-subtle px-1 py-0.5 font-mono text-[10.5px]">Enter</kbd> mở
            </span>
            <span>
              <kbd className="rounded border border-line bg-surface-subtle px-1 py-0.5 font-mono text-[10.5px]">Esc</kbd> đóng
            </span>
          </div>
          <span>
            Phím tắt:{' '}
            <kbd className="rounded border border-line bg-surface-subtle px-1 py-0.5 font-mono text-[10.5px]">Ctrl+K</kbd>{' '}
            hoặc{' '}
            <kbd className="rounded border border-line bg-surface-subtle px-1 py-0.5 font-mono text-[10.5px]">/</kbd>
          </span>
        </div>
      </div>
    </Dialog>
  )
}

export function DesktopManagerModal() {
  const qc = useQueryClient()
  const {
    desktopModalOpen,
    closeDesktopModal,
    desktopOnline,
    desktopDevices,
    maxDesktopDevices,
    pushToast,
  } = useAuth()

  useDesktopDevices(desktopModalOpen)
  const downloadInfoQuery = useDesktopDownloadInfo(desktopModalOpen)
  const createPairCodeMutation = useCreatePairCode()
  const revokeDeviceMutation = useRevokeDesktopDevice()

  const [pairCode, setPairCode] = useState('')
  const [deepLink, setDeepLink] = useState('')
  const [secondsLeft, setSecondsLeft] = useState(0)
  const [copied, setCopied] = useState(false)
  const [showAddDevice, setShowAddDevice] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [revokeTarget, setRevokeTarget] = useState<DesktopDeviceInfo | null>(null)

  const handleGenerateCode = useCallback(async () => {
    try {
      const res = await createPairCodeMutation.mutateAsync()
      setPairCode(res.pair_code || res.code || '')
      setDeepLink(res.deep_link || '')
      setSecondsLeft(res.expires_in_sec || 300)
      setCopied(false)
    } catch (e: unknown) {
      pushToast('error', e instanceof Error ? e.message : 'Không lấy được mã ghép nối')
    }
  }, [createPairCodeMutation, pushToast])

  useEffect(() => {
    if (!desktopModalOpen) {
      setShowAddDevice(false)
      return
    }
  }, [desktopModalOpen])

  useEffect(() => {
    if (!desktopModalOpen || !pairCode || secondsLeft <= 0) return
    const timer = window.setInterval(() => {
      setSecondsLeft((s) => (s > 0 ? s - 1 : 0))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [desktopModalOpen, pairCode, secondsLeft])

  const handleToggleAddDevice = () => {
    if (showAddDevice) {
      setShowAddDevice(false)
      return
    }
    setShowAddDevice(true)
    if (!pairCode || secondsLeft <= 0) {
      void handleGenerateCode()
    }
  }

  const handleCopy = async () => {
    if (!pairCode || secondsLeft <= 0) return
    try {
      await navigator.clipboard.writeText(pairCode)
      setCopied(true)
      pushToast('success', 'Đã sao chép mã ghép nối')
    } catch {
      pushToast('warning', 'Không thể sao chép tự động, vui lòng bôi đen mã để copy.')
    }
  }

  const handleRefresh = async () => {
    setRefreshing(true)
    try {
      await qc.invalidateQueries({ queryKey: DESKTOP_QUERY_KEYS.devices })
    } finally {
      setRefreshing(false)
    }
  }

  const handleConfirmRevoke = async () => {
    if (!revokeTarget) return
    try {
      await revokeDeviceMutation.mutateAsync(revokeTarget.machine_id)
      pushToast('success', `Đã gỡ máy tính ${revokeTarget.hostname || revokeTarget.machine_id}`)
      setRevokeTarget(null)
    } catch (e: unknown) {
      pushToast('error', e instanceof Error ? e.message : 'Không thể gỡ máy tính')
    }
  }

  const fmtCountdown = (sec: number) => {
    const m = Math.floor(sec / 60)
    const s = sec % 60
    return `${m}:${String(s).padStart(2, '0')}`
  }

  const hasDevices = desktopDevices.length > 0
  const codeValid = Boolean(pairCode) && secondsLeft > 0
  const downloadUrl = downloadInfoQuery.data?.download_url || '/downloads/ShopeeVideo.exe'
  const downloadVersion = downloadInfoQuery.data?.version || ''
  const downloadFilename = downloadInfoQuery.data?.filename || 'ShopeeVideo.exe'
  const downloadLabel = `Tải ${downloadFilename}${downloadVersion ? ` (v${downloadVersion})` : ''}`

  const renderPairCodeBox = () => (
    <div className="rounded-xl border border-brand-border bg-brand-soft/80 p-3.5" data-testid="desktop-pair-code-box">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2 text-[12px] font-medium text-brand">
            <span>Mã ghép nối 8 ký tự</span>
            {pairCode && (
              <span
                data-testid="desktop-pair-code-countdown"
                className="rounded bg-surface px-1.5 py-0.5 font-mono text-[11px] font-semibold text-ink tabular-nums"
              >
                {secondsLeft > 0 ? `Còn ${fmtCountdown(secondsLeft)}` : 'Đã hết hạn'}
              </span>
            )}
          </div>
          <div
            data-testid="desktop-pair-code-value"
            className="mt-1 font-mono text-[21px] font-bold tracking-[0.2em] text-ink tabular-nums"
          >
            {createPairCodeMutation.isPending ? 'Đang tạo...' : codeValid ? pairCode : '— — — —'}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {codeValid ? (
            <>
              {deepLink && (
                <a
                  href={deepLink}
                  data-testid="desktop-pair-deep-link"
                  className="inline-flex h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg bg-brand px-3 text-[12.5px] font-medium text-white shadow-[0_1px_2px_rgba(224,67,34,0.22)] transition-colors hover:bg-brand-hover"
                >
                  <Link2 className="h-3.5 w-3.5" />
                  Mở ứng dụng
                </a>
              )}
              <Button
                size="sm"
                variant="secondary"
                data-testid="desktop-pair-code-copy"
                onClick={() => void handleCopy()}
              >
                {copied ? <Check className="h-3.5 w-3.5 text-emerald-600" /> : <Copy className="h-3.5 w-3.5" />}
                {copied ? 'Đã chép' : 'Sao chép'}
              </Button>
            </>
          ) : (
            <Button
              size="sm"
              variant="primary"
              data-testid="desktop-generate-pair-code"
              loading={createPairCodeMutation.isPending}
              onClick={() => void handleGenerateCode()}
            >
              {pairCode ? 'Lấy mã mới' : 'Tạo mã ghép nối'}
            </Button>
          )}
        </div>
      </div>

      <p className="mt-2.5 text-[12px] text-ink-secondary">
        Mở <strong>ShopeeVideo.exe</strong> trên máy tính, chọn kết nối hoặc dán mã này để liên kết trong 5 phút.
      </p>
    </div>
  )

  return (
    <>
      <Dialog
        open={desktopModalOpen}
        onOpenChange={(open) => {
          if (!open) closeDesktopModal()
        }}
        title="Kết nối máy tính (ShopeeVideo.exe)"
        description="Dùng ứng dụng ShopeeVideo trên Windows để tải MP4, Mix video, xem trước tệp video trên máy và đăng lên Shopee."
        size="md"
        footer={
          <div className="flex w-full items-center justify-between gap-3">
            {hasDevices ? (
              <a
                href={downloadUrl}
                download
                data-testid="desktop-download-link"
                className="inline-flex items-center gap-1.5 text-[12.5px] font-medium text-ink-secondary transition-colors hover:text-brand"
              >
                <Download className="h-3.5 w-3.5 text-brand" />
                {downloadLabel}
              </a>
            ) : (
              <span />
            )}
            <div className="flex items-center gap-2">
              <Button
                variant="ghost"
                size="sm"
                data-testid="desktop-refresh-btn"
                loading={refreshing}
                onClick={() => void handleRefresh()}
              >
                <RefreshCw className="h-3.5 w-3.5" />
                Làm mới
              </Button>
              <Button variant="secondary" size="sm" onClick={closeDesktopModal}>
                Đóng
              </Button>
            </div>
          </div>
        }
      >
        <div data-testid="desktop-modal">
          {hasDevices ? (
            <div className="flex flex-col gap-4">
              {!desktopOnline && (
                <div className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2.5 text-[12.5px] text-amber-800">
                  <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
                  <span>
                    Hãy mở lại <strong>ShopeeVideo.exe</strong> trên máy tính để tiếp tục tải và ghép video.
                  </span>
                </div>
              )}

              <div>
                <div className="mb-2.5 flex items-center justify-between gap-2">
                  <h3 className="text-[13px] font-semibold text-ink">
                    Máy tính đã ghép ({desktopDevices.length}/{maxDesktopDevices})
                  </h3>
                  <Button
                    size="sm"
                    variant="ghost"
                    data-testid="desktop-toggle-add-device"
                    onClick={handleToggleAddDevice}
                  >
                    <Plus className="h-3.5 w-3.5" />
                    {showAddDevice ? 'Ẩn mã ghép nối' : 'Kết nối máy khác'}
                  </Button>
                </div>

                <div className="divide-y divide-line-subtle overflow-hidden rounded-xl border border-line">
                  {desktopDevices.map((d) => (
                    <div
                      key={d.machine_id}
                      data-testid={`desktop-device-row-${d.machine_id}`}
                      title={`Mã thiết bị: ${d.machine_id}`}
                      className="flex flex-wrap items-center justify-between gap-3 bg-surface px-3.5 py-3"
                    >
                      <div className="flex min-w-0 items-center gap-3">
                        <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-line bg-surface-subtle text-ink-secondary">
                          <Laptop className="h-4 w-4" />
                        </div>
                        <div className="min-w-0">
                          <div className="truncate text-[13.5px] font-semibold text-ink">
                            {d.hostname || d.machine_id}
                          </div>
                          <div className="truncate text-[12px] text-ink-muted">
                            {d.os_label || 'Windows'}
                            {d.app_version ? ` · v${d.app_version}` : ''}
                            {d.last_seen_at || d.connected_at
                              ? ` · ${fmtRelativeTime(d.last_seen_at || d.connected_at)}`
                              : ''}
                          </div>
                        </div>
                      </div>

                      <div className="flex items-center gap-3">
                        <StatusText
                          tone={d.online ? 'success' : 'neutral'}
                        >
                          <span data-testid={`desktop-device-status-${d.machine_id}`}>
                            {d.online ? 'Online' : 'Offline'}
                          </span>
                        </StatusText>
                        <button
                          type="button"
                          data-testid={`desktop-device-revoke-${d.machine_id}`}
                          onClick={() => setRevokeTarget(d)}
                          title="Ngắt kết nối và gỡ máy tính khỏi tài khoản"
                          className="inline-flex h-7 items-center gap-1 rounded-md border border-transparent px-2 text-[12px] font-medium text-ink-muted transition-colors hover:border-red-200 hover:bg-red-50 hover:text-red-600"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                          Gỡ
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              {showAddDevice && renderPairCodeBox()}
            </div>
          ) : (
            <div className="flex flex-col gap-4">
              {/* Bước 1 */}
              <div className="flex items-start gap-3 rounded-xl border border-line bg-surface p-4">
                <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-surface-subtle text-[12px] font-bold text-ink">
                  1
                </span>
                <div className="min-w-0 flex-1">
                  <div className="text-[13.5px] font-semibold text-ink">
                    Tải và mở ứng dụng trên máy tính
                  </div>
                  <p className="mt-0.5 text-[12.5px] text-ink-muted">
                    Chạy trực tiếp trên Windows, không cần cài đặt.
                  </p>
                  <a
                    href={downloadUrl}
                    download
                    data-testid="desktop-download-link"
                    className="mt-3 inline-flex h-8 items-center gap-1.5 whitespace-nowrap rounded-lg border border-line bg-surface px-3 text-[12.5px] font-medium text-ink transition-colors hover:border-line-strong hover:bg-surface-subtle"
                  >
                    <Download className="h-3.5 w-3.5 text-brand" />
                    {downloadLabel}
                  </a>
                </div>
              </div>

              {/* Bước 2 */}
              <div className="flex items-start gap-3 rounded-xl border border-line bg-surface p-4">
                <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-brand-soft text-[12px] font-bold text-brand">
                  2
                </span>
                <div className="min-w-0 flex-1">
                  <div className="text-[13.5px] font-semibold text-ink">
                    Lấy mã ghép nối 8 ký tự và nhập vào ứng dụng
                  </div>
                  <div className="mt-3">{renderPairCodeBox()}</div>
                </div>
              </div>
            </div>
          )}
        </div>
      </Dialog>

      <ConfirmDialog
        open={Boolean(revokeTarget)}
        onOpenChange={(open) => {
          if (!open) setRevokeTarget(null)
        }}
        title="Ngắt kết nối và gỡ máy tính?"
        description={`Máy tính "${revokeTarget?.hostname || revokeTarget?.machine_id || ''}" sẽ bị thu hồi quyền kết nối ngay lập tức và cần ghép nối lại để tiếp tục sử dụng.`}
        confirmLabel="Gỡ máy tính"
        danger
        loading={revokeDeviceMutation.isPending}
        onConfirm={handleConfirmRevoke}
      />
    </>
  )
}

export function QuotaPlanModal() {
  const { quotaModalOpen, closeQuotaModal, quota } = useAuth()
  const q = normalizeQuota(quota)
  const limit = q.dailyApiUnitsLimit > 0 ? q.dailyApiUnitsLimit : 30
  const totalPct = Math.min(100, Math.round((q.totalApiUnitsUsed / limit) * 100))
  const tiktokPct = Math.min(100, Math.round((q.tiktokRequestsUsed / limit) * 100))
  const shopeePct = Math.min(100, Math.round((q.shopeeRequestsUsed / limit) * 100))

  return (
    <Dialog
      open={quotaModalOpen}
      onOpenChange={(open) => {
        if (!open) closeQuotaModal()
      }}
      title="Quota & Gói dịch vụ"
      description="Theo dõi hạn mức lượt gọi TikTok + Shopee hằng ngày và trần đăng bài của từng tài khoản Shopee."
      size="md"
      footer={
        <Button variant="secondary" onClick={closeQuotaModal}>
          Đóng
        </Button>
      }
    >
      <div data-testid="quota-modal" className="flex flex-col gap-4">
        {q.planExpired && (
          <div
            data-testid="quota-plan-expired-banner"
            className="flex items-start gap-2.5 rounded-xl border border-amber-300 bg-amber-50 px-3.5 py-3 text-[12.5px] text-amber-900"
          >
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
            <span>
              Gói VIP đã hết hạn. Tài khoản hiện áp dụng hạn mức gói Dùng thử (1 acc · 2 bài/ngày/acc · 30 lượt
              request/ngày); dữ liệu cũ vẫn được giữ nguyên.
            </span>
          </div>
        )}

        <div className="flex items-center justify-between rounded-xl border border-line bg-surface-subtle/60 px-4 py-3">
          <div className="flex items-center gap-2.5">
            <ShieldCheck className="h-5 w-5 text-brand" />
            <div>
              <div className="text-[14px] font-semibold text-ink" data-testid="quota-plan-name">
                Gói hiện tại: {q.displayName}
              </div>
              <div className="text-[12px] text-ink-muted">
                Hạn sử dụng: {fmtDateOnly(q.planExpiresAt)}
              </div>
            </div>
          </div>
          <StatusText tone={q.planExpired ? 'warning' : 'success'}>
            {q.planExpired ? 'Hết hạn VIP' : 'Đang hoạt động'}
          </StatusText>
        </div>

        {/* Combined + 2 separate TikTok & Shopee progress bars */}
        <div className="rounded-xl border border-line bg-surface p-4">
          <div className="flex items-center justify-between text-[12.5px]">
            <span className="font-medium text-ink">Tổng lượt gọi TikTok + Shopee hôm nay</span>
            <span
              data-testid="quota-total-value"
              className="font-mono font-semibold text-ink tabular-nums"
            >
              {fmtInt(q.totalApiUnitsUsed)} / {fmtInt(limit)}
            </span>
          </div>
          <div
            data-testid="quota-total-bar"
            className="mt-2 h-2 w-full overflow-hidden rounded-full bg-surface-muted"
          >
            <div className="h-full rounded-full bg-brand transition-all" style={{ width: `${totalPct}%` }} />
          </div>

          <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="rounded-lg bg-surface-subtle px-3 py-2.5">
              <div className="flex items-center justify-between text-[12px]">
                <span className="text-ink-muted">Lượt gọi TikTok hôm nay</span>
                <span
                  data-testid="quota-tiktok-value"
                  className="font-mono font-semibold text-ink tabular-nums"
                >
                  {fmtInt(q.tiktokRequestsUsed)}
                </span>
              </div>
              <div
                data-testid="quota-tiktok-bar"
                className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-slate-200"
              >
                <div
                  className="h-full rounded-full bg-slate-800 transition-all"
                  style={{ width: `${tiktokPct}%` }}
                />
              </div>
            </div>

            <div className="rounded-lg bg-surface-subtle px-3 py-2.5">
              <div className="flex items-center justify-between text-[12px]">
                <span className="text-ink-muted">Lượt gọi Shopee hôm nay</span>
                <span
                  data-testid="quota-shopee-value"
                  className="font-mono font-semibold text-ink tabular-nums"
                >
                  {fmtInt(q.shopeeRequestsUsed)}
                </span>
              </div>
              <div
                data-testid="quota-shopee-bar"
                className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-slate-200"
              >
                <div
                  className="h-full rounded-full bg-brand transition-all"
                  style={{ width: `${shopeePct}%` }}
                />
              </div>
            </div>
          </div>
        </div>

        <div className="grid grid-cols-2 gap-2.5 text-[12.5px] sm:grid-cols-4">
          <div className="rounded-lg border border-line px-3 py-2">
            <div className="text-[11.5px] text-ink-muted">Acc Shopee</div>
            <div className="font-mono font-semibold text-ink tabular-nums" data-testid="quota-limit-accounts">
              {fmtInt(q.shopeeAccountsUsed)} / {fmtInt(q.maxShopeeAccounts)}
            </div>
          </div>
          <div className="rounded-lg border border-line px-3 py-2">
            <div className="text-[11.5px] text-ink-muted">Bài/ngày/acc</div>
            <div className="font-mono font-semibold text-ink tabular-nums" data-testid="quota-limit-publish">
              {fmtInt(q.dailyPublishPerAccount)}
            </div>
          </div>
          <div className="rounded-lg border border-line px-3 py-2">
            <div className="text-[11.5px] text-ink-muted">Kênh TikTok</div>
            <div className="font-mono font-semibold text-ink tabular-nums" data-testid="quota-limit-channels">
              {fmtInt(q.tiktokChannelsUsed)} / {fmtInt(q.maxTiktokChannels)}
            </div>
          </div>
          <div className="rounded-lg border border-line px-3 py-2">
            <div className="text-[11.5px] text-ink-muted">PC kết nối</div>
            <div className="font-mono font-semibold text-ink tabular-nums" data-testid="quota-limit-devices">
              {fmtInt(q.desktopDevicesUsed)} / {fmtInt(q.maxDesktopDevices)}
            </div>
          </div>
        </div>
      </div>
    </Dialog>
  )
}

export function ChangePasswordModal() {
  const { changePasswordModalOpen, closeChangePasswordModal, pushToast } = useAuth()
  const changeMutation = useChangePasswordMutation()
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [errorMsg, setErrorMsg] = useState('')

  const handleClose = () => {
    setCurrentPassword('')
    setNewPassword('')
    setConfirmPassword('')
    setErrorMsg('')
    closeChangePasswordModal()
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setErrorMsg('')
    if (newPassword.length < 8) {
      setErrorMsg('Mật khẩu mới phải có ít nhất 8 ký tự.')
      return
    }
    if (newPassword !== confirmPassword) {
      setErrorMsg('Xác nhận mật khẩu mới không khớp.')
      return
    }
    try {
      const res = await changeMutation.mutateAsync({
        current_password: currentPassword,
        new_password: newPassword,
      })
      pushToast('success', res.message || 'Đổi mật khẩu thành công.')
      handleClose()
    } catch (err) {
      if (err instanceof ApiError) {
        setErrorMsg(err.message)
      } else {
        setErrorMsg(err instanceof Error ? err.message : 'Không thể đổi mật khẩu.')
      }
    }
  }

  return (
    <Dialog
      open={changePasswordModalOpen}
      onOpenChange={(open) => {
        if (!open) handleClose()
      }}
      title="Đổi mật khẩu"
      description="Đổi mật khẩu sẽ tự động đăng xuất toàn bộ các phiên đăng nhập trên thiết bị khác."
      size="sm"
    >
      <form
        onSubmit={handleSubmit}
        data-testid="change-password-modal"
        className="flex flex-col gap-3.5"
      >
        {errorMsg && (
          <div
            role="alert"
            data-testid="change-password-error"
            className="flex items-start gap-2 rounded-xl border border-red-200 bg-red-50/80 px-3 py-2.5 text-[12.5px] text-red-800"
          >
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-red-600" />
            <span>{errorMsg}</span>
          </div>
        )}

        <FormField label="Mật khẩu hiện tại" required>
          <Input
            type="password"
            required
            autoComplete="current-password"
            data-testid="change-password-current"
            value={currentPassword}
            onChange={(e) => setCurrentPassword(e.target.value)}
          />
        </FormField>

        <FormField label="Mật khẩu mới" required hint="Tối thiểu 8 ký tự và khác mật khẩu cũ">
          <Input
            type="password"
            required
            minLength={8}
            autoComplete="new-password"
            data-testid="change-password-new"
            value={newPassword}
            onChange={(e) => setNewPassword(e.target.value)}
          />
        </FormField>

        <FormField label="Xác nhận mật khẩu mới" required>
          <Input
            type="password"
            required
            minLength={8}
            autoComplete="new-password"
            data-testid="change-password-confirm"
            value={confirmPassword}
            onChange={(e) => setConfirmPassword(e.target.value)}
          />
        </FormField>

        <div className="mt-2 flex items-center justify-end gap-2">
          <Button type="button" variant="secondary" onClick={handleClose}>
            Hủy
          </Button>
          <Button
            type="submit"
            variant="primary"
            loading={changeMutation.isPending}
            data-testid="change-password-submit"
          >
            <KeyRound className="h-3.5 w-3.5" />
            <span>Cập nhật mật khẩu</span>
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
