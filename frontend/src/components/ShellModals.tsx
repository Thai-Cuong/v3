import React, { useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  KeyRound,
  Laptop,
  Lock,
  Search,
  ShieldCheck,
} from 'lucide-react'
import { useAuth } from '@/shared/authContext'
import { cn, fmtDateOnly, fmtInt } from '@/shared/format'
import type { NavRoute } from '@/shared/types'
import { Button, Dialog, StatusText } from '@/components/ui'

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
          Tính năng tạo mã ghép nối 8 ký tự và danh sách thiết bị thời gian thực sẽ hoạt động ngay khi kết nối
          dịch vụ máy chủ phiên bản V3.
        </p>
      </div>
    </Dialog>
  )
}

export function QuotaPlanModal() {
  const { quotaModalOpen, closeQuotaModal, quota } = useAuth()
  const plan = quota?.effective_plan
  const tiktokUsed = quota?.tiktok_requests_used ?? 0
  const shopeeUsed = quota?.shopee_requests_used ?? 0
  const totalUsed = quota?.total_api_units_used ?? tiktokUsed + shopeeUsed
  const limit = quota?.daily_api_units_limit ?? plan?.daily_api_units_limit ?? 30
  const pct = limit > 0 ? Math.min(100, Math.round((totalUsed / limit) * 100)) : 0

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
      <div className="flex flex-col gap-4">
        {quota?.plan_expired && (
          <div className="flex items-start gap-2.5 rounded-xl border border-amber-300 bg-amber-50 px-3.5 py-3 text-[12.5px] text-amber-900">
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
              <div className="text-[14px] font-semibold text-ink">
                Gói hiện tại: {plan?.display_name || 'Dùng thử'}
              </div>
              <div className="text-[12px] text-ink-muted">
                Hạn sử dụng: {fmtDateOnly(quota?.plan_expires_at)}
              </div>
            </div>
          </div>
          <StatusText tone={quota?.plan_expired ? 'warning' : 'success'}>
            {quota?.plan_expired ? 'Hết hạn VIP' : 'Đang hoạt động'}
          </StatusText>
        </div>

        <div className="rounded-xl border border-line bg-surface p-4">
          <div className="flex items-center justify-between text-[12.5px]">
            <span className="font-medium text-ink">Tổng lượt gọi TikTok + Shopee hôm nay</span>
            <span className="font-mono font-semibold text-ink tabular-nums">
              {fmtInt(totalUsed)} / {fmtInt(limit)}
            </span>
          </div>
          <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-surface-muted">
            <div className="h-full rounded-full bg-brand transition-all" style={{ width: `${pct}%` }} />
          </div>
          <div className="mt-3 grid grid-cols-2 gap-3 text-[12px] text-ink-secondary">
            <div className="rounded-lg bg-surface-subtle px-3 py-2">
              <div className="text-ink-muted">Lượt gọi TikTok hôm nay</div>
              <div className="mt-0.5 font-mono text-[14px] font-semibold text-ink tabular-nums">
                {fmtInt(tiktokUsed)}
              </div>
            </div>
            <div className="rounded-lg bg-surface-subtle px-3 py-2">
              <div className="text-ink-muted">Lượt gọi Shopee hôm nay</div>
              <div className="mt-0.5 font-mono text-[14px] font-semibold text-ink tabular-nums">
                {fmtInt(shopeeUsed)}
              </div>
            </div>
          </div>
        </div>

        <div className="grid grid-cols-2 gap-2.5 text-[12.5px] sm:grid-cols-4">
          <div className="rounded-lg border border-line px-3 py-2">
            <div className="text-[11.5px] text-ink-muted">Acc Shopee</div>
            <div className="font-mono font-semibold text-ink tabular-nums">
              {fmtInt(plan?.max_shopee_accounts ?? 1)}
            </div>
          </div>
          <div className="rounded-lg border border-line px-3 py-2">
            <div className="text-[11.5px] text-ink-muted">Bài/ngày/acc</div>
            <div className="font-mono font-semibold text-ink tabular-nums">
              {fmtInt(plan?.daily_publish_per_account ?? 2)}
            </div>
          </div>
          <div className="rounded-lg border border-line px-3 py-2">
            <div className="text-[11.5px] text-ink-muted">Kênh TikTok</div>
            <div className="font-mono font-semibold text-ink tabular-nums">
              {fmtInt(plan?.max_tiktok_channels ?? 3)}
            </div>
          </div>
          <div className="rounded-lg border border-line px-3 py-2">
            <div className="text-[11.5px] text-ink-muted">PC kết nối</div>
            <div className="font-mono font-semibold text-ink tabular-nums">
              {fmtInt(plan?.max_desktop_devices ?? 1)}
            </div>
          </div>
        </div>
      </div>
    </Dialog>
  )
}

export function ChangePasswordModal() {
  const { changePasswordModalOpen, closeChangePasswordModal } = useAuth()

  return (
    <Dialog
      open={changePasswordModalOpen}
      onOpenChange={(open) => {
        if (!open) closeChangePasswordModal()
      }}
      title="Đổi mật khẩu"
      description="Đổi mật khẩu sẽ tự động đăng xuất toàn bộ các phiên đăng nhập trên thiết bị khác."
      size="sm"
      footer={
        <Button variant="secondary" onClick={closeChangePasswordModal}>
          Đóng
        </Button>
      }
    >
      <div className="flex items-start gap-3 rounded-xl border border-line bg-surface-subtle/60 p-4 text-[12.5px] text-ink-secondary">
        <KeyRound className="mt-0.5 h-4 w-4 shrink-0 text-brand" />
        <span>
          Biểu mẫu đổi mật khẩu sẽ được kích hoạt đầy đủ khi nối hợp đồng OpenAPI xác thực ở bước tiếp theo.
        </span>
      </div>
    </Dialog>
  )
}

export function AuthGateView() {
  return (
    <div className="flex min-h-screen items-center justify-center bg-canvas px-4 py-10">
      <div className="w-full max-w-md rounded-2xl border border-line bg-surface p-7 shadow-sm">
        <div className="flex items-center gap-2.5">
          <span className="flex h-9 w-9 items-center justify-center rounded-lg bg-brand text-[15px] font-bold text-white">
            SV
          </span>
          <div>
            <h1 className="text-[18px] font-bold tracking-[-0.02em] text-ink">Shopee Video Studio</h1>
            <p className="text-[12px] text-ink-muted">Nền tảng SaaS tự động hóa Shopee Video Affiliate</p>
          </div>
        </div>

        <div className="mt-6 flex items-start gap-3 rounded-xl border border-line bg-surface-subtle/60 p-4 text-[12.5px] text-ink-secondary">
          <Lock className="mt-0.5 h-4 w-4 shrink-0 text-brand" />
          <div>
            <div className="font-semibold text-ink">Yêu cầu đăng nhập tài khoản</div>
            <p className="mt-1 leading-relaxed text-ink-muted">
              Cổng đăng nhập, đăng ký email và xác nhận mã OTP 6 số đang ở chế độ khung sẵn sàng tích hợp
              OpenAPI V3.
            </p>
          </div>
        </div>
      </div>
    </div>
  )
}
