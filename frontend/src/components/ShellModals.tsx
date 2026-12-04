import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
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
  HardDrive,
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
  X,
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
import { cn, fmtDateOnly, fmtInt, fmtRelativeTime, safeExternalHttpUrl } from '@/shared/format'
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
  { id: 'dashboard', label: 'Tổng quan', description: 'Tình hình hoạt động và cảnh báo', icon: LayoutDashboard },
  { id: 'accounts', label: 'Tài khoản Shopee', description: 'Quản lý Cookie, Proxy và quyền tài khoản', icon: Users },
  { id: 'channels', label: 'Kênh TikTok', description: 'Thêm và quét video từ kênh TikTok', icon: Share2 },
  { id: 'library', label: 'Thư viện video', description: 'Xem, lọc và tải file MP4 về máy', icon: Film },
  { id: 'matching', label: 'Ghép sản phẩm', description: 'Tìm và ghép sản phẩm Shopee vào giỏ', icon: Search },
  { id: 'studio', label: 'Mix video', description: 'Mix video chống trùng hàng loạt', icon: Clapperboard },
  { id: 'publishing', label: 'Lịch đăng', description: 'Tạo bài đăng, lịch tự động và nhập Excel', icon: CalendarClock },
  { id: 'logs', label: 'Nhật ký', description: 'Xem lịch sử hoạt động và lỗi', icon: ScrollText },
  { id: 'settings', label: 'Cài đặt', description: 'Cài đặt mặc định của phần mềm', icon: Settings },
  { id: 'admin', label: 'Quản trị', description: 'Quản lý người dùng, gói dịch vụ và UID Shopee', icon: Shield, adminOnly: true },
]

interface PaletteEntry {
  id: string
  group: string
  title: string
  subtitle: string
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
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null
      const isInput =
        target &&
        (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT' || target.isContentEditable)
      if (!isInput && e.key === '/') {
        e.preventDefault()
        setCommandOpen(true)
      } else if ((e.ctrlKey || e.metaKey || e.altKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setCommandOpen((v) => !v)
      } else if (e.key === 'Escape') {
        setCommandOpen(false)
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
    const focusTimer = window.setTimeout(() => inputRef.current?.focus(), 20)
    const debounceTimer = window.setTimeout(() => {
      setDebouncedQuery(query.trim())
    }, 220)
    return () => {
      window.clearTimeout(focusTimer)
      window.clearTimeout(debounceTimer)
    }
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
          group: 'Chuyển trang nhanh',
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
        title: 'Kết nối App máy tính',
        subtitle: 'Xem trạng thái hoặc kết nối máy tính mới',
        icon: Sparkles,
        action: () => {
          closeAndReset()
          openDesktopModal()
        },
      },
      {
        id: 'act_quota',
        group: 'Thao tác nhanh',
        title: 'Xem gói dịch vụ',
        subtitle: 'Kiểm tra giới hạn tài khoản và lượt đăng hôm nay',
        icon: Sparkles,
        action: () => {
          closeAndReset()
          openQuotaModal()
        },
      },
      {
        id: 'act_privacy',
        group: 'Thao tác nhanh',
        title: privacyMode ? 'Tắt ẩn doanh thu' : 'Bật ẩn doanh thu (Ctrl+Shift+H)',
        subtitle: 'Ẩn hoa hồng, đơn hàng và video trên kênh',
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
          group: 'Tài khoản Shopee',
          title: acc.name,
          subtitle: `${acc.username ? `@${acc.username} · ` : ''}${acc.cookie_status === 'LIVE' ? 'Hoạt động' : 'Hết hạn'}`,
          icon: Users,
          action: () => {
            navigate('accounts', { q: acc.name })
            closeAndReset()
          },
        })
      })
      remoteResults.channels.forEach((ch) => {
        list.push({
          id: `ch_${ch.id}`,
          group: 'Kênh TikTok',
          title: ch.display_name || `@${ch.handle}`,
          subtitle: `@${ch.handle} · ${fmtInt(ch.video_count)} video`,
          icon: Share2,
          action: () => {
            navigate('channels', { q: ch.handle })
            closeAndReset()
          },
        })
      })
      remoteResults.matching_rows.forEach((m) => {
        list.push({
          id: `mr_${m.product_id}`,
          group: 'Ghép sản phẩm',
          title: m.title || m.product_id,
          subtitle: m.row_status === 'CONFIRMED' ? 'Đã ghép' : m.row_status === 'REVIEW' ? 'Chờ duyệt' : 'Chưa ghép',
          icon: Search,
          action: () => {
            navigate('matching', { q: (m.title || m.product_id).slice(0, 28) })
            closeAndReset()
          },
        })
      })
      remoteResults.videos.forEach((v) => {
        list.push({
          id: `vid_${v.video_id}`,
          group: 'Video trong thư viện',
          title: v.caption || `#${v.video_id}`,
          subtitle: `#${v.video_id} · @${v.handle || '—'}`,
          icon: Film,
          action: () => {
            navigate('library', { q: v.video_id })
            closeAndReset()
          },
        })
      })
      remoteResults.publish_jobs.forEach((job) => {
        list.push({
          id: `job_${job.id}`,
          group: 'Lịch đăng bài',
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

    return list.slice(0, 20)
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

  if (!commandOpen) return null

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

  return createPortal(
    <div className="fixed inset-0 z-50 flex items-start justify-center bg-ink/40 px-4 pt-[10vh] backdrop-blur-[1px]">
      <div className="fixed inset-0" onClick={closeAndReset} />
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Tìm kiếm và điều hướng nhanh"
        data-testid="command-palette"
        className="relative z-10 flex w-full max-w-2xl flex-col overflow-hidden rounded-xl border border-line bg-surface shadow-2xl"
        onKeyDown={handleKeyDown}
      >
        <div className="flex items-center gap-3 border-b border-line px-4 py-3">
          <Search className="h-4 w-4 shrink-0 text-ink-muted" />
          <input
            ref={inputRef}
            type="text"
            data-testid="command-palette-input"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Tìm trang, tài khoản, kênh TikTok, video, sản phẩm..."
            className="h-7 flex-1 bg-transparent text-[14px] text-ink placeholder:text-ink-faint focus:outline-none"
          />
          {searchQuery.isFetching && (
            <LoaderCircle className="h-4 w-4 shrink-0 animate-spin text-ink-faint" />
          )}
          <span className="hidden rounded border border-line bg-surface-subtle px-1.5 py-0.5 font-mono text-[11px] text-ink-muted sm:inline">
            ESC
          </span>
          <button
            type="button"
            onClick={closeAndReset}
            className="flex h-7 w-7 items-center justify-center rounded-md text-ink-muted hover:bg-surface-subtle hover:text-ink"
            aria-label="Đóng"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="max-h-[58vh] overflow-y-auto p-2" data-testid="command-palette-results">
          {entries.length === 0 && !searchQuery.isFetching ? (
            <div className="px-4 py-10 text-center text-[13px] text-ink-muted">
              Không có kết quả cho “{query}”.
            </div>
          ) : (
            entries.map((entry, idx) => {
              const showHeader = idx === 0 || entries[idx - 1].group !== entry.group
              const isActive = idx === activeIdx
              const Icon = entry.icon
              return (
                <React.Fragment key={entry.id}>
                  {showHeader && (
                    <div className="mt-2 mb-1 px-2.5 text-[11px] font-semibold text-ink-faint first:mt-0">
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
                      'flex w-full items-center justify-between gap-3 rounded-lg px-2.5 py-2 text-left transition-colors',
                      isActive
                        ? 'bg-brand-soft/70 text-ink'
                        : 'text-ink-secondary hover:bg-surface-subtle'
                    )}
                  >
                    <div className="flex min-w-0 items-center gap-2.5">
                      <Icon className={cn('h-4 w-4 shrink-0', isActive ? 'text-brand' : 'text-ink-muted')} />
                      <div className="min-w-0">
                        <div className="truncate text-[13px] font-medium text-ink">{entry.title}</div>
                        <div className="truncate text-[12px] text-ink-muted">{entry.subtitle}</div>
                      </div>
                    </div>
                    <ArrowRight
                      className={cn(
                        'h-3.5 w-3.5 shrink-0 transition-opacity',
                        isActive ? 'text-brand opacity-100' : 'opacity-0'
                      )}
                    />
                  </button>
                </React.Fragment>
              )
            })
          )}
        </div>

        <div className="flex items-center justify-between border-t border-line bg-surface-subtle/60 px-4 py-2 text-[11.5px] text-ink-muted">
          <div className="flex items-center gap-3">
            <span>
              <kbd className="rounded border border-line bg-surface px-1 py-0.5 font-mono text-[10.5px]">↑↓</kbd> chọn
            </span>
            <span>
              <kbd className="rounded border border-line bg-surface px-1 py-0.5 font-mono text-[10.5px]">Enter</kbd> mở
            </span>
          </div>
          <span>
            Phím tắt:{' '}
            <kbd className="rounded border border-line bg-surface px-1 py-0.5 font-mono text-[10.5px]">/</kbd> hoặc{' '}
            <kbd className="rounded border border-line bg-surface px-1 py-0.5 font-mono text-[10.5px]">Ctrl + K</kbd>
          </span>
        </div>
      </div>
    </div>,
    document.body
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
      pushToast('error', e instanceof Error ? e.message : 'Không lấy được mã kết nối')
    }
  }, [createPairCodeMutation, pushToast])

  useEffect(() => {
    if (!desktopModalOpen) {
      setShowAddDevice(false)
      return
    }
  }, [desktopModalOpen])

  const hasCountdown = secondsLeft > 0
  useEffect(() => {
    if (!desktopModalOpen || !pairCode || !hasCountdown) return
    const timer = window.setInterval(() => {
      setSecondsLeft((s) => (s > 0 ? s - 1 : 0))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [desktopModalOpen, pairCode, hasCountdown])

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
      pushToast('success', 'Đã sao chép mã kết nối')
    } catch {
      pushToast('warning', 'Không thể sao chép tự động, vui lòng bôi đen mã để sao chép.')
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
  const safeDeepLink = /^shopeevideo:\/\/pair\b/i.test(deepLink) ? deepLink : ''
  const rawDownloadUrl = downloadInfoQuery.data?.download_url || '/downloads/ShopeeVideo.exe'
  const downloadUrl =
    /^\/downloads\/[^\s"'<>]+$/.test(rawDownloadUrl)
      ? rawDownloadUrl
      : (safeExternalHttpUrl(rawDownloadUrl) ?? '/downloads/ShopeeVideo.exe')
  const downloadVersion = downloadInfoQuery.data?.version || ''
  const downloadFilename = downloadInfoQuery.data?.filename || 'ShopeeVideo.exe'
  const downloadLabel = `Tải ${downloadFilename}${downloadVersion ? ` (v${downloadVersion})` : ''}`

  const renderPairCodeBox = () => (
    <div
      className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-brand-border bg-brand-soft px-4 py-3"
      data-testid="desktop-pair-code-box"
    >
      <div>
        <div className="flex items-center gap-2 text-[12px] font-medium text-brand">
          <span>Mã kết nối (hiệu lực 5 phút)</span>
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
          className="mt-0.5 font-mono text-[20px] font-bold tracking-wider text-ink tabular-nums"
        >
          {createPairCodeMutation.isPending ? 'Đang tạo...' : codeValid ? pairCode : '— — — —'}
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        {codeValid ? (
          <>
            {safeDeepLink && (
              <a
                href={safeDeepLink}
                data-testid="desktop-pair-deep-link"
                className="inline-flex h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg bg-brand px-3 text-[12.5px] font-medium text-white shadow-[0_1px_2px_rgba(224,67,34,0.22)] transition-colors hover:bg-brand-hover"
              >
                <Link2 className="h-3.5 w-3.5" />
                Mở app
              </a>
            )}
            <Button
              size="sm"
              variant="secondary"
              data-testid="desktop-pair-code-copy"
              onClick={() => void handleCopy()}
            >
              {copied ? <Check className="h-3.5 w-3.5 text-emerald-600" /> : <Copy className="h-3.5 w-3.5" />}
              {copied ? 'Đã sao chép' : 'Sao chép mã'}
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
            {pairCode ? 'Lấy mã mới' : 'Tạo mã'}
          </Button>
        )}
      </div>
    </div>
  )

  return (
    <>
      <Dialog
        open={desktopModalOpen}
        onOpenChange={(open) => {
          if (!open) closeDesktopModal()
        }}
        title="App máy tính (ShopeeVideo.exe)"
        description="Cài ShopeeVideo.exe trên máy tính để tải video, Mix video và đăng bài bằng mạng máy tính."
        size="lg"
        footer={
          <>
            <a
              href={downloadUrl}
              download
              data-testid="desktop-download-link"
              className="mr-auto inline-flex items-center gap-1.5 text-[12.5px] font-medium text-ink-secondary transition-colors hover:text-brand"
            >
              <Download className="h-3.5 w-3.5 text-brand" />
              {downloadLabel}
            </a>
            <Button
              variant="secondary"
              data-testid="desktop-refresh-btn"
              loading={refreshing}
              onClick={() => void handleRefresh()}
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Làm mới
            </Button>
            <Button variant="primary" onClick={closeDesktopModal}>
              Đóng
            </Button>
          </>
        }
      >
        <div data-testid="desktop-modal" className="flex flex-col gap-5">
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-line bg-surface-subtle/60 px-4 py-3.5">
            <div>
              <div className="text-[12.5px] text-ink-muted">Trạng thái</div>
              <div className="mt-1">
                <StatusText tone={desktopOnline ? 'success' : 'warning'}>
                  {desktopOnline
                    ? 'Đã kết nối'
                    : 'Mất kết nối — Hãy mở ShopeeVideo.exe trên máy tính'}
                </StatusText>
              </div>
            </div>
            <Button
              size="sm"
              variant="secondary"
              data-testid="desktop-toggle-add-device"
              loading={createPairCodeMutation.isPending}
              onClick={handleToggleAddDevice}
            >
              <KeyRound className="h-3.5 w-3.5" />
              {showAddDevice ? 'Ẩn mã kết nối' : 'Kết nối máy mới'}
            </Button>
          </div>

          {(showAddDevice || !hasDevices) && renderPairCodeBox()}

          <div>
            <h3 className="mb-2.5 text-[13px] font-semibold text-ink">
              Máy tính đã kết nối ({desktopDevices.length}/{maxDesktopDevices})
            </h3>
            {hasDevices ? (
              <div className="divide-y divide-line-subtle overflow-hidden rounded-xl border border-line">
                {desktopDevices.map((d) => (
                  <div
                    key={d.machine_id}
                    data-testid={`desktop-device-row-${d.machine_id}`}
                    className="flex flex-wrap items-center justify-between gap-3 bg-surface px-4 py-3"
                  >
                    <div className="flex min-w-0 items-center gap-3">
                      <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-line bg-surface-subtle text-ink-secondary">
                        <Laptop className="h-4 w-4" />
                      </div>
                      <div className="min-w-0">
                        <div className="truncate text-[13.5px] font-semibold text-ink">
                          {d.hostname || d.machine_id}
                        </div>
                        <div className="truncate text-[12px] text-ink-muted">
                          {d.os_label || 'Windows'}
                          {d.app_version ? ` · v${d.app_version}` : ''} · ID {d.machine_id}
                        </div>
                      </div>
                    </div>

                    <div className="flex items-center gap-4 text-right">
                      <StatusText tone={d.online ? 'success' : 'neutral'}>
                        <span data-testid={`desktop-device-status-${d.machine_id}`}>
                          {d.online ? 'Đã kết nối' : 'Mất kết nối'}
                        </span>
                      </StatusText>
                      {(d.last_seen_at || d.connected_at) && (
                        <span className="font-mono text-[11.5px] text-ink-muted">
                          {fmtRelativeTime(d.last_seen_at || d.connected_at)}
                        </span>
                      )}
                      <button
                        type="button"
                        data-testid={`desktop-device-revoke-${d.machine_id}`}
                        onClick={() => setRevokeTarget(d)}
                        title="Gỡ máy tính khỏi tài khoản"
                        className="inline-flex h-7 items-center gap-1 rounded-md border border-transparent px-2 text-[12px] font-medium text-ink-muted transition-colors hover:border-red-200 hover:bg-red-50 hover:text-red-600"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                        Gỡ
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <div className="rounded-xl border border-dashed border-line bg-surface-subtle/40 px-4 py-4 text-[12.5px] text-ink-muted">
                Chưa có máy tính nào kết nối. Tải <strong>ShopeeVideo.exe</strong> bên dưới, mở lên rồi bấm "Mở app" hoặc nhập mã trên.
              </div>
            )}
          </div>
        </div>
      </Dialog>

      <ConfirmDialog
        open={Boolean(revokeTarget)}
        onOpenChange={(open) => {
          if (!open) setRevokeTarget(null)
        }}
        title="Gỡ máy tính này?"
        description={`Máy "${revokeTarget?.hostname || revokeTarget?.machine_id || ''}" sẽ bị ngắt kết nối. Bạn cần kết nối lại nếu muốn dùng tiếp.`}
        confirmLabel="Gỡ máy tính"
        danger
        loading={revokeDeviceMutation.isPending}
        onConfirm={handleConfirmRevoke}
      />
    </>
  )
}

export function QuotaPlanModal() {
  const { quotaModalOpen, closeQuotaModal, quota, user, navigate } = useAuth()
  const q = normalizeQuota(quota)
  const limit = q.dailyApiUnitsLimit > 0 ? q.dailyApiUnitsLimit : 30
  const shopeePct = Math.min(100, Math.round((q.shopeeRequestsUsed / limit) * 100))
  const tiktokPct = Math.min(100, Math.round((q.tiktokRequestsUsed / limit) * 100))
  const isAdmin = user?.role === 'admin'

  const barTone = (pct: number) =>
    pct >= 90 ? 'bg-red-500' : pct >= 70 ? 'bg-amber-500' : 'bg-brand'

  const accountsPct = Math.min(
    100,
    Math.round((q.shopeeAccountsUsed / Math.max(1, q.maxShopeeAccounts)) * 100)
  )
  const channelsPct = Math.min(
    100,
    Math.round((q.tiktokChannelsUsed / Math.max(1, q.maxTiktokChannels)) * 100)
  )
  const devicesPct = Math.min(
    100,
    Math.round((q.desktopDevicesUsed / Math.max(1, q.maxDesktopDevices)) * 100)
  )

  const planBadgeLabel = /^gói\s+/i.test(q.displayName.trim())
    ? q.displayName.trim()
    : `Gói ${q.displayName.trim()}`

  const statusMeta = useMemo(() => {
    if (q.planExpired) {
      return { dotClass: 'bg-amber-500', text: 'Đã hết hạn' }
    }
    if (!q.planExpiresAt) {
      return { dotClass: 'bg-emerald-500', text: 'Đang hoạt động · Vĩnh viễn' }
    }
    const expMs = new Date(q.planExpiresAt).getTime()
    if (Number.isNaN(expMs)) {
      return { dotClass: 'bg-emerald-500', text: 'Đang hoạt động · Vĩnh viễn' }
    }
    const diffMs = expMs - Date.now()
    if (diffMs <= 0) {
      return { dotClass: 'bg-amber-500', text: 'Đã hết hạn' }
    }
    const daysLeft = Math.max(1, Math.ceil(diffMs / 86_400_000))
    return {
      dotClass: 'bg-emerald-500',
      text: `Đang hoạt động · còn ${fmtInt(daysLeft)} ngày`,
    }
  }, [q.planExpired, q.planExpiresAt])

  const rawPlanCode = quota?.plan_code || q.planCode

  return (
    <Dialog
      open={quotaModalOpen}
      onOpenChange={(open) => {
        if (!open) closeQuotaModal()
      }}
      title="Gói dịch vụ"
      description="Thông tin gói đang dùng và mức sử dụng hôm nay."
      size="md"
      footer={
        <Button variant="primary" onClick={closeQuotaModal}>
          Đóng
        </Button>
      }
    >
      <div data-testid="quota-modal" className="flex flex-col gap-5">
        {q.planExpired && (
          <div
            data-testid="quota-plan-expired-banner"
            className="flex items-start gap-2.5 rounded-xl border border-amber-300 bg-amber-50 px-3.5 py-2.5 text-[12.5px] text-amber-900"
          >
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
            <span>
              {rawPlanCode !== 'free'
                ? 'Gói VIP đã hết hạn, tài khoản đang áp dụng giới hạn gói mặc định. Dữ liệu cũ vẫn được giữ nguyên.'
                : 'Gói dịch vụ đã hết hạn. Dữ liệu cũ vẫn được giữ nguyên; vui lòng liên hệ hỗ trợ để gia hạn.'}
            </span>
          </div>
        )}

        {/* Thanh trạng thái gói hiện tại */}
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-line bg-surface-subtle/60 px-4 py-3">
          <div className="flex flex-wrap items-center gap-2.5">
            <span
              data-testid="quota-plan-name"
              className="inline-flex items-center rounded-md border border-brand-border bg-brand-soft px-2.5 py-1 text-[13px] font-semibold text-brand"
            >
              {planBadgeLabel}
            </span>
            <span
              data-testid="quota-plan-status"
              className="inline-flex items-center gap-1.5 text-[13px] text-ink-secondary"
            >
              <span className={cn('h-2 w-2 rounded-full', statusMeta.dotClass)} />
              <span>{statusMeta.text}</span>
            </span>
          </div>

          {isAdmin && (
            <button
              type="button"
              data-testid="quota-manage-plans-btn"
              onClick={() => {
                closeQuotaModal()
                navigate('admin', { tab: 'plans' })
              }}
              className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[12.5px] font-medium text-brand transition-colors hover:bg-brand-soft"
            >
              <span>Quản lý gói</span>
              <ArrowRight className="h-3.5 w-3.5" />
            </button>
          )}
        </div>

        {/* Nhóm 1: Hoạt động trong ngày */}
        <div className="flex flex-col gap-2">
          <div className="text-[11.5px] font-semibold tracking-wide text-ink-muted uppercase">
            SỬ DỤNG HÔM NAY{' '}
            <span className="font-normal normal-case text-ink-muted">(Đặt lại lúc 00:00)</span>
          </div>

          <div className="overflow-hidden rounded-xl border border-line bg-surface">
            <div className="flex flex-col gap-2 px-4 py-3.5">
              <div className="flex items-baseline justify-between gap-2 text-[13px]">
                <span className="font-medium text-ink">Lượt gọi Shopee hôm nay</span>
                <span className="font-mono text-[13px] font-semibold text-ink tabular-nums">
                  <span data-testid="quota-total-value">
                    <span data-testid="quota-shopee-value">{fmtInt(q.shopeeRequestsUsed)}</span> / {fmtInt(limit)}
                  </span>{' '}
                  <span className="font-sans text-[12.5px] font-normal text-ink-muted">lượt</span>
                </span>
              </div>
              <div
                data-testid="quota-total-bar"
                className="h-2 w-full overflow-hidden rounded-full bg-surface-hover"
              >
                <div
                  className={`h-full rounded-full transition-all ${barTone(shopeePct)}`}
                  style={{ width: `${shopeePct}%` }}
                />
              </div>
              <span data-testid="quota-tiktok-bar" className="sr-only">
                <span style={{ width: `${tiktokPct}%` }} />
              </span>
              <span data-testid="quota-shopee-bar" className="sr-only">
                <span style={{ width: `${shopeePct}%` }} />
              </span>
            </div>

            <div className="grid grid-cols-2 divide-x divide-line border-t border-line bg-surface-subtle/35">
              <div className="px-4 py-3">
                <div className="text-[12px] text-ink-muted">Số bài đăng tối đa</div>
                <div className="mt-0.5 text-[13px] font-semibold text-ink">
                  <span className="font-mono tabular-nums" data-testid="quota-limit-publish">
                    {fmtInt(q.dailyPublishPerAccount)}
                  </span>{' '}
                  <span className="font-normal text-ink-secondary">bài / TK / ngày</span>
                </div>
              </div>

              <div className="px-4 py-3">
                <div className="text-[12px] text-ink-muted">Lượt quét TikTok hôm nay</div>
                <div className="mt-0.5 text-[13px] font-semibold text-ink">
                  <span className="font-mono tabular-nums" data-testid="quota-tiktok-value">
                    {fmtInt(q.tiktokRequestsUsed)}
                  </span>{' '}
                  <span className="font-normal text-ink-secondary">lượt</span>
                </div>
              </div>
            </div>
          </div>
        </div>

        {/* Nhóm 2: Giới hạn sử dụng */}
        <div className="flex flex-col gap-2.5">
          <div className="text-[11.5px] font-semibold tracking-wide text-ink-muted uppercase">
            GIỚI HẠN SỬ DỤNG
          </div>

          <div className="flex flex-col gap-2.5">
            <div className="grid grid-cols-[148px_1fr_auto] items-center gap-3 text-[13px]">
              <div className="flex items-center gap-2 text-ink-secondary">
                <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-ink-muted" />
                <span>Tài khoản Shopee</span>
              </div>
              <div className="h-2 w-full overflow-hidden rounded-full bg-surface-hover">
                <div
                  className={`h-full rounded-full transition-all ${barTone(accountsPct)}`}
                  style={{ width: `${accountsPct}%` }}
                />
              </div>
              <div className="min-w-[118px] text-right font-mono text-[12.5px] font-semibold text-ink tabular-nums">
                <span data-testid="quota-limit-accounts">
                  {fmtInt(q.shopeeAccountsUsed)} / {fmtInt(q.maxShopeeAccounts)}
                </span>{' '}
                <span className="font-sans font-normal text-ink-muted">tài khoản</span>
              </div>
            </div>

            <div className="grid grid-cols-[148px_1fr_auto] items-center gap-3 text-[13px]">
              <div className="flex items-center gap-2 text-ink-secondary">
                <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-ink-muted" />
                <span>Kênh TikTok</span>
              </div>
              <div className="h-2 w-full overflow-hidden rounded-full bg-surface-hover">
                <div
                  className={`h-full rounded-full transition-all ${barTone(channelsPct)}`}
                  style={{ width: `${channelsPct}%` }}
                />
              </div>
              <div className="min-w-[118px] text-right font-mono text-[12.5px] font-semibold text-ink tabular-nums">
                <span data-testid="quota-limit-channels">
                  {fmtInt(q.tiktokChannelsUsed)} / {fmtInt(q.maxTiktokChannels)}
                </span>{' '}
                <span className="font-sans font-normal text-ink-muted">kênh</span>
              </div>
            </div>

            <div className="grid grid-cols-[148px_1fr_auto] items-center gap-3 text-[13px]">
              <div className="flex items-center gap-2 text-ink-secondary">
                <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-ink-muted" />
                <span>Máy tính kết nối</span>
              </div>
              <div className="h-2 w-full overflow-hidden rounded-full bg-surface-hover">
                <div
                  className={`h-full rounded-full transition-all ${barTone(devicesPct)}`}
                  style={{ width: `${devicesPct}%` }}
                />
              </div>
              <div className="min-w-[118px] text-right font-mono text-[12.5px] font-semibold text-ink tabular-nums">
                <span data-testid="quota-limit-devices">
                  {fmtInt(q.desktopDevicesUsed)} / {fmtInt(q.maxDesktopDevices)}
                </span>{' '}
                <span className="font-sans font-normal text-ink-muted">máy</span>
              </div>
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
      setErrorMsg('Mật khẩu nhập lại không khớp.')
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
      description="Sau khi đổi mật khẩu, các thiết bị khác sẽ tự động đăng xuất."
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
            placeholder="Nhập mật khẩu hiện tại"
            value={currentPassword}
            onChange={(e) => setCurrentPassword(e.target.value)}
          />
        </FormField>

        <FormField label="Mật khẩu mới" required hint="Ít nhất 8 ký tự">
          <Input
            type="password"
            required
            minLength={8}
            autoComplete="new-password"
            data-testid="change-password-new"
            placeholder="Nhập mật khẩu mới"
            value={newPassword}
            onChange={(e) => setNewPassword(e.target.value)}
          />
        </FormField>

        <FormField label="Nhập lại mật khẩu mới" required>
          <Input
            type="password"
            required
            minLength={8}
            autoComplete="new-password"
            data-testid="change-password-confirm"
            placeholder="Nhập lại mật khẩu mới"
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
            <span>Đổi mật khẩu</span>
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
