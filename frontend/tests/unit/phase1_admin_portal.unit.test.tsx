import fs from 'node:fs'
import path from 'node:path'
import React from 'react'
import { QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createQueryClient } from '@/api/queryClient'
import App from '@/App'
import { AdminAuthProvider } from '@/apps/admin/AdminAuthProvider'
import { AdminShell } from '@/apps/admin/AdminShell'
import { setAdminAccessToken } from '@/apps/admin/api/adminHttpClient'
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

describe('Phase 1 Refactor — Isolated Admin Portal & Import Boundaries (TC-R1.13 .. TC-R1.15)', () => {
  const originalFetch = globalThis.fetch

  beforeEach(() => {
    window.history.replaceState(null, '', '/')
    setAdminAccessToken('')
  })

  afterEach(() => {
    globalThis.fetch = originalFetch
    setAdminAccessToken('')
    cleanup()
    vi.restoreAllMocks()
    window.history.replaceState(null, '', '/')
  })

  it('TC-R1.13: routes /admin/* and legacy #/admin redirect to isolated AdminApp, while / renders CustomerApp with 0 admin calls', async () => {
    const calledUrls: string[] = []
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      calledUrls.push(url)
      if (url.includes('/refresh')) {
        return jsonResp({ error: { code: 'UNAUTHORIZED', message: 'Not logged in' } }, 401)
      }
      return jsonResp({ ok: true })
    }) as typeof fetch

    // 1. Root `/` mounts CustomerApp (unauthenticated login) and calls 0 `/api/v3/admin/*` endpoints
    const { unmount } = render(<App />)
    await screen.findByTestId('login-submit')
    expect(calledUrls.filter((u) => u.includes('/api/v3/admin'))).toEqual([])
    expect(screen.queryByTestId('admin-login-page')).toBeNull()
    unmount()

    // 2. Legacy hash `/#/admin` redirects cleanly to `/admin` -> `/admin/login` and loads isolated AdminLoginPage
    calledUrls.length = 0
    window.history.replaceState(null, '', '/#/admin')
    render(<App />)
    await screen.findByTestId('admin-login-page')
    expect(window.location.pathname).toBe('/admin/login')
    expect(calledUrls.some((u) => u === '/api/v3/admin/auth/refresh')).toBe(true)
    expect(calledUrls.some((u) => u === '/api/v3/auth/refresh')).toBe(false)
  })

  it('TC-R1.14: renders all 6 Admin pages, health pill, workspace drawer, and hides plan mutations for operator', async () => {
    setAdminAccessToken('phase1-admin-token')
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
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
          shopee_accounts: [],
          tiktok_channels: [],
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
              email_verified: true,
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
            },
          ],
          total: 1,
          limit: 50,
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
              created_at: '2026-12-01T00:00:00Z',
            },
          ],
        })
      }
      if (url.startsWith('/api/v3/admin/shopee-accounts')) {
        return jsonResp({ items: [], total: 0, limit: 50, offset: 0 })
      }
      if (url.startsWith('/api/v3/admin/usage')) {
        return jsonResp({
          date_from: '2026-12-01',
          date_to: '2026-12-04',
          total_tiktok_requests: 5,
          total_shopee_requests: 10,
          total_shopee_signs: 3,
          total_publish_used: 1,
          items: [],
        })
      }
      if (url.startsWith('/api/v3/admin/shopee-uids')) {
        return jsonResp({ items: [], total: 0 })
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
              reason: 'Upgrade',
              ip_address: '127.0.0.1',
              created_at: '2026-12-04T00:00:00Z',
            },
          ],
          total: 1,
          limit: 50,
          offset: 0,
        })
      }
      return jsonResp({ ok: true })
    }) as typeof fetch

    // Part A: super_admin sees all 6 pages + health pill + create/edit/delete plan controls
    const qcSuper = createQueryClient()
    const { unmount } = render(
      <QueryClientProvider client={qcSuper}>
        <AdminAuthProvider initialAdmin={SUPER_ADMIN} initialRoute="users" skipBootstrap>
          <AdminShell />
        </AdminAuthProvider>
      </QueryClientProvider>
    )

    await waitFor(() => {
      expect(screen.getByTestId('admin-system-health-pill')).toHaveTextContent('PG OK · Redis OK · Signer OK · 1 PC')
    })
    expect(screen.getByTestId('admin-role-badge')).toHaveTextContent('Super Admin')
    await screen.findByText('buyer@svs.local')

    // Open CustomerWorkspaceDrawer
    fireEvent.click(screen.getByTestId('admin-inspect-workspace-u-1'))
    expect(await screen.findByTestId('admin-workspace-drawer')).toBeInTheDocument()
    fireEvent.keyDown(window, { key: 'Escape' })

    // Navigate through all remaining 5 Admin pages
    fireEvent.click(screen.getByTestId('admin-nav-shopee-accounts'))
    expect(await screen.findByTestId('admin-shopee-accounts-page')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('admin-nav-usage'))
    expect(await screen.findByTestId('admin-usage-page')).toBeInTheDocument()
    expect(await screen.findByTestId('admin-system-health-card')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('admin-nav-plans'))
    expect(await screen.findByTestId('admin-plans-page')).toBeInTheDocument()
    expect(await screen.findByTestId('admin-create-plan-btn')).toBeInTheDocument()
    expect(screen.getByTestId('admin-edit-plan-vip1')).toBeInTheDocument()
    expect(screen.getByTestId('admin-delete-plan-vip1')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('admin-nav-uids'))
    expect(await screen.findByTestId('admin-uids-page')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('admin-nav-audit-logs'))
    expect(await screen.findByTestId('admin-audit-logs-page')).toBeInTheDocument()
    expect(await screen.findByText('user.plan_updated')).toBeInTheDocument()
    unmount()

    // Part B: operator hides create/edit/delete plan controls on PlansPage
    const qcOp = createQueryClient()
    render(
      <QueryClientProvider client={qcOp}>
        <AdminAuthProvider initialAdmin={OPERATOR_ADMIN} initialRoute="plans" skipBootstrap>
          <AdminShell />
        </AdminAuthProvider>
      </QueryClientProvider>
    )

    expect(screen.getByTestId('admin-role-badge')).toHaveTextContent('Operator')
    await screen.findByTestId('admin-plans-page')
    await waitFor(() => {
      expect(screen.getByText('VIP 1')).toBeInTheDocument()
    })
    expect(screen.queryByTestId('admin-create-plan-btn')).toBeNull()
    expect(screen.queryByTestId('admin-edit-plan-vip1')).toBeNull()
    expect(screen.queryByTestId('admin-delete-plan-vip1')).toBeNull()
  })

  it('TC-R1.15: enforces strict static import boundary between apps/customer and apps/admin', () => {
    const srcRoot = path.resolve(__dirname, '../../src')
    const adminDir = path.join(srcRoot, 'apps', 'admin')
    const customerDir = path.join(srcRoot, 'apps', 'customer')
    const importRe = /(?:import|export)\s+(?:[^'"]*from\s+)?['"]([^'"]+)['"]/g

    const adminViolations: string[] = []
    for (const file of walkTsFiles(adminDir)) {
      const code = fs.readFileSync(file, 'utf-8')
      let m: RegExpExecArray | null
      while ((m = importRe.exec(code)) !== null) {
        const spec = m[1]
        if (
          spec.includes('apps/customer') ||
          spec === '@/api/client' ||
          spec.startsWith('@/api/queries/') ||
          spec === '@/shared/authContext' ||
          spec.startsWith('@/pages/')
        ) {
          adminViolations.push(`${path.relative(srcRoot, file)} -> ${spec}`)
        }
      }
    }
    expect(adminViolations).toEqual([])

    const customerViolations: string[] = []
    for (const file of walkTsFiles(customerDir)) {
      const code = fs.readFileSync(file, 'utf-8')
      let m: RegExpExecArray | null
      while ((m = importRe.exec(code)) !== null) {
        const spec = m[1]
        if (spec.includes('apps/admin')) {
          customerViolations.push(`${path.relative(srcRoot, file)} -> ${spec}`)
        }
      }
    }
    expect(customerViolations).toEqual([])

    // Legacy mixed admin files must remain deleted
    expect(fs.existsSync(path.join(srcRoot, 'pages', 'AdminPage.tsx'))).toBe(false)
    expect(fs.existsSync(path.join(srcRoot, 'api', 'queries', 'admin.ts'))).toBe(false)
  })
})
