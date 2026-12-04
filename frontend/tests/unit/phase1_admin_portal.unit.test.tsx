import fs from 'node:fs'
import path from 'node:path'
import React from 'react'
import ts from 'typescript'
import { QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { resetApiClientState } from '@/shared/api/httpClient'
import { createQueryClient } from '@/shared/api/queryClient'
import App from '@/App'
import { AdminAuthProvider } from '@/apps/admin/AdminAuthProvider'
import { AdminShell } from '@/apps/admin/AdminShell'
import {
  adminApiRequest,
  resetAdminApiClientState,
  setAdminAccessToken,
} from '@/apps/admin/api/adminHttpClient'
import type { AdminProfile } from '@/apps/admin/api/adminQueries'

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const SUPER_ADMIN: AdminProfile = {
  id: '99999999-9999-4999-8999-999999999991',
  email: 'super@svs.local',
  full_name: 'Super Admin',
  role: 'super_admin',
  is_active: true,
  last_login_at: null,
  created_at: '2026-12-01T00:00:00Z',
}

const OPERATOR_ADMIN: AdminProfile = {
  id: '99999999-9999-4999-8999-999999999992',
  email: 'operator@svs.local',
  full_name: 'Operator Admin',
  role: 'operator',
  is_active: true,
  last_login_at: null,
  created_at: '2026-12-01T00:00:00Z',
}

function walkTsFiles(dir: string): string[] {
  if (!fs.existsSync(dir)) return []
  const out: string[] = []
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) {
      out.push(...walkTsFiles(full))
    } else if (/\.(ts|tsx)$/.test(entry.name)) {
      out.push(full)
    }
  }
  return out
}

function extractAllModuleSpecifiersViaAst(filePath: string): string[] {
  const code = fs.readFileSync(filePath, 'utf-8')
  const sf = ts.createSourceFile(filePath, code, ts.ScriptTarget.Latest, true)
  const specs: string[] = []
  const visit = (node: ts.Node) => {
    if (
      (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) &&
      node.moduleSpecifier &&
      ts.isStringLiteral(node.moduleSpecifier)
    ) {
      specs.push(node.moduleSpecifier.text)
    } else if (
      ts.isCallExpression(node) &&
      node.expression.kind === ts.SyntaxKind.ImportKeyword &&
      node.arguments.length > 0 &&
      ts.isStringLiteral(node.arguments[0])
    ) {
      specs.push(node.arguments[0].text)
    }
    ts.forEachChild(node, visit)
  }
  visit(sf)
  return specs
}

describe('Phase 1 Refactor — Isolated Admin Portal, HTTP Client & AST Boundaries (TC-R1.13 .. TC-R1.15)', () => {
  const originalFetch = globalThis.fetch

  beforeEach(() => {
    window.history.replaceState(null, '', '/')
    resetApiClientState()
    resetAdminApiClientState()
  })

  afterEach(() => {
    globalThis.fetch = originalFetch
    resetApiClientState()
    resetAdminApiClientState()
    cleanup()
    vi.restoreAllMocks()
    window.history.replaceState(null, '', '/')
  })

  it('TC-R1.13: routes authenticated Customer on / (0 admin UI/calls), redirects #/admin -> /admin/login, and authenticates via POST /api/v3/admin/auth/login', async () => {
    const called: Array<{ method: string; url: string; body?: unknown }> = []
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = String(init?.method || 'GET').toUpperCase()
      const body = init?.body ? JSON.parse(String(init.body)) : undefined
      called.push({ method, url, body })

      if (url === '/api/v3/auth/refresh') {
        return jsonResp({ access_token: 'cust-jwt' })
      }
      if (url === '/api/v3/auth/me') {
        return jsonResp({
          user: {
            id: '11111111-1111-4111-8111-111111111111',
            email: 'buyer@svs.local',
            name: 'Buyer One',
            avatar_url: '',
            email_verified: true,
            is_suspended: false,
            suspended_reason: '',
            plan_code: 'vip1',
            plan_expires_at: null,
            created_at: '2026-12-01T00:00:00Z',
          },
          quota: {
            plan_code: 'vip1',
            effective_plan_code: 'vip1',
            plan_display_name: 'VIP 1',
            plan_expired: false,
            plan_expires_at: null,
            max_shopee_accounts: 2,
            daily_publish_per_account: 5,
            daily_api_units_limit: 200,
            max_tiktok_channels: 10,
            max_desktop_devices: 2,
            tiktok_requests_used: 0,
            shopee_requests_used: 0,
            shopee_signs_used: 0,
            total_api_units_used: 0,
            max_new_channels_per_day: 10,
            tiktok_crawl_cooldown_sec: 180,
            tiktok_crawls_per_hour: 20,
            shopee_accounts_used: 0,
            tiktok_channels_used: 0,
            desktop_devices_used: 0,
            publish_total_used: 0,
            reset_at: '2026-12-05T00:00:00+07:00',
          },
        })
      }
      if (url === '/api/v3/admin/auth/refresh') {
        return jsonResp({ error: { code: 'UNAUTHORIZED', message: 'Not logged in' } }, 401)
      }
      if (url === '/api/v3/admin/auth/login' && method === 'POST') {
        if ((body as { password?: string })?.password === 'locked') {
          return jsonResp(
            {
              error: {
                code: 'ACCOUNT_LOCKED',
                message: 'Tài khoản quản trị đang bị tạm khóa.',
                details: { locked_until: '2026-12-04T19:00:00Z' },
              },
            },
            429
          )
        }
        return jsonResp({
          access_token: 'admin-jwt-fresh',
          token_type: 'bearer',
          expires_in: 900,
          admin: SUPER_ADMIN,
        })
      }
      if (url === '/api/v3/admin/system/health') {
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
      return jsonResp({ ok: true, items: [], total: 0 })
    }) as typeof fetch

    // 1. Authenticated Customer on `/` sees 9 sidebar items, 0 "Quản trị" button, and 0 `/api/v3/admin/*` calls
    const { unmount } = render(<App />)
    const sidebar = await screen.findByLabelText('Điều hướng chính')
    expect(within(sidebar).queryByRole('button', { name: 'Quản trị' })).toBeNull()
    expect(called.filter((c) => c.url.includes('/api/v3/admin'))).toEqual([])
    unmount()

    // 2. Legacy hash `/#/admin` normalizes to `/admin/login`, shows 429 ACCOUNT_LOCKED error, then logs in via /api/v3/admin/auth/login -> /admin/users
    called.length = 0
    resetAdminApiClientState()
    window.history.replaceState(null, '', '/#/admin')
    render(<App />)
    await screen.findByTestId('admin-login-page')
    expect(window.location.pathname).toBe('/admin/login')
    expect(called.some((c) => c.url === '/api/v3/admin/auth/refresh')).toBe(true)
    expect(called.some((c) => c.url === '/api/v3/auth/refresh')).toBe(false)

    // Locked error display
    fireEvent.change(screen.getByTestId('admin-login-email'), { target: { value: 'super@svs.local' } })
    fireEvent.change(screen.getByTestId('admin-login-password'), { target: { value: 'locked' } })
    fireEvent.click(screen.getByTestId('admin-login-submit'))
    expect(await screen.findByTestId('admin-login-error')).toHaveTextContent(/tạm khóa/i)

    // Valid login submits POST /api/v3/admin/auth/login and lands on /admin/users
    fireEvent.change(screen.getByTestId('admin-login-password'), { target: { value: 'SuperPass123!' } })
    fireEvent.click(screen.getByTestId('admin-login-submit'))
    await screen.findByTestId('admin-portal-shell')
    expect(window.location.pathname).toBe('/admin/users')
    expect(called.some((c) => c.method === 'POST' && c.url === '/api/v3/admin/auth/login')).toBe(true)
  })

  it('TC-R1.14: renders all 6 Admin pages with non-empty data, pagination, audit diff modal, workspace drawer, and operator RBAC', async () => {
    setAdminAccessToken('phase1-admin-token')
    const requestedUrls: string[] = []
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      requestedUrls.push(url)
      if (url === '/api/v3/admin/system/health') {
        return jsonResp({
          status: 'ok',
          postgres_ok: true,
          redis_queue_ok: true,
          redis_cache_ok: true,
          signer_pool_ok: true,
          active_admins: 2,
          total_customers: 5,
          online_desktops: 1,
        })
      }
      if (url.startsWith('/api/v3/admin/users/u-1/workspace')) {
        return jsonResp({
          user: {
            id: 'u-1',
            email: 'buyer@svs.local',
            name: 'Buyer One',
            email_verified: true,
            plan_code: 'vip1',
            plan_display_name: 'VIP 1',
            plan_expires_at: null,
            is_suspended: false,
            suspended_reason: '',
            created_at: '2026-12-01T00:00:00Z',
          },
          summary: {
            orders_30d: 4,
            clicks_30d: 100,
            gmv_30d: 2000000,
            est_commission_30d: 100000,
            net_commission_30d: 90000,
            shopee_accounts_count: 1,
            tiktok_channels_count: 1,
            total_videos_count: 3,
          },
          shopee_accounts: [
            {
              id: 'acc-1',
              name: 'Shop Alpha',
              username: 'alpha',
              nickname: 'Alpha',
              spc_u: '800111222',
              shop_id: '11',
              affiliate_id: '22',
              cookie_status: 'LIVE',
              can_post_video: true,
              can_attach_cart: true,
              can_live: false,
              affiliate_frozen_reason: '',
              payment_status: 'APPROVED',
              tax_status: 'APPROVED',
              egress_mode: 'pc_tunnel',
              device_model: 'SM-S918B',
              daily_quota: 5,
              published_today: 1,
              orders_30d: 4,
              clicks_30d: 100,
              gmv_30d: 2000000,
              est_commission_30d: 100000,
              net_commission_30d: 90000,
              channel_video_count: 3,
              channel_total_views: 5000,
              channel_total_likes: 200,
              unread_notifications: 0,
              last_synced_at: '2026-12-04T00:00:00Z',
              recent_videos: [
                {
                  post_id: 'p1',
                  video_id: 'v1',
                  caption: 'Video review son môi',
                  cover_url: '',
                  video_url: '',
                  products_count: 1,
                  views: 1200,
                  likes: 50,
                  comments: 2,
                  shares: 1,
                  posted_at: '2026-12-04T00:00:00Z',
                },
              ],
            },
          ],
          tiktok_channels: [
            {
              id: 'ch-1',
              handle: 'koc_alpha',
              display_name: 'KOC Alpha',
              follower_count: 12000,
              video_count_saved: 10,
              downloaded_video_count: 5,
              mixed_video_count: 2,
              crawl_status: 'FAILED',
              crawl_error: 'Timeout',
              last_crawled_at: '2026-12-04T00:00:00Z',
            },
          ],
          desktop_devices: [],
        })
      }
      if (url.startsWith('/api/v3/admin/users')) {
        return jsonResp({
          items: [
            {
              id: 'u-1',
              email: 'buyer@svs.local',
              name: 'Buyer One',
              email_verified: false,
              is_suspended: false,
              suspended_reason: '',
              plan_code: 'vip1',
              plan_display_name: 'VIP 1',
              plan_expires_at: null,
              created_at: '2026-12-01T00:00:00Z',
              shopee_accounts_count: 1,
              tiktok_requests_used: 5,
              shopee_requests_used: 10,
              shopee_signs_used: 3,
              publish_total_used: 1,
              daily_api_units_limit: 200,
              custom_limits: { tiktok_crawl_cooldown_sec: 0 },
              abuse_flags: ['Flag A', 'Flag B'],
            },
          ],
          total: 40,
          limit: 25,
          offset: 0,
          usage_date: '2026-12-04',
        })
      }
      if (url.startsWith('/api/v3/admin/plans')) {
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
              duration_days: 30,
              users_count: 1,
              max_new_channels_per_day: 3,
              tiktok_crawl_cooldown_sec: 180,
              tiktok_crawls_per_hour: 10,
              created_at: '2026-12-01T00:00:00Z',
            },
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
              max_new_channels_per_day: 10,
              tiktok_crawl_cooldown_sec: 120,
              tiktok_crawls_per_hour: 20,
              created_at: '2026-12-01T00:00:00Z',
            },
          ],
        })
      }
      if (url.startsWith('/api/v3/admin/shopee-accounts')) {
        return jsonResp({
          items: [
            {
              id: 'acc-1',
              owner_user_id: 'u-1',
              owner_email: 'buyer@svs.local',
              owner_name: 'Buyer One',
              owner_plan_code: 'vip1',
              name: 'Shop Alpha',
              username: 'alpha',
              nickname: 'Alpha',
              spc_u: '800111222',
              shop_id: '11',
              affiliate_id: '22',
              cookie_status: 'LIVE',
              can_post_video: true,
              can_attach_cart: true,
              can_live: false,
              egress_mode: 'pc_tunnel',
              device_model: 'SM-S918B',
              channel_video_count: 3,
              channel_total_views: 5000,
              channel_total_likes: 200,
              orders_30d: 4,
              clicks_30d: 100,
              gmv_30d: 2000000,
              est_commission_30d: 100000,
              net_commission_30d: 90000,
              last_synced_at: '2026-12-04T00:00:00Z',
              updated_at: '2026-12-04T00:00:00Z',
            },
          ],
          total: 40,
          limit: 25,
          offset: 0,
        })
      }
      if (url.startsWith('/api/v3/admin/usage')) {
        return jsonResp({
          date_from: '2026-12-01',
          date_to: '2026-12-04',
          total_tiktok_requests: 5,
          total_shopee_requests: 10,
          total_shopee_signs: 3,
          total_publish_used: 1,
          items: [
            {
              usage_date: '2026-12-04',
              user_id: 'u-1',
              email: 'buyer@svs.local',
              plan_code: 'vip1',
              tiktok_requests_used: 5,
              shopee_requests_used: 10,
              shopee_signs_used: 3,
              publish_total_used: 1,
              top_actions: [{ provider: 'shopee', action: 'check_live', is_signed: true, units: 3 }],
            },
          ],
        })
      }
      if (url.startsWith('/api/v3/admin/shopee-uids')) {
        return jsonResp({
          items: [
            {
              spc_u: '800111222',
              owner_user_id: 'u-1',
              owner_email: 'buyer@svs.local',
              last_owner_user_id: null,
              last_owner_email: null,
              device_profile_name: 'prof_800111222',
              hw_model: 'SM-S918B',
              bound_at: '2026-12-01T00:00:00Z',
              unbound_at: null,
              cooldown_until: null,
            },
          ],
          total: 60,
        })
      }
      if (url.startsWith('/api/v3/admin/audit-logs')) {
        return jsonResp({
          items: [
            {
              id: 1,
              admin_id: SUPER_ADMIN.id,
              admin_email: SUPER_ADMIN.email,
              action: 'user.plan_updated',
              target_type: 'user',
              target_id: 'u-1',
              before_json: { plan_code: 'free' },
              after_json: { plan_code: 'vip1' },
              reason: 'Upgrade',
              ip_address: '127.0.0.1',
              created_at: '2026-12-04T00:00:00Z',
            },
          ],
          total: 45,
          limit: 30,
          offset: 0,
        })
      }
      return jsonResp({ ok: true })
    }) as typeof fetch

    const qcSuper = createQueryClient()
    const { unmount } = render(
      <QueryClientProvider client={qcSuper}>
        <AdminAuthProvider initialAdmin={SUPER_ADMIN} initialRoute="users" skipBootstrap>
          <AdminShell />
        </AdminAuthProvider>
      </QueryClientProvider>
    )

    await waitFor(() => {
      expect(screen.getByTestId('admin-system-health-pill')).toHaveTextContent(
        'DB OK · Cache OK · Ký số OK · 1 máy tính'
      )
    })
    expect(screen.getByTestId('admin-role-badge')).toHaveTextContent('Super Admin')
    await screen.findByText('buyer@svs.local')
    expect(screen.getByText('Chưa xác thực email')).toBeInTheDocument()
    expect(screen.getByText(/Flag B/)).toBeInTheDocument()
    expect(screen.getByTestId('admin-users-next-page')).toBeInTheDocument()

    // Workspace Drawer renders recent_videos + crawl error
    fireEvent.click(screen.getByTestId('admin-inspect-workspace-u-1'))
    const ws = await screen.findByTestId('admin-workspace-drawer')
    expect(await within(ws).findByText('Video review son môi')).toBeInTheDocument()
    expect(within(ws).getByText(/Lỗi quét: Timeout/)).toBeInTheDocument()
    fireEvent.keyDown(window, { key: 'Escape' })

    // Global Shopee Accounts + Pagination
    fireEvent.click(screen.getByTestId('admin-nav-shopee-accounts'))
    expect(await screen.findByText('Shop Alpha')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('admin-shopee-accounts-next-page'))
    await waitFor(() => {
      expect(requestedUrls.some((u) => u.includes('/api/v3/admin/shopee-accounts') && u.includes('offset=25'))).toBe(
        true
      )
    })

    // Usage + top_actions
    fireEvent.click(screen.getByTestId('admin-nav-usage'))
    expect(await screen.findByText(/check live \(3\)/i)).toBeInTheDocument()

    // Plans
    fireEvent.click(screen.getByTestId('admin-nav-plans'))
    expect(await screen.findByTestId('admin-create-plan-btn')).toBeInTheDocument()
    expect(screen.getByText(/Giãn cách 120s/i)).toBeInTheDocument()

    // UIDs + Pagination
    fireEvent.click(screen.getByTestId('admin-nav-uids'))
    expect(await screen.findByText('prof_800111222')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('admin-uids-next-page'))
    await waitFor(() => {
      expect(requestedUrls.some((u) => u.includes('/api/v3/admin/shopee-uids') && u.includes('offset=50'))).toBe(true)
    })

    // Audit Logs + Pagination + Diff Modal
    fireEvent.click(screen.getByTestId('admin-nav-audit-logs'))
    expect(await screen.findByText('user.plan_updated')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('admin-audit-diff-1'))
    expect(await screen.findByTestId('admin-audit-diff-modal')).toHaveTextContent('"vip1"')
    fireEvent.keyDown(window, { key: 'Escape' })
    fireEvent.click(screen.getByTestId('admin-audit-logs-next-page'))
    await waitFor(() => {
      expect(requestedUrls.some((u) => u.includes('/api/v3/admin/audit-logs') && u.includes('offset=30'))).toBe(true)
    })
    unmount()

    // Operator hides create/edit/delete plan controls
    const qcOp = createQueryClient()
    render(
      <QueryClientProvider client={qcOp}>
        <AdminAuthProvider initialAdmin={OPERATOR_ADMIN} initialRoute="plans" skipBootstrap>
          <AdminShell />
        </AdminAuthProvider>
      </QueryClientProvider>
    )
    expect(screen.getByTestId('admin-role-badge')).toHaveTextContent('Vận hành')
    await waitFor(() => {
      expect(screen.getByText('VIP 1')).toBeInTheDocument()
    })
    expect(screen.queryByTestId('admin-create-plan-btn')).toBeNull()
    expect(screen.queryByTestId('admin-edit-plan-vip1')).toBeNull()
    expect(screen.queryByTestId('admin-delete-plan-vip1')).toBeNull()
  })

  it('validates Change Password confirmation mismatch and submits valid change-password without refresh loop', async () => {
    setAdminAccessToken('super-jwt')
    let changePwPayload: Record<string, unknown> | null = null
    let refreshCalls = 0
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/v3/admin/auth/refresh') {
        refreshCalls += 1
        return jsonResp({ error: { code: 'UNAUTHORIZED', message: 'No session' } }, 401)
      }
      if (url === '/api/v3/admin/system/health') {
        return jsonResp({
          status: 'ok',
          postgres_ok: true,
          redis_queue_ok: true,
          redis_cache_ok: true,
          signer_pool_ok: true,
          online_desktops: 0,
          active_admins: 1,
          total_customers: 0,
          checked_at: '2026-12-04T00:00:00Z',
        })
      }
      if (url.startsWith('/api/v3/admin/users')) {
        return jsonResp({ items: [], total: 0, limit: 50, offset: 0 })
      }
      if (url === '/api/v3/admin/plans') {
        return jsonResp({ items: [] })
      }
      if (url === '/api/v3/admin/auth/change-password') {
        changePwPayload = JSON.parse(String(init?.body || '{}'))
        return jsonResp({ ok: true })
      }
      return jsonResp({ ok: true })
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AdminAuthProvider initialAdmin={SUPER_ADMIN} initialRoute="users" skipBootstrap>
          <AdminShell />
        </AdminAuthProvider>
      </QueryClientProvider>
    )

    fireEvent.click(screen.getByTestId('admin-open-change-password'))
    fireEvent.change(screen.getByTestId('admin-change-pw-current'), { target: { value: 'OldPass123!' } })
    fireEvent.change(screen.getByTestId('admin-change-pw-new'), { target: { value: 'NewStrong123!' } })
    fireEvent.change(screen.getByTestId('admin-change-pw-confirm'), { target: { value: 'Mismatch123!' } })
    fireEvent.click(screen.getByTestId('admin-change-pw-submit'))

    expect(await screen.findByTestId('admin-change-pw-error')).toHaveTextContent(/không khớp/i)
    expect(changePwPayload).toBeNull()

    fireEvent.change(screen.getByTestId('admin-change-pw-confirm'), { target: { value: 'NewStrong123!' } })
    fireEvent.click(screen.getByTestId('admin-change-pw-submit'))

    await waitFor(() => {
      expect(changePwPayload).toEqual({
        current_password: 'OldPass123!',
        new_password: 'NewStrong123!',
      })
    })
    expect(refreshCalls).toBe(0)
  })

  it('verifies adminHttpClient 401 single-flight refresh, fresh anti-replay nonce on retry, and no refresh on /auth/change-password 401', async () => {
    setAdminAccessToken('stale-admin-jwt')
    const seenHeaders: Array<{ url: string; reqId: string | null; ts: string | null }> = []
    let refreshCount = 0
    let writeAttempt = 0

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const hdrs = new Headers(init?.headers)
      seenHeaders.push({
        url,
        reqId: hdrs.get('X-Request-Id'),
        ts: hdrs.get('X-Request-Timestamp'),
      })

      if (url === '/api/v3/admin/auth/refresh') {
        refreshCount += 1
        return jsonResp({ access_token: 'refreshed-admin-jwt' })
      }
      if (url === '/api/v3/admin/plans/vip1') {
        writeAttempt += 1
        if (writeAttempt === 1) return jsonResp({ error: { code: 'TOKEN_EXPIRED', message: 'Expired' } }, 401)
        return jsonResp({ code: 'vip1' })
      }
      if (url === '/api/v3/admin/auth/change-password') {
        return jsonResp({ error: { code: 'INVALID_CREDENTIALS', message: 'Mật khẩu hiện tại không đúng.' } }, 401)
      }
      return jsonResp({ ok: true })
    }) as typeof fetch

    const res = await adminApiRequest<{ code: string }>('/plans/vip1', {
      method: 'PATCH',
      body: { daily_api_units_limit: 250 },
    })
    expect(res.code).toBe('vip1')
    expect(refreshCount).toBe(1)

    const patchCalls = seenHeaders.filter((h) => h.url === '/api/v3/admin/plans/vip1')
    expect(patchCalls).toHaveLength(2)
    expect(patchCalls[0].reqId).toBeTruthy()
    expect(patchCalls[1].reqId).toBeTruthy()
    expect(patchCalls[0].reqId).not.toBe(patchCalls[1].reqId)
    expect(patchCalls[0].ts).toBeTruthy()

    // Wrong current password on /auth/change-password MUST NOT trigger /auth/refresh!
    await expect(
      adminApiRequest('/auth/change-password', {
        method: 'POST',
        body: { current_password: 'wrong', new_password: 'NewPassword123!' },
      })
    ).rejects.toThrow(/Mật khẩu hiện tại không đúng/)
    expect(refreshCount).toBe(1)
  })

  it('TC-R1.15: enforces strict TypeScript AST import boundary across ALL src directories (static + dynamic imports)', () => {
    const srcRoot = path.resolve(__dirname, '../../src')
    const adminDir = path.join(srcRoot, 'apps', 'admin')

    const bannedInAdmin = (spec: string) =>
      spec.includes('apps/customer') ||
      spec === '@/api/client' ||
      spec === '@/api/queryClient' ||
      spec.startsWith('@/shared/api/') ||
      spec.startsWith('@/api/queries/') ||
      spec === '@/shared/authContext' ||
      spec === '@/shared/context' ||
      spec === '@/shared/realtime' ||
      spec === '@/components/AppShell' ||
      spec === '@/components/ShellModals' ||
      spec.startsWith('@/pages/')

    const normalizeSpec = (file: string, spec: string): string => {
      if (!spec.startsWith('.')) return spec
      const resolved = path.resolve(path.dirname(file), spec)
      const rel = path.relative(srcRoot, resolved).replace(/\\/g, '/')
      return `@/${rel}`
    }

    const adminViolations: string[] = []
    for (const file of walkTsFiles(adminDir)) {
      for (const rawSpec of extractAllModuleSpecifiersViaAst(file)) {
        const spec = normalizeSpec(file, rawSpec)
        if (bannedInAdmin(spec)) {
          adminViolations.push(`${path.relative(srcRoot, file)} -> ${rawSpec}`)
        }
      }
    }
    expect(adminViolations).toEqual([])

    const customerViolations: string[] = []
    for (const dirName of ['apps/customer', 'pages', 'components', 'api', 'shared']) {
      for (const file of walkTsFiles(path.join(srcRoot, dirName))) {
        for (const rawSpec of extractAllModuleSpecifiersViaAst(file)) {
          const spec = normalizeSpec(file, rawSpec)
          if (spec.includes('apps/admin')) {
            customerViolations.push(`${path.relative(srcRoot, file)} -> ${rawSpec}`)
          }
        }
      }
    }
    expect(customerViolations).toEqual([])

    const sharedToAppViolations: string[] = []
    for (const file of walkTsFiles(path.join(srcRoot, 'shared'))) {
      for (const rawSpec of extractAllModuleSpecifiersViaAst(file)) {
        const spec = normalizeSpec(file, rawSpec)
        if (spec.includes('apps/customer') || spec.includes('apps/admin')) {
          sharedToAppViolations.push(`${path.relative(srcRoot, file)} -> ${rawSpec}`)
        }
      }
    }
    expect(sharedToAppViolations).toEqual([])

    expect(fs.existsSync(path.join(srcRoot, 'pages', 'AdminPage.tsx'))).toBe(false)
    expect(fs.existsSync(path.join(srcRoot, 'api', 'queries', 'admin.ts'))).toBe(false)
  })
})
