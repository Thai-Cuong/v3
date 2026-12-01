import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { resetApiClientState } from '@/api/client'
import { createQueryClient } from '@/api/queryClient'
import type { QuotaSnapshot, UserProfile } from '@/api/queries/auth'
import { AppShell } from '@/components/AppShell'
import AdminPage from '@/pages/AdminPage'
import { AuthProvider } from '@/shared/authContext'

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const OPENAPI_USER: UserProfile = {
  id: '22222222-2222-4222-8222-222222222222',
  email: 'seller@svs.local',
  name: 'Trần Bán Hàng',
  avatar_url: '',
  role: 'user',
  email_verified: true,
  is_suspended: false,
  plan_code: 'vip1',
  plan_expires_at: '2027-06-01T00:00:00Z',
  created_at: '2026-12-01T00:00:00Z',
}

const OPENAPI_ADMIN: UserProfile = {
  ...OPENAPI_USER,
  id: '99999999-9999-4999-8999-999999999999',
  email: 'admin@svs.local',
  name: 'Quản Trị Viên',
  role: 'admin',
  plan_code: 'vip3',
}

const OPENAPI_QUOTA_ACTIVE: QuotaSnapshot = {
  plan_code: 'vip1',
  effective_plan_code: 'vip1',
  plan_display_name: 'VIP 1',
  plan_expired: false,
  plan_expires_at: '2027-06-01T00:00:00Z',
  max_shopee_accounts: 2,
  daily_publish_per_account: 5,
  daily_api_units_limit: 200,
  max_tiktok_channels: 10,
  max_desktop_devices: 2,
  tiktok_requests_used: 24,
  shopee_requests_used: 56,
  shopee_signs_used: 12,
  total_api_units_used: 80,
  publish_total_used: 3,
  shopee_accounts_used: 1,
  tiktok_channels_used: 4,
  desktop_devices_used: 1,
  reset_at: '2026-12-03T00:00:00+07:00',
}

const OPENAPI_QUOTA_EXPIRED: QuotaSnapshot = {
  ...OPENAPI_QUOTA_ACTIVE,
  effective_plan_code: 'free',
  plan_display_name: 'Dùng thử',
  plan_expired: true,
  plan_expires_at: '2026-01-01T00:00:00Z',
  max_shopee_accounts: 1,
  daily_publish_per_account: 2,
  daily_api_units_limit: 30,
  max_tiktok_channels: 3,
  max_desktop_devices: 1,
  tiktok_requests_used: 11,
  shopee_requests_used: 14,
  total_api_units_used: 25,
}

describe('P1_T3b Auth, Quota Modal & AdminPage', () => {
  const originalFetch = globalThis.fetch

  beforeEach(() => {
    resetApiClientState()
    window.history.pushState({}, '', '/')
  })

  afterEach(() => {
    globalThis.fetch = originalFetch
    cleanup()
    vi.restoreAllMocks()
  })

  it('completes Register -> Verify OTP (error + resend + success) -> Login with 0 duplicate /auth/me calls', async () => {
    let meCalls = 0
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const body = init?.body ? JSON.parse(String(init.body)) : {}

      if (url === '/api/v3/auth/register') {
        return jsonResp({
          user_id: OPENAPI_USER.id,
          email: body.email,
          email_verified: false,
          plan_code: 'free',
          message: 'Đã gửi mã OTP 6 số về Email',
        })
      }
      if (url === '/api/v3/auth/verify-email') {
        if (body.code === '000000') {
          return jsonResp(
            {
              error: {
                code: 'OTP_INVALID',
                message: 'Mã OTP không đúng (còn 4 lần thử)',
                details: {},
                request_id: 'req_otp_bad',
              },
            },
            400
          )
        }
        return jsonResp({ ok: true, message: 'Xác nhận Email thành công' })
      }
      if (url === '/api/v3/auth/resend-verification') {
        return jsonResp({ ok: true, message: 'Đã gửi lại mã OTP mới' })
      }
      if (url === '/api/v3/auth/login') {
        return jsonResp({
          access_token: 'tok-login-ok',
          token_type: 'bearer',
          expires_in: 900,
          user: OPENAPI_USER,
          quota: OPENAPI_QUOTA_ACTIVE,
        })
      }
      if (url === '/api/v3/auth/me') {
        meCalls += 1
        return jsonResp({ user: OPENAPI_USER, quota: OPENAPI_QUOTA_ACTIVE })
      }
      return jsonResp({ ok: true })
    })
    globalThis.fetch = fetchMock as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider skipBootstrap>
          <AppShell />
        </AuthProvider>
      </QueryClientProvider>
    )

    // 1. Register
    fireEvent.click(screen.getByTestId('auth-mode-register'))
    fireEvent.change(screen.getByTestId('register-name'), { target: { value: 'Trần Bán Hàng' } })
    fireEvent.change(screen.getByTestId('register-email'), { target: { value: 'seller@svs.local' } })
    fireEvent.change(screen.getByTestId('register-password'), { target: { value: 'MatKhau123!' } })
    fireEvent.click(screen.getByTestId('register-submit'))

    // Switches automatically to verify mode with email prefilled
    const verifyEmailInput = await screen.findByTestId('verify-email')
    expect((verifyEmailInput as HTMLInputElement).value).toBe('seller@svs.local')

    // 2. Wrong OTP shows error banner
    fireEvent.change(screen.getByTestId('verify-code'), { target: { value: '000000' } })
    fireEvent.click(screen.getByTestId('verify-submit'))
    expect(await screen.findByTestId('auth-error-banner')).toHaveTextContent(/Mã OTP không đúng/i)

    // 3. Resend OTP
    fireEvent.click(screen.getByTestId('verify-resend'))
    expect(await screen.findByTestId('auth-success-banner')).toHaveTextContent(/Đã gửi lại mã OTP mới/i)

    // 4. Correct OTP switches to login mode
    fireEvent.change(screen.getByTestId('verify-code'), { target: { value: '654321' } })
    fireEvent.click(screen.getByTestId('verify-submit'))
    await screen.findByTestId('login-form')

    // 5. Login -> enters AppShell immediately without firing redundant GET /auth/me
    fireEvent.change(screen.getByTestId('login-email'), { target: { value: 'seller@svs.local' } })
    fireEvent.change(screen.getByTestId('login-password'), { target: { value: 'MatKhau123!' } })
    fireEvent.click(screen.getByTestId('login-submit'))

    await waitFor(() => {
      expect(screen.getByLabelText('Điều hướng chính')).toBeInTheDocument()
    })
    expect(meCalls).toBe(0)
  })

  it('handles EMAIL_NOT_VERIFIED quick switch, Forgot/Reset Password, and Change Password', async () => {
    const calledUrls: string[] = []
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      calledUrls.push(url)
      if (url === '/api/v3/auth/login') {
        return jsonResp(
          {
            error: {
              code: 'EMAIL_NOT_VERIFIED',
              message: 'Email chưa được xác nhận',
              details: {},
              request_id: 'req_unv',
            },
          },
          403
        )
      }
      if (url === '/api/v3/auth/forgot-password') {
        return jsonResp({ ok: true, message: 'Mã đặt lại đã được gửi' })
      }
      if (url === '/api/v3/auth/reset-password') {
        return jsonResp({ ok: true, message: 'Đặt lại mật khẩu thành công' })
      }
      if (url === '/api/v3/auth/change-password') {
        return jsonResp({ ok: true, message: 'Đổi mật khẩu thành công' })
      }
      return jsonResp({ ok: true })
    }) as typeof fetch

    const qc = createQueryClient()
    const { unmount } = render(
      <QueryClientProvider client={qc}>
        <AuthProvider skipBootstrap>
          <AppShell />
        </AuthProvider>
      </QueryClientProvider>
    )

    // Login fails with EMAIL_NOT_VERIFIED -> offers quick button to Verify Email
    fireEvent.change(screen.getByTestId('login-email'), { target: { value: 'unverified@svs.local' } })
    fireEvent.change(screen.getByTestId('login-password'), { target: { value: 'MatKhau123!' } })
    fireEvent.click(screen.getByTestId('login-submit'))

    const gotoVerifyBtn = await screen.findByTestId('goto-verify-from-error')
    fireEvent.click(gotoVerifyBtn)
    expect(screen.getByTestId('verify-form')).toBeInTheDocument()

    // Forgot + Reset Password flow
    fireEvent.click(screen.getByTestId('auth-mode-forgot'))
    fireEvent.change(screen.getByTestId('forgot-email'), { target: { value: 'seller@svs.local' } })
    fireEvent.click(screen.getByTestId('forgot-submit'))
    await screen.findByTestId('reset-form')

    fireEvent.change(screen.getByTestId('reset-code'), { target: { value: '112233' } })
    fireEvent.change(screen.getByTestId('reset-new-password'), { target: { value: 'NewPass999!' } })
    fireEvent.click(screen.getByTestId('reset-submit'))
    await screen.findByTestId('login-form')

    unmount()

    // Change Password modal from User Menu when logged in
    const qc2 = createQueryClient()
    render(
      <QueryClientProvider client={qc2}>
        <AuthProvider
          initialUser={OPENAPI_USER}
          initialQuota={OPENAPI_QUOTA_ACTIVE}
          initialRoute="dashboard"
          skipBootstrap
        >
          <AppShell />
        </AuthProvider>
      </QueryClientProvider>
    )

    fireEvent.click(screen.getByRole('button', { name: /Trần Bán Hàng/i }))
    fireEvent.click(screen.getByRole('menuitem', { name: /Đổi mật khẩu/i }))

    const cpModal = await screen.findByTestId('change-password-modal')
    fireEvent.change(within(cpModal).getByTestId('change-password-current'), {
      target: { value: 'OldPass123!' },
    })
    fireEvent.change(within(cpModal).getByTestId('change-password-new'), {
      target: { value: 'NewPass123!' },
    })
    fireEvent.change(within(cpModal).getByTestId('change-password-confirm'), {
      target: { value: 'NewPass123!' },
    })
    fireEvent.click(within(cpModal).getByTestId('change-password-submit'))

    await waitFor(() => {
      expect(calledUrls).toContain('/api/v3/auth/change-password')
    })
  })

  it('renders Quota Modal with 2 separate TikTok & Shopee bars, daily_publish_per_account, and plan_expired warning', async () => {
    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider
          initialUser={OPENAPI_USER}
          initialQuota={OPENAPI_QUOTA_EXPIRED}
          initialRoute="dashboard"
          skipBootstrap
        >
          <AppShell />
        </AuthProvider>
      </QueryClientProvider>
    )

    fireEvent.click(screen.getByTestId('topbar-quota-button'))
    const modal = await screen.findByTestId('quota-modal')

    expect(within(modal).getByTestId('quota-plan-expired-banner')).toHaveTextContent(/Gói VIP đã hết hạn/i)
    expect(within(modal).getByTestId('quota-tiktok-bar')).toBeInTheDocument()
    expect(within(modal).getByTestId('quota-shopee-bar')).toBeInTheDocument()
    expect(within(modal).getByTestId('quota-total-bar')).toBeInTheDocument()
    expect(within(modal).getByTestId('quota-tiktok-value')).toHaveTextContent('11')
    expect(within(modal).getByTestId('quota-shopee-value')).toHaveTextContent('14')
    expect(within(modal).getByTestId('quota-total-value')).toHaveTextContent('25 / 30')
    expect(within(modal).getByTestId('quota-limit-publish')).toHaveTextContent('2')
  })

  it('blocks AdminPage for normal user with 0 admin API requests', () => {
    const fetchSpy = vi.fn(async () => jsonResp({ ok: true }))
    globalThis.fetch = fetchSpy as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider
          initialUser={OPENAPI_USER}
          initialQuota={OPENAPI_QUOTA_ACTIVE}
          initialRoute="admin"
          skipBootstrap
        >
          <AdminPage />
        </AuthProvider>
      </QueryClientProvider>
    )

    expect(screen.getByTestId('admin-access-denied')).toBeInTheDocument()
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('loads all 4 AdminPage tabs and dispatches PATCH user plan, PATCH plan, and POST UID release', async () => {
    const calls: { method: string; url: string; body?: unknown }[] = []

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      const body = init?.body ? JSON.parse(String(init.body)) : undefined
      calls.push({ method, url, body })

      if (url.startsWith('/api/v3/admin/users') && method === 'GET') {
        return jsonResp({
          items: [
            {
              id: OPENAPI_USER.id,
              email: OPENAPI_USER.email,
              name: OPENAPI_USER.name,
              role: 'user',
              email_verified: true,
              is_suspended: false,
              plan_code: 'vip1',
              plan_display_name: 'VIP 1',
              plan_expires_at: null,
              created_at: '2026-12-01T00:00:00Z',
              shopee_accounts_count: 1,
              tiktok_requests_used: 15,
              shopee_requests_used: 25,
              shopee_signs_used: 8,
              publish_total_used: 2,
              daily_api_units_limit: 200,
            },
          ],
          total: 1,
          limit: 50,
          offset: 0,
          usage_date: '2026-12-02',
        })
      }
      if (url.includes('/plan') && method === 'PATCH') {
        return jsonResp({
          user: { ...OPENAPI_USER, plan_code: 'vip2', is_suspended: true },
          sessions_revoked: 2,
          ws_disconnected: true,
        })
      }
      if (url.startsWith('/api/v3/admin/usage') && method === 'GET') {
        return jsonResp({
          date_from: '2026-12-01',
          date_to: '2026-12-02',
          total_tiktok_requests: 15,
          total_shopee_requests: 25,
          total_shopee_signs: 8,
          total_publish_used: 2,
          items: [
            {
              usage_date: '2026-12-02',
              user_id: OPENAPI_USER.id,
              email: OPENAPI_USER.email,
              plan_code: 'vip1',
              tiktok_requests_used: 15,
              shopee_requests_used: 25,
              shopee_signs_used: 8,
              publish_total_used: 2,
              top_actions: [{ provider: 'shopee', action: 'check_live', is_signed: true, units: 8 }],
            },
          ],
        })
      }
      if (url === '/api/v3/admin/plans' && method === 'GET') {
        return jsonResp({
          items: [
            {
              code: 'vip1',
              display_name: 'VIP 1',
              max_shopee_accounts: 2,
              daily_publish_per_account: 5,
              daily_api_units_limit: 200,
              max_tiktok_channels: 10,
              max_desktop_devices: 2,
              price_vnd_monthly: 199000,
              is_active: true,
              created_at: '2026-12-01T00:00:00Z',
            },
          ],
        })
      }
      if (url === '/api/v3/admin/plans/vip1' && method === 'PATCH') {
        return jsonResp({
          code: 'vip1',
          display_name: 'VIP 1 Pro',
          max_shopee_accounts: 3,
          daily_publish_per_account: 5,
          daily_api_units_limit: 250,
          max_tiktok_channels: 10,
          max_desktop_devices: 2,
          price_vnd_monthly: 199000,
          is_active: true,
          created_at: '2026-12-01T00:00:00Z',
        })
      }
      if (url.startsWith('/api/v3/admin/shopee-uids') && method === 'GET') {
        return jsonResp({
          items: [
            {
              spc_u: '8003605475',
              owner_user_id: OPENAPI_USER.id,
              owner_email: OPENAPI_USER.email,
              last_owner_user_id: null,
              last_owner_email: null,
              device_profile_name: 's22u_01',
              hw_model: 'SM-S908E',
              bound_at: '2026-12-01T00:00:00Z',
              unbound_at: null,
              cooldown_until: null,
            },
          ],
          total: 1,
        })
      }
      if (url === '/api/v3/admin/shopee-uids/8003605475/release' && method === 'POST') {
        return jsonResp({
          spc_u: '8003605475',
          released_from_user_id: OPENAPI_USER.id,
          device_profile_name: 's22u_01',
          accounts_archived: 1,
          jobs_cancelled: 2,
          message: 'Đã mở khóa UID 8003605475',
        })
      }
      return jsonResp({ ok: true })
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider
          initialUser={OPENAPI_ADMIN}
          initialQuota={OPENAPI_QUOTA_ACTIVE}
          initialRoute="admin"
          skipBootstrap
        >
          <AdminPage />
        </AuthProvider>
      </QueryClientProvider>
    )

    // Tab 1: Users -> edit plan & save
    const editBtn = await screen.findByTestId(`admin-user-edit-${OPENAPI_USER.id}`)
    fireEvent.click(editBtn)
    fireEvent.change(screen.getByTestId('admin-user-plan-select'), { target: { value: 'vip2' } })
    fireEvent.click(screen.getByTestId('admin-user-save'))
    await waitFor(() => {
      expect(
        calls.some(
          (c) => c.method === 'PATCH' && c.url === `/api/v3/admin/users/${OPENAPI_USER.id}/plan`
        )
      ).toBe(true)
    })

    // Tab 2: Usage
    fireEvent.click(screen.getByTestId('admin-tab-usage'))
    await waitFor(() => {
      expect(screen.getByText(/shopee:check_live/i)).toBeInTheDocument()
    })

    // Tab 3: Plans -> edit vip1 & save
    fireEvent.click(screen.getByTestId('admin-tab-plans'))
    const editPlanBtn = await screen.findByTestId('admin-plan-edit-vip1')
    fireEvent.click(editPlanBtn)
    fireEvent.change(screen.getByTestId('admin-plan-daily-api'), { target: { value: '250' } })
    fireEvent.click(screen.getByTestId('admin-plan-save'))
    await waitFor(() => {
      expect(
        calls.some((c) => c.method === 'PATCH' && c.url === '/api/v3/admin/plans/vip1')
      ).toBe(true)
    })

    // Tab 4: UID Shopee -> release
    fireEvent.click(screen.getByTestId('admin-tab-uids'))
    const releaseBtn = await screen.findByTestId('admin-uid-release-8003605475')
    fireEvent.click(releaseBtn)
    const confirmDialog = await screen.findByRole('dialog')
    fireEvent.click(within(confirmDialog).getByRole('button', { name: 'Xác nhận mở khóa' }))
    await waitFor(() => {
      expect(
        calls.some(
          (c) => c.method === 'POST' && c.url === '/api/v3/admin/shopee-uids/8003605475/release'
        )
      ).toBe(true)
    })
  })
})
