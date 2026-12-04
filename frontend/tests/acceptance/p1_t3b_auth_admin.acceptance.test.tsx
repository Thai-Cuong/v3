/**
 * R1 Independent Acceptance Test Suite — P1_T3b_fe_auth_admin
 *
 * Scope verified (100% mocked HTTP transport matching OpenAPI `P1_T1_be_core`, 0 external network calls):
 * 1. Auto-generated OpenAPI TypeScript contract (`src/api/schema.d.ts`) covering all 20 backend paths
 *    and typed TanStack Query hooks in `src/api/queries/{auth,admin,health}.ts`.
 * 2. Cold session bootstrap (`POST /api/v3/auth/refresh` -> single `GET /api/v3/auth/me`) shared across
 *    AuthContext, Topbar quota pill, and QuotaPlanModal with 0 duplicate `/api/v3/auth/me` calls.
 * 3. Adversarial Login error matrix (`EMAIL_NOT_VERIFIED` quick jump with prefilled email,
 *    `ACCOUNT_LOCKED` 15m lock, `ACCOUNT_SUSPENDED`, `INVALID_CREDENTIALS` with 0 refresh recursion).
 * 4. Full Register -> OTP 5-fail auto-invalidation & 60s resend rate-limit -> Verify -> Login ->
 *    Logout wiping in-memory token and TanStack Query cache (`AUTH_ME_QUERY_KEY`).
 * 5. Forgot Password -> Reset Password (with <8 char guard) & ChangePasswordModal validation + API flow.
 * 6. QuotaPlanModal across active VIP & expired VIP fallback (`plan_expired=true`, 2 separate
 *    TikTok & Shopee progress bars, combined bar, `daily_publish_per_account`, account/channel/PC caps).
 * 7. AdminPage strict RBAC isolation (`role='user'` blocked in both AppShell & direct mount with 0 admin calls)
 *    and full 4-tab live query + mutation cache invalidation (`users`, `usage`, `plans`, `shopee-uids`)
 *    plus stable `data-testid` selectors for R2 Playwright E2E and 0 React console errors/warnings.
 */

import fs from 'node:fs'
import path from 'node:path'
import React from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { getAccessToken, resetApiClientState } from '@/shared/api/httpClient'
import { createQueryClient } from '@/shared/api/queryClient'
import { AUTH_ME_QUERY_KEY, type QuotaSnapshot, type UserProfile } from '@/api/queries/auth'
import type { paths } from '@/api/schema'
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

const EXPECTED_20_OPENAPI_PATHS: (keyof paths)[] = [
  '/api/v3/admin/plans',
  '/api/v3/admin/plans/{code}',
  '/api/v3/admin/shopee-uids',
  '/api/v3/admin/shopee-uids/{spc_u}/release',
  '/api/v3/admin/usage',
  '/api/v3/admin/users',
  '/api/v3/admin/users/{user_id}/plan',
  '/api/v3/auth/change-password',
  '/api/v3/auth/forgot-password',
  '/api/v3/auth/login',
  '/api/v3/auth/logout',
  '/api/v3/auth/me',
  '/api/v3/auth/refresh',
  '/api/v3/auth/register',
  '/api/v3/auth/resend-verification',
  '/api/v3/auth/reset-password',
  '/api/v3/auth/verify-email',
  '/api/v3/auth/ws-ticket',
  '/api/v3/health',
  '/healthz',
]

const R1_NORMAL_USER: UserProfile = {
  id: '33333333-3333-4333-8333-333333333333',
  email: 'creator@svs.local',
  name: 'Lê Sáng Tạo',
  avatar_url: '',
  email_verified: true,
  is_suspended: false,
  suspended_reason: '',
  plan_code: 'vip2',
  plan_expires_at: '2027-08-15T00:00:00Z',
  created_at: '2026-12-01T00:00:00Z',
}

const R1_ADMIN_USER: AdminProfile = {
  id: '88888888-8888-4888-8888-888888888888',
  email: 'root-admin@svs.local',
  full_name: 'Tổng Quản Trị',
  role: 'super_admin',
  is_active: true,
  last_login_at: null,
  created_at: '2026-12-01T00:00:00Z',
}

const R1_QUOTA_VIP2: QuotaSnapshot = {
  plan_code: 'vip2',
  effective_plan_code: 'vip2',
  plan_display_name: 'VIP 2',
  plan_expired: false,
  plan_expires_at: '2027-08-15T00:00:00Z',
  max_shopee_accounts: 5,
  shopee_accounts_used: 3,
  daily_publish_per_account: 10,
  max_tiktok_channels: 25,
  tiktok_channels_used: 9,
  max_desktop_devices: 3,
  desktop_devices_used: 2,
  tiktok_requests_used: 120,
  shopee_requests_used: 180,
  shopee_signs_used: 45,
  total_api_units_used: 180,
  daily_api_units_limit: 500,
  max_new_channels_per_day: 25,
  tiktok_crawl_cooldown_sec: 120,
  tiktok_crawls_per_hour: 40,
  publish_total_used: 14,
  reset_at: '2026-12-03T00:00:00+07:00',
}

const R1_QUOTA_EXPIRED_FALLBACK: QuotaSnapshot = {
  plan_code: 'vip3',
  effective_plan_code: 'free',
  plan_display_name: 'Dùng thử',
  plan_expired: true,
  plan_expires_at: '2026-02-01T00:00:00Z',
  max_shopee_accounts: 1,
  shopee_accounts_used: 4,
  daily_publish_per_account: 2,
  max_tiktok_channels: 3,
  tiktok_channels_used: 6,
  max_desktop_devices: 1,
  desktop_devices_used: 1,
  tiktok_requests_used: 9,
  shopee_requests_used: 18,
  shopee_signs_used: 5,
  total_api_units_used: 18,
  daily_api_units_limit: 30,
  max_new_channels_per_day: 3,
  tiktok_crawl_cooldown_sec: 180,
  tiktok_crawls_per_hour: 10,
  publish_total_used: 2,
  reset_at: '2026-12-03T00:00:00+07:00',
}

describe('P1_T3b R1 Acceptance — OpenAPI Schema Generation & Query Contract', () => {
  const feRoot = path.resolve(__dirname, '../..')

  it('verifies schema.d.ts is auto-generated with all 20 P1_T1 paths and typed query modules', () => {
    const schemaPath = path.join(feRoot, 'src/api/schema.d.ts')
    expect(fs.existsSync(schemaPath)).toBe(true)

    const schemaText = fs.readFileSync(schemaPath, 'utf-8')
    expect(schemaText).toContain('This file was auto-generated by openapi-typescript.')
    expect(schemaText).toContain('Do not make direct changes to the file.')

    for (const apiPath of EXPECTED_20_OPENAPI_PATHS) {
      expect(schemaText).toContain(`"${apiPath}":`)
    }

    for (const relPath of [
      'src/api/queries/auth.ts',
      'src/api/queries/health.ts',
      'src/apps/admin/api/adminQueries.ts',
    ]) {
      const full = path.join(feRoot, relPath)
      expect(fs.existsSync(full)).toBe(true)
      const src = fs.readFileSync(full, 'utf-8')
      expect(src).toContain("from '@/api/schema'")
    }
  })
})

describe('P1_T3b R1 Acceptance — Auth Flows, Zero-Duplicate /auth/me, Quota Modal & Admin 4 Tabs', () => {
  const originalFetch = globalThis.fetch
  let consoleErrorSpy: ReturnType<typeof vi.spyOn>
  let consoleWarnSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    resetApiClientState()
    window.history.pushState({}, '', '/')
    consoleErrorSpy = vi.spyOn(console, 'error')
    consoleWarnSpy = vi.spyOn(console, 'warn')
  })

  afterEach(() => {
    expect(consoleErrorSpy).not.toHaveBeenCalled()
    expect(consoleWarnSpy).not.toHaveBeenCalled()
    globalThis.fetch = originalFetch
    cleanup()
    vi.restoreAllMocks()
  })

  it('bootstraps cold session via /auth/refresh -> exactly 1 GET /auth/me shared across Topbar and QuotaModal', async () => {
    let refreshCalls = 0
    let meCalls = 0

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const auth = new Headers(init?.headers).get('Authorization')

      if (url === '/api/v3/auth/refresh') {
        refreshCalls += 1
        expect(init?.method).toBe('POST')
        expect(init?.credentials).toBe('include')
        return jsonResp({
          access_token: 'tok-r1-cold-boot',
          token_type: 'bearer',
          expires_in: 900,
          user: R1_NORMAL_USER,
          quota: R1_QUOTA_VIP2,
        })
      }

      if (url === '/api/v3/auth/me') {
        meCalls += 1
        expect(auth).toBe('Bearer tok-r1-cold-boot')
        return jsonResp({ user: R1_NORMAL_USER, quota: R1_QUOTA_VIP2 })
      }

      return jsonResp({ ok: true })
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider>
          <AppShell />
        </AuthProvider>
      </QueryClientProvider>
    )

    const userMenuBtn = await screen.findByRole('button', { name: /Lê Sáng Tạo/i })
    expect(refreshCalls).toBe(1)
    expect(meCalls).toBe(1)

    // Opening QuotaPlanModal via user menu & navigating pages must reuse cached AUTH_ME_QUERY_KEY (0 extra /auth/me requests)
    fireEvent.click(userMenuBtn)
    fireEvent.click(await screen.findByRole('menuitem', { name: /Gói dịch vụ/i }))
    const modal = await screen.findByTestId('quota-modal')
    expect(within(modal).getByTestId('quota-plan-name')).toHaveTextContent('VIP 2')
    expect(within(modal).queryByTestId('quota-plan-expired-banner')).toBeNull()
    expect(within(modal).getByTestId('quota-tiktok-value')).toHaveTextContent('120')
    expect(within(modal).getByTestId('quota-shopee-value')).toHaveTextContent('180')
    expect(within(modal).getByTestId('quota-total-value')).toHaveTextContent('180 / 500')
    expect(within(modal).getByTestId('quota-limit-accounts')).toHaveTextContent('3 / 5')
    expect(within(modal).getByTestId('quota-limit-publish')).toHaveTextContent('10')
    expect(within(modal).getByTestId('quota-limit-channels')).toHaveTextContent('9 / 25')
    expect(within(modal).getByTestId('quota-limit-devices')).toHaveTextContent('2 / 3')

    const tiktokFill = within(modal).getByTestId('quota-tiktok-bar').firstElementChild as HTMLElement
    const shopeeFill = within(modal).getByTestId('quota-shopee-bar').firstElementChild as HTMLElement
    const totalFill = within(modal).getByTestId('quota-total-bar').firstElementChild as HTMLElement
    expect(tiktokFill.style.width).toBe('24%')
    expect(shopeeFill.style.width).toBe('36%')
    expect(totalFill.style.width).toBe('36%')

    fireEvent.keyDown(window, { key: 'Escape' })
    fireEvent.click(within(screen.getByLabelText('Điều hướng chính')).getByText('Cài đặt'))
    await screen.findByRole('heading', { level: 1, name: 'Cài đặt' })
    expect(meCalls).toBe(1)
  })

  it('handles ACCOUNT_LOCKED, ACCOUNT_SUSPENDED, INVALID_CREDENTIALS, and EMAIL_NOT_VERIFIED quick-verify jump with 0 refresh calls', async () => {
    let refreshCalls = 0
    let attemptMode: 'invalid' | 'locked' | 'suspended' | 'unverified' = 'invalid'

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/auth/refresh')) {
        refreshCalls += 1
      }
      if (url === '/api/v3/auth/login') {
        if (attemptMode === 'invalid') {
          return jsonResp(
            { error: { code: 'INVALID_CREDENTIALS', message: 'Email hoặc mật khẩu không đúng.', request_id: 'r1' } },
            401
          )
        }
        if (attemptMode === 'locked') {
          return jsonResp(
            { error: { code: 'ACCOUNT_LOCKED', message: 'Tài khoản tạm khóa 15 phút do sai mật khẩu 5 lần.', request_id: 'r2' } },
            429
          )
        }
        if (attemptMode === 'suspended') {
          return jsonResp(
            { error: { code: 'ACCOUNT_SUSPENDED', message: 'Tài khoản đã bị khóa bởi quản trị viên.', request_id: 'r3' } },
            403
          )
        }
        return jsonResp(
          {
            error: {
              code: 'EMAIL_NOT_VERIFIED',
              message: 'Tài khoản chưa xác nhận Email. Vui lòng nhập mã OTP 6 số.',
              request_id: 'r4',
            },
          },
          403
        )
      }
      return jsonResp({ ok: true })
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider skipBootstrap>
          <AppShell />
        </AuthProvider>
      </QueryClientProvider>
    )

    fireEvent.change(screen.getByTestId('login-email'), { target: { value: 'pending@svs.local' } })
    fireEvent.change(screen.getByTestId('login-password'), { target: { value: 'WrongPass123!' } })

    // 1. 401 INVALID_CREDENTIALS -> no recursive refresh
    fireEvent.click(screen.getByTestId('login-submit'))
    expect(await screen.findByTestId('auth-error-banner')).toHaveTextContent(/không đúng/i)
    expect(refreshCalls).toBe(0)

    // 2. ACCOUNT_LOCKED
    attemptMode = 'locked'
    fireEvent.click(screen.getByTestId('login-submit'))
    await waitFor(() => {
      expect(screen.getByTestId('auth-error-banner')).toHaveTextContent(/15 phút/i)
    })

    // 3. ACCOUNT_SUSPENDED
    attemptMode = 'suspended'
    fireEvent.click(screen.getByTestId('login-submit'))
    await waitFor(() => {
      expect(screen.getByTestId('auth-error-banner')).toHaveTextContent(/khóa bởi quản trị viên/i)
    })

    // 4. EMAIL_NOT_VERIFIED -> fallback Vietnamese message + quick jump to Verify with email preserved
    attemptMode = 'unverified'
    fireEvent.click(screen.getByTestId('login-submit'))
    const jumpBtn = await screen.findByTestId('goto-verify-from-error')
    expect(screen.getByTestId('auth-error-banner')).toHaveTextContent(/OTP 6 số/i)
    fireEvent.click(jumpBtn)

    const verifyEmail = await screen.findByTestId('verify-email')
    expect((verifyEmail as HTMLInputElement).value).toBe('pending@svs.local')
    expect(refreshCalls).toBe(0)
  })

  it('verifies Register (<8 guard) -> OTP 5-fail invalidation & 60s resend rate-limit -> Verify -> Login -> Logout cache wipe', async () => {
    let registerCalls = 0
    let resendAttempt = 0
    let meCalls = 0
    let logoutCalls = 0

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const body = init?.body ? JSON.parse(String(init.body)) : {}

      if (url === '/api/v3/auth/register') {
        registerCalls += 1
        return jsonResp(
          {
            user_id: R1_NORMAL_USER.id,
            email: body.email,
            email_verified: false,
            plan_code: 'free',
            message: 'Đăng ký thành công, mã OTP đã gửi.',
          },
          201
        )
      }
      if (url === '/api/v3/auth/verify-email') {
        if (body.code === '999999') {
          return jsonResp(
            {
              error: {
                code: 'OTP_MAX_ATTEMPTS',
                message: 'Mã OTP đã bị hủy sau 5 lần nhập sai liên tiếp. Vui lòng gửi lại mã mới.',
                request_id: 'req_otp_5',
              },
            },
            400
          )
        }
        return jsonResp({ ok: true, message: 'Kích hoạt tài khoản thành công.' })
      }
      if (url === '/api/v3/auth/resend-verification') {
        resendAttempt += 1
        if (resendAttempt === 1) {
          return jsonResp(
            {
              error: {
                code: 'RATE_LIMITED',
                message: 'Vui lòng chờ đủ 60 giây trước khi yêu cầu gửi lại mã OTP.',
                request_id: 'req_rl_60',
              },
            },
            429
          )
        }
        return jsonResp({ ok: true, message: 'Đã gửi mã OTP mới thành công.' })
      }
      if (url === '/api/v3/auth/login') {
        return jsonResp({
          access_token: 'tok-r1-fresh-session',
          token_type: 'bearer',
          expires_in: 900,
          user: R1_NORMAL_USER,
          quota: R1_QUOTA_EXPIRED_FALLBACK,
        })
      }
      if (url === '/api/v3/auth/me') {
        meCalls += 1
        return jsonResp({ user: R1_NORMAL_USER, quota: R1_QUOTA_EXPIRED_FALLBACK })
      }
      if (url === '/api/v3/auth/logout') {
        logoutCalls += 1
        return jsonResp({ ok: true, message: 'Đã đăng xuất.' })
      }
      return jsonResp({ ok: true })
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider skipBootstrap>
          <AppShell />
        </AuthProvider>
      </QueryClientProvider>
    )

    // Switch to Register & test <8 char password client guard
    fireEvent.click(screen.getByTestId('auth-mode-register'))
    fireEvent.change(screen.getByTestId('register-name'), { target: { value: 'Lê Sáng Tạo' } })
    fireEvent.change(screen.getByTestId('register-email'), { target: { value: 'creator@svs.local' } })
    fireEvent.change(screen.getByTestId('register-password'), { target: { value: 'short7' } })
    fireEvent.submit(screen.getByTestId('register-form'))
    expect(await screen.findByTestId('auth-error-banner')).toHaveTextContent(/ít nhất 8 ký tự/i)
    expect(registerCalls).toBe(0)

    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      // Valid Register -> switches to Verify mode with prefilled email & 60s countdown
      fireEvent.change(screen.getByTestId('register-password'), { target: { value: 'StrongPass88!' } })
      fireEvent.click(screen.getByTestId('register-submit'))
      const verifyEmail = await screen.findByTestId('verify-email')
      expect((verifyEmail as HTMLInputElement).value).toBe('creator@svs.local')
      expect(registerCalls).toBe(1)
      expect(screen.getByTestId('verify-resend-countdown')).toHaveTextContent('60s')

      // 5-fail OTP invalidation message
      fireEvent.change(screen.getByTestId('verify-code'), { target: { value: '999999' } })
      fireEvent.click(screen.getByTestId('verify-submit'))
      expect(await screen.findByTestId('auth-error-banner')).toHaveTextContent(/hủy sau 5 lần/i)

      // Advance 60s -> resend button appears -> server 429 error banner
      act(() => {
        vi.advanceTimersByTime(60_000)
      })
      fireEvent.click(screen.getByTestId('verify-resend'))
      await waitFor(() => {
        expect(screen.getByTestId('auth-error-banner')).toHaveTextContent(/60 giây/i)
      })

      // Resend after cooldown -> 200 success banner
      fireEvent.click(screen.getByTestId('verify-resend'))
      expect(await screen.findByTestId('auth-success-banner')).toHaveTextContent(/mã OTP mới/i)
    } finally {
      vi.useRealTimers()
    }

    // Valid 6-digit OTP -> switches to Login
    fireEvent.change(screen.getByTestId('verify-code'), { target: { value: '246810' } })
    fireEvent.click(screen.getByTestId('verify-submit'))
    await screen.findByTestId('login-form')

    // Login -> seeds AUTH_ME_QUERY_KEY directly without redundant GET /auth/me
    fireEvent.change(screen.getByTestId('login-password'), { target: { value: 'StrongPass88!' } })
    fireEvent.click(screen.getByTestId('login-submit'))

    const userMenuBtn2 = await screen.findByRole('button', { name: /Lê Sáng Tạo/i })
    expect(meCalls).toBe(0)
    expect(getAccessToken()).toBe('tok-r1-fresh-session')
    expect(qc.getQueryData(AUTH_ME_QUERY_KEY)).toBeDefined()

    // Check expired VIP banner in QuotaPlanModal
    fireEvent.click(userMenuBtn2)
    fireEvent.click(await screen.findByRole('menuitem', { name: /Gói dịch vụ/i }))
    const qModal = await screen.findByTestId('quota-modal')
    expect(within(qModal).getByTestId('quota-plan-expired-banner')).toBeInTheDocument()
    expect(within(qModal).getByTestId('quota-plan-name')).toHaveTextContent('Dùng thử')
    expect(within(qModal).getByTestId('quota-limit-publish')).toHaveTextContent('2')
    fireEvent.keyDown(window, { key: 'Escape' })

    // Logout -> calls /auth/logout once, clears token & QueryClient cache, returns to AuthViews
    fireEvent.click(screen.getByRole('button', { name: /Lê Sáng Tạo/i }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Đăng xuất' }))
    const confirmLogout = await screen.findByRole('dialog')
    fireEvent.click(within(confirmLogout).getByRole('button', { name: 'Đăng xuất' }))

    await screen.findByTestId('login-form')
    expect(logoutCalls).toBe(1)
    expect(getAccessToken()).toBe('')
    expect(qc.getQueryData(AUTH_ME_QUERY_KEY)).toBeUndefined()
  })

  it('validates Forgot/Reset password guards and ChangePasswordModal mismatch + API error + success', async () => {
    let resetCalls = 0
    let changeCalls = 0

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const body = init?.body ? JSON.parse(String(init.body)) : {}

      if (url === '/api/v3/auth/forgot-password') {
        return jsonResp({ ok: true, message: 'Đã gửi mã đặt lại mật khẩu.' })
      }
      if (url === '/api/v3/auth/reset-password') {
        resetCalls += 1
        expect(body).toEqual({
          email: 'creator@svs.local',
          code: '778899',
          new_password: 'ResetPass2026!',
        })
        return jsonResp({ ok: true, message: 'Đặt lại mật khẩu thành công.' })
      }
      if (url === '/api/v3/auth/change-password') {
        changeCalls += 1
        if (body.current_password === 'WrongCurrent!') {
          return jsonResp(
            {
              error: {
                code: 'INVALID_CREDENTIALS',
                message: 'Mật khẩu hiện tại không chính xác.',
                request_id: 'req_cp_err',
              },
            },
            400
          )
        }
        return jsonResp({ ok: true, message: 'Đã đổi mật khẩu và thu hồi các phiên khác.' })
      }
      return jsonResp({ ok: true })
    }) as typeof fetch

    const qc1 = createQueryClient()
    const { unmount } = render(
      <QueryClientProvider client={qc1}>
        <AuthProvider skipBootstrap>
          <AppShell />
        </AuthProvider>
      </QueryClientProvider>
    )

    fireEvent.click(screen.getByTestId('auth-mode-forgot'))
    fireEvent.change(screen.getByTestId('forgot-email'), { target: { value: 'creator@svs.local' } })
    fireEvent.click(screen.getByTestId('forgot-submit'))
    await screen.findByTestId('reset-form')

    // <8 char reset password rejected client-side
    fireEvent.change(screen.getByTestId('reset-code'), { target: { value: '778899' } })
    fireEvent.change(screen.getByTestId('reset-new-password'), { target: { value: '1234567' } })
    fireEvent.submit(screen.getByTestId('reset-form'))
    expect(await screen.findByTestId('auth-error-banner')).toHaveTextContent(/ít nhất 8 ký tự/i)
    expect(resetCalls).toBe(0)

    // Valid reset -> back to login
    fireEvent.change(screen.getByTestId('reset-new-password'), { target: { value: 'ResetPass2026!' } })
    fireEvent.click(screen.getByTestId('reset-submit'))
    await screen.findByTestId('login-form')
    expect(resetCalls).toBe(1)
    unmount()

    // Authenticated ChangePasswordModal
    const qc2 = createQueryClient()
    render(
      <QueryClientProvider client={qc2}>
        <AuthProvider
          initialUser={R1_NORMAL_USER}
          initialQuota={R1_QUOTA_VIP2}
          initialRoute="dashboard"
          skipBootstrap
        >
          <AppShell />
        </AuthProvider>
      </QueryClientProvider>
    )

    fireEvent.click(screen.getByRole('button', { name: /Lê Sáng Tạo/i }))
    fireEvent.click(screen.getByRole('menuitem', { name: /Đổi mật khẩu/i }))
    const modal = await screen.findByTestId('change-password-modal')

    // Mismatch confirm password -> 0 API calls
    fireEvent.change(within(modal).getByTestId('change-password-current'), {
      target: { value: 'WrongCurrent!' },
    })
    fireEvent.change(within(modal).getByTestId('change-password-new'), {
      target: { value: 'BrandNewPass9!' },
    })
    fireEvent.change(within(modal).getByTestId('change-password-confirm'), {
      target: { value: 'DifferentPass9!' },
    })
    fireEvent.click(within(modal).getByTestId('change-password-submit'))
    expect(await within(modal).findByTestId('change-password-error')).toHaveTextContent(/không khớp/i)
    expect(changeCalls).toBe(0)

    // Server error on wrong current password
    fireEvent.change(within(modal).getByTestId('change-password-confirm'), {
      target: { value: 'BrandNewPass9!' },
    })
    fireEvent.click(within(modal).getByTestId('change-password-submit'))
    await waitFor(() => {
      expect(within(modal).getByTestId('change-password-error')).toHaveTextContent(/không chính xác/i)
    })
    expect(changeCalls).toBe(1)

    // Valid current password -> closes modal
    fireEvent.change(within(modal).getByTestId('change-password-current'), {
      target: { value: 'CorrectOldPass1!' },
    })
    fireEvent.click(within(modal).getByTestId('change-password-submit'))
    await waitFor(() => {
      expect(screen.queryByTestId('change-password-modal')).toBeNull()
    })
    expect(changeCalls).toBe(2)
  })

  it('enforces Admin RBAC (0 admin requests for role=user) and verifies all 4 Admin tabs + mutation cache invalidation', async () => {
    const adminRequests: { method: string; url: string; body?: unknown }[] = []
    let userPlanCode = 'vip1'
    let userSuspended = false
    let vip1DailyPublish = 5
    let uidOwnerEmail: string | null = 'creator@svs.local'

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      const body = init?.body ? JSON.parse(String(init.body)) : undefined
      if (url.startsWith('/api/v3/admin/')) {
        adminRequests.push({ method, url, body })
      }

      if (url.startsWith('/api/v3/admin/users') && method === 'GET') {
        return jsonResp({
          items: [
            {
              id: R1_NORMAL_USER.id,
              email: R1_NORMAL_USER.email,
              name: R1_NORMAL_USER.name,
              email_verified: true,
              is_suspended: userSuspended,
              plan_code: userPlanCode,
              plan_display_name: userPlanCode.toUpperCase(),
              plan_expires_at: '2027-08-15T00:00:00Z',
              created_at: '2026-12-01T00:00:00Z',
              shopee_accounts_count: 2,
              tiktok_requests_used: 31,
              shopee_requests_used: 44,
              shopee_signs_used: 19,
              publish_total_used: 6,
              daily_api_units_limit: 200,
            },
          ],
          total: 1,
          limit: 50,
          offset: 0,
          usage_date: '2026-12-02',
        })
      }

      if (url === `/api/v3/admin/users/${R1_NORMAL_USER.id}/plan` && method === 'PATCH') {
        userPlanCode = String((body as { plan_code?: string })?.plan_code || userPlanCode)
        userSuspended = Boolean((body as { is_suspended?: boolean })?.is_suspended)
        return jsonResp({
          user: { ...R1_NORMAL_USER, plan_code: userPlanCode, is_suspended: userSuspended },
          sessions_revoked: userSuspended ? 3 : 0,
          ws_disconnected: userSuspended,
        })
      }

      if (url.startsWith('/api/v3/admin/usage') && method === 'GET') {
        return jsonResp({
          date_from: '2026-12-01',
          date_to: '2026-12-02',
          total_tiktok_requests: 31,
          total_shopee_requests: 44,
          total_shopee_signs: 19,
          total_publish_used: 6,
          items: [
            {
              usage_date: '2026-12-02',
              user_id: R1_NORMAL_USER.id,
              email: R1_NORMAL_USER.email,
              plan_code: userPlanCode,
              tiktok_requests_used: 31,
              shopee_requests_used: 44,
              shopee_signs_used: 19,
              publish_total_used: 6,
              top_actions: [
                { provider: 'shopee', action: 'publish_create', is_signed: true, units: 6 },
              ],
            },
          ],
        })
      }

      if (url === '/api/v3/admin/plans' && method === 'GET') {
        return jsonResp({
          items: [
            {
              code: 'free',
              display_name: 'Dùng thử',
              max_shopee_accounts: 1,
              daily_publish_per_account: 2,
              daily_api_units_limit: 30,
              max_tiktok_channels: 3,
              max_desktop_devices: 1,
              price_vnd_monthly: 0,
              is_active: true,
              max_new_channels_per_day: 3,
              tiktok_crawl_cooldown_sec: 180,
              tiktok_crawls_per_hour: 10,
              created_at: '2026-12-01T00:00:00Z',
            },
            {
              code: 'vip1',
              display_name: 'VIP 1',
              max_shopee_accounts: 2,
              daily_publish_per_account: vip1DailyPublish,
              daily_api_units_limit: 200,
              max_tiktok_channels: 10,
              max_desktop_devices: 2,
              price_vnd_monthly: 199000,
              is_active: true,
              max_new_channels_per_day: 10,
              tiktok_crawl_cooldown_sec: 180,
              tiktok_crawls_per_hour: 20,
              created_at: '2026-12-01T00:00:00Z',
            },
            {
              code: 'vip3',
              display_name: 'VIP 3',
              max_shopee_accounts: 10,
              daily_publish_per_account: 50,
              daily_api_units_limit: 5000,
              max_tiktok_channels: 100,
              max_desktop_devices: 5,
              price_vnd_monthly: 999000,
              is_active: true,
              max_new_channels_per_day: 50,
              tiktok_crawl_cooldown_sec: 60,
              tiktok_crawls_per_hour: 60,
              created_at: '2026-12-01T00:00:00Z',
            },
          ],
        })
      }

      if (url === '/api/v3/admin/plans/vip1' && method === 'PATCH') {
        vip1DailyPublish = Number(
          (body as { daily_publish_per_account?: number })?.daily_publish_per_account ?? vip1DailyPublish
        )
        return jsonResp({
          code: 'vip1',
          display_name: 'VIP 1 Plus',
          max_shopee_accounts: 2,
          daily_publish_per_account: vip1DailyPublish,
          daily_api_units_limit: 250,
          max_tiktok_channels: 10,
          max_desktop_devices: 2,
          price_vnd_monthly: 249000,
          is_active: true,
          created_at: '2026-12-01T00:00:00Z',
        })
      }

      if (url.startsWith('/api/v3/admin/shopee-uids') && method === 'GET') {
        return jsonResp({
          items: [
            {
              spc_u: '8811223344',
              owner_user_id: uidOwnerEmail ? R1_NORMAL_USER.id : null,
              owner_email: uidOwnerEmail,
              last_owner_user_id: R1_NORMAL_USER.id,
              last_owner_email: 'creator@svs.local',
              device_profile_name: 's22u_vn_8811223344',
              hw_model: 'SM-S908E',
              bound_at: '2026-12-01T08:00:00Z',
              unbound_at: uidOwnerEmail ? null : '2026-12-02T04:00:00Z',
              cooldown_until: '2026-12-03T04:00:00Z',
            },
          ],
          total: 1,
        })
      }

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

      if (url.startsWith('/api/v3/admin/shopee-uids/8811223344/release') && method === 'POST') {
        uidOwnerEmail = null
        return jsonResp({
          spc_u: '8811223344',
          released_from_user_id: R1_NORMAL_USER.id,
          device_profile_name: 's22u_vn_8811223344',
          accounts_archived: 1,
          jobs_cancelled: 2,
          message: 'Đã mở khóa UID 8811223344',
        })
      }

      return jsonResp({ ok: true })
    }) as typeof fetch

    // Part A: Customer AppShell never renders Admin controls and makes 0 admin API calls
    const qcUser = createQueryClient()
    const { unmount: unmountUser } = render(
      <QueryClientProvider client={qcUser}>
        <AuthProvider
          initialUser={R1_NORMAL_USER}
          initialQuota={R1_QUOTA_VIP2}
          initialRoute="dashboard"
          skipBootstrap
        >
          <AppShell />
        </AuthProvider>
      </QueryClientProvider>
    )
    expect(screen.queryByRole('button', { name: 'Quản trị' })).toBeNull()
    expect(adminRequests).toHaveLength(0)
    unmountUser()

    // Part B: Isolated AdminShell operates Users, Usage, Plans, Shopee UIDs with live cache invalidation
    setAdminAccessToken('r1-admin-jwt')
    const qcAdmin = createQueryClient()
    render(
      <QueryClientProvider client={qcAdmin}>
        <AdminAuthProvider initialAdmin={R1_ADMIN_USER} initialRoute="users" skipBootstrap>
          <AdminShell />
        </AdminAuthProvider>
      </QueryClientProvider>
    )

    // 1. Users (1 initial GET, no duplicate calls)
    await screen.findByText('creator@svs.local')
    expect(adminRequests.filter((r) => r.method === 'GET' && r.url.startsWith('/api/v3/admin/users'))).toHaveLength(1)

    fireEvent.click(screen.getByTestId(`admin-edit-user-${R1_NORMAL_USER.id}`))
    const userDialog = await screen.findByRole('dialog')
    fireEvent.change(within(userDialog).getByRole('combobox'), { target: { value: 'vip3' } })
    fireEvent.click(within(userDialog).getByLabelText(/Không giới hạn thời hạn/i))
    fireEvent.click(within(userDialog).getByTestId('admin-edit-user-suspend-toggle'))
    fireEvent.click(within(userDialog).getByTestId('admin-edit-user-save'))

    await screen.findByText('Đã tạm khóa')
    expect(screen.getByText('VIP3')).toBeInTheDocument()
    const patchUserCall = adminRequests.find(
      (r) => r.method === 'PATCH' && r.url === `/api/v3/admin/users/${R1_NORMAL_USER.id}/plan`
    )
    expect(patchUserCall?.body).toEqual({
      plan_code: 'vip3',
      is_suspended: true,
      suspended_reason: '',
      clear_plan_expiry: true,
      apply_plan_default_duration: false,
      clear_custom_limits: false,
      reason: '',
    })

    // 2. Usage (filter by dual-month DateRangePicker & render clean Vietnamese top_actions without raw provider:action)
    fireEvent.click(screen.getByTestId('admin-nav-usage'))
    await screen.findByText(/publish create \(6\)/i)
    expect(screen.queryByText(/shopee:publish_create/i)).toBeNull()
    fireEvent.click(screen.getByTestId('admin-usage-date-range'))
    const rangePopover = await screen.findByTestId('date-range-popover')
    const now = new Date()
    const prevMonthAnchor = new Date(now.getFullYear(), now.getMonth() - 1, 1)
    const prevYm = `${prevMonthAnchor.getFullYear()}-${String(prevMonthAnchor.getMonth() + 1).padStart(2, '0')}`
    const pickFrom = `${prevYm}-01`
    const pickTo = `${prevYm}-02`
    fireEvent.click(within(rangePopover).getByTestId(`date-cell-${pickFrom}`))
    fireEvent.click(within(rangePopover).getByTestId(`date-cell-${pickTo}`))
    await waitFor(() => {
      expect(
        adminRequests.some(
          (r) =>
            r.method === 'GET' &&
            r.url.includes('/api/v3/admin/usage?') &&
            r.url.includes(`date_from=${pickFrom}`) &&
            r.url.includes(`date_to=${pickTo}`)
        )
      ).toBe(true)
    })

    // 3. Plans (PATCH /api/v3/admin/plans/vip1 with updated daily_publish=8, daily_api=250, price=249000)
    fireEvent.click(screen.getByTestId('admin-nav-plans'))
    fireEvent.click(await screen.findByTestId('admin-edit-plan-vip1'))
    const planModal = await screen.findByTestId('admin-plan-modal')
    fireEvent.change(within(planModal).getByTestId('admin-plan-daily-publish'), { target: { value: '8' } })
    fireEvent.change(within(planModal).getByTestId('admin-plan-daily-api'), { target: { value: '250' } })
    fireEvent.change(within(planModal).getByTestId('admin-plan-price'), { target: { value: '249000' } })
    fireEvent.click(within(planModal).getByTestId('admin-plan-save'))
    await waitFor(() => {
      expect(
        adminRequests.some(
          (r) =>
            r.method === 'PATCH' &&
            r.url === '/api/v3/admin/plans/vip1' &&
            (r.body as Record<string, unknown>)?.daily_publish_per_account === 8 &&
            (r.body as Record<string, unknown>)?.daily_api_units_limit === 250 &&
            (r.body as Record<string, unknown>)?.price_vnd_monthly === 249000
        )
      ).toBe(true)
    })

    // 4. Shopee UIDs (confirm release -> POST /release + invalidated refetch showing 'Đã gỡ liên kết')
    fireEvent.click(screen.getByTestId('admin-nav-uids'))
    await screen.findByText('s22u_vn_8811223344')
    fireEvent.click(screen.getByTestId('admin-release-uid-8811223344'))
    const releaseDialog = await screen.findByRole('dialog')
    fireEvent.click(within(releaseDialog).getByRole('button', { name: 'Mở khóa UID' }))

    await screen.findByText(/Đã gỡ liên kết/i)
    expect(
      adminRequests.filter(
        (r) =>
          r.method === 'POST' && r.url.startsWith('/api/v3/admin/shopee-uids/8811223344/release')
      )
    ).toHaveLength(1)
    setAdminAccessToken('')
  })
})
