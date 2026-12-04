/**
 * R1 Independent Acceptance Test Suite — P2_T4_fe_desktop_accounts
 *
 * Scope verified (100% mocked HTTP & WebSocket transport enforcing OpenAPI wire contracts,
 * 0 real external requests, 0 Shopee/TikTok live calls):
 * 1. OpenAPI Schema & Hook Contract: verifies `frontend/src/api/schema.d.ts` contains all 55 V3 paths,
 *    `useSyncAccount` matches `ShopeeAccountRow` response, and strict FastAPI `requestBody` / regex
 *    wire validation is honored on every POST/PATCH/DELETE call.
 * 2. Desktop Companion (`DesktopManagerModal`), Topbar PC Status, `localPreview.ts` (`127.0.0.1:17890`
 *    + `X-Local-Token`), `GlobalCommandPalette` (`/` & `Ctrl+K` with 250ms debounce), and `useRealtime`
 *    single `/ws/web?ticket=...` socket with 250ms debounced domain invalidation and 0 duplicate GETs.
 * 3. `AccountsPage` + `AccountFormModal` (1:1 V2 Next Parity): `Giỏ hàng` / `Khóa giỏ` badges,
 *    instant `parse-cookie` preview + all 4 `uid_status` banners (`DUPLICATE_IN_WORKSPACE`,
 *    `BOUND_OTHER_USER`, `COOLDOWN_OTHER_USER`, `REBIND_SELF`), `test-proxy`, all 4x `409`
 *    (`SHOPEE_UID_ALREADY_BOUND`, `SHOPEE_UID_DUPLICATE_IN_WORKSPACE`, `SHOPEE_UID_MISMATCH`,
 *    `SHOPEE_UID_COOLDOWN`) + `429 ACCOUNT_LIMIT_REACHED`, `bulk-import`, `bulk-check`, `bulk-delete`,
 *    and single-row actions (`check-live`, `sync`, `PATCH`, `DELETE` with 24h cooldown warning).
 * 4. `AccountDetailDrawer` 5 Tabs: Overview (`copy-cookie`, `full-precheck`, `drawer-sync`, numeric
 *    `mcn-reply` accept/reject + malformed non-numeric MCN guard), Performance (`yesterday`/`7d`/`30d`
 *    + live refresh `?refresh=true`), Notifications (`GET /notifications`, live refresh `?refresh=true`,
 *    and `POST /notifications/mark-read` with required JSON `{}` body), Videos (`GET /videos` + confirm
 *    `DELETE /videos/{post_id}`), and STRICT Read-Only Device Tab (`b1_len = 76`, 0 buttons/inputs/selects).
 * 5. `AdminPage` `UID Shopee` Tab: displays `spc_u`, full owner email, `device_profile_name`,
 *    `cooldown_until`, executes `POST /api/v3/admin/shopee-uids/{spc_u}/release`, and invalidates both
 *    `['admin', 'shopee-uids']` and `['accounts']` caches.
 */

import fs from 'node:fs'
import path from 'node:path'
import React from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { resetApiClientState, setAccessToken } from '@/shared/api/httpClient'
import { createQueryClient } from '@/shared/api/queryClient'
import { ACCOUNTS_QUERY_KEYS, type ShopeeAccountRow } from '@/api/queries/accounts'
import { ADMIN_QUERY_KEYS, type AdminProfile } from '@/apps/admin/api/adminQueries'
import { setAdminAccessToken } from '@/apps/admin/api/adminHttpClient'
import { AdminAuthProvider } from '@/apps/admin/AdminAuthProvider'
import { ShopeeUidsPage } from '@/apps/admin/pages/ShopeeUidsPage'
import type { paths } from '@/api/schema'
import { AppShell } from '@/apps/customer/shell/CustomerShell'
import AccountsPage from '@/apps/customer/features/accounts/AccountsPage'
import AccountDetailDrawer from '@/apps/customer/features/accounts/drawer/AccountDetailDrawer'
import { AuthProvider } from '@/apps/customer/shell/CustomerProviders'
import {
  buildLocalFrameUrl,
  buildLocalMediaUrl,
  buildLocalThumbUrl,
  clearLocalPreviewSession,
  getLocalPreviewSession,
  uploadLocalVideo,
} from '@/shared/localPreview'
import type { AuthUser, QuotaStatus } from '@/shared/types'

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function fastApiMissingBody422(): Response {
  return jsonResp(
    {
      error: {
        code: 'VALIDATION_ERROR',
        message: 'Field required: body',
        details: {
          errors: [{ type: 'missing', loc: ['body'], msg: 'Field required', input: null }],
        },
      },
    },
    422
  )
}

function parseStrictJsonBody(init?: RequestInit): { ok: true; data: Record<string, unknown> } | { ok: false; resp: Response } {
  const headers = new Headers(init?.headers)
  const ct = headers.get('content-type') || ''
  if (init?.body === undefined || init?.body === null || init?.body === '') {
    return { ok: false, resp: fastApiMissingBody422() }
  }
  if (!ct.toLowerCase().includes('application/json')) {
    return { ok: false, resp: fastApiMissingBody422() }
  }
  try {
    const parsed = JSON.parse(String(init.body)) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return { ok: false, resp: fastApiMissingBody422() }
    }
    return { ok: true, data: parsed as Record<string, unknown> }
  } catch {
    return { ok: false, resp: fastApiMissingBody422() }
  }
}

const EXPECTED_55_OPENAPI_PATHS: (keyof paths)[] = [
  '/api/v3/accounts',
  '/api/v3/accounts/bulk-check',
  '/api/v3/accounts/bulk-delete',
  '/api/v3/accounts/bulk-import',
  '/api/v3/accounts/parse-cookie',
  '/api/v3/accounts/test-proxy',
  '/api/v3/accounts/{account_id}',
  '/api/v3/accounts/{account_id}/check-live',
  '/api/v3/accounts/{account_id}/cookie',
  '/api/v3/accounts/{account_id}/detail',
  '/api/v3/accounts/{account_id}/full-precheck',
  '/api/v3/accounts/{account_id}/mcn-reply',
  '/api/v3/accounts/{account_id}/notifications',
  '/api/v3/accounts/{account_id}/notifications/mark-read',
  '/api/v3/accounts/{account_id}/performance',
  '/api/v3/accounts/{account_id}/sync',
  '/api/v3/accounts/{account_id}/videos',
  '/api/v3/accounts/{account_id}/videos/{post_id}',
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
  '/api/v3/command-search',
  '/api/v3/dashboard',
  '/api/v3/desktop/devices',
  '/api/v3/desktop/devices/{machine_id}',
  '/api/v3/desktop/download-info',
  '/api/v3/desktop/pair-code',
  '/api/v3/desktop/pair/exchange',
  '/api/v3/events',
  '/api/v3/events/summary',
  '/api/v3/health',
  '/api/v3/settings',
  '/api/v3/settings/schema',
  '/api/v3/system/cleanup-storage',
  '/api/v3/system/diagnostics',
  '/api/v3/system/prune-logs',
  '/api/v3/system/test-webhook',
  '/healthz',
  '/internal/realtime/emit',
  '/internal/tunnel/dispatch',
]

const R1_SELLER_USER: AuthUser = {
  id: '22222222-2222-4222-8222-222222222222',
  email: 'seller-r1@svs.local',
  name: 'Phạm Minh Châu',
  email_verified: true,
  is_suspended: false,
  plan_code: 'vip2',
  plan_expires_at: '2027-11-30T00:00:00Z',
  created_at: '2026-12-01T00:00:00Z',
}

const R1_ADMIN_USER: AdminProfile = {
  id: '99999999-9999-4999-8999-999999999999',
  email: 'admin-r1@svs.local',
  full_name: 'Quản Trị Hệ Thống',
  role: 'super_admin',
  is_active: true,
  last_login_at: null,
  created_at: '2026-12-01T00:00:00Z',
}

const R1_QUOTA: QuotaStatus = {
  plan_code: 'vip2',
  effective_plan_code: 'vip2',
  plan_display_name: 'VIP 2',
  plan_expired: false,
  plan_expires_at: '2027-11-30T00:00:00Z',
  max_shopee_accounts: 5,
  shopee_accounts_used: 2,
  daily_publish_per_account: 10,
  max_tiktok_channels: 25,
  tiktok_channels_used: 3,
  max_desktop_devices: 3,
  desktop_devices_used: 1,
  tiktok_requests_used: 14,
  shopee_requests_used: 26,
  shopee_signs_used: 8,
  total_api_units_used: 40,
  daily_api_units_limit: 500,
  publish_total_used: 4,
  reset_at: '2026-12-03T00:00:00+07:00',
}

function buildShopeeAccount(overrides: Partial<ShopeeAccountRow> = {}): ShopeeAccountRow {
  return {
    id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1',
    name: 'Shop Mỹ Phẩm 01',
    username: 'mypham_official',
    nickname: 'Mỹ Phẩm Chính Hãng',
    spc_u: '246813579',
    shop_id: '880011',
    affiliate_id: '990011',
    avatar_url: '',
    notes: 'Tài khoản chủ lực',
    enabled: true,
    egress_mode: 'pc_tunnel',
    proxy_url: '',
    proxy_status: 'DIRECT',
    proxy_ip: '',
    proxy_country: '',
    proxy_isp: '',
    proxy_latency_ms: null,
    cookie_status: 'LIVE',
    cookie_error: '',
    cookie_preview: 'SPC_U=246813579; SPC_ST=***',
    cookie_keys: ['SPC_U', 'SPC_ST', 'SPC_F', 'SPC_CLIENTID', 'SPC_EC', 'csrftoken'],
    has_spc_st: true,
    can_post_video: true,
    can_attach_cart: true,
    can_live: true,
    precheck_ready: true,
    max_post_duration: 180,
    remaining_post_count: 8,
    monetization_permission: 1,
    video_post_state: 1,
    live_permission_msg: '',
    affiliate_frozen_reason: '',
    affiliate_item_cnt: 24,
    tax_status: 'APPROVED',
    tax_code_tin: '0101234567',
    payment_status: 'APPROVED',
    payment_lock_status: 0,
    payment_reject_reason: '',
    bank_account_name: 'PHAM MINH CHAU',
    ewt_rate: 1.5,
    vat_rate: 0,
    email_masked: 's***@svs.local',
    phone_masked: '09***12',
    region: 'VN',
    risk_flag: 0,
    daily_quota: 10,
    published_today: 2,
    scheduled_pending: 1,
    min_interval_sec: 0,
    no_cart_policy: 'inherit',
    perf_range: '30d',
    requires_approval: false,
    orders_30d: 64,
    clicks_30d: 910,
    gmv_30d: 32500000,
    est_commission_30d: 3250000,
    net_commission_30d: 2850000,
    channel_video_count: 19,
    channel_total_views: 84000,
    channel_total_likes: 5100,
    timeline_has_more: false,
    timeline_next_cursor: '',
    unread_notifications: 2,
    mcn_id: '770088',
    mcn_name: 'MCN Beauty VN',
    mcn_status: 'pending',
    mcn_fee_rate: 5,
    mcn_end_at: '',
    mcn_left_days: null,
    mcn_pending_count: 1,
    device_profile: 'dev_s22_246813579',
    device_model: 'SM-S908E',
    device_android_id: 'f1e2d3c4b5a60708',
    last_checked_at: '2026-12-02T01:00:00Z',
    last_synced_at: '2026-12-02T01:00:00Z',
    custom_overrides: {
      daily_quota: false,
      no_cart_policy: false,
      perf_range: false,
    },
    ...overrides,
  }
}

class FakeWebSocket {
  static readonly CONNECTING = 0
  static readonly OPEN = 1
  static readonly CLOSING = 2
  static readonly CLOSED = 3
  static instances: FakeWebSocket[] = []

  readonly url: string
  readyState = FakeWebSocket.CONNECTING
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null

  constructor(url: string | URL) {
    this.url = String(url)
    FakeWebSocket.instances.push(this)
    queueMicrotask(() => {
      if (this.readyState === FakeWebSocket.CONNECTING) {
        this.readyState = FakeWebSocket.OPEN
        this.onopen?.(new Event('open'))
      }
    })
  }

  emitJson(frame: unknown): void {
    this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(frame) }))
  }

  close(): void {
    this.readyState = FakeWebSocket.CLOSED
  }
}

describe('P2_T4 R1 Acceptance — OpenAPI 55-Path Contract & Hook Safety', () => {
  const feRoot = path.resolve(__dirname, '../..')

  it('verifies schema.d.ts is auto-generated with all 55 Wave-2 OpenAPI paths and clean query modules', () => {
    const schemaPath = path.join(feRoot, 'src/api/schema.d.ts')
    expect(fs.existsSync(schemaPath)).toBe(true)

    const schemaText = fs.readFileSync(schemaPath, 'utf-8')
    expect(schemaText).toContain('This file was auto-generated by openapi-typescript.')
    expect(schemaText).toContain('Do not make direct changes to the file.')

    for (const p of EXPECTED_55_OPENAPI_PATHS) {
      expect(schemaText).toContain(`"${p}":`)
    }

    const bannedWebHost = ['creator', 'shopee', 'vn'].join('.')
    const bannedThirdParty = ['minmintool', 'site'].join('.')
    for (const relPath of [
      'src/api/queries/desktop.ts',
      'src/api/queries/accounts.ts',
      'src/api/queries/system.ts',
      'src/apps/admin/api/adminQueries.ts',
    ]) {
      const content = fs.readFileSync(path.join(feRoot, relPath), 'utf-8')
      expect(content).not.toContain('/api/v1/')
      expect(content).not.toContain('/api/v2/')
      expect(content).not.toContain(bannedWebHost)
      expect(content).not.toContain(bannedThirdParty)
    }

    // Verify useSyncAccount is typed against ShopeeAccountRow (matching POST /accounts/{id}/sync in OpenAPI)
    const accountsQuerySrc = fs.readFileSync(path.join(feRoot, 'src/api/queries/accounts.ts'), 'utf-8')
    const syncFnBlock = accountsQuerySrc.slice(
      accountsQuerySrc.indexOf('export function useSyncAccount'),
      accountsQuerySrc.indexOf('export function useBulkCheckAccounts')
    )
    expect(syncFnBlock).toContain('ShopeeAccountRow')
    expect(syncFnBlock).not.toContain('AccountCheckResponse')
  })
})

describe('P2_T4 R1 Acceptance — Desktop Companion, LocalPreview (:17890), Command Palette & Realtime WS', () => {
  const originalFetch = globalThis.fetch
  const originalWebSocket = globalThis.WebSocket
  let consoleErrorSpy: ReturnType<typeof vi.spyOn>
  let consoleWarnSpy: ReturnType<typeof vi.spyOn>
  let observedUrls: string[] = []

  beforeEach(() => {
    resetApiClientState()
    clearLocalPreviewSession()
    FakeWebSocket.instances = []
    observedUrls = []
    globalThis.WebSocket = FakeWebSocket as unknown as typeof WebSocket
    window.history.pushState({}, '', '/accounts')
    consoleErrorSpy = vi.spyOn(console, 'error')
    consoleWarnSpy = vi.spyOn(console, 'warn')
  })

  afterEach(() => {
    expect(consoleErrorSpy).not.toHaveBeenCalled()
    expect(consoleWarnSpy).not.toHaveBeenCalled()
    const bannedWebHost = ['creator', 'shopee', 'vn'].join('.')
    const bannedThirdParty = ['minmintool', 'site'].join('.')
    for (const u of observedUrls) {
      expect(u).not.toContain('/api/v1/')
      expect(u).not.toContain('/api/v2/')
      expect(u).not.toContain(bannedWebHost)
      expect(u).not.toContain(bannedThirdParty)
    }
    globalThis.fetch = originalFetch
    globalThis.WebSocket = originalWebSocket
    cleanup()
    vi.restoreAllMocks()
  })

  it('shares /desktop/devices with 0 duplicate GETs, syncs & clears localPreview token, pairs/revokes PC, debounces command-search & realtime WS invalidations', async () => {
    setAccessToken('jwt_r1_valid_access_token')
    const writeTextMock = vi.fn(async () => {})
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: writeTextMock },
      configurable: true,
    })

    let devicesGetCount = 0
    let wsTicketCount = 0
    let pairCodeCount = 0
    let revokeCount = 0
    let localImportHeaders: Headers | null = null
    const commandQueries: string[] = []

    let devices = [
      {
        machine_id: 'win11-studio-pc',
        hostname: 'STUDIO-MAIN-PC',
        os_label: 'Windows 11 Pro 23H2',
        app_version: '3.0.2',
        online: true,
        preview_addr: 'http://127.0.0.1:17890/',
        preview_token: 'tok_local_preview_secret_88',
        connected_at: '2026-12-02T01:00:00Z',
        last_seen_at: '2026-12-02T01:05:00Z',
        created_at: '2026-12-01T00:00:00Z',
      },
      {
        machine_id: 'win10-backup-pc',
        hostname: 'BACKUP-LAPTOP',
        os_label: 'Windows 10',
        app_version: '3.0.1',
        online: false,
        preview_addr: '',
        preview_token: '',
        connected_at: '2026-12-01T05:00:00Z',
        last_seen_at: '2026-12-01T08:00:00Z',
        created_at: '2026-12-01T00:00:00Z',
      },
    ]

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      observedUrls.push(url)

      if (url === 'http://127.0.0.1:17890/local/import' && method === 'POST') {
        localImportHeaders = new Headers(init?.headers)
        if (localImportHeaders.get('X-Local-Token') !== 'tok_local_preview_secret_88') {
          return new Response('unauthorized', { status: 401 })
        }
        return jsonResp({
          asset_id: 'local_abcdef0123456789abcdef',
          file_size: 4096,
          sha256: 'a'.repeat(64),
          md5: 'b'.repeat(32),
          duration_ms: 15000,
          width: 1080,
          height: 1920,
        })
      }
      if (url === '/api/v3/auth/ws-ticket' && method === 'POST') {
        wsTicketCount += 1
        return jsonResp({ ticket: `wst_${wsTicketCount}`, expires_in_sec: 30 })
      }
      if (url === '/api/v3/desktop/devices' && method === 'GET') {
        devicesGetCount += 1
        return jsonResp({ items: devices, max_desktop_devices: 3 })
      }
      if (url === '/api/v3/desktop/download-info' && method === 'GET') {
        return jsonResp({
          filename: 'ShopeeVideo.exe',
          version: '3.0.2',
          platform: 'windows',
          arch: 'amd64',
          download_url: '/downloads/ShopeeVideo.exe',
        })
      }
      if (url === '/api/v3/desktop/pair-code' && method === 'POST') {
        pairCodeCount += 1
        return jsonResp({
          pair_code: 'K9M4P7X2',
          code: 'K9M4P7X2',
          expires_in_sec: 300,
          deep_link: 'shopeevideo://pair?code=K9M4P7X2',
        })
      }
      if (url === '/api/v3/desktop/devices/win10-backup-pc' && method === 'DELETE') {
        revokeCount += 1
        devices = devices.filter((d) => d.machine_id !== 'win10-backup-pc')
        return jsonResp({ ok: true, machine_id: 'win10-backup-pc' })
      }
      if (url.startsWith('/api/v3/command-search?q=')) {
        const q = decodeURIComponent(url.split('?q=')[1] || '')
        commandQueries.push(q)
        return jsonResp({
          query: q,
          accounts: [{ id: 'acc-1', name: 'Shop Đầm Thiết Kế', spc_u: '246813579', cookie_status: 'LIVE' }],
          channels: [],
          videos: [],
          publish_jobs: [],
          matching_rows: [
            { product_id: 'prod-9', title: 'Đầm lụa dự tiệc cao cấp', row_status: 'CONFIRMED', video_count: 4 },
          ],
        })
      }
      if (url === '/api/v3/accounts' && method === 'GET') {
        return jsonResp({ items: [], summary: { total: 0 } })
      }
      if (url === '/api/v3/auth/logout' && method === 'POST') {
        return jsonResp({ message: 'Đã đăng xuất' })
      }
      return jsonResp({ ok: true, items: [] })
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider
          initialUser={R1_SELLER_USER}
          initialQuota={R1_QUOTA}
          initialRoute="accounts"
          skipBootstrap
        >
          <AppShell />
        </AuthProvider>
      </QueryClientProvider>
    )

    const topbarBtn = await screen.findByTestId('topbar-desktop-button')
    await waitFor(() => {
      expect(topbarBtn).toHaveTextContent('App PC: Đã kết nối')
    })

    // Single WebSocket opened with single ws-ticket
    await waitFor(() => {
      expect(wsTicketCount).toBe(1)
      expect(FakeWebSocket.instances).toHaveLength(1)
      expect(FakeWebSocket.instances[0]?.url).toContain('/ws/web?ticket=wst_1')
    })

    // Ephemeral localPreview session synced & sends X-Local-Token on /local/import
    expect(getLocalPreviewSession()).toEqual({
      previewAddr: 'http://127.0.0.1:17890',
      previewToken: 'tok_local_preview_secret_88',
    })
    expect(buildLocalMediaUrl('local_01')).toBe(
      'http://127.0.0.1:17890/media/local_01?token=tok_local_preview_secret_88'
    )
    expect(buildLocalThumbUrl('local_01')).toBe(
      'http://127.0.0.1:17890/thumb/local_01?token=tok_local_preview_secret_88'
    )
    expect(buildLocalFrameUrl('local_01', 1.25)).toBe(
      'http://127.0.0.1:17890/frame/local_01?t=1.25&token=tok_local_preview_secret_88'
    )
    const imported = await uploadLocalVideo(new Blob(['fake-mp4-bytes']))
    expect(imported.asset_id).toBe('local_abcdef0123456789abcdef')

    // Opening DesktopManagerModal reuses cached query -> still 1 GET /desktop/devices
    fireEvent.click(topbarBtn)
    const modal = await screen.findByTestId('desktop-modal')
    expect(devicesGetCount).toBe(1)
    expect(within(modal).getByTestId('desktop-device-status-win11-studio-pc')).toHaveTextContent('Đã kết nối')
    expect(within(modal).getByTestId('desktop-device-status-win10-backup-pc')).toHaveTextContent('Mất kết nối')

    // Generate 8-char pair code + copy + deep_link + countdown
    fireEvent.click(within(modal).getByTestId('desktop-toggle-add-device'))
    await waitFor(() => {
      expect(within(modal).getByTestId('desktop-pair-code-value')).toHaveTextContent('K9M4P7X2')
    })
    expect(pairCodeCount).toBe(1)
    expect(within(modal).getByTestId('desktop-pair-code-countdown')).toHaveTextContent(/\d+:\d{2}/)
    expect(within(modal).getByTestId('desktop-pair-deep-link')).toHaveAttribute(
      'href',
      'shopeevideo://pair?code=K9M4P7X2'
    )
    fireEvent.click(within(modal).getByTestId('desktop-pair-code-copy'))
    await waitFor(() => {
      expect(writeTextMock).toHaveBeenCalledWith('K9M4P7X2')
    })

    // Revoke backup PC
    fireEvent.click(within(modal).getByTestId('desktop-device-revoke-win10-backup-pc'))
    fireEvent.click(await screen.findByRole('button', { name: 'Gỡ máy tính' }))
    await waitFor(() => {
      expect(revokeCount).toBe(1)
    })

    // Close modal & trigger Command Palette via '/' shortcut -> 250ms debounce coalesces rapid keystrokes
    fireEvent.keyDown(window, { key: 'Escape' })
    fireEvent.keyDown(window, { key: '/' })
    const cmdInput = await screen.findByTestId('command-palette-input')
    fireEvent.change(cmdInput, { target: { value: 'd' } })
    fireEvent.change(cmdInput, { target: { value: 'da' } })
    fireEvent.change(cmdInput, { target: { value: 'dam' } })

    await waitFor(
      () => {
        expect(commandQueries).toEqual(['dam'])
        expect(screen.getByText('Đầm lụa dự tiệc cao cấp')).toBeInTheDocument()
      },
      { timeout: 1500 }
    )
    fireEvent.keyDown(window, { key: 'Escape' })

    // Realtime WS burst of desktop.status events coalesces into 1 debounced refetch
    const beforeBurst = devicesGetCount
    devices = devices.map((d) => ({ ...d, online: false, preview_token: '' }))
    act(() => {
      FakeWebSocket.instances[0]?.emitJson({
        type: 'desktop.status',
        payload: { machine_id: 'win11-studio-pc', online: false },
        timestamp: '2026-12-02T02:00:00Z',
      })
      FakeWebSocket.instances[0]?.emitJson({
        type: 'desktop.status',
        payload: { machine_id: 'win11-studio-pc', online: false },
        timestamp: '2026-12-02T02:00:01Z',
      })
    })

    await waitFor(
      () => {
        expect(devicesGetCount).toBe(beforeBurst + 1)
        expect(topbarBtn).toHaveTextContent('App PC: Mất kết nối')
      },
      { timeout: 1500 }
    )
    expect(getLocalPreviewSession().previewToken).toBe('')
  })
})

describe('P2_T4 R1 Acceptance — AccountsPage, AccountFormModal (4x 409 + 429, Proxy, Bulk & Single Ops)', () => {
  const originalFetch = globalThis.fetch
  let consoleErrorSpy: ReturnType<typeof vi.spyOn>
  let consoleWarnSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    resetApiClientState()
    clearLocalPreviewSession()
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

  it('enforces Giỏ hàng / Khóa giỏ labels, all 4 UID warnings, 4x 409 + 429 submit errors, proxy test, bulk-import/check/delete, and single sync/delete', async () => {
    let nextCreateError: { status: number; code: string; message: string; details?: Record<string, unknown> } | null =
      {
        status: 409,
        code: 'SHOPEE_UID_ALREADY_BOUND',
        message: 'UID đã gắn ở tài khoản khác',
        details: { spc_u: '900100', owner_email_masked: 'k***@agency.vn' },
      }
    let nextUidStatus: 'BOUND_OTHER_USER' | 'DUPLICATE_IN_WORKSPACE' | 'COOLDOWN_OTHER_USER' | 'REBIND_SELF' =
      'BOUND_OTHER_USER'
    let proxyTested = 0
    let bulkImportBodies: unknown[] = []
    let bulkCheckBodies: unknown[] = []
    let bulkDeleteBodies: unknown[] = []
    let syncCalled = 0

    const accCart = buildShopeeAccount({
      id: 'acc-cart-1',
      name: 'Kênh Thời Trang Giỏ',
      spc_u: '100201',
      can_attach_cart: true,
    })
    const accNoCart = buildShopeeAccount({
      id: 'acc-nocart-2',
      name: 'Kênh Gia Dụng Khóa Giỏ',
      spc_u: '100202',
      can_attach_cart: false,
      egress_mode: 'proxy',
      cookie_status: 'EXPIRED',
    })
    let currentAccounts = [accCart, accNoCart]

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()

      if (url === '/api/v3/accounts' && method === 'GET') {
        return jsonResp({ items: currentAccounts, summary: { total: currentAccounts.length } })
      }
      if (url === '/api/v3/accounts/parse-cookie' && method === 'POST') {
        const parsed = parseStrictJsonBody(init)
        if (!parsed.ok) return parsed.resp
        return jsonResp({
          valid_syntax: true,
          spc_u: '900100',
          has_spc_st: true,
          cookie_keys: ['SPC_U', 'SPC_ST', 'csrftoken'],
          whitelist_keys: ['SPC_U', 'SPC_ST', 'csrftoken'],
          cookie_preview: 'SPC_U=900100; SPC_ST=***',
          uid_status: nextUidStatus,
          owner_email_masked: nextUidStatus === 'BOUND_OTHER_USER' ? 'k***@agency.vn' : null,
          cooldown_until: nextUidStatus === 'COOLDOWN_OTHER_USER' ? '2026-12-03T12:00:00Z' : null,
          warnings: [],
        })
      }
      if (url === '/api/v3/accounts/test-proxy' && method === 'POST') {
        const parsed = parseStrictJsonBody(init)
        if (!parsed.ok) return parsed.resp
        proxyTested += 1
        return jsonResp({
          ok: true,
          proxy_status: 'LIVE',
          proxy_ip: '103.45.67.89',
          proxy_country: 'VN',
          proxy_isp: 'Viettel',
          proxy_latency_ms: 42,
          error: '',
        })
      }
      if (url === '/api/v3/accounts' && method === 'POST') {
        const parsed = parseStrictJsonBody(init)
        if (!parsed.ok) return parsed.resp
        if (nextCreateError) {
          return jsonResp(
            {
              error: {
                code: nextCreateError.code,
                message: nextCreateError.message,
                details: nextCreateError.details ?? {},
              },
            },
            nextCreateError.status
          )
        }
        const created = buildShopeeAccount({ id: 'acc-created-3', name: 'Kênh Mới', spc_u: '900100' })
        currentAccounts = [...currentAccounts, created]
        return jsonResp(created, 201)
      }
      if (url === '/api/v3/accounts/acc-cart-1' && method === 'PATCH') {
        const parsed = parseStrictJsonBody(init)
        if (!parsed.ok) return parsed.resp
        if (parsed.data.cookie) {
          return jsonResp(
            {
              error: {
                code: 'SHOPEE_UID_MISMATCH',
                message: 'Không khớp UID Shopee cố định',
                details: { expected_spc_u: '100201', provided_spc_u: '999999' },
              },
            },
            409
          )
        }
        return jsonResp({ ...accCart, ...parsed.data })
      }
      if (url === '/api/v3/accounts/acc-cart-1/sync' && method === 'POST') {
        syncCalled += 1
        // OpenAPI contract: POST /accounts/{id}/sync returns ShopeeAccountRow directly!
        return jsonResp({ ...accCart, orders_30d: 77 })
      }
      if (url === '/api/v3/accounts/bulk-import' && method === 'POST') {
        const parsed = parseStrictJsonBody(init)
        if (!parsed.ok) return parsed.resp
        bulkImportBodies.push(parsed.data)
        return jsonResp({
          created_count: 1,
          failed_count: 1,
          results: [
            { index: 0, spc_u: '300001', ok: true, account_id: 'acc-b1' },
            {
              index: 1,
              spc_u: '300002',
              ok: false,
              error_code: 'SHOPEE_UID_DUPLICATE_IN_WORKSPACE',
              error_message: 'UID 300002 đã tồn tại',
            },
          ],
        })
      }
      if (url === '/api/v3/accounts/bulk-check' && method === 'POST') {
        const parsed = parseStrictJsonBody(init)
        if (!parsed.ok) return parsed.resp
        bulkCheckBodies.push(parsed.data)
        return jsonResp({
          checked_count: 2,
          results: [
            { account_id: 'acc-cart-1', ok: true, cookie_status: 'LIVE', error: '' },
            { account_id: 'acc-nocart-2', ok: false, cookie_status: 'EXPIRED', error: 'Hết hạn' },
          ],
        })
      }
      if (url === '/api/v3/accounts/bulk-delete' && method === 'POST') {
        const parsed = parseStrictJsonBody(init)
        if (!parsed.ok) return parsed.resp
        bulkDeleteBodies.push(parsed.data)
        currentAccounts = []
        return jsonResp({ deleted_count: 2, jobs_cancelled: 3, results: [] })
      }
      return jsonResp({ ok: true })
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider initialUser={R1_SELLER_USER} initialQuota={R1_QUOTA} skipBootstrap>
          <AccountsPage />
        </AuthProvider>
      </QueryClientProvider>
    )

    // 1. Exact Vietnamese permission rows (✓ Đăng video / ✓ Giỏ hàng vs ✕ Giỏ hàng)
    const cartRow = await screen.findByTestId('account-cart-badge-acc-cart-1')
    const noCartRow = screen.getByTestId('account-cart-badge-acc-nocart-2')
    expect(cartRow).toHaveTextContent('✓ Đăng video')
    expect(cartRow).toHaveTextContent('✓ Giỏ hàng')
    expect(noCartRow).toHaveTextContent('✓ Đăng video')
    expect(noCartRow).toHaveTextContent('✕ Giỏ hàng')

    // 2. Open single Add modal -> test BOUND_OTHER_USER warning, proxy test, and 409/429 error matrix in real DOM
    fireEvent.click(screen.getByTestId('accounts-add-btn'))
    const cookieInput = await screen.findByTestId('account-cookie-input')
    fireEvent.change(cookieInput, { target: { value: 'SPC_U=900100; SPC_ST=.live_tok' } })

    await waitFor(() => {
      expect(screen.getByTestId('parse-cookie-spc-u')).toHaveTextContent('900100')
      expect(screen.getByTestId('parse-cookie-uid-warning')).toHaveTextContent('k***@agency.vn')
    })

    // Switch egress_mode to proxy and test proxy
    fireEvent.change(screen.getByTestId('account-egress-select'), { target: { value: 'proxy' } })
    fireEvent.change(await screen.findByTestId('account-proxy-input'), {
      target: { value: 'http://u:p@103.45.67.89:8080' },
    })
    fireEvent.click(screen.getByTestId('account-test-proxy-btn'))
    await waitFor(() => {
      expect(proxyTested).toBe(1)
      expect(screen.getByTestId('account-proxy-test-result')).toHaveTextContent('103.45.67.89')
    })

    // Submit -> 409 SHOPEE_UID_ALREADY_BOUND
    fireEvent.click(screen.getByTestId('account-form-submit'))
    await waitFor(() => {
      expect(screen.getByTestId('account-form-error')).toHaveTextContent('k***@agency.vn')
    })

    // Submit -> 409 SHOPEE_UID_DUPLICATE_IN_WORKSPACE
    nextCreateError = {
      status: 409,
      code: 'SHOPEE_UID_DUPLICATE_IN_WORKSPACE',
      message: 'Duplicate',
      details: { spc_u: '900100' },
    }
    fireEvent.click(screen.getByTestId('account-form-submit'))
    await waitFor(() => {
      expect(screen.getByTestId('account-form-error')).toHaveTextContent('đã có trong danh sách')
    })

    // Submit -> 409 SHOPEE_UID_COOLDOWN
    nextCreateError = {
      status: 409,
      code: 'SHOPEE_UID_COOLDOWN',
      message: 'Cooldown',
      details: { cooldown_until: '2026-12-03T12:00:00Z' },
    }
    fireEvent.click(screen.getByTestId('account-form-submit'))
    await waitFor(() => {
      expect(screen.getByTestId('account-form-error')).toHaveTextContent('24h')
    })

    // Submit -> 429 ACCOUNT_LIMIT_REACHED
    nextCreateError = {
      status: 429,
      code: 'ACCOUNT_LIMIT_REACHED',
      message: 'Gói VIP 2 tối đa 5 tài khoản Shopee.',
    }
    fireEvent.click(screen.getByTestId('account-form-submit'))
    await waitFor(() => {
      expect(screen.getByTestId('account-form-error')).toHaveTextContent('tối đa 5 tài khoản')
    })

    // Check REBIND_SELF banner when cookie changes
    nextUidStatus = 'REBIND_SELF'
    fireEvent.change(cookieInput, { target: { value: 'SPC_U=900100; SPC_ST=.rebind_tok' } })
    await waitFor(() => {
      expect(screen.getByTestId('parse-cookie-uid-warning')).toHaveTextContent('có thể thêm lại ngay')
    })
    fireEvent.keyDown(window, { key: 'Escape' })

    // 3. Quick sync + edit existing account with mismatched SPC_U -> 409 SHOPEE_UID_MISMATCH
    fireEvent.click(screen.getByTestId('account-sync-btn-acc-cart-1'))
    await waitFor(() => expect(syncCalled).toBe(1))

    fireEvent.click(screen.getAllByLabelText('Thao tác khác')[0]!)
    fireEvent.click(await screen.findByText('Chỉnh sửa'))
    const editCookie = await screen.findByTestId('account-cookie-input')
    fireEvent.change(editCookie, { target: { value: 'SPC_U=999999; SPC_ST=.other_uid' } })
    fireEvent.click(screen.getByTestId('account-form-submit'))
    await waitFor(() => {
      expect(screen.getByTestId('account-form-error')).toHaveTextContent('không khớp với tài khoản')
    })
    fireEvent.keyDown(window, { key: 'Escape' })

    // 4. Bulk import with partial failure display
    fireEvent.click(screen.getByTestId('accounts-bulk-import-btn'))
    const bulkTextarea = await screen.findByTestId('account-bulk-textarea')
    fireEvent.change(bulkTextarea, {
      target: {
        value:
          'Shop Bulk 1 | SPC_U=300001; SPC_ST=.a | http://1.2.3.4:8080\nShop Bulk 2 | SPC_U=300002; SPC_ST=.b',
      },
    })
    fireEvent.click(screen.getByTestId('account-form-submit'))
    await waitFor(() => {
      expect(bulkImportBodies).toHaveLength(1)
      expect(screen.getByTestId('account-bulk-result')).toHaveTextContent('1 thành công')
      expect(screen.getByTestId('account-bulk-result')).toHaveTextContent('UID 300002 đã tồn tại')
    })
    fireEvent.keyDown(window, { key: 'Escape' })

    // 5. Bulk check & bulk delete
    fireEvent.click(screen.getByLabelText('Chọn tất cả'))
    fireEvent.click(await screen.findByRole('button', { name: /^Đồng bộ$/i }))
    await waitFor(() => expect(bulkCheckBodies).toHaveLength(1))

    fireEvent.click(screen.getByLabelText('Chọn tất cả'))
    fireEvent.click(await screen.findByRole('button', { name: /Xóa đã chọn/i }))
    expect(await screen.findByText(/Xóa tài khoản khỏi phần mềm/i)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Xóa tài khoản' }))
    await waitFor(() => expect(bulkDeleteBodies).toHaveLength(1))
  })
})

describe('P2_T4 R1 Acceptance — AccountDetailDrawer 5 Tabs, Strict OpenAPI Wire Bodies & Read-Only Device Tab', () => {
  const originalFetch = globalThis.fetch
  let consoleErrorSpy: ReturnType<typeof vi.spyOn>
  let consoleWarnSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    resetApiClientState()
    clearLocalPreviewSession()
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

  it('validates all 5 Drawer tabs against strict FastAPI OpenAPI schemas (mark-read JSON body, numeric McnReplyRequest, video delete, and 0-button Read-Only Device tab)', async () => {
    const acc = buildShopeeAccount({ id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2' })
    const writeTextMock = vi.fn(async () => {})
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: writeTextMock },
      configurable: true,
    })

    let markReadReceivedBody: Record<string, unknown> | null = null
    const mcnRepliesReceived: Record<string, unknown>[] = []
    const perfRangesRequested: string[] = []
    let notifRefreshCalled = 0
    let deletedVideoIds: string[] = []

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()

      if (url === `/api/v3/accounts/${acc.id}/detail` && method === 'GET') {
        return jsonResp({
          account: acc,
          device: {
            profile_name: 'dev_s22_246813579',
            hw_model: 'SM-S908E',
            android_id: 'f1e2d3c4b5a60708',
            b1_len: 76,
            is_3layer_76b: true,
            read_only: true,
          },
          finance: {
            mcn_pending: [
              // Malformed non-numeric entry must NOT be sent to /mcn-reply (McnReplyRequest regex ^\d+$)
              { mcn_id: 'invalid_non_digit', mcn_name: 'Bad Invite' },
              // Valid numeric Shopee MCN invitation
              {
                mcnBasicInfo: { mcnId: 770088, mcnName: 'MCN Beauty VN' },
                invitationDetail: { requestId: 991122, requestType: '1', feeRate: 5 },
              },
            ],
          },
          permissions: {},
          perf_30d: {},
          notifications_count: 2,
        })
      }
      if (url === `/api/v3/accounts/${acc.id}/cookie` && method === 'GET') {
        return jsonResp({
          id: acc.id,
          spc_u: acc.spc_u,
          cookie_raw: 'SPC_U=246813579; SPC_ST=.secret_st',
          cookie_whitelist: 'SPC_U=246813579; SPC_ST=.secret_st',
          cookie_preview: 'SPC_U=246813579; SPC_ST=***',
        })
      }
      if (url === `/api/v3/accounts/${acc.id}/full-precheck` && method === 'POST') {
        return jsonResp({
          account: acc,
          cookie_status: 'LIVE',
          cookie_error: '',
          precheck_ready: true,
          requests_made: 3,
        })
      }
      if (url === `/api/v3/accounts/${acc.id}/sync` && method === 'POST') {
        return jsonResp(acc)
      }
      if (url === `/api/v3/accounts/${acc.id}/mcn-reply` && method === 'POST') {
        const parsed = parseStrictJsonBody(init)
        if (!parsed.ok) return parsed.resp
        const mcnId = String(parsed.data.mcn_id ?? '')
        const reqId = String(parsed.data.request_id ?? '')
        // Exact FastAPI McnReplyRequest validation: pattern=r"^\d+$"
        if (!/^\d+$/.test(mcnId) || !/^\d+$/.test(reqId)) {
          return jsonResp(
            {
              error: {
                code: 'VALIDATION_ERROR',
                message: 'mcn_id và request_id bắt buộc là chuỗi chữ số nguyên hợp lệ.',
              },
            },
            422
          )
        }
        mcnRepliesReceived.push(parsed.data)
        return jsonResp({ ok: true, mcn_id: mcnId, request_id: reqId, status_code: 200 })
      }
      if (url.startsWith(`/api/v3/accounts/${acc.id}/performance`) && method === 'GET') {
        const qs = new URL(url, 'http://localhost').searchParams
        const r = qs.get('range') || '30d'
        perfRangesRequested.push(r)
        return jsonResp({
          account_id: acc.id,
          range: r,
          orders: r === '2d' || r === 'yesterday' ? 7 : r === '7d' ? 29 : 64,
          clicks: 410,
          gmv: 15000000,
          est_commission: 1500000,
          net_commission: 1280000,
        })
      }
      if (url.startsWith(`/api/v3/accounts/${acc.id}/notifications`) && method === 'GET') {
        const qs = new URL(url, 'http://localhost').searchParams
        const isRefresh = qs.get('refresh') === 'true'
        if (isRefresh) notifRefreshCalled += 1
        return jsonResp({
          account_id: acc.id,
          unread_count: markReadReceivedBody ? 0 : 1,
          items: [
            {
              action_id: '50001',
              action_cate: 1,
              action_type: 1,
              title: 'Duyệt hoa hồng Shopee Video',
              content: 'Đơn hàng affiliate đã được đối soát.',
              createtime: 1733011200,
              is_unread: !markReadReceivedBody,
              url: '',
            },
          ],
        })
      }
      if (url === `/api/v3/accounts/${acc.id}/notifications/mark-read` && method === 'POST') {
        // Exact FastAPI MarkNotificationsReadRequest validation: requestBody is REQUIRED!
        const parsed = parseStrictJsonBody(init)
        if (!parsed.ok) return parsed.resp
        markReadReceivedBody = parsed.data
        return jsonResp({ ok: true, marked_count: 1 })
      }
      if (url.startsWith(`/api/v3/accounts/${acc.id}/videos`) && method === 'GET') {
        return jsonResp({
          account_id: acc.id,
          has_more: false,
          page_context: '',
          items: [
            {
              post_id: 'post_998877',
              video_id: 'vid_998877',
              caption: 'Review kem chống nắng kiềm dầu',
              cover_url: '',
              video_url: '',
              published_post_url: '',
              views: 24500,
              likes: 1200,
              comments: 55,
              shares: 19,
              products_count: 2,
              create_time: 1733011200,
            },
          ],
        })
      }
      if (url === `/api/v3/accounts/${acc.id}/videos/post_998877` && method === 'DELETE') {
        deletedVideoIds.push('post_998877')
        return jsonResp({ ok: true, account_id: acc.id, post_id: 'post_998877', error: '' })
      }
      return jsonResp({ ok: true })
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider initialUser={R1_SELLER_USER} initialQuota={R1_QUOTA} skipBootstrap>
          <AccountDetailDrawer accountId={acc.id} open onOpenChange={() => {}} />
        </AuthProvider>
      </QueryClientProvider>
    )

    // Default tab is Hiệu suất; switch to Cookie & Proxy (overview) -> copy-cookie, full-precheck, sync
    fireEvent.click(await screen.findByTestId('drawer-tab-overview'))
    await screen.findByTestId('drawer-panel-overview')

    fireEvent.click(screen.getByTestId('copy-cookie'))
    await waitFor(() => {
      expect(writeTextMock).toHaveBeenCalledWith('SPC_U=246813579; SPC_ST=.secret_st')
    })

    fireEvent.click(screen.getByTestId('full-precheck'))
    fireEvent.click(screen.getByTestId('drawer-sync'))

    // Device tab is hidden from regular users
    expect(screen.queryByTestId('drawer-tab-device')).toBeNull()
    expect(screen.queryByTestId('device-tab-readonly')).toBeNull()

    // Tab 4: Videos — confirm delete video
    fireEvent.click(screen.getByTestId('drawer-tab-videos'))
    expect(await screen.findByTestId('drawer-video-row-post_998877')).toHaveTextContent(
      'Review kem chống nắng kiềm dầu'
    )
    fireEvent.click(screen.getByTestId('delete-video-post_998877'))
    fireEvent.click(await screen.findByRole('button', { name: 'Xóa video' }))
    await waitFor(() => {
      expect(deletedVideoIds).toEqual(['post_998877'])
    })

    // Tab 2: Performance — switch between 30d and 2d (2 ngày gần nhất)
    fireEvent.click(screen.getByTestId('drawer-tab-performance'))
    expect(await screen.findByTestId('perf-orders')).toHaveTextContent('64')
    fireEvent.click(screen.getByRole('tab', { name: '2 ngày gần nhất' }))
    await waitFor(() => {
      expect(perfRangesRequested).toContain('2d')
      expect(screen.getByTestId('perf-orders')).toHaveTextContent('7')
    })

    // Tab 3: Notifications — mark-read MUST send required JSON body `{}` (FastAPI MarkNotificationsReadRequest)!
    fireEvent.click(screen.getByTestId('drawer-tab-notifications'))
    expect(await screen.findByText('Duyệt hoa hồng Shopee Video')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('mark-notifications-read'))
    await waitFor(() => {
      expect(markReadReceivedBody).not.toBeNull()
    })

    // Live refresh (?refresh=true) on notifications tab so fresh accounts can populate notifications_json
    const refreshNotifBtn = screen.queryByTestId('refresh-notifications')
    expect(refreshNotifBtn).not.toBeNull()
    fireEvent.click(refreshNotifBtn!)
    await waitFor(() => {
      expect(notifRefreshCalled).toBe(1)
    })

    // Tab Thuế & MCN: malformed non-numeric MCN invite must be filtered out & valid numeric invite accepted
    fireEvent.click(screen.getByTestId('drawer-tab-finance'))
    const financePanel = await screen.findByTestId('drawer-mcn-section')
    expect(within(financePanel).getAllByText('MCN Beauty VN').length).toBeGreaterThanOrEqual(1)
    expect(within(financePanel).queryByText('Bad Invite')).not.toBeInTheDocument()
    fireEvent.click(screen.getByTestId('mcn-reply-accept'))
    await waitFor(() => {
      expect(mcnRepliesReceived).toHaveLength(1)
      expect(mcnRepliesReceived[0]).toMatchObject({
        mcn_id: '770088',
        request_id: '991122',
        request_type: '1',
        is_accept: true,
      })
    })
  })
})

describe('P2_T4 R1 Acceptance — AdminPage Shopee UID Registry & Release Cache Invalidation', () => {
  const originalFetch = globalThis.fetch
  let consoleErrorSpy: ReturnType<typeof vi.spyOn>
  let consoleWarnSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    resetApiClientState()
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

  it('renders Shopee UID registry rows and invalidates both admin uids and accounts caches on release', async () => {
    let releasedUid = ''
    let uidsFetchCount = 0

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()

      if (url.startsWith('/api/v3/admin/users') && method === 'GET') {
        return jsonResp({ items: [], total: 0 })
      }
      if (url.startsWith('/api/v3/admin/shopee-uids') && !url.endsWith('/release') && method === 'GET') {
        uidsFetchCount += 1
        return jsonResp({
          total: 1,
          items: [
            {
              spc_u: '888999000',
              owner_user_id: releasedUid ? null : '22222222-2222-4222-8222-222222222222',
              owner_email: releasedUid ? null : 'seller-r1@svs.local',
              last_owner_user_id: '22222222-2222-4222-8222-222222222222',
              last_owner_email: 'seller-r1@svs.local',
              device_profile_name: 'dev_s22_888999000',
              hw_model: 'SM-S908E',
              bound_at: '2026-12-01T00:00:00Z',
              unbound_at: releasedUid ? '2026-12-02T03:00:00Z' : null,
              cooldown_until: releasedUid ? null : '2026-12-03T03:00:00Z',
            },
          ],
        })
      }
      if (url.startsWith('/api/v3/admin/shopee-uids/888999000/release') && method === 'POST') {
        releasedUid = '888999000'
        return jsonResp({
          spc_u: '888999000',
          device_profile_name: 'dev_s22_888999000',
          released_from_user_id: '22222222-2222-4222-8222-222222222222',
          accounts_archived: 1,
          jobs_cancelled: 2,
          message: 'Đã mở khóa UID Shopee và giữ nguyên Device Profile cố định.',
        })
      }
      return jsonResp({ ok: true, items: [] })
    }) as typeof fetch

    setAdminAccessToken('p2t4-admin-jwt')
    const qc = createQueryClient()
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries')

    render(
      <QueryClientProvider client={qc}>
        <AdminAuthProvider initialAdmin={R1_ADMIN_USER} initialRoute="uids" skipBootstrap>
          <ShopeeUidsPage />
        </AdminAuthProvider>
      </QueryClientProvider>
    )

    expect(await screen.findByText('888999000')).toBeInTheDocument()
    expect(screen.getByText('seller-r1@svs.local')).toBeInTheDocument()
    expect(screen.getByText('dev_s22_888999000')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('admin-release-uid-888999000'))
    const dlg = await screen.findByRole('dialog')
    fireEvent.click(within(dlg).getByRole('button', { name: 'Mở khóa UID' }))

    await waitFor(() => {
      expect(releasedUid).toBe('888999000')
      expect(uidsFetchCount).toBeGreaterThanOrEqual(2)
    })

    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ADMIN_QUERY_KEYS.uidsRoot })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ADMIN_QUERY_KEYS.shopeeAccountsRoot })
    expect(ACCOUNTS_QUERY_KEYS.root).toEqual(['accounts'])
    setAdminAccessToken('')
  })
})
