import React, { useEffect, useMemo, useState } from 'react'
import {
  AlertCircle,
  AlertTriangle,
  KeyRound,
  Laptop,
  Search,
  ShieldCheck,
} from 'lucide-react'
import { ApiError } from '@/api/client'
import { useChangePasswordMutation } from '@/api/queries/auth'
import { useAuth } from '@/shared/authContext'
import { cn, fmtDateOnly, fmtInt } from '@/shared/format'
import { normalizeQuota, type NavRoute } from '@/shared/types'
import { Button, Dialog, FormField, Input, StatusText } from '@/components/ui'

interface QuickNavItem {
  id: NavRoute
  label: string
  description: string
  adminOnly?: boolean
}

const QUICK_NAV_ITEMS: QuickNavItem[] = [
  { id: 'dashboard', label: 'Tổng quan', description: 'KPI tổng hợp và tiến độ 5 bước vận hành' },
  { id: 'accounts', label: 'Tài khoản Shopee', description: 'Quản lý Cookie Mobile, UID và hồ sơ thiết bị 76B' },
  { id: 'channels', label: 'Kênh TikTok', description: 'Quản lý kênh nguồn TikTok và lịch quét video' },
  { id: 'library', label: 'Thư viện video', description: 'Kho video TikTok đã thu thập và trạng thái tải MP4' },
  { id: 'matching', label: 'Ghép sản phẩm', description: 'Đối sánh sản phẩm Shopee bằng ảnh và từ khóa' },
  { id: 'studio', label: 'Video Mix Studio', description: 'Biến đổi video FFmpeg Android-Clean trên PC' },
  { id: 'publishing', label: 'Đăng & Lịch', description: 'Lên lịch đăng, chiến dịch tự động và nhập Excel/Sheets' },
  { id: 'logs', label: 'Nhật ký', description: 'Nhật ký hoạt động và theo dõi lỗi hệ thống' },
  { id: 'settings', label: 'Cài đặt', description: '39 cấu hình vận hành chia theo 6 nhóm chuẩn' },
  { id: 'admin', label: 'Quản trị', description: 'Quản lý người dùng, gói VIP, quota và khóa UID Shopee', adminOnly: true },
]

export function GlobalCommandPalette() {
  const { commandOpen, setCommandOpen, navigate, user } = useAuth()
  const [query, setQuery] = useState('')

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null
      const isInput =
        target &&
        (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable)
      if (!isInput && e.key === '/') {
        e.preventDefault()
        setCommandOpen(true)
      } else if (e.altKey && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setCommandOpen((v) => !v)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [setCommandOpen])

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return QUICK_NAV_ITEMS.filter((item) => {
      if (item.adminOnly && user?.role !== 'admin') return false
      if (!q) return true
      return (
        item.label.toLowerCase().includes(q) ||
        item.description.toLowerCase().includes(q)
      )
    })
  }, [query, user?.role])

  return (
    <Dialog
      open={commandOpen}
      onOpenChange={(open) => {
        setCommandOpen(open)
        if (!open) setQuery('')
      }}
      title="Tìm kiếm nhanh"
      description="Chuyển nhanh tới bất kỳ chức năng nào trong Shopee Video Studio."
      size="md"
    >
      <div className="flex flex-col gap-3">
        <div className="relative">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-faint" />
          <input
            type="text"
            autoFocus
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Nhập tên trang hoặc chức năng..."
            className="h-10 w-full rounded-lg border border-line bg-surface pl-9 pr-3 text-[13.5px] text-ink placeholder:text-ink-faint focus:border-brand focus:outline-none"
          />
        </div>
        <div className="flex max-h-72 flex-col gap-1 overflow-y-auto">
          {filtered.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => {
                navigate(item.id)
                setCommandOpen(false)
                setQuery('')
              }}
              className="flex flex-col items-start rounded-lg px-3 py-2 text-left transition-colors hover:bg-surface-subtle"
            >
              <span className="text-[13px] font-semibold text-ink">{item.label}</span>
              <span className="text-[12px] text-ink-muted">{item.description}</span>
            </button>
          ))}
          {filtered.length === 0 && (
            <div className="py-6 text-center text-[12.5px] text-ink-muted">
              Không tìm thấy mục phù hợp với &ldquo;{query}&rdquo;.
            </div>
          )}
        </div>
      </div>
    </Dialog>
  )
}

export function DesktopManagerModal() {
  const { desktopModalOpen, closeDesktopModal, desktopOnline, desktopDevices } = useAuth()

  return (
    <Dialog
      open={desktopModalOpen}
      onOpenChange={(open) => {
        if (!open) closeDesktopModal()
      }}
      title="Kết nối máy tính (ShopeeVideo.exe)"
      description="Ứng dụng máy tính Windows chịu trách nhiệm tải MP4, FFmpeg Mix, phát Preview cục bộ (:17890) và upload Shopee CDN."
      size="md"
      footer={
        <Button variant="secondary" onClick={closeDesktopModal}>
          Đóng
        </Button>
      }
    >
      <div className="flex flex-col gap-4">
        <div className="flex items-center justify-between rounded-xl border border-line bg-surface-subtle/60 px-4 py-3">
          <div className="flex items-center gap-2.5">
            <Laptop className={cn('h-4 w-4', desktopOnline ? 'text-emerald-600' : 'text-amber-600')} />
            <div>
              <div className="text-[13px] font-semibold text-ink">
                {desktopOnline ? 'PC đã kết nối sẵn sàng' : 'Chưa phát hiện PC trực tuyến'}
              </div>
              <div className="text-[12px] text-ink-muted">
                {desktopDevices.length} thiết bị đã ghép nối trong tài khoản này
              </div>
            </div>
          </div>
          <StatusText tone={desktopOnline ? 'success' : 'warning'}>
            {desktopOnline ? 'Trực tuyến' : 'Ngoại tuyến'}
          </StatusText>
        </div>

        <p className="text-[12.5px] leading-relaxed text-ink-secondary">
          Tính năng tạo mã ghép nối 8 ký tự và danh sách thiết bị thời gian thực sẽ hoạt động đầy đủ ở Pha 2
          khi kết nối WebSocket Tunnel Desktop.
        </p>
      </div>
    </Dialog>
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
