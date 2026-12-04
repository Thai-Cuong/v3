import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { resetApiClientState } from '@/shared/api/httpClient'
import { createQueryClient } from '@/shared/api/queryClient'
import type { QuotaSnapshot, UserProfile } from '@/api/queries/auth'
import { AdminAuthProvider } from '@/apps/admin/AdminAuthProvider'
import { AdminShell } from '@/apps/admin/AdminShell'
import { setAdminAccessToken } from '@/apps/admin/api/adminHttpClient'
import type { AdminProfile } from '@/apps/admin/api/adminQueries'
import { AppShell } from '@/apps/customer/shell/CustomerShell'
import { AuthProvider } from '@/apps/customer/shell/CustomerProviders'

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
  email_verified: true,
  is_suspended: false,
  suspended_reason: '',
  plan_code: 'vip1',
  plan_expires_at: '2027-06-01T00:00:00Z',
  created_at: '2026-12-01T00:00:00Z',
}

const OPENAPI_ADMIN: AdminProfile = {
  id: '99999999-9999-4999-8999-999999999999',
  email: 'admin@svs.local',
  full_name: 'Quản Trị Viên',
  role: 'super_admin',
  is_active: true,
  last_login_at: null,
  created_at: '2026-12-01T00:00:00Z',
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
  total_api_units_used: 56,
  max_new_channels_per_day: 10,
  tiktok_crawl_cooldown_sec: 180,
  tiktok_crawls_per_hour: 20,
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

    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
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

      // Switches automatically to verify mode with email prefilled & 60s countdown active
      const verifyEmailInput = await screen.findByTestId('verify-email')
      expect((verifyEmailInput as HTMLInputElement).value).toBe('seller@svs.local')
      expect(screen.getByTestId('verify-resend-countdown')).toHaveTextContent('60s')
      expect(screen.queryByTestId('verify-resend')).not.toBeInTheDocument()

      // 2. Wrong OTP shows error banner
      fireEvent.change(screen.getByTestId('verify-code'), { target: { value: '000000' } })
      fireEvent.click(screen.getByTestId('verify-submit'))
      expect(await screen.findByTestId('auth-error-banner')).toHaveTextContent(/Mã OTP không đúng/i)

      // 3. After 60s countdown expires, resend button appears
      act(() => {
        vi.advanceTimersByTime(60_000)
      })
      fireEvent.click(screen.getByTestId('verify-resend'))
      expect(await screen.findByTestId('auth-success-banner')).toHaveTextContent(/Đã gửi lại mã OTP mới/i)
      expect(screen.getByTestId('verify-resend-countdown')).toHaveTextContent('60s')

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
    } finally {
      vi.useRealTimers()
    }
  })

  it('handles EMAIL_NOT_VERIFIED quick switch, Forgot/Reset Password, and Change Password', async () => {
    const calledUrls: string[] = []
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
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
        const body = JSON.parse(String(init?.body || '{}')) as { email?: string }
        if (body.email === 'missing@svs.local') {
          return jsonResp(
            {
              error: {
                code: 'NOT_FOUND',
                message: 'Email này chưa được đăng ký trong hệ thống.',
                request_id: 'req_forgot_404',
              },
            },
            404
          )
        }
        return jsonResp({ ok: true, message: 'Đã gửi mã xác nhận đến email của bạn.' })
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

    // Return to login, then open Forgot + Reset Password flow with 404 check & 60s countdown
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      fireEvent.click(screen.getByTestId('auth-back-login'))
      fireEvent.click(screen.getByTestId('auth-mode-forgot'))
      expect(screen.queryByTestId('forgot-have-code')).not.toBeInTheDocument()

      // Code, new password, and submit stay locked before sending code
      expect(screen.getByTestId('reset-code')).toBeDisabled()
      expect(screen.getByTestId('reset-new-password')).toBeDisabled()
      expect(screen.getByTestId('reset-submit')).toBeDisabled()

      // Non-existent email stays locked and shows clear error
      fireEvent.change(screen.getByTestId('forgot-email'), { target: { value: 'missing@svs.local' } })
      fireEvent.click(screen.getByTestId('forgot-submit'))
      expect(await screen.findByTestId('auth-error-banner')).toHaveTextContent('chưa được đăng ký')
      expect(screen.getByTestId('forgot-form')).toBeInTheDocument()
      expect(screen.queryByTestId('reset-form')).not.toBeInTheDocument()
      expect(screen.getByTestId('reset-code')).toBeDisabled()

      // Valid email unlocks code/password fields, locks email input & starts 60s inline resend countdown
      fireEvent.change(screen.getByTestId('forgot-email'), { target: { value: 'seller@svs.local' } })
      fireEvent.click(screen.getByTestId('forgot-submit'))
      await screen.findByTestId('reset-form')
      expect(screen.getByTestId('forgot-email')).toBeDisabled()
      expect(screen.getByTestId('reset-code')).toBeEnabled()
      expect(screen.getByTestId('reset-new-password')).toBeEnabled()
      expect(screen.getByTestId('reset-submit')).toBeEnabled()
      expect(screen.getByTestId('forgot-resend-countdown')).toHaveTextContent('60s')
      expect(screen.queryByTestId('forgot-resend')).not.toBeInTheDocument()

      // After 60s, resend button appears and triggers resend directly at step 2
      act(() => {
        vi.advanceTimersByTime(60_000)
      })
      fireEvent.click(screen.getByTestId('forgot-resend'))
      expect(await screen.findByTestId('forgot-resend-countdown')).toHaveTextContent('60s')

      fireEvent.change(screen.getByTestId('reset-code'), { target: { value: '112233' } })
      fireEvent.change(screen.getByTestId('reset-new-password'), { target: { value: 'NewPass999!' } })
      fireEvent.click(screen.getByTestId('reset-submit'))
      await screen.findByTestId('login-form')
    } finally {
      vi.useRealTimers()
    }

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

    fireEvent.click(screen.getByRole('button', { name: /Trần Bán Hàng/i }))
    fireEvent.click(screen.getByRole('menuitem', { name: /Gói dịch vụ/i }))
    const modal = await screen.findByTestId('quota-modal')

    expect(within(modal).getByTestId('quota-plan-expired-banner')).toHaveTextContent(/Gói VIP đã hết hạn/i)
    expect(within(modal).getByTestId('quota-tiktok-bar')).toBeInTheDocument()
    expect(within(modal).getByTestId('quota-shopee-bar')).toBeInTheDocument()
    expect(within(modal).getByTestId('quota-total-bar')).toBeInTheDocument()
    expect(within(modal).getByTestId('quota-tiktok-value')).toHaveTextContent('11')
    expect(within(modal).getByTestId('quota-shopee-value')).toHaveTextContent('14')
    expect(within(modal).getByTestId('quota-total-value')).toHaveTextContent('14 / 30')
    expect(within(modal).getByTestId('quota-limit-publish')).toHaveTextContent('2')
  })

  it('isolates Customer AppShell with 0 admin buttons and 0 admin API requests', () => {
    const fetchSpy = vi.fn(async (_input?: RequestInfo | URL) => jsonResp({ ok: true }))
    globalThis.fetch = fetchSpy as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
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

    expect(screen.queryByRole('button', { name: 'Quản trị' })).toBeNull()
    const calledUrls = fetchSpy.mock.calls.map(([input]) => String(input ?? ''))
    expect(calledUrls.filter((u) => u.includes('/api/v3/admin'))).toEqual([])
  })

  it('loads isolated AdminShell pages and dispatches PATCH user plan, PATCH plan, and POST UID release', async () => {
    const calls: { method: string; url: string; body?: unknown }[] = []
    setAdminAccessToken('unit-admin-jwt')

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      const body = init?.body ? JSON.parse(String(init.body)) : undefined
      calls.push({ method, url, body })

      if (url === '/api/v3/admin/system/health' && method === 'GET') {
        return jsonResp({
          status: 'ok',
          postgres_ok: true,
          redis_queue_ok: true,
          redis_cache_ok: true,
          signer_pool_ok: true,
          active_admins: 1,
          total_customers: 1,
          online_desktops: 0,
        })
      }
      if (url === `/api/v3/admin/users/${OPENAPI_USER.id}/workspace` && method === 'GET') {
        return jsonResp({
          user: {
            id: OPENAPI_USER.id,
            email: OPENAPI_USER.email,
            name: OPENAPI_USER.name,
            email_verified: true,
            plan_code: 'vip1',
            plan_display_name: 'VIP 1',
            plan_expires_at: null,
            is_suspended: false,
            suspended_reason: '',
            created_at: '2026-12-01T00:00:00Z',
          },
          summary: {
            orders_30d: 12,
            clicks_30d: 450,
            gmv_30d: 8500000,
            est_commission_30d: 420000,
            net_commission_30d: 390000,
            shopee_accounts_count: 1,
            tiktok_channels_count: 1,
            total_videos_count: 25,
          },
          shopee_accounts: [
            {
              id: 'acc-ws-1',
              name: 'Shop VIP Gia Dụng',
              username: 'shopvip_gd',
              nickname: 'Shop VIP',
              spc_u: '8003605475',
              shop_id: '112233',
              affiliate_id: '998877',
              cookie_status: 'LIVE',
              can_post_video: true,
              can_attach_cart: true,
              can_live: true,
              affiliate_frozen_reason: '',
              payment_status: 'APPROVED',
              tax_status: 'APPROVED',
              egress_mode: 'pc_tunnel',
              device_model: 'SM-S908E',
              daily_quota: 5,
              published_today: 2,
              orders_30d: 12,
              clicks_30d: 450,
              gmv_30d: 8500000,
              est_commission_30d: 420000,
              net_commission_30d: 390000,
              channel_video_count: 8,
              channel_total_views: 18500,
              channel_total_likes: 640,
              unread_notifications: 0,
              last_synced_at: '2026-12-02T01:00:00Z',
              recent_videos: [
                {
                  post_id: 'post_101',
                  video_id: 'vid_101',
                  caption: 'Review nồi chiên không dầu',
                  cover_url: '',
                  video_url: '',
                  products_count: 1,
                  views: 3200,
                  likes: 120,
                  comments: 8,
                  shares: 3,
                  posted_at: '2026-12-02T00:30:00Z',
                },
              ],
            },
          ],
          tiktok_channels: [
            {
              id: 'ch-ws-1',
              handle: 'reviewgiadung',
              display_name: 'Review Gia Dụng',
              follower_count: 52000,
              video_count_saved: 25,
              downloaded_video_count: 10,
              mixed_video_count: 6,
              crawl_status: 'COMPLETED',
              crawl_error: '',
              last_crawled_at: '2026-12-02T01:00:00Z',
            },
          ],
          desktop_devices: [],
        })
      }
      if (url.startsWith('/api/v3/admin/shopee-accounts') && method === 'GET') {
        return jsonResp({
          items: [
            {
              id: 'acc-ws-1',
              owner_user_id: OPENAPI_USER.id,
              owner_email: OPENAPI_USER.email,
              owner_name: OPENAPI_USER.name,
              owner_plan_code: 'vip1',
              name: 'Shop VIP Gia Dụng',
              username: 'shopvip_gd',
              nickname: 'Shop VIP',
              spc_u: '8003605475',
              shop_id: '112233',
              affiliate_id: '998877',
              cookie_status: 'LIVE',
              can_post_video: true,
              can_attach_cart: true,
              can_live: true,
              egress_mode: 'pc_tunnel',
              device_model: 'SM-S908E',
              channel_video_count: 8,
              channel_total_views: 18500,
              channel_total_likes: 640,
              orders_30d: 12,
              clicks_30d: 450,
              gmv_30d: 8500000,
              est_commission_30d: 420000,
              net_commission_30d: 390000,
              last_synced_at: '2026-12-02T01:00:00Z',
              updated_at: '2026-12-02T01:00:00Z',
            },
          ],
          total: 1,
          limit: 50,
          offset: 0,
        })
      }
      if (url.startsWith('/api/v3/admin/users') && method === 'GET') {
        return jsonResp({
          items: [
            {
              id: OPENAPI_USER.id,
              email: OPENAPI_USER.email,
              name: OPENAPI_USER.name,
              email_verified: true,
              is_suspended: false,
              suspended_reason: '',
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
              duration_days: 30,
              users_count: 1,
              created_at: '2026-12-01T00:00:00Z',
            },
            {
              code: 'vip2',
              display_name: 'VIP 2',
              max_shopee_accounts: 5,
              daily_publish_per_account: 20,
              daily_api_units_limit: 1000,
              max_tiktok_channels: 30,
              max_desktop_devices: 3,
              price_vnd_monthly: 399000,
              is_active: true,
              duration_days: 30,
              users_count: 0,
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
          duration_days: 30,
          users_count: 1,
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
      if (url.startsWith('/api/v3/admin/shopee-uids/8003605475/release') && method === 'POST') {
        return jsonResp({
          spc_u: '8003605475',
          released_from_user_id: OPENAPI_USER.id,
          device_profile_name: 's22u_01',
          accounts_archived: 1,
          jobs_cancelled: 2,
          message: 'Đã mở khóa UID 8003605475',
        })
      }
      return jsonResp({ ok: true, items: [], total: 0 })
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AdminAuthProvider initialAdmin={OPENAPI_ADMIN} initialRoute="users" skipBootstrap>
          <AdminShell />
        </AdminAuthProvider>
      </QueryClientProvider>
    )

    // 1. Users -> edit plan & save + inspect Customer Workspace Drawer
    const editBtn = await screen.findByTestId(`admin-edit-user-${OPENAPI_USER.id}`)
    fireEvent.click(editBtn)
    const editDialog = await screen.findByRole('dialog')
    fireEvent.change(within(editDialog).getByRole('combobox'), { target: { value: 'vip2' } })
    fireEvent.click(within(editDialog).getByTestId('admin-edit-user-save'))
    await waitFor(() => {
      expect(
        calls.some(
          (c) => c.method === 'PATCH' && c.url === `/api/v3/admin/users/${OPENAPI_USER.id}/plan`
        )
      ).toBe(true)
    })

    fireEvent.click(screen.getByTestId(`admin-inspect-workspace-${OPENAPI_USER.id}`))
    const wsDrawer = await screen.findByTestId('admin-workspace-drawer')
    expect(await within(wsDrawer).findByText('Shop VIP Gia Dụng')).toBeInTheDocument()
    expect(within(wsDrawer).getByText('Review nồi chiên không dầu')).toBeInTheDocument()
    expect(within(wsDrawer).getByText('@reviewgiadung')).toBeInTheDocument()
    fireEvent.keyDown(window, { key: 'Escape' })

    // 2. Global Shopee Accounts
    fireEvent.click(screen.getByTestId('admin-nav-shopee-accounts'))
    expect(await screen.findByText('Shop VIP Gia Dụng')).toBeInTheDocument()

    // 3. Usage (clean Vietnamese columns, zero raw technical strings)
    fireEvent.click(screen.getByTestId('admin-nav-usage'))
    await waitFor(() => {
      expect(screen.getByText(OPENAPI_USER.email)).toBeInTheDocument()
    })
    expect(screen.getByText(/check live \(8\)/i)).toBeInTheDocument()
    expect(screen.queryByText(/shopee:check_live/i)).toBeNull()

    // 4. Plans -> edit vip1 daily_api=250 & save
    fireEvent.click(screen.getByTestId('admin-nav-plans'))
    fireEvent.click(await screen.findByTestId('admin-edit-plan-vip1'))
    const planModal = await screen.findByTestId('admin-plan-modal')
    fireEvent.change(within(planModal).getByTestId('admin-plan-daily-api'), { target: { value: '250' } })
    fireEvent.click(within(planModal).getByTestId('admin-plan-save'))
    await waitFor(() => {
      expect(
        calls.some(
          (c) =>
            c.method === 'PATCH' &&
            c.url === '/api/v3/admin/plans/vip1' &&
            (c.body as Record<string, unknown>)?.daily_api_units_limit === 250
        )
      ).toBe(true)
    })

    // 5. UID Shopee -> release
    fireEvent.click(screen.getByTestId('admin-nav-uids'))
    fireEvent.click(await screen.findByTestId('admin-release-uid-8003605475'))
    const confirmDialog = await screen.findByRole('dialog')
    fireEvent.click(within(confirmDialog).getByRole('button', { name: 'Mở khóa UID' }))
    await waitFor(() => {
      expect(
        calls.some(
          (c) =>
            c.method === 'POST' && c.url.startsWith('/api/v3/admin/shopee-uids/8003605475/release')
        )
      ).toBe(true)
    })
    setAdminAccessToken('')
  })
})
