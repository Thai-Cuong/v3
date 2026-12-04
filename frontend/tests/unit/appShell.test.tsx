import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, describe, expect, it } from 'vitest'
import { createQueryClient } from '@/shared/api/queryClient'
import { AuthProvider } from '@/apps/customer/shell/CustomerProviders'
import { AppShell } from '@/apps/customer/shell/CustomerShell'
import type { AuthUser, QuotaStatus } from '@/shared/types'

const EXPECTED_9_LABELS = [
  'Tổng quan',
  'Tài khoản Shopee',
  'Kênh TikTok',
  'Thư viện video',
  'Ghép sản phẩm',
  'Mix video',
  'Lịch đăng',
  'Nhật ký',
  'Cài đặt',
]

const SAMPLE_QUOTA: QuotaStatus = {
  effective_plan: {
    code: 'vip1',
    display_name: 'VIP 1',
    max_shopee_accounts: 2,
    daily_publish_per_account: 5,
    daily_api_units_limit: 200,
    max_tiktok_channels: 10,
    max_desktop_devices: 2,
  },
  plan_expired: false,
  plan_expires_at: null,
  tiktok_requests_used: 12,
  shopee_requests_used: 18,
  total_api_units_used: 30,
  daily_api_units_limit: 200,
}

function renderShell() {
  const user: AuthUser = {
    id: 'u_customer',
    email: 'customer@example.com',
    name: 'Người Dùng Thường',
    plan_code: 'vip1',
  }
  const qc = createQueryClient()
  return render(
    <QueryClientProvider client={qc}>
      <AuthProvider initialUser={user} initialQuota={SAMPLE_QUOTA} initialRoute="dashboard" skipBootstrap>
        <AppShell />
      </AuthProvider>
    </QueryClientProvider>
  )
}

describe('AppShell & Sidebar', () => {
  afterEach(() => {
    cleanup()
    window.history.pushState({}, '', '/')
  })

  it('renders all 9 Vietnamese V2 Next labels and never exposes Quản trị in Customer AppShell', () => {
    renderShell()
    const sidebar = screen.getByLabelText('Điều hướng chính')

    for (const label of EXPECTED_9_LABELS) {
      expect(within(sidebar).getByRole('button', { name: label })).toBeInTheDocument()
    }
    expect(within(sidebar).queryByRole('button', { name: 'Quản trị' })).not.toBeInTheDocument()
  })

  it('navigates cleanly between customer routes in AppShell', async () => {
    renderShell()
    const sidebar = screen.getByLabelText('Điều hướng chính')
    fireEvent.click(within(sidebar).getByRole('button', { name: 'Cài đặt' }))
    expect(window.location.pathname).toBe('/settings')
    expect(await screen.findByRole('heading', { level: 1, name: /Cài đặt/i })).toBeInTheDocument()
  })

  it('shows Gói & Lượt dùng, Đổi mật khẩu, and Đăng xuất in the user menu', () => {
    renderShell()
    fireEvent.click(screen.getByRole('button', { name: /Người Dùng Thường/i }))

    const menu = screen.getByRole('menu')
    expect(within(menu).getByRole('menuitem', { name: /Gói dịch vụ/i })).toBeInTheDocument()
    expect(within(menu).getByRole('menuitem', { name: /Đổi mật khẩu/i })).toBeInTheDocument()
    expect(within(menu).getByRole('menuitem', { name: /Đăng xuất/i })).toBeInTheDocument()
  })
})
