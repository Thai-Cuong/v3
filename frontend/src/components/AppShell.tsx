import React, { Suspense, lazy, useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  CalendarClock,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Clapperboard,
  Film,
  KeyRound,
  Laptop,
  LayoutDashboard,
  LoaderCircle,
  LogOut,
  ScrollText,
  Search,
  Settings,
  Share2,
  Shield,
  ShieldCheck,
  Users,
} from 'lucide-react'
import { useDesktopDevices } from '@/api/queries/desktop'
import { useAuth } from '@/shared/authContext'
import { cn } from '@/shared/format'
import { normalizeQuota, type NavRoute } from '@/shared/types'
import { ConfirmDialog, ToastViewport, VideoPreviewModal } from '@/components/ui'
import { AuthViews } from '@/components/AuthViews'
import { BackgroundJobTray } from '@/components/BackgroundJobTray'
import {
  ChangePasswordModal,
  DesktopManagerModal,
  GlobalCommandPalette,
  QuotaPlanModal,
} from '@/components/ShellModals'

const DashboardPage = lazy(() => import('@/pages/DashboardPage'))
const AccountsPage = lazy(() => import('@/pages/AccountsPage'))
const ChannelsPage = lazy(() => import('@/pages/ChannelsPage'))
const LibraryPage = lazy(() => import('@/pages/LibraryPage'))
const MatchingPage = lazy(() => import('@/pages/MatchingPage'))
const StudioPage = lazy(() => import('@/pages/StudioPage'))
const PublishingPage = lazy(() => import('@/pages/PublishingPage'))
const LogsPage = lazy(() => import('@/pages/LogsPage'))
const SettingsPage = lazy(() => import('@/pages/SettingsPage'))
const AdminPage = lazy(() => import('@/pages/AdminPage'))

export interface NavItem {
  id: NavRoute
  label: string
  section: string
  icon: typeof LayoutDashboard
  adminOnly?: boolean
}

export const NAV_ITEMS: NavItem[] = [
  { id: 'dashboard', label: 'Tổng quan', section: 'Vận hành', icon: LayoutDashboard },
  { id: 'accounts', label: 'Tài khoản Shopee', section: 'Vận hành', icon: Users },
  { id: 'channels', label: 'Kênh TikTok', section: 'Vận hành', icon: Share2 },
  { id: 'library', label: 'Thư viện video', section: 'Nội dung', icon: Film },
  { id: 'matching', label: 'Ghép sản phẩm', section: 'Nội dung', icon: Search },
  { id: 'studio', label: 'Video Mix Studio', section: 'Nội dung', icon: Clapperboard },
  { id: 'publishing', label: 'Đăng & Lịch', section: 'Đăng bài', icon: CalendarClock },
  { id: 'logs', label: 'Nhật ký', section: 'Hệ thống', icon: ScrollText },
  { id: 'settings', label: 'Cài đặt', section: 'Hệ thống', icon: Settings },
  { id: 'admin', label: 'Quản trị', section: 'Hệ thống', icon: Shield, adminOnly: true },
]

class PageErrorBoundary extends React.Component<
  { children: React.ReactNode },
  { error: Error | null }
> {
  state: { error: Error | null } = { error: null }

  static getDerivedStateFromError(error: Error) {
    return { error }
  }

  render() {
    if (this.state.error) {
      return (
        <div className="flex flex-col items-center justify-center gap-3 rounded-xl border border-red-200 bg-red-50/70 px-6 py-10 text-center">
          <AlertTriangle className="h-8 w-8 text-red-600" />
          <div className="text-[14px] font-semibold text-red-900">Đã xảy ra lỗi hiển thị tại màn hình này</div>
          <p className="max-w-md text-[12.5px] text-red-700">{this.state.error.message || 'Lỗi không xác định'}</p>
          <button
            type="button"
            onClick={() => {
              this.setState({ error: null })
              window.location.reload()
            }}
            className="rounded-lg bg-brand px-4 py-1.5 text-[12.5px] font-semibold text-white hover:bg-brand-hover"
          >
            Tải lại trang
          </button>
        </div>
      )
    }
    return this.props.children
  }
}

export function AppShell() {
  const {
    booting,
    route,
    navigate,
    user,
    quota,
    backendOnline,
    logout,
    desktopOnline,
    desktopOnlineCount,
    openDesktopModal,
    openQuotaModal,
    openChangePasswordModal,
    setCommandOpen,
  } = useAuth()

  const [collapsed, setCollapsed] = useState(false)
  const [userMenuOpen, setUserMenuOpen] = useState(false)
  const [logoutConfirmOpen, setLogoutConfirmOpen] = useState(false)
  const [loggingOut, setLoggingOut] = useState(false)
  const userMenuRef = useRef<HTMLDivElement>(null)

  useDesktopDevices(Boolean(user))

  const visibleNavItems = useMemo(
    () => NAV_ITEMS.filter((item) => !item.adminOnly || user?.role === 'admin'),
    [user?.role]
  )

  useEffect(() => {
    if (!userMenuOpen) return
    const onDown = (e: MouseEvent) => {
      if (userMenuRef.current && !userMenuRef.current.contains(e.target as Node)) {
        setUserMenuOpen(false)
      }
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setUserMenuOpen(false)
    }
    window.addEventListener('mousedown', onDown)
    window.addEventListener('keydown', onKey)
    return () => {
      window.removeEventListener('mousedown', onDown)
      window.removeEventListener('keydown', onKey)
    }
  }, [userMenuOpen])

  const handleConfirmLogout = async () => {
    setLoggingOut(true)
    try {
      await logout()
    } finally {
      setLoggingOut(false)
      setLogoutConfirmOpen(false)
    }
  }

  if (booting) {
    return (
      <div className="flex min-h-screen flex-col bg-canvas">
        <div className="flex h-14 items-center justify-between border-b border-line bg-surface px-5">
          <div className="h-6 w-48 rounded svs-skeleton" />
          <div className="h-8 w-44 rounded-lg svs-skeleton" />
        </div>
        <div className="mx-auto mt-8 grid w-full max-w-6xl grid-cols-2 gap-3 px-5 lg:grid-cols-4">
          {[1, 2, 3, 4].map((i) => (
            <div key={i} className="h-24 rounded-xl svs-skeleton" />
          ))}
        </div>
      </div>
    )
  }

  if (!user) {
    return (
      <>
        <AuthViews />
        <ToastViewport />
      </>
    )
  }

  const displayName = (user.name || '').trim() || user.email
  const initialChar = displayName.slice(0, 1).toUpperCase()
  const normQuota = normalizeQuota(quota)
  const totalApiUsed = normQuota.totalApiUnitsUsed
  const totalApiLimit = normQuota.dailyApiUnitsLimit

  return (
    <div className="flex min-h-screen flex-col bg-canvas text-ink">
      {/* Crisp Top Header */}
      <header className="sticky top-0 z-30 flex h-14 items-center justify-between gap-4 border-b border-line bg-surface px-5">
        {/* Zone 1: Brand */}
        <div className="flex min-w-0 items-center gap-3">
          <button
            type="button"
            onClick={() => navigate('dashboard')}
            className="flex shrink-0 items-center gap-2.5 whitespace-nowrap text-left focus:outline-none"
          >
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-brand text-[14px] font-bold text-white">
              SV
            </span>
            <span className="text-[18px] font-bold tracking-[-0.02em] text-ink">
              Shopee Video Studio
            </span>
          </button>
        </div>

        {/* Zone 2 & 3: Quick Search (/), Quota Button, Desktop Companion, User Menu */}
        <div className="flex shrink-0 items-center gap-2">
          <button
            type="button"
            onClick={() => setCommandOpen(true)}
            title="Mở tìm kiếm nhanh (Ctrl+K hoặc phím /)"
            className="hidden h-8 shrink-0 items-center gap-2 whitespace-nowrap rounded-lg border border-line bg-surface-subtle/60 px-2.5 text-[12.5px] text-ink-muted transition-colors hover:border-line-strong hover:bg-surface-subtle hover:text-ink lg:inline-flex"
          >
            <Search className="h-3.5 w-3.5" />
            <span>Tìm nhanh...</span>
            <kbd className="rounded border border-line bg-surface px-1.5 py-0.5 font-mono text-[10.5px] text-ink-secondary">
              /
            </kbd>
          </button>

          <BackgroundJobTray />

          <button
            type="button"
            data-testid="topbar-quota-button"
            onClick={openQuotaModal}
            className={cn(
              'hidden h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border px-2.5 text-[12.5px] font-medium transition-colors md:inline-flex',
              normQuota.planExpired
                ? 'border-amber-300 bg-amber-50 text-amber-900 hover:bg-amber-100/70'
                : 'border-line bg-surface text-ink-secondary hover:bg-surface-subtle hover:text-ink'
            )}
          >
            <ShieldCheck className="h-3.5 w-3.5 text-brand" />
            <span>{normQuota.displayName}</span>
            <span className="font-mono text-[11.5px] text-ink-muted tabular-nums">
              {totalApiUsed}/{totalApiLimit}
            </span>
          </button>

          <button
            type="button"
            data-testid="topbar-desktop-button"
            onClick={openDesktopModal}
            className={cn(
              'inline-flex h-8 shrink-0 items-center gap-2 whitespace-nowrap rounded-lg border px-3 text-[12.5px] font-medium transition-colors',
              desktopOnline
                ? 'border-line bg-surface text-ink-secondary hover:bg-surface-subtle hover:text-ink'
                : 'border-amber-300 bg-amber-50 text-amber-900 hover:bg-amber-100/70'
            )}
          >
            <Laptop className={cn('h-3.5 w-3.5', desktopOnline ? 'text-emerald-600' : 'text-amber-700')} />
            <span>{desktopOnline ? `Online (${desktopOnlineCount} PC)` : 'Chưa kết nối PC'}</span>
          </button>

          {/* User Button + Dropdown Menu */}
          <div ref={userMenuRef} className="relative">
            <button
              type="button"
              onClick={() => setUserMenuOpen((v) => !v)}
              aria-expanded={userMenuOpen}
              aria-haspopup="menu"
              className="inline-flex h-8 shrink-0 items-center gap-2 whitespace-nowrap rounded-lg border border-line bg-surface pl-1.5 pr-2 text-[12.5px] font-medium text-ink transition-colors hover:bg-surface-subtle"
            >
              {user.avatar_url ? (
                <img
                  src={user.avatar_url}
                  alt={displayName}
                  referrerPolicy="no-referrer"
                  className="h-5 w-5 rounded object-cover"
                />
              ) : (
                <span className="flex h-5 w-5 items-center justify-center rounded bg-brand-soft text-[11px] font-bold text-brand">
                  {initialChar}
                </span>
              )}
              <span className="hidden max-w-[130px] truncate sm:inline">{displayName}</span>
              <ChevronDown className="h-3.5 w-3.5 text-ink-muted" />
            </button>

            {userMenuOpen && (
              <div
                role="menu"
                className="absolute right-0 top-10 z-50 w-64 rounded-xl border border-line bg-surface p-1.5 shadow-xl"
              >
                <div className="border-b border-line-subtle px-2.5 py-2">
                  <div className="truncate text-[13px] font-semibold text-ink">{displayName}</div>
                  <div className="truncate text-[11.5px] text-ink-muted">{user.email}</div>
                  {quota && (
                    <div className="mt-1.5 rounded-md bg-brand-soft px-2 py-1 font-mono text-[11.5px] font-medium text-brand tabular-nums">
                      {totalApiUsed}/{totalApiLimit} lượt gọi hôm nay
                    </div>
                  )}
                </div>

                <div className="mt-1 space-y-0.5">
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setUserMenuOpen(false)
                      openQuotaModal()
                    }}
                    className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[12.5px] font-medium text-ink-secondary transition-colors hover:bg-surface-subtle hover:text-ink"
                  >
                    <ShieldCheck className="h-3.5 w-3.5 text-brand" />
                    <span>Quota &amp; Gói dịch vụ</span>
                  </button>

                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setUserMenuOpen(false)
                      openChangePasswordModal()
                    }}
                    className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[12.5px] font-medium text-ink-secondary transition-colors hover:bg-surface-subtle hover:text-ink"
                  >
                    <KeyRound className="h-3.5 w-3.5 text-ink-muted" />
                    <span>Đổi mật khẩu</span>
                  </button>

                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setUserMenuOpen(false)
                      setLogoutConfirmOpen(true)
                    }}
                    className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[12.5px] font-medium text-red-600 transition-colors hover:bg-red-50"
                  >
                    <LogOut className="h-3.5 w-3.5" />
                    <span>Đăng xuất</span>
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      </header>

      {/* Main Workspace Shell */}
      <div className="flex min-w-0 flex-1">
        {/* Left Navigation Sidebar */}
        <aside
          aria-label="Điều hướng chính"
          className={cn(
            'sticky top-14 z-20 flex h-[calc(100vh-3.5rem)] shrink-0 flex-col border-r border-line bg-surface transition-[width] duration-150',
            collapsed ? 'w-[64px]' : 'w-[232px]'
          )}
        >
          <nav className="flex-1 overflow-y-auto px-2.5 py-3">
            {visibleNavItems.map((item, idx) => {
              const showGroup = !collapsed && (idx === 0 || visibleNavItems[idx - 1].section !== item.section)
              const active = route === item.id
              const Icon = item.icon

              return (
                <React.Fragment key={item.id}>
                  {showGroup && (
                    <div className="mt-4 mb-1.5 px-2.5 text-[11.5px] font-semibold text-ink-faint first:mt-0">
                      {item.section}
                    </div>
                  )}
                  <button
                    type="button"
                    title={collapsed ? item.label : undefined}
                    onClick={() => navigate(item.id)}
                    className={cn(
                      'mb-0.5 flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-[13px] font-medium transition-colors',
                      collapsed && 'justify-center px-0',
                      active
                        ? 'bg-brand-soft font-semibold text-brand'
                        : 'text-ink-secondary hover:bg-surface-subtle hover:text-ink'
                    )}
                  >
                    <Icon className={cn('h-[17px] w-[17px] shrink-0', active ? 'text-brand' : 'text-ink-muted')} />
                    {!collapsed && <span className="truncate">{item.label}</span>}
                  </button>
                </React.Fragment>
              )
            })}
          </nav>

          <div className="border-t border-line p-2.5">
            <button
              type="button"
              onClick={() => setCollapsed((v) => !v)}
              className={cn(
                'flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-[12.5px] font-medium text-ink-muted transition-colors hover:bg-surface-subtle hover:text-ink',
                collapsed ? 'justify-center px-0' : 'justify-between'
              )}
            >
              {!collapsed ? (
                <>
                  <span>Thu gọn</span>
                  <ChevronLeft className="h-4 w-4" />
                </>
              ) : (
                <ChevronRight className="h-4 w-4" />
              )}
            </button>
          </div>
        </aside>

        {/* Active Page Canvas */}
        <main className="min-w-0 flex-1 px-5 py-5 lg:px-6">
          <div className="flex w-full flex-col gap-4">
            {!backendOnline && (
              <div className="flex items-center gap-2 rounded-xl border border-amber-200 bg-amber-50 px-4 py-2.5 text-[12.5px] font-medium text-amber-900">
                <AlertTriangle className="h-4 w-4 shrink-0 text-amber-700" />
                <span>
                  Máy chủ đang tạm ngắt kết nối hoặc ở trạng thái degraded. Vui lòng kiểm tra kết nối mạng hoặc thử tải lại.
                </span>
              </div>
            )}

            <PageErrorBoundary key={route}>
              <Suspense
                fallback={
                  <div className="flex items-center justify-center gap-2 py-16 text-[13.5px] text-ink-muted">
                    <LoaderCircle className="h-4 w-4 animate-spin text-brand" />
                    <span>Đang tải giao diện...</span>
                  </div>
                }
              >
                {route === 'dashboard' && <DashboardPage />}
                {route === 'accounts' && <AccountsPage />}
                {route === 'channels' && <ChannelsPage />}
                {route === 'library' && <LibraryPage />}
                {route === 'matching' && <MatchingPage />}
                {route === 'studio' && <StudioPage />}
                {route === 'publishing' && <PublishingPage />}
                {route === 'logs' && <LogsPage />}
                {route === 'settings' && <SettingsPage />}
                {route === 'admin' && user.role === 'admin' && <AdminPage />}
                {route === 'admin' && user.role !== 'admin' && <DashboardPage />}
              </Suspense>
            </PageErrorBoundary>
          </div>
        </main>
      </div>

      {/* Global Interactive Modals & Notifications */}
      <GlobalCommandPalette />
      <DesktopManagerModal />
      <QuotaPlanModal />
      <ChangePasswordModal />
      <VideoPreviewModal />
      <ConfirmDialog
        open={logoutConfirmOpen}
        onOpenChange={setLogoutConfirmOpen}
        title="Đăng xuất khỏi Shopee Video Studio?"
        description="Phiên làm việc trên trình duyệt này sẽ kết thúc. Bạn có thể đăng nhập lại bất cứ lúc nào."
        confirmLabel="Đăng xuất"
        danger
        loading={loggingOut}
        onConfirm={handleConfirmLogout}
      />
      <ToastViewport />
    </div>
  )
}
