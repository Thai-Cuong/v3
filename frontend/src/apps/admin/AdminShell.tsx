import React, { useState } from 'react'
import {
  Activity,
  BarChart3,
  KeyRound,
  LogOut,
  Package,
  ScrollText,
  Shield,
  ShieldCheck,
  Store,
  Users,
  X,
} from 'lucide-react'
import { cn } from '@/shared/format'
import { Button, Dialog } from '@/shared/ui'
import { useAdminAuth, type AdminRoute } from './AdminAuthProvider'
import { useAdminSystemHealthQuery } from './api/adminQueries'
import { AuditLogsPage } from './pages/AuditLogsPage'
import { CustomerWorkspaceDrawer } from './pages/CustomerWorkspaceDrawer'
import { GlobalShopeeAccountsPage } from './pages/GlobalShopeeAccountsPage'
import { PlansPage } from './pages/PlansPage'
import { ShopeeUidsPage } from './pages/ShopeeUidsPage'
import { UsageAnalyticsPage } from './pages/UsageAnalyticsPage'
import { UsersPage } from './pages/UsersPage'
import { AdminShopeeAccountDrawer } from './components/AdminShopeeAccountDrawer'

const ADMIN_NAV: { id: AdminRoute; label: string; icon: typeof Users }[] = [
  { id: 'users', label: 'Khách hàng', icon: Users },
  { id: 'shopee-accounts', label: 'Tài khoản Shopee', icon: Store },
  { id: 'usage', label: 'Mức sử dụng', icon: BarChart3 },
  { id: 'plans', label: 'Gói dịch vụ', icon: Package },
  { id: 'uids', label: 'Khóa UID Shopee', icon: Shield },
  { id: 'audit-logs', label: 'Nhật ký quản trị', icon: ScrollText },
]

export function AdminShell() {
  const { admin, isSuperAdmin, route, navigate, logout, changePassword, toasts, toast, dismissToast } =
    useAdminAuth()
  const [workspaceUserId, setWorkspaceUserId] = useState<string | null>(null)
  const [accountFilterUser, setAccountFilterUser] = useState<{ id: string; email: string } | null>(null)
  const [inspectAccount, setInspectAccount] = useState<{ userId: string; accountId: string } | null>(null)
  const [pwModalOpen, setPwModalOpen] = useState(false)
  const [curPw, setCurPw] = useState('')
  const [newPw, setNewPw] = useState('')
  const [confirmPw, setConfirmPw] = useState('')
  const [pwError, setPwError] = useState('')
  const [pwSaving, setPwSaving] = useState(false)

  const healthQ = useAdminSystemHealthQuery(Boolean(admin))
  const health = healthQ.data

  const handleChangePw = async (e: React.FormEvent) => {
    e.preventDefault()
    setPwError('')
    if (newPw.length < 8) {
      setPwError('Mật khẩu mới phải có tối thiểu 8 ký tự.')
      return
    }
    if (newPw !== confirmPw) {
      setPwError('Xác nhận mật khẩu mới không khớp.')
      return
    }
    setPwSaving(true)
    try {
      await changePassword(curPw, newPw)
      setPwModalOpen(false)
      setCurPw('')
      setNewPw('')
      setConfirmPw('')
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Đổi mật khẩu thất bại.'
      setPwError(msg)
      toast('error', msg)
    } finally {
      setPwSaving(false)
    }
  }

  return (
    <div data-testid="admin-portal-shell" className="flex min-h-screen flex-col bg-surface-subtle text-ink">
      <header className="sticky top-0 z-30 flex h-14 items-center justify-between border-b border-line bg-surface px-5">
        <div className="flex items-center gap-3">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-brand text-white">
            <ShieldCheck className="h-4.5 w-4.5" />
          </div>
          <div>
            <div className="text-[14px] font-bold leading-tight text-ink">Quản trị hệ thống</div>
            <div className="text-[11px] text-ink-muted">Shopee Video Studio</div>
          </div>
        </div>

        <div className="flex items-center gap-3">
          <div
            data-testid="admin-system-health-pill"
            className={cn(
              'hidden items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11.5px] font-medium sm:flex',
              health?.status === 'ok'
                ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
                : 'border-amber-200 bg-amber-50 text-amber-800'
            )}
          >
            <Activity className="h-3.5 w-3.5" />
            <span>
              {health
                ? `DB ${health.postgres_ok ? 'OK' : 'Lỗi'} · Cache ${health.redis_queue_ok && health.redis_cache_ok ? 'OK' : 'Lỗi'} · Ký số ${health.signer_pool_ok ? 'OK' : 'Tắt'} · ${health.online_desktops} máy tính`
                : 'Đang kiểm tra hệ thống...'}
            </span>
          </div>

          <span
            data-testid="admin-role-badge"
            className="rounded-md border border-brand-border bg-brand-soft px-2 py-0.5 text-[11.5px] font-semibold text-brand"
          >
            {isSuperAdmin ? 'Super Admin' : 'Vận hành'}
          </span>

          <span className="hidden text-[12.5px] text-ink-secondary md:inline">{admin?.email}</span>

          <button
            type="button"
            data-testid="admin-open-change-password"
            onClick={() => setPwModalOpen(true)}
            className="inline-flex items-center gap-1 rounded-lg border border-line px-2.5 py-1.5 text-[12px] font-medium text-ink-secondary hover:bg-surface-subtle"
          >
            <KeyRound className="h-3.5 w-3.5" />
            <span className="hidden sm:inline">Đổi mật khẩu</span>
          </button>

          <button
            type="button"
            data-testid="admin-logout-btn"
            onClick={() => void logout()}
            className="inline-flex items-center gap-1 rounded-lg border border-red-200 bg-red-50 px-2.5 py-1.5 text-[12px] font-medium text-red-700 hover:bg-red-100"
          >
            <LogOut className="h-3.5 w-3.5" />
            <span>Đăng xuất</span>
          </button>
        </div>
      </header>

      <div className="flex min-w-0 flex-1">
        <aside
          aria-label="Điều hướng quản trị"
          className="sticky top-14 flex h-[calc(100vh-3.5rem)] w-[224px] shrink-0 flex-col border-r border-line bg-surface px-2.5 py-3"
        >
          <nav className="flex flex-col gap-0.5">
            {ADMIN_NAV.map((item) => {
              const Icon = item.icon
              const active = route === item.id
              return (
                <button
                  key={item.id}
                  type="button"
                  data-testid={`admin-nav-${item.id}`}
                  onClick={() => {
                    if (item.id === 'shopee-accounts') {
                      setAccountFilterUser(null)
                    }
                    navigate(item.id)
                  }}
                  className={cn(
                    'flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-[13px] font-medium transition-colors',
                    active
                      ? 'bg-brand-soft font-semibold text-brand'
                      : 'text-ink-secondary hover:bg-surface-subtle hover:text-ink'
                  )}
                >
                  <Icon className={cn('h-4 w-4 shrink-0', active ? 'text-brand' : 'text-ink-muted')} />
                  <span>{item.label}</span>
                </button>
              )
            })}
          </nav>
        </aside>

        <main className="min-w-0 flex-1 px-6 py-5">
          {route === 'users' && <UsersPage onInspectWorkspace={setWorkspaceUserId} />}
          {route === 'shopee-accounts' && (
            <GlobalShopeeAccountsPage
              filterUser={accountFilterUser}
              onClearFilterUser={() => setAccountFilterUser(null)}
              onInspectAccount={(userId, accountId) => setInspectAccount({ userId, accountId })}
            />
          )}
          {route === 'usage' && <UsageAnalyticsPage health={health} />}
          {route === 'plans' && <PlansPage />}
          {route === 'uids' && <ShopeeUidsPage />}
          {route === 'audit-logs' && <AuditLogsPage />}
        </main>
      </div>

      <CustomerWorkspaceDrawer
        userId={workspaceUserId}
        onClose={() => setWorkspaceUserId(null)}
        onViewShopeeAccounts={(userId, email) => {
          setWorkspaceUserId(null)
          setAccountFilterUser({ id: userId, email })
          navigate('shopee-accounts')
        }}
        onInspectShopeeAccount={(userId, accountId) => {
          setInspectAccount({ userId, accountId })
        }}
      />

      <AdminShopeeAccountDrawer
        target={inspectAccount}
        onClose={() => setInspectAccount(null)}
        onInspectWorkspace={setWorkspaceUserId}
      />

      <Dialog
        open={pwModalOpen}
        onOpenChange={(open) => {
          setPwModalOpen(open)
          if (!open) setPwError('')
        }}
        title="Đổi mật khẩu quản trị"
        description="Sau khi đổi mật khẩu, các thiết bị khác sẽ tự động đăng xuất."
        size="sm"
      >
        <form onSubmit={handleChangePw} className="flex flex-col gap-3">
          {pwError && (
            <div
              data-testid="admin-change-pw-error"
              role="alert"
              className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12.5px] text-red-700"
            >
              {pwError}
            </div>
          )}
          <input
            type="password"
            required
            data-testid="admin-change-pw-current"
            placeholder="Mật khẩu hiện tại"
            value={curPw}
            onChange={(e) => setCurPw(e.target.value)}
            className="rounded-lg border border-line px-3 py-2 text-[13px]"
          />
          <input
            type="password"
            required
            minLength={8}
            data-testid="admin-change-pw-new"
            placeholder="Mật khẩu mới (tối thiểu 8 ký tự)"
            value={newPw}
            onChange={(e) => setNewPw(e.target.value)}
            className="rounded-lg border border-line px-3 py-2 text-[13px]"
          />
          <input
            type="password"
            required
            minLength={8}
            data-testid="admin-change-pw-confirm"
            placeholder="Xác nhận mật khẩu mới"
            value={confirmPw}
            onChange={(e) => setConfirmPw(e.target.value)}
            className="rounded-lg border border-line px-3 py-2 text-[13px]"
          />
          <div className="flex justify-end gap-2 pt-2">
            <Button
              variant="secondary"
              type="button"
              onClick={() => {
                setPwModalOpen(false)
                setPwError('')
                setCurPw('')
                setNewPw('')
                setConfirmPw('')
              }}
            >
              Hủy
            </Button>
            <Button
              variant="primary"
              type="submit"
              data-testid="admin-change-pw-submit"
              loading={pwSaving}
            >
              Cập nhật mật khẩu
            </Button>
          </div>
        </form>
      </Dialog>

      {toasts.length > 0 && (
        <div className="fixed right-4 bottom-4 z-50 flex flex-col gap-2">
          {toasts.map((t) => (
            <div
              key={t.id}
              className={cn(
                'flex items-center gap-2 rounded-lg border px-3.5 py-2.5 text-[12.5px] font-medium shadow-md',
                t.kind === 'error'
                  ? 'border-red-200 bg-red-50 text-red-800'
                  : t.kind === 'success'
                    ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
                    : 'border-line bg-surface text-ink'
              )}
            >
              <span>{t.message}</span>
              <button type="button" onClick={() => dismissToast(t.id)} aria-label="Đóng">
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
