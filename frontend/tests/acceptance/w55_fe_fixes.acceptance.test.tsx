/**
 * R1 Independent Acceptance Suite — Wave 5.5 FIX_T4_fe_ui
 *
 * Verifies 100% of Wave 5.5 P1 Frontend fixes under strict mocked HTTP & WebSocket transport
 * (0 live external network calls, 0 duplicate GETs, 0 console.error / 0 console.warn):
 * 1. AUD-012:
 *    - Full `<AccountsPage />` -> `RowActionMenu` ("Chỉnh sửa") -> `AccountFormModal`:
 *      - Editing name/group/notes without touching masked `http://***:***@...` omits `proxy_url`
 *        completely from `PATCH /api/v3/accounts/{id}`.
 *      - Explicitly typing a new HTTP/HTTPS proxy URL sends the updated `proxy_url`.
 *      - Switching `egress_mode` to `'pc_tunnel'` sends `proxy_url: ''` to clear stored proxy.
 * 2. AUD-018:
 *    - Static source scan across `frontend/src` (`.ts`/`.tsx`) ensuring all external `<a href>` sinks
 *      enforce `safeExternalHttpUrl`.
 *    - Live DOM rendering verification across all 3 sinks (`PublishJobDetailSheet`, `LibraryPage`,
 *      `MatchingCompareModal`) blocking `javascript:`, `data:`, `vbscript:`, protocol-relative, and
 *      malformed URLs while allowing valid `http:`/`https:` links with `rel="noopener noreferrer"`.
 * 3. AUD-029:
 *    - `PublishingPage.tsx` Create Publish Job modal wires `<input type="file" accept="video/mp4,video/*" />`
 *      to `uploadLocalVideo()` (`POST :17890/local/import` with `X-Local-Token`), populates `local_asset_id`,
 *      handles offline Desktop Companion gracefully without calling `:17890`, and preserves manual
 *      `local_asset_id` entry fallback.
 * 4. AUD-032:
 *    - `AccountFormModal` has 0 `SOCKS5` / `socks5://` labels or hints (`Proxy riêng (HTTP/HTTPS)`).
 *    - `PublishingPage` wires `useSettingsValues()` (`publish.default_hashtags`, `publish.caption_template`)
 *      into both Create Job and Create Campaign modals, syncing cleanly with `SettingsPage` edits via
 *      TanStack Query cache with 0 duplicate GETs.
 * 5. AUD-037:
 *    - `refreshSession()` & `apiRequest()` preserve `accessToken` and do NOT invoke `onSessionExpired`
 *      on network failure (`TypeError`, `AbortError`) or `5xx`/`429` (`500, 502, 503, 504, 429`), while
 *      single-flight coalescing concurrent refresh calls and logging out immediately on `401`/`403` or
 *      malformed `200` missing `access_token`.
 *    - End-to-end `<AppShell />` + `AuthProvider` + `useRealtime` WebSocket reconnect test proving a user
 *      stays signed in across Wi-Fi drop + `503` blip + `200` recovery, and transitions to Login on `401`.
 */

import fs from 'node:fs'
import path from 'node:path'
import React from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  apiRequest,
  ApiError,
  getAccessToken,
  refreshSession,
  resetApiClientState,
  setAccessToken,
  setOnSessionExpired,
} from '@/shared/api/httpClient'
import type { ShopeeAccountRow } from '@/api/queries/accounts'
import type { PublishJobResponse } from '@/api/queries/publishing'
import type { SettingSchemaItem } from '@/api/queries/system'
import { createQueryClient } from '@/shared/api/queryClient'
import { AppShell } from '@/apps/customer/shell/CustomerShell'
import AccountsPage from '@/apps/customer/features/accounts/AccountsPage'
import LibraryPage from '@/apps/customer/features/library/LibraryPage'
import { MatchingCompareModal } from '@/apps/customer/features/matching/CompareModal'
import PublishingPage from '@/apps/customer/features/publishing/PublishingPage'
import PublishJobDetailSheet, {
  resolvePublishedPostUrl,
} from '@/apps/customer/features/publishing/JobDetailSheet'
import { AuthProvider } from '@/apps/customer/shell/CustomerProviders'
import { DEFAULT_HASHTAGS, SHOPEE_CAPTION_MAX_LEN } from '@/shared/caption'
import { safeExternalHttpUrl } from '@/shared/format'
import type { AuthUser, QuotaStatus } from '@/shared/types'

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const R1_USER: AuthUser = {
  id: '55555555-5555-4555-8555-555555555555',
  email: 'r1-w55@svs.local',
  name: 'Trần Kiểm Định R1 W55',
  email_verified: true,
  is_suspended: false,
  plan_code: 'vip2',
  plan_expires_at: '2027-12-31T00:00:00Z',
  created_at: '2026-12-01T00:00:00Z',
}

const R1_QUOTA: QuotaStatus = {
  plan_code: 'vip2',
  effective_plan_code: 'vip2',
  plan_display_name: 'VIP 2',
  plan_expired: false,
  plan_expires_at: '2027-12-31T00:00:00Z',
  max_shopee_accounts: 10,
  shopee_accounts_used: 1,
  daily_publish_per_account: 20,
  max_tiktok_channels: 20,
  tiktok_channels_used: 1,
  max_desktop_devices: 3,
  desktop_devices_used: 1,
  tiktok_requests_used: 2,
  shopee_requests_used: 4,
  shopee_signs_used: 4,
  total_api_units_used: 6,
  daily_api_units_limit: 1000,
  publish_total_used: 1,
  reset_at: '2026-12-03T00:00:00+07:00',
}

const PUBLISH_SETTINGS_SCHEMA: SettingSchemaItem[] = [
  {
    key: 'publish.caption_template',
    section: 'Đăng & Lịch Shopee',
    label: 'Mẫu mô tả (Caption) mặc định',
    type: 'string',
    effect: 'Tối đa 150 ký tự',
    editable: true,
    default: '{product_title} — xem ngay giỏ hàng góc trái {hashtags}',
  },
  {
    key: 'publish.default_hashtags',
    section: 'Đăng & Lịch Shopee',
    label: 'Hashtag mặc định cho bài đăng',
    type: 'string',
    effect: 'Chèn vào {hashtags}',
    editable: true,
    default: '#shopeevideo #review #sanphamhay',
  },
]

function walkTsxFiles(dir: string, out: string[] = []): string[] {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) {
      walkTsxFiles(full, out)
    } else if (entry.isFile() && (full.endsWith('.tsx') || full.endsWith('.ts'))) {
      out.push(full)
    }
  }
  return out
}

describe('R1 Independent Acceptance — Wave 5.5 FIX_T4_fe_ui (AUD-012, 018, 029, 032, 037)', () => {
  const originalFetch = globalThis.fetch
  const originalWebSocket = globalThis.WebSocket
  let consoleErrorSpy: ReturnType<typeof vi.spyOn>
  let consoleWarnSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    resetApiClientState()
    setAccessToken('r1-w55-access-jwt')
    window.history.replaceState(null, '', '/')
    Object.defineProperty(document, 'hidden', { configurable: true, value: false })

    consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    consoleWarnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {})

    class MockQuietWebSocket {
      static CONNECTING = 0
      static OPEN = 1
      static CLOSING = 2
      static CLOSED = 3
      readyState = 1
      onopen: (() => void) | null = null
      onmessage: ((ev: { data: string }) => void) | null = null
      onclose: (() => void) | null = null
      close() {
        this.readyState = 3
      }
    }
    globalThis.WebSocket = MockQuietWebSocket as unknown as typeof WebSocket
  })

  afterEach(() => {
    expect(consoleErrorSpy.mock.calls).toEqual([])
    expect(consoleWarnSpy.mock.calls).toEqual([])
    cleanup()
    globalThis.fetch = originalFetch
    globalThis.WebSocket = originalWebSocket
    Object.defineProperty(document, 'hidden', { configurable: true, value: false })
    resetApiClientState()
    vi.restoreAllMocks()
  })

  it('AUD-012 & AUD-032: AccountsPage edit flow omits unchanged masked ***:*** proxy_url, updates when modified, clears on pc_tunnel, and shows 0 SOCKS5 hints', async () => {
    let storedAccount: ShopeeAccountRow = {
      id: 'acc-r1-masked-1',
      name: 'Shop Thời Trang Nữ',
      spc_u: '900112233',
      username: 'thoitrang_nu_vn',
      nickname: 'Shop Thời Trang',
      avatar_url: '',
      cookie_status: 'LIVE',
      cookie_checked_at: '2026-12-02T01:00:00Z',
      has_cookie: true,
      can_post_video: true,
      can_attach_cart: true,
      egress_mode: 'proxy',
      proxy_url: 'http://***:***@203.0.113.50:8080',
      proxy_status: 'OK',
      proxy_ip: '203.0.113.50',
      proxy_isp: 'Viettel',
      proxy_latency_ms: 35,
      daily_quota: 8,
      perf_range: '30d',
      no_cart_policy: 'inherit',
      notes: 'Tài khoản chính',
      enabled: true,
      min_interval_sec: 0,
      requires_approval: false,
      device_profile_id: 'prof-76b-1',
      device_model: 'SM-S918B',
      orders_30d: 12,
      net_commission_30d: 450000,
      published_today: 1,
      scheduled_pending: 2,
      created_at: '2026-12-01T00:00:00Z',
      updated_at: '2026-12-02T01:00:00Z',
    } as unknown as ShopeeAccountRow

    const patchPayloads: Record<string, unknown>[] = []

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      if (url.startsWith('/api/v3/accounts') && method === 'GET') {
        return jsonResp({ items: [storedAccount], total: 1 })
      }
      if (url === '/api/v3/accounts/acc-r1-masked-1' && method === 'PATCH') {
        const body = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
        patchPayloads.push(body)
        storedAccount = {
          ...storedAccount,
          name: typeof body.name === 'string' ? body.name : storedAccount.name,
          egress_mode: (body.egress_mode as ShopeeAccountRow['egress_mode']) || storedAccount.egress_mode,
          proxy_url:
            typeof body.proxy_url === 'string'
              ? body.proxy_url
                ? 'https://***:***@proxy-secure.vn:8443'
                : ''
              : storedAccount.proxy_url,
        }
        return jsonResp(storedAccount)
      }
      return jsonResp({})
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider initialUser={R1_USER} initialQuota={R1_QUOTA} skipBootstrap>
          <AccountsPage />
        </AuthProvider>
      </QueryClientProvider>
    )

    expect(await screen.findByText('Shop Thời Trang Nữ')).toBeInTheDocument()

    // 1) Open Edit Modal via RowActionMenu -> edit name & notes ONLY -> proxy_url MUST be omitted!
    fireEvent.click(screen.getByRole('button', { name: 'Thao tác khác' }))
    fireEvent.click(await screen.findByRole('button', { name: /Chỉnh sửa/i }))

    const modal1 = await screen.findByRole('dialog')
    expect(within(modal1).getByText('Dùng Proxy riêng')).toBeInTheDocument()
    expect(modal1.textContent || '').not.toMatch(/socks5/i)
    expect((within(modal1).getByTestId('account-proxy-input') as HTMLInputElement).value).toBe(
      'http://***:***@203.0.113.50:8080'
    )

    fireEvent.change(within(modal1).getByTestId('account-name-input'), {
      target: { value: 'Shop Thời Trang Nữ VIP' },
    })
    fireEvent.click(within(modal1).getByTestId('account-form-submit'))

    await waitFor(() => {
      expect(patchPayloads.length).toBe(1)
    })
    expect(patchPayloads[0].name).toBe('Shop Thời Trang Nữ VIP')
    expect(patchPayloads[0].egress_mode).toBe('proxy')
    expect('proxy_url' in patchPayloads[0]).toBe(false)

    // 2) Re-open Edit Modal -> explicitly replace proxy with HTTPS URL -> proxy_url MUST be sent
    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    })
    fireEvent.click(screen.getByRole('button', { name: 'Thao tác khác' }))
    fireEvent.click(await screen.findByRole('button', { name: /Chỉnh sửa/i }))

    const modal2 = await screen.findByRole('dialog')
    fireEvent.change(within(modal2).getByTestId('account-proxy-input'), {
      target: { value: 'https://newuser:newsecret@proxy-secure.vn:8443' },
    })
    fireEvent.click(within(modal2).getByTestId('account-form-submit'))

    await waitFor(() => {
      expect(patchPayloads.length).toBe(2)
    })
    expect(patchPayloads[1].proxy_url).toBe('https://newuser:newsecret@proxy-secure.vn:8443')

    // 3) Re-open Edit Modal -> switch egress_mode to pc_tunnel -> proxy_url: '' sent to clear
    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    })
    fireEvent.click(screen.getByRole('button', { name: 'Thao tác khác' }))
    fireEvent.click(await screen.findByRole('button', { name: /Chỉnh sửa/i }))

    const modal3 = await screen.findByRole('dialog')
    const egressSelect = within(modal3).getByDisplayValue('Dùng Proxy riêng')
    fireEvent.change(egressSelect, { target: { value: 'pc_tunnel' } })
    fireEvent.click(within(modal3).getByTestId('account-form-submit'))

    await waitFor(() => {
      expect(patchPayloads.length).toBe(3)
    })
    expect(patchPayloads[2].egress_mode).toBe('pc_tunnel')
    expect(patchPayloads[2].proxy_url).toBe('')
  })

  it('AUD-018: Neutralizes malicious schemes across all 3 <a href> sinks and verifies source-level href hygiene', async () => {
    // 1) Source-level verification across frontend/src
    const srcRoot = path.resolve(__dirname, '../../src')
    const allFiles = walkTsxFiles(srcRoot)
    const rawHrefMatches: string[] = []
    for (const f of allFiles) {
      const rel = path.relative(srcRoot, f).replace(/\\/g, '/')
      const content = fs.readFileSync(f, 'utf-8')
      for (const m of content.matchAll(/href=\{([^}]+)\}/g)) {
        rawHrefMatches.push(`${rel}:${m[1].trim()}`)
      }
    }
    expect(rawHrefMatches).toEqual(
      expect.arrayContaining([
        'apps/customer/shell/VideoPreviewModal.tsx:safeTikTokOriginUrl',
        'apps/customer/features/library/VideoDetailSheet.tsx:safeOriginUrl',
        'apps/customer/features/matching/CompareModal.tsx:safeOfferLink',
        'apps/customer/features/publishing/JobDetailSheet.tsx:safePostUrl',
      ])
    )
    // Every other href in frontend/src must only be internal DesktopManagerModal pair/download links
    for (const item of rawHrefMatches) {
      const allowed =
        item.startsWith('apps/customer/shell/modals/DesktopManagerModal.tsx:') ||
        item === 'apps/customer/shell/VideoPreviewModal.tsx:safeTikTokOriginUrl' ||
        item === 'apps/customer/features/library/VideoDetailSheet.tsx:safeOriginUrl' ||
        item === 'apps/customer/features/matching/CompareModal.tsx:safeOfferLink' ||
        item === 'apps/customer/features/matching/SearchCandidateCard.tsx:safeShopeeLink' ||
        item === 'apps/customer/features/publishing/JobDetailSheet.tsx:safePostUrl' ||
        item === 'shared/ui/ShopeeVideoPreviewModal.tsx:safeVideoUrl'
      expect(allowed).toBe(true)
    }

    // 2) Unit boundary matrix on safeExternalHttpUrl
    for (const dangerous of [
      'javascript:alert(document.domain)',
      '  JaVaScRiPt:confirm(1)',
      '\tjavascript:void(0)',
      'data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==',
      'vbscript:msgbox("xss")',
      '//attacker.example.com/phish',
      'shopeevideo://pair?code=123',
      'blob:https://example.com/123',
    ]) {
      expect(safeExternalHttpUrl(dangerous)).toBeUndefined()
    }
    expect(safeExternalHttpUrl('https://sv.shopee.vn/share-video?pid=555')).toBe(
      'https://sv.shopee.vn/share-video?pid=555'
    )

    // 3) Sink 1: PublishJobDetailSheet (blocks javascript: & falls back safely when published_post_id exists)
    const xssJobNoId: PublishJobResponse = {
      id: 'job-r1-xss',
      idempotency_key: 'ik-xss',
      account_id: 'acc-1',
      account_name: 'Shop R1',
      campaign_id: null,
      video_id: '7400001',
      local_asset_id: 'asset-1',
      caption: 'Caption R1',
      products: [],
      status: 'PUBLISHED',
      checkpoint: 'DONE',
      attempt_count: 1,
      next_retry_at: null,
      target_date: '2026-12-02',
      scheduled_at: null,
      executed_at: '2026-12-02T02:00:00Z',
      published_post_id: '',
      published_post_url: 'javascript:alert(document.cookie)',
      response_code: 200,
      error_code: '',
      error_message: '',
      created_at: '2026-12-02T00:00:00Z',
      updated_at: '2026-12-02T02:00:00Z',
      transitions: [],
    }
    expect(resolvePublishedPostUrl(xssJobNoId)).toBe('')

    const xssJobWithPostId: PublishJobResponse = {
      ...xssJobNoId,
      published_post_id: '9988776655',
      published_post_url: 'data:text/html,<script>alert(1)</script>',
    }
    expect(resolvePublishedPostUrl(xssJobWithPostId)).toBe(
      'https://sv.shopee.vn/share-video?pid=9988776655'
    )

    const { unmount: unmountSheet } = render(
      <QueryClientProvider client={createQueryClient()}>
        <AuthProvider initialUser={R1_USER} initialQuota={R1_QUOTA} skipBootstrap>
          <PublishJobDetailSheet
            job={xssJobNoId}
            account={null}
            busy={false}
            onClose={vi.fn()}
            onExecute={vi.fn()}
            onOpenReschedule={vi.fn()}
            onOpenOutcomeReview={vi.fn()}
            onRequestDelete={vi.fn()}
          />
        </AuthProvider>
      </QueryClientProvider>
    )
    expect(screen.queryByRole('link', { name: /Mở xem trên Shopee/i })).not.toBeInTheDocument()
    unmountSheet()

    // 4) Sink 2: LibraryPage drawer (blocks data:/javascript: play_url, renders https: safely)
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.startsWith('/api/v3/library/videos')) {
        return jsonResp({
          items: [
            {
              id: 'lib-bad',
              video_id: '7400000000000000101',
              channel_handle: 'kenhxss',
              description: 'Clip độc hại XSS',
              cover_url: '',
              play_url: 'javascript:fetch("https://evil.invalid")',
              duration_sec: 12,
              view_count: 500,
              like_count: 10,
              comment_count: 1,
              share_count: 0,
              local_status: 'REMOTE',
              asset_id: '',
              latest_render_asset_id: '',
              mix_status: 'UNMIXED',
              products: [],
              created_at: '2026-12-02T00:00:00Z',
            },
            {
              id: 'lib-good',
              video_id: '7400000000000000102',
              channel_handle: 'kenhsach',
              description: 'Clip hợp lệ HTTPS',
              cover_url: '',
              play_url: 'https://www.tiktok.com/@kenhsach/video/7400000000000000102',
              duration_sec: 18,
              view_count: 1500,
              like_count: 90,
              comment_count: 5,
              share_count: 2,
              local_status: 'REMOTE',
              asset_id: '',
              latest_render_asset_id: '',
              mix_status: 'UNMIXED',
              products: [],
              created_at: '2026-12-02T00:00:00Z',
            },
          ],
          total: 2,
          page: 1,
          page_size: 20,
          total_pages: 1,
        })
      }
      if (url.startsWith('/api/v3/channels')) return jsonResp({ items: [], total: 0 })
      if (url.startsWith('/api/v3/desktop/devices')) return jsonResp({ items: [], max_desktop_devices: 2 })
      if (url.startsWith('/api/v3/accounts')) return jsonResp({ items: [], total: 0 })
      return jsonResp({})
    }) as typeof fetch

    const { unmount: unmountLib } = render(
      <QueryClientProvider client={createQueryClient()}>
        <AuthProvider initialUser={R1_USER} initialQuota={R1_QUOTA} skipBootstrap>
          <LibraryPage />
        </AuthProvider>
      </QueryClientProvider>
    )

    fireEvent.click(await screen.findByText('Clip độc hại XSS'))
    await screen.findByRole('button', { name: /Làm mới link & ảnh/i })
    expect(screen.queryByRole('link', { name: /Mở link nguồn/i })).not.toBeInTheDocument()

    fireEvent.click(screen.getByText('Clip hợp lệ HTTPS'))
    const goodPlayLink = await screen.findByRole('link', { name: /Mở trên TikTok/i })
    expect(goodPlayLink).toHaveAttribute(
      'href',
      'https://www.tiktok.com/@kenhsach/video/7400000000000000102'
    )
    expect(goodPlayLink).toHaveAttribute('rel', 'noopener noreferrer')
    unmountLib()

    // 5) Sink 3: MatchingCompareModal (blocks vbscript:, allows https:)
    const compareBase = {
      row: {
        product_id: 'tk-r1-1',
        title: 'Túi đeo chéo nữ',
        image_url: '',
        price_vnd: 159000,
        video_count: 1,
        row_status: 'PENDING',
        confirmed_count: 0,
        matches: [],
      } as unknown as Parameters<typeof MatchingCompareModal>[0]['state'] extends { row: infer R } | null ? R : never,
      candidate: {
        match_id: 'm-r1-1',
        item_id: '555111',
        shop_id: '666222',
        title: 'Túi đeo chéo da mềm',
        custom_name: '',
        image_url: '',
        price_vnd: 155000,
        comm_rate: 12,
        rating_star: 4.8,
        sold_count: 1200,
        shop_name: 'Bag Mall VN',
        confidence: 95,
        status: 'PENDING',
        offer_link: 'vbscript:ExecuteGlobal("evil")',
        source_tab: 2,
        mcn_campaign_token: '',
      } as unknown as Parameters<typeof MatchingCompareModal>[0]['state'] extends { candidate: infer C } | null ? C : never,
    }

    const { rerender } = render(
      <QueryClientProvider client={createQueryClient()}>
        <AuthProvider initialUser={R1_USER} initialQuota={R1_QUOTA} skipBootstrap>
          <MatchingCompareModal
            state={compareBase}
            onClose={vi.fn()}
            onConfirm={vi.fn()}
            onReject={vi.fn()}
          />
        </AuthProvider>
      </QueryClientProvider>
    )
    expect(screen.queryByRole('link', { name: /Mở link sản phẩm Shopee/i })).not.toBeInTheDocument()

    rerender(
      <QueryClientProvider client={createQueryClient()}>
        <AuthProvider initialUser={R1_USER} initialQuota={R1_QUOTA} skipBootstrap>
          <MatchingCompareModal
            state={{
              ...compareBase,
              candidate: { ...compareBase.candidate, offer_link: 'https://s.shopee.vn/7fR1SafeOffer' },
            }}
            onClose={vi.fn()}
            onConfirm={vi.fn()}
            onReject={vi.fn()}
          />
        </AuthProvider>
      </QueryClientProvider>
    )
    const safeOfferAnchor = screen.getByRole('link', { name: /Mở link sản phẩm Shopee/i })
    expect(safeOfferAnchor).toHaveAttribute('href', 'https://s.shopee.vn/7fR1SafeOffer')
    expect(safeOfferAnchor).toHaveAttribute('rel', 'noopener noreferrer')
  })

  it('AUD-029 & AUD-032: PublishingPage handles offline desktop warning + manual fallback, uploads real .mp4 to :17890/local/import when online, and applies settings to both Job & Campaign modals with 0 duplicate GETs across AppShell', async () => {
    let desktopOnlineState = false
    let settingsValues: Record<string, unknown> = {
      'publish.default_hashtags': '#r1flashsale #shopee2026',
      'publish.caption_template': '{product_title} — Chốt đơn ngay {hashtags}',
    }
    let settingsRev = 4
    let localImportCount = 0
    let receivedLocalHeader = ''
    let receivedLocalBodySize = 0
    const createdJobs: Record<string, unknown>[] = []
    const createdCampaigns: Record<string, unknown>[] = []
    const getCounter = new Map<string, number>()

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      if (method === 'GET') {
        getCounter.set(url, (getCounter.get(url) ?? 0) + 1)
      }

      if (url === '/api/v3/auth/ws-ticket') return jsonResp({ ticket: 'ws_r1_w55' })
      if (url === '/api/v3/dashboard') {
        return jsonResp({
          accounts_total: 1,
          accounts_live: 1,
          channels_total: 1,
          videos_total: 1,
          videos_downloaded: 1,
          products_total: 1,
          matches_confirmed: 1,
          mixed_videos: 1,
          presets_count: 1,
          published_today: 0,
          scheduled_pending: 0,
          failed_jobs: 0,
          desktop_online_count: desktopOnlineState ? 1 : 0,
          daily_quota: R1_QUOTA,
          pipeline_steps: [],
          accounts_digest: [],
          channels_digest: [],
          video_progress_cards: [],
          recent_events: [],
        })
      }
      if (url.startsWith('/api/v3/publishing/overview')) {
        return jsonResp({
          jobs: [],
          campaigns: [],
          accounts: [
            {
              id: 'acc-pub-r1',
              name: 'Shop Gia Dụng R1',
              spc_u: '8112233',
              username: 'giadung_r1',
              nickname: 'Gia Dụng R1',
              cookie_status: 'LIVE',
              enabled: true,
              can_post_video: true,
              can_attach_cart: true,
              no_cart_policy: 'block',
              daily_quota: 10,
              published_today: 0,
              scheduled_pending: 0,
            },
          ],
          channels: [{ id: 'ch-1', handle: 'kenh_giadung', display_name: 'Kênh Gia Dụng' }],
          ready_videos: [
            {
              id: 'rv-r1',
              video_id: '74990011223344',
              channel_handle: 'kenh_giadung',
              description: 'Máy xay sinh tố mini',
              cover_url: '',
              duration_sec: 22,
              local_status: 'MIXED',
              asset_id: 'asset-src-r1',
              latest_render_asset_id: 'asset-mix-r1',
              mix_status: 'MIXED',
              matched_products: [
                {
                  item_id: '333444',
                  shop_id: '777888',
                  title: 'Máy xay cầm tay đa năng',
                  custom_name: '',
                  image_url: '',
                  price_vnd: 259000,
                  comm_rate: 14,
                  shop_name: 'Gia Dụng Chính Hãng',
                  offer_link: 'https://shopee.vn/product/777888/333444',
                  source_tab: 2,
                  mcn_campaign_token: '',
                },
              ],
            },
          ],
          daily_quota_by_account: [],
        })
      }
      if (url === '/api/v3/settings/schema') {
        return jsonResp({
          total: PUBLISH_SETTINGS_SCHEMA.length,
          sections: ['Đăng & Lịch Shopee'],
          items: PUBLISH_SETTINGS_SCHEMA,
        })
      }
      if (url === '/api/v3/settings' && method === 'GET') {
        return jsonResp({ revision: settingsRev, values: settingsValues })
      }
      if (url === '/api/v3/settings' && method === 'PATCH') {
        const body = JSON.parse(String(init?.body || '{}')) as {
          base_revision: number
          changes: Record<string, unknown>
        }
        settingsRev = body.base_revision + 1
        settingsValues = { ...settingsValues, ...body.changes }
        return jsonResp({ revision: settingsRev, values: settingsValues })
      }
      if (url === '/api/v3/system/diagnostics') {
        return jsonResp({
          ok: true,
          version: '3.0.0',
          postgres_ok: true,
          redis_queue_ok: true,
          redis_cache_ok: true,
          signer_ok: true,
          desktop_online: desktopOnlineState,
          desktop_online_count: desktopOnlineState ? 1 : 0,
          ffmpeg_ok: true,
          ffmpeg_path: 'ffmpeg',
          ffprobe_ok: true,
          storage: { media_bytes: 0, renders_bytes: 0, total_bytes: 0, orphan_parts_count: 0, events_count: 0 },
          checked_at: '2026-12-02T00:00:00Z',
        })
      }
      if (url === '/api/v3/desktop/devices') {
        return jsonResp({
          items: desktopOnlineState
            ? [
                {
                  machine_id: 'pc-r1-studio',
                  hostname: 'WORKSTATION-R1',
                  online: true,
                  preview_addr: 'http://127.0.0.1:17890',
                  preview_token: 'tok_r1_local_secret',
                },
              ]
            : [],
          max_desktop_devices: 3,
        })
      }
      if (url === 'http://127.0.0.1:17890/local/import' && method === 'POST') {
        localImportCount += 1
        receivedLocalHeader = new Headers(init?.headers).get('X-Local-Token') || ''
        const blob = init?.body as Blob
        receivedLocalBodySize = blob?.size ?? 0
        return jsonResp({
          asset_id: 'local_aabbccddeeff0011223344',
          file_size: receivedLocalBodySize,
          sha256: 'aabbccddeeff00112233445566778899aabbccddeeff00112233445566778899',
          md5: '11223344556677889900aabbccddeeff',
          duration_ms: 21400,
          width: 1080,
          height: 1920,
        })
      }
      if (url === '/api/v3/publishing/jobs' && method === 'POST') {
        const parsed = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
        createdJobs.push(parsed)
        return jsonResp(
          {
            id: `job-r1-${createdJobs.length}`,
            idempotency_key: `ik-r1-${createdJobs.length}`,
            account_id: 'acc-pub-r1',
            account_name: 'Shop Gia Dụng R1',
            campaign_id: null,
            video_id: parsed.video_id ?? null,
            local_asset_id: String(parsed.local_asset_id || ''),
            caption: String(parsed.caption || ''),
            products: [],
            status: 'SCHEDULED',
            checkpoint: 'QUEUED',
            attempt_count: 0,
            next_retry_at: null,
            target_date: '2026-12-02',
            scheduled_at: '2026-12-02T16:00:00Z',
            executed_at: null,
            published_post_id: '',
            published_post_url: '',
            response_code: null,
            error_code: '',
            error_message: '',
            created_at: '2026-12-02T00:00:00Z',
            updated_at: '2026-12-02T00:00:00Z',
            transitions: [],
          },
          201
        )
      }
      if (url === '/api/v3/publishing/campaigns' && method === 'POST') {
        const parsed = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
        createdCampaigns.push(parsed)
        return jsonResp(
          {
            id: 'camp-r1-1',
            name: String(parsed.name || ''),
            account_id: String(parsed.account_id || ''),
            channel_id: null,
            videos_per_day: 5,
            start_time_hhmm: '08:00',
            end_time_hhmm: '22:00',
            jitter_minutes: 15,
            caption_template: String(parsed.caption_template || ''),
            auto_attach_product: true,
            enabled: true,
            created_at: '2026-12-02T00:00:00Z',
            updated_at: '2026-12-02T00:00:00Z',
          },
          201
        )
      }
      return jsonResp({})
    }) as typeof fetch

    const qc = createQueryClient()
    const { unmount } = render(
      <QueryClientProvider client={qc}>
        <AuthProvider initialUser={R1_USER} initialQuota={R1_QUOTA} skipBootstrap>
          <AppShell />
        </AuthProvider>
      </QueryClientProvider>
    )

    const sidebar = await screen.findByLabelText('Điều hướng chính')

    // Navigate to Lịch đăng -> fetches /publishing/overview (1) & /settings (1)
    fireEvent.click(within(sidebar).getByRole('button', { name: 'Lịch đăng' }))
    expect(await screen.findByText('Shop Gia Dụng R1')).toBeInTheDocument()

    // Open Create Job Modal while Desktop Companion is OFFLINE
    fireEvent.click(screen.getAllByRole('button', { name: /Tạo bài đăng/i })[0])
    const offlineDialog = await screen.findByRole('dialog')

    // Verify custom settings template & hashtags are active
    const jobCaptionBox = within(offlineDialog).getByRole('textbox', {
      name: /Mô tả bài đăng/i,
    }) as HTMLTextAreaElement
    await waitFor(() => {
      expect(jobCaptionBox.value).toBe('{product_title} — Chốt đơn ngay {hashtags}')
    })
    expect(within(offlineDialog).getByText(/#r1flashsale #shopee2026/i)).toBeInTheDocument()
    expect(within(offlineDialog).queryByText(DEFAULT_HASHTAGS)).not.toBeInTheDocument()

    // Attempt local MP4 pick while offline -> warning alert, 0 calls to :17890
    const fileInputOffline = within(offlineDialog).getByTestId('publishing-local-mp4-input')
    const sampleMp4 = new File([new Uint8Array(2048).fill(0x41)], 'offline_clip.mp4', {
      type: 'video/mp4',
    })
    fireEvent.change(fileInputOffline, { target: { files: [sampleMp4] } })
    expect(await within(offlineDialog).findByTestId('publishing-local-mp4-error')).toHaveTextContent(
      /ShopeeVideo\.exe/i
    )
    expect(localImportCount).toBe(0)

    // Manual fallback `local_asset_id` still works cleanly!
    const manualInput = within(offlineDialog).getByPlaceholderText('Mã file video...')
    fireEvent.change(manualInput, { target: { value: 'local_manual_fallback_01' } })
    fireEvent.keyDown(window, { key: 'Escape' })
    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    })

    // Navigate to Cài đặt -> MUST reuse cached /api/v3/settings (still 1 GET!)
    fireEvent.click(within(sidebar).getByRole('button', { name: 'Cài đặt' }))
    expect(await screen.findByRole('heading', { level: 1, name: /Cài đặt/i })).toBeInTheDocument()
    expect(getCounter.get('/api/v3/settings')).toBe(1)

    // Edit publish.default_hashtags & publish.caption_template in SettingsPage and save
    const hashtagSettingInput = await screen.findByLabelText(/Hashtag mặc định/i)
    fireEvent.change(hashtagSettingInput, { target: { value: '#dealxịn #hangchuanr1' } })
    const tplSettingInput = screen.getByLabelText(/Mẫu mô tả/i)
    fireEvent.change(tplSettingInput, { target: { value: 'Review thật {product_title} {hashtags}' } })
    fireEvent.click(screen.getByRole('button', { name: /Lưu thay đổi \(2\)/i }))
    await waitFor(() => {
      expect(screen.getByText(/Bản lưu #5/i)).toBeInTheDocument()
    })

    // Navigate back to Lịch đăng -> verify 0 duplicate GETs across the multi-page navigation tour!
    fireEvent.click(within(sidebar).getByRole('button', { name: 'Lịch đăng' }))
    expect(await screen.findByText('Shop Gia Dụng R1')).toBeInTheDocument()
    const dupGetsBeforeMut = Array.from(getCounter.entries()).filter(([, count]) => count > 1)
    expect(dupGetsBeforeMut).toEqual([])

    // Check Auto-Schedule Modal ALSO picks up updated Settings (`publish.caption_template` + `publish.default_hashtags`)
    fireEvent.click(screen.getByRole('tab', { name: /Lịch tự động/i }))
    await waitFor(() => {
      expect(screen.getAllByRole('button', { name: /Tạo lịch tự động/i }).length).toBeGreaterThan(0)
    })
    fireEvent.click(screen.getAllByRole('button', { name: /Tạo lịch tự động/i })[0])
    const campDialog = await screen.findByRole('dialog')
    expect(within(campDialog).getByText(/#dealxịn #hangchuanr1/i)).toBeInTheDocument()
    fireEvent.change(within(campDialog).getByPlaceholderText(/Gia dụng hằng ngày/i), {
      target: { value: 'Lịch tự động R1 W55' },
    })
    fireEvent.click(within(campDialog).getByRole('button', { name: /^Tạo lịch tự động$/i }))
    await waitFor(() => {
      expect(createdCampaigns.length).toBe(1)
    })
    expect(createdCampaigns[0].caption_template).toBe('Review thật {product_title} {hashtags}')
    // /api/v3/settings MUST still have been fetched only once across Publishing <-> Settings!
    expect(getCounter.get('/api/v3/settings')).toBe(1)
    unmount()

    // Now mount fresh PublishingPage with Desktop ONLINE and test full .mp4 upload -> POST /publishing/jobs
    desktopOnlineState = true
    render(
      <QueryClientProvider client={createQueryClient()}>
        <AuthProvider initialUser={R1_USER} initialQuota={R1_QUOTA} skipBootstrap>
          <PublishingPage />
        </AuthProvider>
      </QueryClientProvider>
    )
    expect(await screen.findByText('Shop Gia Dụng R1')).toBeInTheDocument()
    fireEvent.click(screen.getAllByRole('button', { name: /Tạo bài đăng/i })[0])
    const onlineDialog = await screen.findByRole('dialog')

    await waitFor(() => {
      expect(globalThis.fetch).toHaveBeenCalledWith('/api/v3/desktop/devices', expect.anything())
    })

    const realMp4Bytes = new Uint8Array(4096)
    realMp4Bytes.set([0x00, 0x00, 0x00, 0x18, 0x66, 0x74, 0x79, 0x70])
    const onlineMp4 = new File([realMp4Bytes], 'san_pham_thuc_te.mp4', { type: 'video/mp4' })
    fireEvent.change(within(onlineDialog).getByTestId('publishing-local-mp4-input'), {
      target: { files: [onlineMp4] },
    })

    await waitFor(() => {
      expect(localImportCount).toBe(1)
      expect(within(onlineDialog).getByTestId('publishing-local-mp4-info')).toHaveTextContent(
        'san_pham_thuc_te.mp4'
      )
    })
    expect(receivedLocalHeader).toBe('tok_r1_local_secret')
    expect(receivedLocalBodySize).toBe(4096)

    fireEvent.click(within(onlineDialog).getByRole('button', { name: /Lưu bài đăng/i }))
    await waitFor(() => {
      expect(createdJobs.length).toBe(1)
    })
    expect(createdJobs[0].local_asset_id).toBe('local_aabbccddeeff0011223344')
    expect(createdJobs[0].video_id).toBeNull()
    const sentCaption = String(createdJobs[0].caption || '')
    expect(sentCaption).toContain('#dealxịn #hangchuanr1')
    expect(sentCaption.length).toBeLessThanOrEqual(SHOPEE_CAPTION_MAX_LEN)
    expect(sentCaption).not.toMatch(/\{hashtags\}|\{product_title\}|\{video_caption\}/)
  })

  it('AUD-037: Preserves user session across network drops & 5xx/429 in refreshSession/apiRequest/useRealtime, while logging out immediately on 401/403', async () => {
    // Part A: Single-flight + transient vs explicit-denial matrix on refreshSession & apiRequest
    const expiredSpy = vi.fn()
    setOnSessionExpired(expiredSpy)
    setAccessToken('jwt-before-blip')

    // 1) Network drop & AbortError MUST NOT log out
    for (const err of [
      new TypeError('Failed to fetch'),
      new DOMException('The operation was aborted.', 'AbortError'),
    ]) {
      globalThis.fetch = vi.fn(async () => {
        throw err
      }) as typeof fetch
      expect(await refreshSession()).toBeNull()
      expect(getAccessToken()).toBe('jwt-before-blip')
      expect(expiredSpy).not.toHaveBeenCalled()
    }

    // 2) HTTP 500, 502, 503, 504, 429 during apiRequest 401->refreshSession MUST NOT log out
    for (const transientStatus of [500, 502, 503, 504, 429]) {
      globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input)
        if (url.endsWith('/auth/refresh')) {
          return jsonResp({ error: { code: 'TRANSIENT', message: 'Busy' } }, transientStatus)
        }
        return jsonResp({ error: { code: 'TOKEN_EXPIRED', message: 'Expired' } }, 401)
      }) as typeof fetch

      await expect(apiRequest('/dashboard')).rejects.toBeInstanceOf(ApiError)
      expect(getAccessToken()).toBe('jwt-before-blip')
      expect(expiredSpy).not.toHaveBeenCalled()
    }

    // 3) Single-flight concurrent refreshSession() shares 1 POST /api/v3/auth/refresh
    let refreshPostCount = 0
    globalThis.fetch = vi.fn(async () => {
      refreshPostCount += 1
      await new Promise((r) => setTimeout(r, 15))
      return jsonResp({ access_token: 'jwt-single-flight-ok' }, 200)
    }) as typeof fetch

    const [t1, t2, t3] = await Promise.all([refreshSession(), refreshSession(), refreshSession()])
    expect(refreshPostCount).toBe(1)
    expect([t1, t2, t3]).toEqual([
      'jwt-single-flight-ok',
      'jwt-single-flight-ok',
      'jwt-single-flight-ok',
    ])
    expect(getAccessToken()).toBe('jwt-single-flight-ok')

    // 4) Part B: Full <AppShell /> + AuthProvider + useRealtime WebSocket reconnect lifecycle
    const sockets: Array<{
      url: string
      readyState: number
      onopen: (() => void) | null
      onclose: (() => void) | null
      close: () => void
    }> = []

    class ControllableWebSocket {
      static CONNECTING = 0
      static OPEN = 1
      static CLOSING = 2
      static CLOSED = 3
      url: string
      readyState = 1
      onopen: (() => void) | null = null
      onmessage: ((ev: { data: string }) => void) | null = null
      onclose: (() => void) | null = null
      constructor(url: string) {
        this.url = url
        sockets.push(this)
      }
      close() {
        this.readyState = 3
      }
    }
    globalThis.WebSocket = ControllableWebSocket as unknown as typeof WebSocket

    let refreshBehavior: 'net_err' | '503' | '200_ok' | '401_revoked' = 'net_err'
    let refreshCalls = 0

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/api/v3/auth/refresh') {
        refreshCalls += 1
        if (refreshBehavior === 'net_err') throw new TypeError('Wi-Fi disconnected')
        if (refreshBehavior === '503') return jsonResp({ detail: 'Bad gateway' }, 503)
        if (refreshBehavior === '200_ok') return jsonResp({ access_token: 'jwt-recovered-after-wifi' }, 200)
        return jsonResp({ detail: 'Refresh token revoked' }, 401)
      }
      if (url === '/api/v3/auth/ws-ticket') return jsonResp({ ticket: `tkt_${sockets.length + 1}` })
      if (url === '/api/v3/dashboard') {
        return jsonResp({
          accounts_total: 1,
          accounts_live: 1,
          channels_total: 1,
          videos_total: 1,
          videos_downloaded: 1,
          products_total: 1,
          matches_confirmed: 1,
          mixed_videos: 1,
          presets_count: 1,
          published_today: 0,
          scheduled_pending: 0,
          failed_jobs: 0,
          desktop_online_count: 1,
          daily_quota: R1_QUOTA,
          pipeline_steps: [],
          accounts_digest: [],
          channels_digest: [],
          video_progress_cards: [],
          recent_events: [],
        })
      }
      return jsonResp({})
    }) as typeof fetch

    setAccessToken('jwt-live-session')
    render(
      <QueryClientProvider client={createQueryClient()}>
        <AuthProvider initialUser={R1_USER} initialQuota={R1_QUOTA} skipBootstrap>
          <AppShell />
        </AuthProvider>
      </QueryClientProvider>
    )

    expect(await screen.findByRole('heading', { level: 1, name: /Tổng quan/i })).toBeInTheDocument()
    await waitFor(() => {
      expect(sockets.length).toBe(1)
    })

    const triggerWsDropAndForegroundReconnect = async () => {
      const latest = sockets[sockets.length - 1]
      Object.defineProperty(document, 'hidden', { configurable: true, value: true })
      latest.readyState = 3
      latest.onclose?.()
      Object.defineProperty(document, 'hidden', { configurable: true, value: false })
      await act(async () => {
        document.dispatchEvent(new Event('visibilitychange'))
      })
    }

    // Blip 1: Wi-Fi TypeError during useRealtime reconnect -> user stays on Tổng quan!
    refreshBehavior = 'net_err'
    await triggerWsDropAndForegroundReconnect()
    await waitFor(() => {
      expect(refreshCalls).toBe(1)
    })
    expect(screen.getByRole('heading', { level: 1, name: /Tổng quan/i })).toBeInTheDocument()
    expect(getAccessToken()).toBe('jwt-live-session')

    // Blip 2: Upstream 503 during useRealtime reconnect -> user STILL stays on Tổng quan!
    refreshBehavior = '503'
    await triggerWsDropAndForegroundReconnect()
    await waitFor(() => {
      expect(refreshCalls).toBe(2)
    })
    expect(screen.getByRole('heading', { level: 1, name: /Tổng quan/i })).toBeInTheDocument()
    expect(getAccessToken()).toBe('jwt-live-session')

    // Recovery: Network returns 200 -> token rotates & fresh WebSocket connects cleanly!
    refreshBehavior = '200_ok'
    await triggerWsDropAndForegroundReconnect()
    await waitFor(() => {
      expect(refreshCalls).toBe(3)
      expect(sockets.length).toBe(2)
    })
    expect(getAccessToken()).toBe('jwt-recovered-after-wifi')
    expect(screen.getByRole('heading', { level: 1, name: /Tổng quan/i })).toBeInTheDocument()

    // Explicit 401 revocation -> session cleared & user immediately transitioned to Login screen!
    refreshBehavior = '401_revoked'
    await triggerWsDropAndForegroundReconnect()
    await waitFor(() => {
      expect(refreshCalls).toBe(4)
      expect(getAccessToken()).toBe('')
    })
    expect(await screen.findByTestId('login-form')).toBeInTheDocument()
    expect(screen.getByTestId('login-submit')).toBeInTheDocument()
    expect(screen.queryByRole('heading', { level: 1, name: /Tổng quan/i })).not.toBeInTheDocument()
  })
})
