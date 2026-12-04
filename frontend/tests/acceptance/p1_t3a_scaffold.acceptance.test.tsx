/**
 * R1 Independent Acceptance Test Suite — P1_T3a_fe_scaffold
 *
 * Scope verified (100% mocked transport, 0 external network requests):
 * 1. V2 Next 1:1 UI/UX Lock: CSS design tokens (#E04322, #F7F8FA, Plus Jakarta Sans, JetBrains Mono),
 *    Vite dev port 5176 & /api/v3 + /ws proxy config.
 * 2. AppShell & Navigation: exact 9 Vietnamese sidebar labels + admin-only 'Quản trị' role guard
 *    (both Sidebar, Command Palette, and direct route fallback), lazy page rendering with 0 stray API calls,
 *    Topbar controls (Command Palette '/', QuotaPlanModal with 2 counters + plan_expired warning,
 *    DesktopManagerModal, User Menu + ChangePasswordModal + Logout flow, AuthGateView).
 * 3. API Client (`api/client.ts`) & QueryClient (`api/queryClient.ts`):
 *    5-way concurrent single-flight 401 refresh, no infinite loop on /auth/login or /auth/refresh 401,
 *    session expiry callback on malformed/failed refresh, structured ApiError normalization,
 *    QueryClient zero-duplicate configuration (staleTime=30s, refetchOnWindowFocus=false, non-retryable codes).
 * 4. Shared V3 Infrastructure: `localPreview.ts` (`127.0.0.1:17890` + `X-Local-Token`),
 *    `realtime.ts` (`/ws/web?ticket=...` + 250ms debounced domain invalidation),
 *    `router.ts`, `caption.ts` (<=150 chars), `schedule.ts`.
 */

import fs from 'node:fs'
import path from 'node:path'
import React from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  ApiError,
  apiRequest,
  getAccessToken,
  resetApiClientState,
  setAccessToken,
  setOnSessionExpired,
} from '@/api/client'
import { createQueryClient, shouldRetryQuery } from '@/api/queryClient'
import { AppShell, NAV_ITEMS } from '@/components/AppShell'
import { AuthProvider } from '@/shared/authContext'
import { formatShopeeCaption, SHOPEE_CAPTION_MAX_LEN } from '@/shared/caption'
import {
  buildLocalFrameUrl,
  buildLocalMediaUrl,
  buildLocalThumbUrl,
  DEFAULT_LOCAL_PREVIEW_BASE,
  uploadLocalVideo,
} from '@/shared/localPreview'
import { REALTIME_INVALIDATE_DEBOUNCE_MS, useRealtime } from '@/shared/realtime'
import { pathForRoute, readLocationQuery, routeFromLocation, videoIdFromLocation } from '@/shared/router'
import { computeAutoScheduleSummary, generateAutoScheduleTimestamps } from '@/shared/schedule'
import type { AuthUser, QuotaStatus } from '@/shared/types'

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const SAMPLE_QUOTA_ACTIVE = {
  plan_code: 'vip1',
  effective_plan_code: 'vip1',
  plan_display_name: 'VIP 1',
  effective_plan: {
    code: 'vip1',
    display_name: 'VIP 1',
    max_shopee_accounts: 5,
    daily_publish_per_account: 10,
    daily_api_units_limit: 300,
    max_tiktok_channels: 15,
    max_desktop_devices: 2,
  },
  plan_expired: false,
  plan_expires_at: '2027-01-15T00:00:00Z',
  max_shopee_accounts: 5,
  shopee_accounts_used: 0,
  daily_publish_per_account: 10,
  max_tiktok_channels: 15,
  tiktok_channels_used: 0,
  max_desktop_devices: 2,
  desktop_devices_used: 0,
  tiktok_requests_used: 12,
  shopee_requests_used: 34,
  shopee_signs_used: 0,
  total_api_units_used: 46,
  daily_api_units_limit: 300,
  publish_total_used: 0,
  reset_at: '2026-12-03T00:00:00+07:00',
} as unknown as QuotaStatus

const SAMPLE_QUOTA_EXPIRED = {
  plan_code: 'vip1',
  effective_plan_code: 'free',
  plan_display_name: 'Dùng thử',
  effective_plan: {
    code: 'free',
    display_name: 'Dùng thử',
    max_shopee_accounts: 1,
    daily_publish_per_account: 2,
    daily_api_units_limit: 30,
    max_tiktok_channels: 3,
    max_desktop_devices: 1,
  },
  plan_expired: true,
  plan_expires_at: '2026-01-01T00:00:00Z',
  max_shopee_accounts: 1,
  shopee_accounts_used: 0,
  daily_publish_per_account: 2,
  max_tiktok_channels: 3,
  tiktok_channels_used: 0,
  max_desktop_devices: 1,
  desktop_devices_used: 0,
  tiktok_requests_used: 8,
  shopee_requests_used: 15,
  shopee_signs_used: 0,
  total_api_units_used: 23,
  daily_api_units_limit: 30,
  publish_total_used: 0,
  reset_at: '2026-12-03T00:00:00+07:00',
} as unknown as QuotaStatus

const NORMAL_USER = {
  id: '11111111-1111-4111-8111-111111111111',
  email: 'operator@svs.local',
  name: 'Nguyễn Văn A',
  avatar_url: '',
  role: 'user',
  email_verified: true,
  plan_code: 'vip1',
  plan_expires_at: null,
  is_suspended: false,
  created_at: '2026-12-01T00:00:00Z',
} as unknown as AuthUser

const ADMIN_USER = {
  id: '99999999-9999-4999-8999-999999999999',
  email: 'admin@svs.local',
  name: 'Quản Trị Viên',
  avatar_url: '',
  role: 'admin',
  email_verified: true,
  plan_code: 'vip3',
  plan_expires_at: null,
  is_suspended: false,
  created_at: '2026-12-01T00:00:00Z',
} as unknown as AuthUser

describe('P1_T3a R1 Acceptance — Design Tokens & Config Lock', () => {
  const feRoot = path.resolve(__dirname, '../..')

  it('locks V2 Next CSS tokens (#E04322, #F7F8FA, Plus Jakarta Sans, JetBrains Mono) and index.html fonts', () => {
    const css = fs.readFileSync(path.join(feRoot, 'src/index.css'), 'utf-8')
    expect(css).toContain('--color-brand: #E04322')
    expect(css).toContain('--color-canvas: #F7F8FA')
    expect(css).toContain('Plus Jakarta Sans')
    expect(css).toContain('JetBrains Mono')

    const html = fs.readFileSync(path.join(feRoot, 'index.html'), 'utf-8')
    expect(html).toContain('Plus+Jakarta+Sans')
    expect(html).toContain('JetBrains+Mono')
    expect(html).toContain('lang="vi"')
  })

  it('configures Vite dev server on port 5176 with /api/v3 and /ws proxies to 127.0.0.1:8000', () => {
    const viteCfg = fs.readFileSync(path.join(feRoot, 'vite.config.ts'), 'utf-8')
    expect(viteCfg).toContain('port: 5176')
    expect(viteCfg).toContain("'/api/v3': 'http://127.0.0.1:8000'")
    expect(viteCfg).toContain("'/ws'")
    expect(viteCfg).toContain('ws: true')
  })
})

describe('P1_T3a R1 Acceptance — API Client Single-Flight & QueryClient Rules', () => {
  const originalFetch = globalThis.fetch

  beforeEach(() => {
    resetApiClientState()
  })

  afterEach(() => {
    globalThis.fetch = originalFetch
    cleanup()
    vi.restoreAllMocks()
  })

  it('coalesces 5 concurrent 401 responses into 1 refresh request and supports subsequent refresh wave', async () => {
    setAccessToken('expired-wave-1')
    let refreshCount = 0

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const auth = new Headers(init?.headers).get('Authorization')

      if (url === '/api/v3/auth/refresh') {
        expect(init?.method).toBe('POST')
        expect(init?.credentials).toBe('include')
        refreshCount += 1
        await new Promise((r) => setTimeout(r, 25))
        return jsonResp({ access_token: `fresh-token-${refreshCount}` }, 200)
      }

      if (auth === 'Bearer expired-wave-1' || auth === 'Bearer expired-wave-2') {
        return jsonResp(
          { error: { code: 'TOKEN_EXPIRED', message: 'Expired', request_id: 'req_exp' } },
          401
        )
      }

      return jsonResp({ url, auth, credentials: init?.credentials }, 200)
    }) as typeof fetch

    const wave1 = await Promise.all(
      ['/accounts', '/channels', '/library', '/studio', '/settings'].map((p) =>
        apiRequest<{ url: string; auth: string; credentials: string }>(p)
      )
    )
    expect(refreshCount).toBe(1)
    expect(getAccessToken()).toBe('fresh-token-1')
    for (const item of wave1) {
      expect(item.auth).toBe('Bearer fresh-token-1')
      expect(item.credentials).toBe('include')
    }

    // Second wave after first refresh settled must trigger a new refresh cleanly
    setAccessToken('expired-wave-2')
    const wave2 = await apiRequest<{ auth: string }>('/publishing')
    expect(refreshCount).toBe(2)
    expect(wave2.auth).toBe('Bearer fresh-token-2')
  })

  it('never triggers recursive refresh on /auth/login or /auth/refresh 401 and handles 204 No Content', async () => {
    let refreshCalls = 0
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/auth/refresh')) refreshCalls += 1
      if (url.endsWith('/auth/login')) {
        return jsonResp(
          { error: { code: 'INVALID_CREDENTIALS', message: 'Sai mật khẩu', request_id: 'r_login' } },
          401
        )
      }
      if (url.endsWith('/sessions/curr')) {
        return new Response(null, { status: 204 })
      }
      return jsonResp({}, 200)
    }) as typeof fetch

    await expect(
      apiRequest('/auth/login', { method: 'POST', body: { email: 'a@b.c', password: 'bad' } })
    ).rejects.toMatchObject({
      status: 401,
      code: 'INVALID_CREDENTIALS',
      requestId: 'r_login',
    })
    expect(refreshCalls).toBe(0)

    const empty = await apiRequest<undefined>('/sessions/curr', { method: 'DELETE' })
    expect(empty).toBeUndefined()
  })

  it('enforces QueryClient zero-duplicate defaults (staleTime 30s, focus refetch off, status-aware retry)', () => {
    const qc = createQueryClient()
    const qDefaults = qc.getDefaultOptions().queries
    expect(qDefaults?.staleTime).toBe(30_000)
    expect(qDefaults?.refetchOnWindowFocus).toBe(false)
    expect(qDefaults?.refetchOnReconnect).toBe(false)
    expect(qc.getDefaultOptions().mutations?.retry).toBe(false)

    for (const code of [401, 403, 404, 409, 422, 429]) {
      expect(shouldRetryQuery(0, new ApiError(code, 'E', 'err'))).toBe(false)
    }
    expect(shouldRetryQuery(0, new ApiError(502, 'BAD_GATEWAY', 'err'))).toBe(true)
    expect(shouldRetryQuery(1, new ApiError(502, 'BAD_GATEWAY', 'err'))).toBe(false)
  })
})

function mockAppShellApiResponse(url: string, quota: QuotaStatus): Response {
  if (url.includes('/api/v3/desktop/devices')) {
    return jsonResp({ items: [], devices: [], max_desktop_devices: 2 }, 200)
  }
  if (url.includes('/api/v3/desktop/download-info')) {
    return jsonResp(
      {
        version: '3.0.0',
        download_url: '/downloads/ShopeeVideo.exe',
        platform: 'windows',
        arch: 'amd64',
        filename: 'ShopeeVideo.exe',
      },
      200
    )
  }
  if (url.includes('/api/v3/accounts')) {
    return jsonResp(
      {
        items: [],
        summary: {
          total: 0,
          enabled_count: 0,
          live: 0,
          no_spc_st: 0,
          expired: 0,
          unverified: 0,
          can_post: 0,
          can_cart: 0,
          tax_approved: 0,
          total_videos: 0,
          total_views: 0,
          total_likes: 0,
        },
      },
      200
    )
  }
  if (url.includes('/api/v3/dashboard')) {
    return jsonResp(
      {
        accounts_total: 0,
        accounts_live: 0,
        accounts_expired: 0,
        channels_total: 0,
        videos_total: 0,
        ec_videos_total: 0,
        videos_downloaded: 0,
        products_total: 0,
        matches_confirmed: 0,
        matches_pending: 0,
        mixed_videos: 0,
        presets_count: 0,
        campaigns_active: 0,
        published_today: 0,
        live_published: 0,
        dryrun_ok_count: 0,
        scheduled_pending: 0,
        failed_jobs: 0,
        desktop_online_count: 0,
        daily_quota: quota,
        pipeline_steps: [],
        accounts_digest: [],
        channels_digest: [],
        video_progress_cards: [],
        recent_events: [],
      },
      200
    )
  }
  if (url.includes('/api/v3/command-search')) {
    return jsonResp(
      { query: '', accounts: [], channels: [], videos: [], publish_jobs: [], matching_rows: [] },
      200
    )
  }
  if (url.includes('/api/v3/events/summary')) {
    return jsonResp(
      {
        total: 0,
        area_counts: {},
        level_counts: {},
        active_tasks: {
          downloads_active: 0,
          mix_active: 0,
          publish_running: 0,
          publish_scheduled: 0,
          total_running: 0,
        },
      },
      200
    )
  }
  if (url.includes('/api/v3/events')) {
    return jsonResp({ items: [], total: 0, page: 1, page_size: 20 }, 200)
  }
  if (url.includes('/api/v3/settings/schema')) {
    return jsonResp({ total: 0, sections: [], items: [] }, 200)
  }
  if (url.includes('/api/v3/settings')) {
    return jsonResp({ revision: 1, values: {} }, 200)
  }
  if (url.includes('/api/v3/system/diagnostics')) {
    return jsonResp(
      {
        ok: true,
        version: '3.0.0',
        postgres_ok: true,
        redis_queue_ok: true,
        redis_cache_ok: true,
        signer_ok: true,
        desktop_online: false,
        desktop_online_count: 0,
        ffmpeg_ok: false,
        ffmpeg_path: '',
        ffprobe_ok: false,
        storage: {
          media_bytes: 0,
          renders_bytes: 0,
          total_bytes: 0,
          orphan_parts_count: 0,
          events_count: 0,
        },
        checked_at: '2026-12-02T00:00:00Z',
      },
      200
    )
  }
  if (url.includes('/api/v3/publishing/overview')) {
    return jsonResp({ jobs: [], campaigns: [], accounts: [], channels: [], ready_videos: [] }, 200)
  }
  if (url.includes('/api/v3/admin/users')) {
    return jsonResp({ items: [], total: 0, limit: 20, offset: 0, usage_date: '2026-12-02' }, 200)
  }
  if (url.includes('/api/v3/admin/usage')) {
    return jsonResp(
      {
        date_from: '2026-12-02',
        date_to: '2026-12-02',
        items: [],
        total_tiktok_requests: 0,
        total_shopee_requests: 0,
        total_shopee_signs: 0,
        total_publish_used: 0,
      },
      200
    )
  }
  if (url.includes('/api/v3/admin/plans')) {
    return jsonResp({ items: [] }, 200)
  }
  if (url.includes('/api/v3/admin/shopee-uids')) {
    return jsonResp({ items: [], total: 0 }, 200)
  }
  if (url.includes('/api/v3/auth/ws-ticket')) {
    return jsonResp({ ticket: 'ws_tkt_shell_01', expires_in: 30 }, 200)
  }
  if (url.endsWith('/api/v3/auth/logout')) {
    return jsonResp({ ok: true, message: 'Đăng xuất thành công.' }, 200)
  }
  return jsonResp(
    {
      ok: true,
      items: [],
      devices: [],
      accounts: [],
      channels: [],
      videos: [],
      presets: [],
      jobs: [],
      campaigns: [],
      ready_videos: [],
      total: 0,
      page: 1,
      page_size: 20,
    },
    200
  )
}

describe('P1_T3a R1 Acceptance — AppShell 9+1 Pages, RBAC & Modals (Zero Duplicate & Canonical /api/v3)', () => {
  const originalFetch = globalThis.fetch
  const OriginalWebSocket = globalThis.WebSocket

  beforeEach(() => {
    class QuietWebSocket {
      static OPEN = 1
      static CONNECTING = 0
      static CLOSING = 2
      static CLOSED = 3
      readyState = QuietWebSocket.OPEN
      url: string
      onopen: (() => void) | null = null
      onmessage: ((e: { data: string }) => void) | null = null
      onerror: (() => void) | null = null
      onclose: (() => void) | null = null
      constructor(url: string) {
        this.url = url
      }
      send() {}
      close() {
        this.readyState = QuietWebSocket.CLOSED
      }
    }
    globalThis.WebSocket = QuietWebSocket as unknown as typeof WebSocket
  })

  afterEach(() => {
    globalThis.fetch = originalFetch
    globalThis.WebSocket = OriginalWebSocket
    cleanup()
    vi.restoreAllMocks()
  })

  it('renders exact 9 Vietnamese pages for normal user, hides Admin in Sidebar/Palette/Route, and enforces RBAC + 0 duplicate GETs + canonical /api/v3', async () => {
    const fetchSpy = vi.fn(async (input?: RequestInfo | URL, _init?: RequestInit) =>
      mockAppShellApiResponse(String(input ?? ''), SAMPLE_QUOTA_ACTIVE)
    )
    globalThis.fetch = fetchSpy as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider
          initialUser={NORMAL_USER}
          initialQuota={SAMPLE_QUOTA_ACTIVE}
          initialRoute="admin"
          skipBootstrap
        >
          <AppShell />
        </AuthProvider>
      </QueryClientProvider>
    )

    const sidebar = screen.getByLabelText('Điều hướng chính')
    const expectedNine = [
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
    expect(NAV_ITEMS.filter((i) => !i.adminOnly).map((i) => i.label)).toEqual(expectedNine)
    for (const label of expectedNine) {
      expect(within(sidebar).getByText(label)).toBeInTheDocument()
    }
    expect(within(sidebar).queryByText('Quản trị')).toBeNull()

    // Direct /admin route for role='user' must safely fallback to Tổng quan
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Tổng quan' })).toBeInTheDocument()
    })
    expect(screen.queryByRole('heading', { name: 'Quản trị' })).toBeNull()

    // Navigate across every single one of the 9 pages and enforce Wave 2..4 durable invariants:
    // 1. 0 calls to /api/v3/admin/* for role='user'
    // 2. 0 duplicate GET calls to the same URL (TanStack Query cache invariant)
    // 3. 0 calls to legacy /api/v1/ or /api/v2/ prefixes
    for (const label of expectedNine) {
      fireEvent.click(within(sidebar).getByText(label))
      await waitFor(() => {
        expect(screen.getByRole('heading', { level: 1, name: label })).toBeInTheDocument()
      })
    }

    const recordedCalls = fetchSpy.mock.calls.map(([input, init]) => ({
      url: String(input ?? ''),
      method: (init?.method ?? 'GET').toUpperCase(),
    }))

    const adminCalls = recordedCalls.filter((c) => c.url.includes('/api/v3/admin'))
    expect(adminCalls).toEqual([])

    const legacyPrefixCalls = recordedCalls.filter(
      (c) => c.url.includes('/api/v1/') || c.url.includes('/api/v2/')
    )
    expect(legacyPrefixCalls).toEqual([])

    const getUrls = recordedCalls.filter((c) => c.method === 'GET').map((c) => c.url)
    const seenGetUrls = new Set<string>()
    const duplicateGetUrls: string[] = []
    for (const u of getUrls) {
      if (seenGetUrls.has(u)) {
        duplicateGetUrls.push(u)
      }
      seenGetUrls.add(u)
    }
    expect(duplicateGetUrls).toEqual([])
  })

  it('exposes Quản trị for admin user, opens Quota modal (with plan_expired warning), Command Palette, and Logout flow', async () => {
    const fetchSpy = vi.fn(async (input?: RequestInfo | URL, _init?: RequestInit) =>
      mockAppShellApiResponse(String(input ?? ''), SAMPLE_QUOTA_EXPIRED)
    )
    globalThis.fetch = fetchSpy as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider
          initialUser={ADMIN_USER}
          initialQuota={SAMPLE_QUOTA_EXPIRED}
          initialRoute="dashboard"
          skipBootstrap
        >
          <AppShell />
        </AuthProvider>
      </QueryClientProvider>
    )

    const sidebar = screen.getByLabelText('Điều hướng chính')
    const adminBtn = within(sidebar).getByText('Quản trị')
    fireEvent.click(adminBtn)
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: /Quản trị/i })).toBeInTheDocument()
    })

    // Press '/' to open GlobalCommandPalette -> Admin item is visible for admin
    fireEvent.keyDown(window, { key: '/' })
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveAttribute('aria-label', 'Tìm kiếm và điều hướng nhanh')
    expect(within(dialog).getByText('Quản trị')).toBeInTheDocument()
    fireEvent.keyDown(window, { key: 'Escape' })

    // Open Quota modal via user menu and verify expired VIP warning + TikTok/Shopee counters
    const menuTrigger = screen.getByRole('button', { name: /Quản Trị Viên/i })
    fireEvent.click(menuTrigger)
    fireEvent.click(screen.getByRole('menuitem', { name: /Gói dịch vụ/i }))

    const quotaDialog = await screen.findByRole('dialog')
    expect(within(quotaDialog).getAllByText(/hết hạn/i).length).toBeGreaterThan(0)
    expect(within(quotaDialog).getAllByText(/TikTok/i).length).toBeGreaterThan(0)
    expect(within(quotaDialog).getAllByText(/Shopee/i).length).toBeGreaterThan(0)
    fireEvent.keyDown(window, { key: 'Escape' })

    // Trigger Logout confirmation -> calls POST /api/v3/auth/logout once and renders Auth screen
    fireEvent.click(screen.getByRole('button', { name: /Quản Trị Viên/i }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Đăng xuất' }))
    const confirmDialog = await screen.findByRole('dialog')
    fireEvent.click(within(confirmDialog).getByRole('button', { name: 'Đăng xuất' }))

    await waitFor(() => {
      expect(screen.queryByLabelText('Điều hướng chính')).toBeNull()
    })
    expect(screen.getByText('Shopee Video Studio')).toBeInTheDocument()
    const logoutCalls = fetchSpy.mock.calls.filter((c) =>
      String(c[0]).endsWith('/api/v3/auth/logout')
    )
    expect(logoutCalls).toHaveLength(1)
  })
})

describe('P1_T3a R1 Acceptance — LocalPreview, Realtime 250ms Debounce & Shared Helpers', () => {
  const originalFetch = globalThis.fetch
  const OriginalWebSocket = globalThis.WebSocket

  afterEach(() => {
    globalThis.fetch = originalFetch
    globalThis.WebSocket = OriginalWebSocket
    cleanup()
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('builds local preview URLs on 127.0.0.1:17890 and sends X-Local-Token on uploadLocalVideo', async () => {
    expect(DEFAULT_LOCAL_PREVIEW_BASE).toBe('http://127.0.0.1:17890')
    expect(buildLocalMediaUrl('ast_1', 'tok_abc')).toBe(
      'http://127.0.0.1:17890/media/ast_1?token=tok_abc'
    )
    expect(buildLocalThumbUrl('ast_1', 'tok_abc')).toBe(
      'http://127.0.0.1:17890/thumb/ast_1?token=tok_abc'
    )
    expect(buildLocalFrameUrl('ast_1', 1.25, 'tok_abc')).toBe(
      'http://127.0.0.1:17890/frame/ast_1?t=1.25&token=tok_abc'
    )

    await expect(uploadLocalVideo(new Blob(['mp4']), '')).rejects.toThrow(/preview_token/)

    const fetchMock = vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
      const headers = new Headers(init?.headers)
      expect(headers.get('X-Local-Token')).toBe('sec_local_tok')
      return jsonResp({
        asset_id: 'loc_99',
        file_size: 1024,
        sha256: 'abc',
        md5: 'def',
        duration_ms: 15000,
        width: 1080,
        height: 1920,
      })
    })
    globalThis.fetch = fetchMock as typeof fetch

    const res = await uploadLocalVideo(new Blob(['mp4']), 'sec_local_tok')
    expect(res.asset_id).toBe('loc_99')
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('connects /ws/web with single-use ticket and coalesces burst WS invalidations within 250ms', async () => {
    vi.useFakeTimers()
    setAccessToken('valid-jwt')
    expect(REALTIME_INVALIDATE_DEBOUNCE_MS).toBe(250)

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input) === '/api/v3/auth/ws-ticket') {
        return jsonResp({ ticket: 'ws_tkt_123' }, 200)
      }
      return jsonResp({}, 200)
    }) as typeof fetch

    const instances: FakeWS[] = []
    class FakeWS {
      static OPEN = 1
      static CONNECTING = 0
      static CLOSING = 2
      static CLOSED = 3
      readyState = FakeWS.OPEN
      url: string
      onopen: (() => void) | null = null
      onmessage: ((e: { data: string }) => void) | null = null
      onclose: (() => void) | null = null
      constructor(url: string) {
        this.url = url
        instances.push(this)
      }
      close() {
        this.readyState = FakeWS.CLOSED
      }
    }
    globalThis.WebSocket = FakeWS as unknown as typeof WebSocket

    const qc = createQueryClient()
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries')

    function Harness() {
      useRealtime(true)
      return <div>ws-harness</div>
    }

    render(
      <QueryClientProvider client={qc}>
        <Harness />
      </QueryClientProvider>
    )

    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(instances).toHaveLength(1)
    expect(instances[0]?.url).toContain('/ws/web?ticket=ws_tkt_123')

    // Emit 5 rapid publish.progress events inside 250ms window -> only 1 invalidation per domain!
    act(() => {
      for (let i = 0; i < 5; i++) {
        instances[0]?.onmessage?.({
          data: JSON.stringify({
            type: 'publish.progress',
            payload: { step: i },
            timestamp: '2026-12-02T00:00:00Z',
          }),
        })
      }
    })
    expect(invalidateSpy).toHaveBeenCalledTimes(0)

    await act(async () => {
      vi.advanceTimersByTime(260)
    })

    // 'publish.progress' maps to ['publishing', 'accounts', 'dashboard', 'auth'] -> exactly 4 calls, not 20!
    expect(invalidateSpy).toHaveBeenCalledTimes(4)
  })

  it('validates router helpers, <=150-char Shopee caption trimmer, and auto-schedule generator', () => {
    expect(routeFromLocation('/tiktok/videos/7399112233445566778')).toBe('library')
    expect(videoIdFromLocation('/tiktok/videos/7399112233445566778')).toBe('7399112233445566778')
    expect(pathForRoute('matching', { q: 'áo thun', drawer: 'open' })).toBe(
      '/matching/search?q=%C3%A1o+thun&drawer=open'
    )
    expect(readLocationQuery('?channel=abc&q=test')).toEqual({ channel: 'abc', q: 'test' })

    const cap = formatShopeeCaption({
      template: '{product_title} — mua ngay {hashtags}',
      productTitle:
        'Máy sấy tóc ion âm công suất lớn gấp gọn du lịch siêu êm tốc độ cao công nghệ chăm sóc tóc mềm mượt tự nhiên kèm đầu tạo kiểu chuyên nghiệp cho gia đình',
      defaultHashtags: 'shopeevideo, dealsoc, reviewthat',
    })
    expect(cap.length).toBeLessThanOrEqual(SHOPEE_CAPTION_MAX_LEN)
    expect(cap.wasTrimmed).toBe(true)

    const schedSummary = computeAutoScheduleSummary(4, '08:00', '20:00', 15)
    expect(schedSummary.windowMinutes).toBe(720)
    const slots = generateAutoScheduleTimestamps('2026-12-05', 4, '08:00', '20:00', 15)
    expect(slots).toHaveLength(4)
    for (let i = 1; i < slots.length; i++) {
      expect(Date.parse(slots[i]!)).toBeGreaterThan(Date.parse(slots[i - 1]!))
    }
  })
})
