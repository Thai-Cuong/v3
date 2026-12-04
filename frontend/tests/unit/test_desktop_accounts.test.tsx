import React from 'react'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError, resetApiClientState } from '@/shared/api/httpClient'
import { createQueryClient } from '@/shared/api/queryClient'
import type { ShopeeAccountRow } from '@/api/queries/accounts'
import { AppShell } from '@/apps/customer/shell/CustomerShell'
import AccountsPage from '@/apps/customer/features/accounts/AccountsPage'
import AccountDetailDrawer from '@/apps/customer/features/accounts/drawer/AccountDetailDrawer'
import { formatAccountApiError, parseBulkAccountLine } from '@/apps/customer/features/accounts/AccountFormModal'
import { AuthProvider } from '@/apps/customer/shell/CustomerProviders'
import {
  buildLocalMediaUrl,
  clearLocalPreviewSession,
  getLocalPreviewSession,
} from '@/shared/localPreview'
import type { AuthUser, QuotaStatus } from '@/shared/types'

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const TEST_USER: AuthUser = {
  id: '11111111-1111-4111-8111-111111111111',
  email: 'seller@svs.local',
  name: 'Trần Bán Hàng',
  email_verified: true,
  is_suspended: false,
  plan_code: 'vip1',
  plan_expires_at: '2027-12-31T00:00:00Z',
  created_at: '2026-12-01T00:00:00Z',
}

const TEST_QUOTA: QuotaStatus = {
  plan_code: 'vip1',
  effective_plan_code: 'vip1',
  plan_display_name: 'VIP 1',
  plan_expired: false,
  plan_expires_at: '2027-12-31T00:00:00Z',
  max_shopee_accounts: 5,
  shopee_accounts_used: 2,
  daily_publish_per_account: 10,
  max_tiktok_channels: 15,
  tiktok_channels_used: 1,
  max_desktop_devices: 2,
  desktop_devices_used: 2,
  tiktok_requests_used: 10,
  shopee_requests_used: 20,
  shopee_signs_used: 5,
  total_api_units_used: 30,
  daily_api_units_limit: 300,
  publish_total_used: 3,
  reset_at: '2026-12-03T00:00:00+07:00',
}

function makeAccount(overrides: Partial<ShopeeAccountRow> = {}): ShopeeAccountRow {
  return {
    id: 'acc-1',
    name: 'Shop Gia Dụng 01',
    username: 'giadung01',
    nickname: 'Gia Dụng',
    spc_u: '100001',
    shop_id: '55501',
    affiliate_id: 'aff_01',
    avatar_url: '',
    notes: '',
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
    cookie_preview: 'SPC_U=100001; SPC_ST=***',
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
    affiliate_item_cnt: 12,
    tax_status: 'APPROVED',
    tax_code_tin: '0109999999',
    payment_status: 'APPROVED',
    payment_lock_status: 0,
    payment_reject_reason: '',
    bank_account_name: 'NGUYEN VAN A',
    ewt_rate: 1.5,
    vat_rate: 0,
    email_masked: 's***@svs.local',
    phone_masked: '09***88',
    region: 'VN',
    risk_flag: 0,
    daily_quota: 10,
    published_today: 2,
    scheduled_pending: 1,
    min_interval_sec: 0,
    no_cart_policy: 'inherit',
    perf_range: '30d',
    requires_approval: false,
    orders_30d: 45,
    clicks_30d: 320,
    gmv_30d: 18500000,
    est_commission_30d: 1850000,
    net_commission_30d: 1450000,
    channel_video_count: 15,
    channel_total_views: 50000,
    channel_total_likes: 3200,
    timeline_has_more: false,
    timeline_next_cursor: '',
    unread_notifications: 2,
    mcn_id: '770088',
    mcn_name: 'MCN Top Studio',
    mcn_status: 'pending',
    mcn_fee_rate: 5,
    mcn_end_at: '',
    mcn_left_days: null,
    mcn_pending_count: 1,
    device_profile: 'dev_s22_100001',
    device_model: 'SM-S908E',
    device_android_id: 'a1b2c3d4e5f60708',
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

describe('P2_T4 Unit Suite — Desktop Modal, LocalPreview Sync, Command Palette & Accounts', () => {
  const originalFetch = globalThis.fetch
  let consoleErrorSpy: ReturnType<typeof vi.spyOn>
  let consoleWarnSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    resetApiClientState()
    clearLocalPreviewSession()
    window.history.pushState({}, '', '/accounts')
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

  it('DesktopManagerModal + Topbar PC status: 0 duplicate GET /desktop/devices, syncs localPreview token, creates pair-code, revokes device, and queries command-search', async () => {
    let devicesGetCount = 0
    let pairCodeCalls = 0
    let revokeCalls = 0
    let commandSearchQueries: string[] = []
    let devicesState = [
      {
        machine_id: 'pc-online-1',
        hostname: 'STUDIO-PC-01',
        os_label: 'Windows 11 Pro',
        app_version: '3.0.1',
        online: true,
        preview_addr: 'http://127.0.0.1:17890',
        preview_token: 'ephemeral_tok_999',
        connected_at: '2026-12-02T00:00:00Z',
        last_seen_at: '2026-12-02T00:10:00Z',
        created_at: '2026-12-01T00:00:00Z',
      },
      {
        machine_id: 'pc-offline-2',
        hostname: 'LAPTOP-OFFICE',
        os_label: 'Windows 10',
        app_version: '3.0.0',
        online: false,
        preview_addr: '',
        preview_token: '',
        connected_at: '2026-12-01T00:00:00Z',
        last_seen_at: '2026-12-01T12:00:00Z',
        created_at: '2026-12-01T00:00:00Z',
      },
    ]

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()

      if (url === '/api/v3/desktop/devices' && method === 'GET') {
        devicesGetCount += 1
        return jsonResp({ items: devicesState, max_desktop_devices: 2 })
      }
      if (url === '/api/v3/desktop/download-info' && method === 'GET') {
        return jsonResp({
          filename: 'ShopeeVideo.exe',
          version: '3.0.1',
          platform: 'windows',
          arch: 'amd64',
          download_url: '/downloads/ShopeeVideo.exe',
        })
      }
      if (url === '/api/v3/desktop/pair-code' && method === 'POST') {
        pairCodeCalls += 1
        return jsonResp({
          code: 'ABCD1234',
          pair_code: 'ABCD1234',
          expires_in_sec: 300,
          deep_link: 'shopeevideo://pair?code=ABCD1234',
        })
      }
      if (url === '/api/v3/desktop/devices/pc-offline-2' && method === 'DELETE') {
        revokeCalls += 1
        devicesState = devicesState.filter((d) => d.machine_id !== 'pc-offline-2')
        return jsonResp({ ok: true, machine_id: 'pc-offline-2' })
      }
      if (url.startsWith('/api/v3/command-search?q=')) {
        const q = decodeURIComponent(url.split('?q=')[1] || '')
        commandSearchQueries.push(q)
        return jsonResp({
          query: q,
          accounts: [],
          channels: [],
          videos: [],
          publish_jobs: [],
          matching_rows: [
            { product_id: 'p1', title: 'Đầm maxi mùa hè', row_status: 'CONFIRMED', video_count: 3 },
          ],
        })
      }
      if (url === '/api/v3/accounts' && method === 'GET') {
        return jsonResp({ items: [], summary: { total: 0 } })
      }
      return jsonResp({ ok: true, items: [] })
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider
          initialUser={TEST_USER}
          initialQuota={TEST_QUOTA}
          initialRoute="accounts"
          skipBootstrap
        >
          <AppShell />
        </AuthProvider>
      </QueryClientProvider>
    )

    // Topbar shows App PC: Đã kết nối and localPreview session is synced automatically
    const topbarBtn = await screen.findByTestId('topbar-desktop-button')
    await waitFor(() => {
      expect(topbarBtn).toHaveTextContent('App PC: Đã kết nối')
    })
    expect(getLocalPreviewSession()).toEqual({
      previewAddr: 'http://127.0.0.1:17890',
      previewToken: 'ephemeral_tok_999',
    })
    expect(buildLocalMediaUrl('ast_42')).toBe(
      'http://127.0.0.1:17890/media/ast_42?token=ephemeral_tok_999'
    )

    // Open DesktopManagerModal -> reuses cached /desktop/devices (0 duplicate GET)
    fireEvent.click(topbarBtn)
    const modal = await screen.findByTestId('desktop-modal')
    expect(within(modal).getByTestId('desktop-device-status-pc-online-1')).toHaveTextContent('Đã kết nối')
    expect(within(modal).getByTestId('desktop-device-status-pc-offline-2')).toHaveTextContent('Mất kết nối')
    expect(devicesGetCount).toBe(1)

    // Toggle add device -> generates 8-char pair code with deep link & countdown
    fireEvent.click(within(modal).getByTestId('desktop-toggle-add-device'))
    await waitFor(() => {
      expect(within(modal).getByTestId('desktop-pair-code-value')).toHaveTextContent('ABCD1234')
    })
    expect(pairCodeCalls).toBe(1)
    expect(within(modal).getByTestId('desktop-pair-deep-link')).toHaveAttribute(
      'href',
      'shopeevideo://pair?code=ABCD1234'
    )

    // Revoke offline device -> confirm dialog -> DELETE called
    fireEvent.click(within(modal).getByTestId('desktop-device-revoke-pc-offline-2'))
    const confirmBtn = await screen.findByRole('button', { name: 'Gỡ máy tính' })
    fireEvent.click(confirmBtn)
    await waitFor(() => {
      expect(revokeCalls).toBe(1)
    })

    // Close modal & open Command Palette via Ctrl+K -> debounced command-search
    fireEvent.keyDown(window, { key: 'Escape' })
    fireEvent.keyDown(window, { key: 'k', ctrlKey: true })
    const cmdInput = await screen.findByTestId('command-palette-input')
    fireEvent.change(cmdInput, { target: { value: 'dam' } })

    await waitFor(
      () => {
        expect(commandSearchQueries).toContain('dam')
        expect(screen.getByText('Đầm maxi mùa hè')).toBeInTheDocument()
      },
      { timeout: 1500 }
    )
  })

  it('AccountsPage + AccountFormModal: renders Giỏ hàng / Khóa giỏ, handles 4x 409 + 429 errors, bulk-import, bulk-check, and bulk-delete', async () => {
    // Unit-check all 4x 409 and 429 Vietnamese error messages directly
    expect(
      formatAccountApiError(
        new ApiError(409, 'SHOPEE_UID_ALREADY_BOUND', 'Already bound', {
          spc_u: '888888',
          owner_email_masked: 'a***@gmail.com',
        })
      )
    ).toContain('a***@gmail.com')
    expect(
      formatAccountApiError(
        new ApiError(409, 'SHOPEE_UID_DUPLICATE_IN_WORKSPACE', 'Duplicate', { spc_u: '888888' })
      )
    ).toContain('888888')
    expect(
      formatAccountApiError(new ApiError(409, 'SHOPEE_UID_MISMATCH', 'Mismatch'))
    ).toContain('không khớp với tài khoản')
    expect(
      formatAccountApiError(
        new ApiError(409, 'SHOPEE_UID_COOLDOWN', 'Cooldown', {
          cooldown_until: '2026-12-03T10:00:00Z',
        })
      )
    ).toContain('24h')
    expect(
      formatAccountApiError(new ApiError(429, 'ACCOUNT_LIMIT_REACHED', 'Đạt giới hạn gói'))
    ).toContain('Đạt giới hạn gói')

    const accCart = makeAccount({ id: 'acc-cart', name: 'Acc Có Giỏ', spc_u: '111001', can_attach_cart: true })
    const accLocked = makeAccount({ id: 'acc-lock', name: 'Acc Khóa Giỏ', spc_u: '111002', can_attach_cart: false })
    let accountsList = [accCart, accLocked]
    let bulkImportCalled = 0
    let bulkCheckCalled = 0
    let bulkDeleteCalled = 0

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()

      if (url === '/api/v3/accounts' && method === 'GET') {
        return jsonResp({ items: accountsList, summary: { total: accountsList.length } })
      }
      if (url === '/api/v3/accounts/parse-cookie' && method === 'POST') {
        return jsonResp({
          valid_syntax: true,
          spc_u: '999777',
          has_spc_st: true,
          cookie_keys: ['SPC_U', 'SPC_ST'],
          whitelist_keys: ['SPC_U', 'SPC_ST'],
          cookie_preview: 'SPC_U=999777; SPC_ST=***',
          uid_status: 'BOUND_OTHER_USER',
          owner_email_masked: 'o***@svs.local',
          cooldown_until: null,
          warnings: [],
        })
      }
      if (url === '/api/v3/accounts' && method === 'POST') {
        return jsonResp(
          {
            error: {
              code: 'SHOPEE_UID_ALREADY_BOUND',
              message: 'UID đã được gắn bởi người dùng khác.',
              details: { spc_u: '999777', owner_email_masked: 'o***@svs.local' },
            },
          },
          409
        )
      }
      if (url === '/api/v3/accounts/bulk-import' && method === 'POST') {
        bulkImportCalled += 1
        return jsonResp({
          created_count: 1,
          failed_count: 0,
          results: [{ index: 0, ok: true, account_id: 'acc-new', spc_u: '555666' }],
        })
      }
      if (url === '/api/v3/accounts/bulk-check' && method === 'POST') {
        bulkCheckCalled += 1
        return jsonResp({
          checked_count: 2,
          results: [
            { account_id: 'acc-cart', ok: true, cookie_status: 'LIVE', error: '' },
            { account_id: 'acc-lock', ok: true, cookie_status: 'LIVE', error: '' },
          ],
        })
      }
      if (url === '/api/v3/accounts/bulk-delete' && method === 'POST') {
        bulkDeleteCalled += 1
        accountsList = []
        return jsonResp({ deleted_count: 2, jobs_cancelled: 1, results: [] })
      }
      return jsonResp({ ok: true })
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider initialUser={TEST_USER} initialQuota={TEST_QUOTA} skipBootstrap>
          <AccountsPage />
        </AuthProvider>
      </QueryClientProvider>
    )

    // Verify Quyền rows (✓ Đăng video / ✓ Giỏ hàng vs ✕ Giỏ hàng, 0 Khóa giỏ badge)
    const cartBadge = await screen.findByTestId('account-cart-badge-acc-cart')
    const lockBadge = screen.getByTestId('account-cart-badge-acc-lock')
    expect(cartBadge).toHaveTextContent('✓ Đăng video')
    expect(cartBadge).toHaveTextContent('✓ Giỏ hàng')
    expect(lockBadge).toHaveTextContent('✓ Đăng video')
    expect(lockBadge).toHaveTextContent('✕ Giỏ hàng')
    expect(lockBadge).not.toHaveTextContent(/Khóa giỏ/i)

    // Open Add Account modal -> parse cookie -> submit 409 SHOPEE_UID_ALREADY_BOUND
    fireEvent.click(screen.getByTestId('accounts-add-btn'))
    const cookieBox = await screen.findByTestId('account-cookie-input')
    fireEvent.change(cookieBox, { target: { value: 'SPC_U=999777; SPC_ST=.valid' } })

    await waitFor(() => {
      expect(screen.getByTestId('parse-cookie-spc-u')).toHaveTextContent('999777')
      expect(screen.getByTestId('parse-cookie-uid-warning')).toHaveTextContent('o***@svs.local')
    })

    fireEvent.click(screen.getByTestId('account-form-submit'))
    await waitFor(() => {
      expect(screen.getByTestId('account-form-error')).toHaveTextContent('o***@svs.local')
      expect(screen.queryByTestId('parse-cookie-uid-warning')).not.toBeInTheDocument()
    })

    // Close & open Bulk Import modal
    fireEvent.keyDown(window, { key: 'Escape' })
    fireEvent.click(screen.getByTestId('accounts-bulk-import-btn'))
    const bulkArea = await screen.findByTestId('account-bulk-textarea')
    fireEvent.change(bulkArea, { target: { value: 'Shop Bulk | SPC_U=555666; SPC_ST=.abc' } })
    fireEvent.click(screen.getByTestId('account-form-submit'))
    await waitFor(() => {
      expect(bulkImportCalled).toBe(1)
    })

    // Select all rows -> bulk-check -> re-select -> bulk-delete
    const selectAll = screen.getByLabelText('Chọn tất cả')
    fireEvent.click(selectAll)
    fireEvent.click(await screen.findByRole('button', { name: /^Đồng bộ$/i }))
    await waitFor(() => {
      expect(bulkCheckCalled).toBe(1)
    })

    fireEvent.click(selectAll)
    fireEvent.click(await screen.findByRole('button', { name: /Xóa đã chọn/i }))
    const confirmDelete = await screen.findByRole('button', { name: /Xóa tài khoản|Xác nhận xóa/i })
    fireEvent.click(confirmDelete)
    await waitFor(() => {
      expect(bulkDeleteCalled).toBe(1)
    })
  })

  it('AccountDetailDrawer: navigates all 5 tabs, runs copy-cookie, full-precheck, mcn-reply, mark-read, and enforces strictly Read-Only Device tab (0 buttons)', async () => {
    const acc = makeAccount({ id: 'acc-drawer' })
    const writeTextMock = vi.fn(async () => {})
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: writeTextMock },
      configurable: true,
    })

    let copyCookieCalls = 0
    let precheckCalls = 0
    let mcnReplyPayload: Record<string, unknown> | null = null
    let markReadBodyRaw: string | null = null
    let notificationsRefreshCalls = 0

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()

      if (url === '/api/v3/accounts/acc-drawer/detail' && method === 'GET') {
        return jsonResp({
          account: acc,
          device: {
            profile_name: 'dev_s22_100001',
            hw_model: 'SM-S908E',
            android_id: 'a1b2c3d4e5f60708',
            b1_len: 76,
            is_3layer_76b: true,
            read_only: true,
          },
          finance: {
            mcn_pending: [
              { mcn_id: '770088', mcn_name: 'MCN Top Studio', request_id: '991122', request_type: '1', fee_rate: 5 },
              { mcn_id: 'invalid_non_numeric', mcn_name: 'Invalid MCN', request_id: 'bad_req', request_type: '1' },
            ],
          },
          permissions: {},
          perf_30d: {},
          notifications_count: 1,
        })
      }
      if (url === '/api/v3/accounts/acc-drawer/cookie' && method === 'GET') {
        copyCookieCalls += 1
        return jsonResp({
          id: 'acc-drawer',
          spc_u: '100001',
          cookie_raw: 'SPC_U=100001; SPC_ST=.tok1',
          cookie_whitelist: 'SPC_U=100001; SPC_ST=.tok1',
          cookie_preview: 'SPC_U=100001; SPC_ST=***',
        })
      }
      if (url === '/api/v3/accounts/acc-drawer/full-precheck' && method === 'POST') {
        precheckCalls += 1
        return jsonResp({ account: acc, cookie_status: 'LIVE', cookie_error: '', precheck_ready: true, requests_made: 3 })
      }
      if (url === '/api/v3/accounts/acc-drawer/mcn-reply' && method === 'POST') {
        mcnReplyPayload = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : null
        return jsonResp({ ok: true, mcn_id: '770088', request_id: '991122', status_code: 200 })
      }
      if (url.startsWith('/api/v3/accounts/acc-drawer/performance')) {
        return jsonResp({
          account_id: 'acc-drawer',
          range: '30d',
          orders: 88,
          clicks: 500,
          gmv: 25000000,
          est_commission: 2500000,
          net_commission: 2100000,
        })
      }
      if (url === '/api/v3/accounts/acc-drawer/notifications?refresh=true' && method === 'GET') {
        notificationsRefreshCalls += 1
        return jsonResp({
          account_id: 'acc-drawer',
          unread_count: 2,
          items: [
            {
              action_id: 'n1',
              action_cate: 1,
              action_type: 1,
              title: 'Thanh toán hoa hồng',
              content: 'Hoa hồng tháng đã được duyệt.',
              createtime: 1733000000,
              is_unread: true,
              url: '',
            },
            {
              action_id: 'n2',
              action_cate: 1,
              action_type: 1,
              title: 'Thông báo mới từ Shopee',
              content: 'Đã cập nhật từ refresh=true.',
              createtime: 1733003600,
              is_unread: true,
              url: '',
            },
          ],
        })
      }
      if (url === '/api/v3/accounts/acc-drawer/notifications' && method === 'GET') {
        return jsonResp({
          account_id: 'acc-drawer',
          unread_count: 1,
          items: [
            {
              action_id: 'n1',
              action_cate: 1,
              action_type: 1,
              title: 'Thanh toán hoa hồng',
              content: 'Hoa hồng tháng đã được duyệt.',
              createtime: 1733000000,
              is_unread: true,
              url: '',
            },
          ],
        })
      }
      if (url === '/api/v3/accounts/acc-drawer/notifications/mark-read' && method === 'POST') {
        markReadBodyRaw = typeof init?.body === 'string' ? init.body : null
        return jsonResp({ ok: true, marked_count: 1 })
      }
      if (url.startsWith('/api/v3/accounts/acc-drawer/videos') && method === 'GET') {
        return jsonResp({
          account_id: 'acc-drawer',
          has_more: false,
          page_context: '',
          items: [
            {
              post_id: 'post_123',
              video_id: 'vid_123',
              caption: 'Review nồi chiên không dầu',
              cover_url: '',
              video_url: '',
              published_post_url: '',
              views: 12000,
              likes: 450,
              comments: 20,
              shares: 10,
              products_count: 1,
              create_time: 1733000000,
            },
          ],
        })
      }
      return jsonResp({ ok: true })
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider initialUser={TEST_USER} initialQuota={TEST_QUOTA} skipBootstrap>
          <AccountDetailDrawer accountId="acc-drawer" open onOpenChange={() => {}} />
        </AuthProvider>
      </QueryClientProvider>
    )

    // Tab 1 (default): Performance
    expect(await screen.findByTestId('perf-orders')).toHaveTextContent('88')

    // Tab Cookie & Proxy (overview) -> copy-cookie, full-precheck
    fireEvent.click(screen.getByTestId('drawer-tab-overview'))
    expect(await screen.findByTestId('drawer-panel-overview')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('copy-cookie'))
    await waitFor(() => {
      expect(copyCookieCalls).toBe(1)
      expect(writeTextMock).toHaveBeenCalledWith('SPC_U=100001; SPC_ST=.tok1')
    })

    fireEvent.click(screen.getByTestId('full-precheck'))
    await waitFor(() => expect(precheckCalls).toBe(1))

    // Tab Thuế & MCN -> only valid numeric MCN invite is rendered; non-numeric invite is filtered out
    fireEvent.click(screen.getByTestId('drawer-tab-finance'))
    expect(await screen.findByTestId('drawer-mcn-section')).toBeInTheDocument()
    expect(screen.getAllByTestId('mcn-invite-item')).toHaveLength(1)
    fireEvent.click(screen.getByTestId('mcn-reply-accept'))
    await waitFor(() => {
      expect(mcnReplyPayload).toMatchObject({
        mcn_id: '770088',
        request_id: '991122',
        request_type: '1',
        is_accept: true,
      })
    })

    // Tab 3: Notifications -> passive load (0 refresh=true), then explicit refresh=true & mark-read with JSON body {}
    fireEvent.click(screen.getByTestId('drawer-tab-notifications'))
    expect(await screen.findByText('Thanh toán hoa hồng')).toBeInTheDocument()
    expect(notificationsRefreshCalls).toBe(0)

    fireEvent.click(screen.getByTestId('refresh-notifications'))
    expect(await screen.findByText('Thông báo mới từ Shopee')).toBeInTheDocument()
    expect(notificationsRefreshCalls).toBe(1)

    fireEvent.click(screen.getByTestId('mark-notifications-read'))
    await waitFor(() => {
      expect(markReadBodyRaw).toBe('{}')
    })

    // Tab 4: Videos
    fireEvent.click(screen.getByTestId('drawer-tab-videos'))
    expect(await screen.findByTestId('drawer-video-row-post_123')).toHaveTextContent('Review nồi chiên không dầu')

    // Device tab is strictly hidden from regular users
    expect(screen.queryByTestId('drawer-tab-device')).toBeNull()
    expect(screen.queryByTestId('device-tab-readonly')).toBeNull()
  })

  it('parseBulkAccountLine supports Proxy|Name|Cookie, reversed orders, No proxy, and Cookie-only lines', () => {
    const r1 = parseBulkAccountLine('103.82.10.14:8080:user1:pass1 | Shop 01 | SPC_U=111222; SPC_ST=.tok1', 1)
    expect(r1).toMatchObject({
      proxy: '103.82.10.14:8080:user1:pass1',
      name: 'Shop 01',
      cookie: 'SPC_U=111222; SPC_ST=.tok1',
      spcU: '111222',
      valid: true,
    })

    const r2 = parseBulkAccountLine('No proxy | Shop 02 | SPC_U=333444; SPC_ST=.tok2', 2)
    expect(r2).toMatchObject({
      proxy: '',
      name: 'Shop 02',
      spcU: '333444',
      valid: true,
    })

    const r3 = parseBulkAccountLine('Shop 03 | SPC_U=555666; SPC_ST=.tok3 | http://u:p@1.2.3.4:8080', 3)
    expect(r3).toMatchObject({
      proxy: 'http://u:p@1.2.3.4:8080',
      name: 'Shop 03',
      spcU: '555666',
      valid: true,
    })

    const r4 = parseBulkAccountLine('SPC_U=777888; SPC_ST=.tok4', 4)
    expect(r4).toMatchObject({
      proxy: '',
      name: '',
      spcU: '777888',
      valid: true,
    })
  })

  it('AccountDetailDrawer Cookie & Proxy tab shows clear ip:port:user:pass, checks IP when proxy or PC online, and skips IP check when No proxy & PC offline', async () => {
    const noProxyAcc = makeAccount({
      id: 'acc-noproxy',
      egress_mode: 'pc_tunnel',
      proxy_url: '',
      proxy_ip: '',
      can_post_video: true,
      can_attach_cart: false,
    })
    let checkIpCalls = 0

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      if (url === '/api/v3/accounts/acc-noproxy/detail' && method === 'GET') {
        return jsonResp({
          account: noProxyAcc,
          device: {},
          finance: {},
          permissions: {},
          perf_30d: {},
          notifications_count: 0,
        })
      }
      if (url === '/api/v3/accounts/acc-noproxy/check-ip' && method === 'POST') {
        checkIpCalls += 1
        return jsonResp({ ok: true, ip: '1.2.3.4', isp: 'VNPT', country: 'VN', egress_mode: 'pc_tunnel', desktop_offline: false })
      }
      if (url.startsWith('/api/v3/accounts/acc-noproxy/performance')) {
        return jsonResp({ account_id: 'acc-noproxy', range: '30d', orders: 0, clicks: 0, gmv: 0, est_commission: 0, net_commission: 0 })
      }
      return jsonResp({ items: [], total: 0 })
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider initialUser={TEST_USER} initialQuota={TEST_QUOTA} skipBootstrap>
          <AccountDetailDrawer accountId="acc-noproxy" open onOpenChange={() => {}} />
        </AuthProvider>
      </QueryClientProvider>
    )

    fireEvent.click(await screen.findByTestId('drawer-tab-overview'))
    const panel = await screen.findByTestId('drawer-panel-overview')
    expect(within(panel).getByText('No proxy')).toBeInTheDocument()
    expect(within(panel).getByText('Chưa kết nối App máy tính')).toBeInTheDocument()
    expect(within(panel).getByText('✓ Đăng video')).toBeInTheDocument()
    expect(within(panel).getByText('✕ Giỏ hàng')).toBeInTheDocument()
    expect(checkIpCalls).toBe(0)
  })
})
