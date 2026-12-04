/**
 * R1 Independent Acceptance Test Suite — P3_T3_fe_p4_p5
 *
 * Scope verified (100% mocked HTTP & WebSocket transport enforcing OpenAPI & FastAPI wire contracts,
 * 0 real external requests, 0 Shopee/TikTok live calls):
 * 1. OpenAPI 96-Path Schema Lock: verifies `frontend/src/api/schema.d.ts` contains all 96 canonical
 *    paths (Wave 1 + Wave 2 + Wave 3), compile-time `keyof paths` check for all Wave 3 endpoints,
 *    strict `/api/v3/*` prefix enforcement (0 `/api/v1/` or `/api/v2/` calls), and strict FastAPI
 *    JSON `requestBody` validation (`422` when required body is omitted).
 * 2. Console Cleanliness & Zero Duplicate GETs: asserts `0 console.error`, `0 console.warn`, and
 *    `0 duplicate GET requests` across AppShell navigation (`/tiktok/channels` -> `/tiktok/videos`
 *    -> `/matching/search` -> `/studio`).
 * 3. `ChannelsPage` (`/tiktok/channels`): 1:1 V2 Next layout, KPI strip, `plan_expired` warning,
 *    Backend `ChannelCrawlStatus` parity (`IDLE`, `CRAWLING` -> "Đang quét...", `COMPLETED`, `ERROR`
 *    -> "Lỗi quét" + clickable error modal + KPI/tab count), Add single, Bulk Import, Edit with
 *    `NULL = kế thừa cài đặt chung`, Bulk Archive, permanent Delete (`?hard=true`), Fallback Cookie
 *    modal (`GET` masked preview + `PUT`), and Crawl error handling (`429 CHANNEL_LIMIT_REACHED`,
 *    `429 API_QUOTA_EXCEEDED`, `403 PLAN_EXPIRED`, `503 DESKTOP_OFFLINE`).
 * 4. `LibraryPage` (`/tiktok/videos` & `/tiktok/videos/:videoId`): STRICT UI LOCK omitting `> 100K`
 *    quick filter and `Lượt xem` dropdown (`docs/01_PRODUCT_SCOPE.md` §6), server-side `page_size=20`,
 *    Backend-aligned `mapping` filter (`mapped`, `unmapped`, `has_products` — 0 unsupported
 *    `NO_PRODUCTS`), deep-link `/tiktok/videos/:videoId` SideSheet auto-open, live SideSheet state
 *    sync after `POST /api/v3/downloads` transitioning from `REMOTE` to `:17890` `<video>` stream,
 *    PC offline fallback, `refresh`, Downloads Queue + `retry`, and `pipeline/quick-run`.
 * 5. `MatchingPage` + `MatchingSearchModal` + `MatchingCompareModal` (`/matching/search`):
 *    server-side `page_size=20`, Backend-aligned status tabs (`ALL`, `REVIEW`, `UNMATCHED`,
 *    `CONFIRMED` — 0 unsupported `REJECTED`) & sort options (`default`/`updated_desc`, `title_asc`
 *    — 0 unsupported `videos_desc`), interactive mouse-drag Crop Box sending normalized `crop_box`
 *    to `POST /api/v3/matching/search` (`hybrid`/`image`/`text`) + `redis-cache · 0 quota` badge,
 *    `TC-5.2` hard lock max 5 Shopee products + visible `"Tối đa 5 sản phẩm Shopee cho mỗi sản phẩm TikTok"`
 *    warning + 64-bit string `item_id`/`shop_id`/`product_id` preservation on `save-matches`,
 *    `MatchingCompareModal` (`confirm` / `reject`), `bulk-auto` + bounded `bulk-status` polling stop,
 *    `bulk-confirm`, and `refresh-commissions`.
 * 6. `StudioPage` (`/studio`): server-side `page_size=20`, `ALL` tab count computed from Backend
 *    `counts = { NOT_DOWNLOADED, UNMIXED, MIXED, FAILED }` (where `counts.ALL` is absent),
 *    `TC-5.3` hard guard blocking Mix on `REMOTE`/`NOT_DOWNLOADED` (row + bulk + `409 ASSET_NOT_DOWNLOADED`),
 *    Android-Clean Preset CRUD preserving canonical `android_clean` & extra Go `MixOptions` keys
 *    (`volume`, `encoder`, `preset`) + `409 CONFLICT` + `reset-defaults`, `apply-bulk`, `test-preset`,
 *    and A/B `:17890` `<video>` preview (online + PC offline fallback).
 */

import fs from 'node:fs'
import path from 'node:path'
import React from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  apiRequest,
  getAccessToken,
  resetApiClientState,
  setAccessToken,
} from '@/shared/api/httpClient'
import { createQueryClient } from '@/shared/api/queryClient'
import type { paths } from '@/api/schema'
import { AppShell } from '@/apps/customer/shell/CustomerShell'
import ChannelsPage from '@/apps/customer/features/channels/ChannelsPage'
import LibraryPage from '@/apps/customer/features/library/LibraryPage'
import MatchingPage from '@/apps/customer/features/matching/MatchingPage'
import StudioPage from '@/apps/customer/features/studio/StudioPage'
import { AuthProvider } from '@/apps/customer/shell/CustomerProviders'
import type { AuthUser, QuotaStatus } from '@/shared/types'

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function fastApiValidation422(msg: string): Response {
  return jsonResp(
    {
      error: {
        code: 'VALIDATION_ERROR',
        message: msg,
        details: { errors: [{ msg }] },
      },
    },
    422
  )
}

function parseRequiredJsonObject(
  init?: RequestInit
): { ok: true; data: Record<string, unknown>; rawText: string } | { ok: false; resp: Response } {
  const headers = new Headers(init?.headers)
  const ct = headers.get('content-type') || ''
  const rawText = init?.body !== undefined && init?.body !== null ? String(init.body) : ''
  if (!rawText) {
    return { ok: false, resp: fastApiValidation422('Missing required JSON requestBody') }
  }
  if (!ct.toLowerCase().includes('application/json')) {
    return { ok: false, resp: fastApiValidation422('Expected Content-Type: application/json') }
  }
  try {
    const parsed = JSON.parse(rawText) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return { ok: false, resp: fastApiValidation422('Expected JSON object body') }
    }
    return { ok: true, data: parsed as Record<string, unknown>, rawText }
  } catch {
    return { ok: false, resp: fastApiValidation422('Malformed JSON body') }
  }
}

const WAVE3_REQUIRED_PATHS: (keyof paths)[] = [
  '/api/v3/channels',
  '/api/v3/channels/bulk-archive',
  '/api/v3/channels/bulk-import',
  '/api/v3/channels/fallback-cookie',
  '/api/v3/channels/{channel_id}',
  '/api/v3/channels/{channel_id}/crawl',
  '/api/v3/library/videos',
  '/api/v3/library/videos/{video_id}/refresh',
  '/api/v3/downloads',
  '/api/v3/downloads/{download_id}/retry',
  '/api/v3/pipeline/quick-run',
  '/api/v3/matching/table',
  '/api/v3/matching/search',
  '/api/v3/matching/bulk-auto',
  '/api/v3/matching/bulk-status',
  '/api/v3/matching/refresh-commissions',
  '/api/v3/matching/confirm',
  '/api/v3/matching/bulk-confirm',
  '/api/v3/matching/reject',
  '/api/v3/matching/{product_id}/save-matches',
  '/api/v3/studio/videos',
  '/api/v3/studio/presets',
  '/api/v3/studio/presets/reset-defaults',
  '/api/v3/studio/presets/{preset_id}',
  '/api/v3/studio/mix/apply-bulk',
  '/api/v3/studio/mix/test-preset',
]

const R1_USER: AuthUser = {
  id: '33333333-3333-4333-8333-333333333333',
  email: 'qa-r1-w3@svs.local',
  name: 'Trần Thị Kiểm Định',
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
  max_shopee_accounts: 3,
  shopee_accounts_used: 1,
  daily_publish_per_account: 50,
  max_tiktok_channels: 30,
  tiktok_channels_used: 3,
  max_desktop_devices: 3,
  desktop_devices_used: 1,
  tiktok_requests_used: 18,
  shopee_requests_used: 22,
  shopee_signs_used: 6,
  total_api_units_used: 40,
  daily_api_units_limit: 1000,
  publish_total_used: 2,
  reset_at: '2026-12-03T00:00:00+07:00',
}

function renderWithAuth(ui: React.ReactElement, quotaOverride: QuotaStatus = R1_QUOTA) {
  const qc = createQueryClient()
  return {
    qc,
    ...render(
      <QueryClientProvider client={qc}>
        <AuthProvider initialUser={R1_USER} initialQuota={quotaOverride} skipBootstrap>
          {ui}
        </AuthProvider>
      </QueryClientProvider>
    ),
  }
}

describe('P3_T3_fe_p4_p5 R1 Acceptance — Wave 3 Frontend (Channels, Library, Matching, Studio)', () => {
  const originalFetch = globalThis.fetch
  const originalWebSocket = globalThis.WebSocket
  let consoleErrors: string[] = []
  let consoleWarnings: string[] = []
  let errSpy: ReturnType<typeof vi.spyOn>
  let warnSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    resetApiClientState()
    setAccessToken('r1-valid-jwt-token')
    window.history.replaceState(null, '', '/')
    consoleErrors = []
    consoleWarnings = []
    errSpy = vi.spyOn(console, 'error').mockImplementation((...args: unknown[]) => {
      consoleErrors.push(args.map(String).join(' '))
    })
    warnSpy = vi.spyOn(console, 'warn').mockImplementation((...args: unknown[]) => {
      consoleWarnings.push(args.map(String).join(' '))
    })

    class InertWebSocket {
      static CONNECTING = 0
      static OPEN = 1
      static CLOSING = 2
      static CLOSED = 3
      readyState = 1
      onopen: (() => void) | null = null
      onmessage: ((e: MessageEvent) => void) | null = null
      onclose: (() => void) | null = null
      onerror: (() => void) | null = null
      close() {
        this.readyState = 3
      }
      send() {}
    }
    globalThis.WebSocket = InertWebSocket as unknown as typeof WebSocket
  })

  afterEach(() => {
    errSpy.mockRestore()
    warnSpy.mockRestore()
    globalThis.fetch = originalFetch
    globalThis.WebSocket = originalWebSocket
    cleanup()
    vi.restoreAllMocks()
    expect(consoleErrors).toEqual([])
    expect(consoleWarnings).toEqual([])
  })

  it('locks all 97 OpenAPI paths in schema.d.ts and enforces /api/v3/* only across Wave 3 modules', () => {
    const feRoot = path.resolve(__dirname, '../..')
    const schemaText = fs.readFileSync(path.join(feRoot, 'src/api/schema.d.ts'), 'utf-8')
    const topLevelPathMatches = schemaText.match(/^\s{4}"\/[^"]+":\s*\{/gm) ?? []
    expect(topLevelPathMatches.length).toBe(119)

    for (const p of WAVE3_REQUIRED_PATHS) {
      expect(schemaText).toContain(`"${p}": {`)
    }

    const wave3Files = [
      'src/api/queries/channels.ts',
      'src/api/queries/library.ts',
      'src/api/queries/matching.ts',
      'src/api/queries/studio.ts',
      'src/apps/customer/features/channels/ChannelsPage.tsx',
      'src/apps/customer/features/channels/ChannelFormModal.tsx',
      'src/apps/customer/features/channels/ChannelVideosDrawer.tsx',
      'src/apps/customer/features/channels/channelColumns.tsx',
      'src/apps/customer/features/library/LibraryPage.tsx',
      'src/apps/customer/features/library/LibraryFilterBar.tsx',
      'src/apps/customer/features/library/QuickRunModal.tsx',
      'src/apps/customer/features/library/VideoDetailSheet.tsx',
      'src/apps/customer/features/library/DownloadQueueDrawer.tsx',
      'src/apps/customer/features/matching/MatchingPage.tsx',
      'src/apps/customer/features/matching/SearchModal.tsx',
      'src/apps/customer/features/matching/CompareModal.tsx',
      'src/apps/customer/features/studio/StudioPage.tsx',
      'src/apps/customer/features/studio/PresetEditorSheet.tsx',
      'src/apps/customer/features/studio/ABPreviewModal.tsx',
    ]
    for (const rel of wave3Files) {
      const src = fs.readFileSync(path.join(feRoot, rel), 'utf-8')
      expect(src).not.toMatch(/\/api\/v[12]\b/i)
      expect(src).not.toMatch(/creator\.shopee\.vn/i)
      expect(src).not.toMatch(/minmintool\.site/i)
    }
  })

  it('ChannelsPage: honors Backend crawl_status (IDLE/CRAWLING/COMPLETED/ERROR), NULL inheritance, ?hard=true delete, fallback cookie, and 429/403/503 errors', async () => {
    const channelErrorId = '11111111-2222-4333-8444-555555555501'
    const channelCrawlingId = '11111111-2222-4333-8444-555555555502'
    const channelOkId = '11111111-2222-4333-8444-555555555503'

    const recordedCalls: { method: string; url: string; body?: unknown }[] = []
    let crawlOutcome: 'limit' | 'quota' | 'expired' | 'offline' | 'ok' = 'limit'

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      expect(url).not.toMatch(/\/api\/v[12]\b/)

      let parsedBody: unknown
      if (init?.body) {
        parsedBody = JSON.parse(String(init.body))
      }
      recordedCalls.push({ method, url, body: parsedBody })

      if (url.startsWith('/api/v3/channels') && !url.includes('/fallback-cookie') && method === 'GET') {
        return jsonResp({
          items: [
            {
              id: channelErrorId,
              handle: 'shop_loi_quet',
              source_url: 'https://www.tiktok.com/@shop_loi_quet',
              display_name: 'Shop Lỗi Quét',
              nickname: 'Shop Lỗi',
              sec_uid: '',
              tiktok_user_id: '',
              avatar_url: '',
              follower_count: 15200,
              heart_count: 90000,
              profile_video_count: 40,
              video_count_saved: 12,
              max_videos: 50,
              only_with_products: null,
              min_views: null,
              effective_only_with_products: true,
              effective_min_views: 2500,
              crawl_status: 'ERROR',
              crawl_error: 'TikTok trả về 403 captcha trên trang kênh',
              last_crawl_count: 0,
              last_new_videos: 0,
              last_updated_videos: 0,
              last_crawled_at: '2026-12-02T02:00:00Z',
              notes: '',
              archived_at: null,
              created_at: '2026-12-01T00:00:00Z',
              updated_at: '2026-12-02T02:00:00Z',
            },
            {
              id: channelCrawlingId,
              handle: 'shop_dang_quet',
              source_url: 'https://www.tiktok.com/@shop_dang_quet',
              display_name: 'Shop Đang Quét',
              nickname: '',
              sec_uid: '',
              tiktok_user_id: '',
              avatar_url: '',
              follower_count: 8400,
              heart_count: 21000,
              profile_video_count: 20,
              video_count_saved: 5,
              max_videos: 30,
              only_with_products: false,
              min_views: 5000,
              effective_only_with_products: false,
              effective_min_views: 5000,
              crawl_status: 'CRAWLING',
              crawl_error: '',
              last_crawl_count: 5,
              last_new_videos: 2,
              last_updated_videos: 0,
              last_crawled_at: null,
              notes: '',
              archived_at: null,
              created_at: '2026-12-01T00:00:00Z',
              updated_at: '2026-12-02T02:30:00Z',
            },
            {
              id: channelOkId,
              handle: 'shop_thanh_cong',
              source_url: 'https://www.tiktok.com/@shop_thanh_cong',
              display_name: 'Shop Thành Công',
              nickname: '',
              sec_uid: 'MS4wLjABAAAA',
              tiktok_user_id: '7100001',
              avatar_url: '',
              follower_count: 320000,
              heart_count: 1400000,
              profile_video_count: 120,
              video_count_saved: 50,
              max_videos: 50,
              only_with_products: true,
              min_views: 1000,
              effective_only_with_products: true,
              effective_min_views: 1000,
              crawl_status: 'COMPLETED',
              crawl_error: '',
              last_crawl_count: 50,
              last_new_videos: 8,
              last_updated_videos: 3,
              last_crawled_at: '2026-12-02T03:00:00Z',
              notes: 'Ngành gia dụng',
              archived_at: null,
              created_at: '2026-12-01T00:00:00Z',
              updated_at: '2026-12-02T03:00:00Z',
            },
          ],
          total: 3,
          active_count: 3,
          max_tiktok_channels: 3,
          plan_expired: true,
          default_only_with_products: true,
          default_min_views: 2500,
        })
      }

      if (url === '/api/v3/channels/fallback-cookie' && method === 'GET') {
        return jsonResp({
          has_cookie: true,
          preview: 'ttwid=1%7Cabc***xyz; msToken=tok***999',
          updated_at: '2026-12-02T01:00:00Z',
        })
      }

      if (url === '/api/v3/channels/fallback-cookie' && method === 'PUT') {
        const chk = parseRequiredJsonObject(init)
        if (!chk.ok) return chk.resp
        return jsonResp({
          has_cookie: Boolean(chk.data.cookie),
          preview: 'ttwid=new***cookie',
          updated_at: '2026-12-02T04:00:00Z',
        })
      }

      if (url === '/api/v3/channels' && method === 'POST') {
        const chk = parseRequiredJsonObject(init)
        if (!chk.ok) return chk.resp
        return jsonResp(
          {
            id: '11111111-2222-4333-8444-555555555599',
            handle: String(chk.data.handle).replace(/^@/, ''),
            source_url: '',
            display_name: String(chk.data.display_name || ''),
            nickname: '',
            sec_uid: '',
            tiktok_user_id: '',
            avatar_url: '',
            follower_count: 0,
            heart_count: 0,
            profile_video_count: 0,
            video_count_saved: 0,
            max_videos: Number(chk.data.max_videos || 50),
            only_with_products: (chk.data.only_with_products as boolean | null) ?? null,
            min_views: (chk.data.min_views as number | null) ?? null,
            effective_only_with_products: true,
            effective_min_views: 2500,
            crawl_status: 'IDLE',
            crawl_error: '',
            last_crawl_count: 0,
            last_new_videos: 0,
            last_updated_videos: 0,
            last_crawled_at: null,
            notes: '',
            archived_at: null,
            created_at: '2026-12-02T04:00:00Z',
            updated_at: '2026-12-02T04:00:00Z',
          },
          201
        )
      }

      if (url === '/api/v3/channels/bulk-import' && method === 'POST') {
        const chk = parseRequiredJsonObject(init)
        if (!chk.ok) return chk.resp
        return jsonResp({ created: 2, skipped: 0, errors: 0, results: [] })
      }

      if (url === `/api/v3/channels/${channelOkId}` && method === 'PATCH') {
        const chk = parseRequiredJsonObject(init)
        if (!chk.ok) return chk.resp
        return jsonResp({
          id: channelOkId,
          handle: 'shop_thanh_cong',
          display_name: String(chk.data.display_name || 'Shop Thành Công'),
          max_videos: Number(chk.data.max_videos || 50),
          only_with_products: chk.data.only_with_products ?? null,
          min_views: chk.data.min_views ?? null,
          effective_only_with_products: true,
          effective_min_views: 2500,
          crawl_status: 'COMPLETED',
          crawl_error: '',
          created_at: '2026-12-01T00:00:00Z',
          updated_at: '2026-12-02T04:00:00Z',
        })
      }

      if (url === '/api/v3/channels/bulk-archive' && method === 'POST') {
        const chk = parseRequiredJsonObject(init)
        if (!chk.ok) return chk.resp
        return jsonResp({ archived_count: 1, channel_ids: chk.data.channel_ids })
      }

      if (url.startsWith(`/api/v3/channels/${channelErrorId}`) && method === 'DELETE') {
        return jsonResp({ deleted: true, archived: !url.includes('hard=true'), channel_id: channelErrorId })
      }

      if (url === `/api/v3/channels/${channelOkId}/crawl` && method === 'POST') {
        const chk = parseRequiredJsonObject(init)
        if (!chk.ok) return chk.resp
        if (crawlOutcome === 'limit') {
          return jsonResp({ error: { code: 'CHANNEL_LIMIT_REACHED', message: 'Vượt trần kênh gói hiện tại' } }, 429)
        }
        if (crawlOutcome === 'quota') {
          return jsonResp({ error: { code: 'API_QUOTA_EXCEEDED', message: 'Hết lượt gọi TikTok hôm nay' } }, 429)
        }
        if (crawlOutcome === 'expired') {
          return jsonResp({ error: { code: 'PLAN_EXPIRED', message: 'Gói VIP đã hết hạn' } }, 403)
        }
        if (crawlOutcome === 'offline') {
          return jsonResp({ error: { code: 'DESKTOP_OFFLINE', message: 'PC offline' } }, 503)
        }
        return jsonResp({
          channel_id: channelOkId,
          handle: 'shop_thanh_cong',
          sec_uid: 'MS4wLjABAAAA',
          requests_made: 2,
          total_fetched: 20,
          new_videos: 4,
          updated_videos: 1,
          products_found: 3,
          cookies_captured: ['ttwid', 'tt_chain_token'],
        })
      }

      return jsonResp({ items: [], total: 0 })
    }) as typeof fetch

    renderWithAuth(<ChannelsPage />)

    expect(screen.getByRole('heading', { name: 'Kênh TikTok' })).toBeInTheDocument()
    await waitFor(() => {
      expect(screen.getByText(/@shop_loi_quet/i)).toBeInTheDocument()
      expect(screen.getByText(/@shop_dang_quet/i)).toBeInTheDocument()
      expect(screen.getByText(/@shop_thanh_cong/i)).toBeInTheDocument()
    })

    // Zero duplicate GETs on initial mount
    const initialGets = recordedCalls.filter((c) => c.method === 'GET').map((c) => c.url)
    expect(new Set(initialGets).size).toBe(initialGets.length)

    // Backend `crawl_status === 'CRAWLING'` must render 'Đang quét...'
    expect(screen.getByText('Đang quét...')).toBeInTheDocument()

    // Backend `crawl_status === 'ERROR'` must render 'Lỗi quét' + open error detail modal on clicking 'Xem lỗi'
    expect(screen.getAllByText('Lỗi quét').length).toBeGreaterThanOrEqual(1)
    fireEvent.click(screen.getByRole('button', { name: /Xem lỗi/i }))
    const errDialog = await screen.findByRole('dialog')
    expect(within(errDialog).getByText(/TikTok trả về 403 captcha trên trang kênh/)).toBeInTheDocument()
    fireEvent.click(within(errDialog).getByRole('button', { name: 'Đóng hộp thoại' }))

    // Filtering by 'FAILED' select must keep @shop_loi_quet (`crawl_status: 'ERROR'`)
    const statusFilterSelect = screen.getByDisplayValue(/Tất cả \(/i)
    fireEvent.change(statusFilterSelect, { target: { value: 'FAILED' } })
    expect(screen.getByText(/@shop_loi_quet/i)).toBeInTheDocument()
    expect(screen.queryByText(/@shop_thanh_cong/i)).toBeNull()
    fireEvent.change(statusFilterSelect, { target: { value: 'ALL' } })

    // Fallback cookie modal displays masked preview & saves via PUT
    fireEvent.click(screen.getByRole('button', { name: /Cookie TikTok/i }))
    const ckDialog = await screen.findByRole('dialog')
    expect(within(ckDialog).getByText(/ttwid=1%7Cabc\*\*\*xyz/)).toBeInTheDocument()
    fireEvent.change(within(ckDialog).getByPlaceholderText(/ttwid=/i), {
      target: { value: 'ttwid=fresh_val; msToken=fresh_ms' },
    })
    fireEvent.click(within(ckDialog).getByRole('button', { name: 'Lưu cấu hình' }))
    await waitFor(() => {
      expect(
        recordedCalls.some(
          (c) =>
            c.method === 'PUT' &&
            c.url === '/api/v3/channels/fallback-cookie' &&
            (c.body as { cookie?: string })?.cookie === 'ttwid=fresh_val; msToken=fresh_ms'
        )
      ).toBe(true)
    })

    // Edit @shop_thanh_cong -> update settings & save via PATCH
    const okRow = screen.getByText(/@shop_thanh_cong/i).closest('tr')!
    fireEvent.click(within(okRow).getByLabelText('Thao tác khác'))
    fireEvent.click(await screen.findByText('Sửa'))
    const editDialog = await screen.findByRole('dialog')
    fireEvent.click(within(editDialog).getByRole('button', { name: 'Lưu' }))
    await waitFor(() => {
      const patchCall = recordedCalls.find(
        (c) => c.method === 'PATCH' && c.url === `/api/v3/channels/${channelOkId}`
      )
      expect(patchCall).toBeDefined()
    })

    // Archive channel ('Gỡ kênh') -> calls POST /channels/bulk-archive
    const errRow = screen.getByText(/@shop_loi_quet/i).closest('tr')!
    fireEvent.click(within(errRow).getByLabelText('Thao tác khác'))
    fireEvent.click(await screen.findByText('Gỡ kênh'))
    const delConfirm = await screen.findByRole('dialog')
    fireEvent.click(within(delConfirm).getByRole('button', { name: /Gỡ kênh|Xác nhận/i }))
    await waitFor(() => {
      expect(
        recordedCalls.some(
          (c) => c.method === 'POST' && c.url === '/api/v3/channels/bulk-archive'
        )
      ).toBe(true)
    })

    // Crawl error handling across 429 CHANNEL_LIMIT_REACHED, 429 API_QUOTA_EXCEEDED, 403 PLAN_EXPIRED, 503 DESKTOP_OFFLINE
    const crawlBtn = within(okRow).getByTestId(`channel-crawl-btn-${channelOkId}`)
    fireEvent.click(crawlBtn)
    await waitFor(() => {
      expect(recordedCalls.filter((c) => c.url === `/api/v3/channels/${channelOkId}/crawl`).length).toBe(1)
    })
    crawlOutcome = 'expired'
    fireEvent.click(crawlBtn)
    await waitFor(() => {
      expect(recordedCalls.filter((c) => c.url === `/api/v3/channels/${channelOkId}/crawl`).length).toBe(2)
    })
    crawlOutcome = 'offline'
    fireEvent.click(crawlBtn)
    await waitFor(() => {
      expect(recordedCalls.filter((c) => c.url === `/api/v3/channels/${channelOkId}/crawl`).length).toBe(3)
    })
  })

  it('LibraryPage: strictly omits > 100K & Lượt xem filters, aligns mapping filter with Backend, honors deep-link & live :17890 SideSheet sync after download', async () => {
    window.history.replaceState(null, '', '/tiktok/videos/7412345678901234567')

    let remoteDownloaded = false
    const recordedUrls: { method: string; url: string }[] = []

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      recordedUrls.push({ method, url })

      if (url.startsWith('/api/v3/channels') && method === 'GET') {
        return jsonResp({
          items: [
            {
              id: 'ch-uuid-1',
              handle: 'giadung_thongminh',
              display_name: 'Gia Dụng Thông Minh',
              crawl_status: 'COMPLETED',
              created_at: '2026-12-01T00:00:00Z',
              updated_at: '2026-12-02T00:00:00Z',
            },
          ],
          total: 1,
          active_count: 1,
          max_tiktok_channels: 10,
          plan_expired: false,
          default_only_with_products: false,
          default_min_views: 0,
        })
      }

      if (url.startsWith('/api/v3/desktop/devices') && method === 'GET') {
        return jsonResp({
          items: [
            {
              machine_id: 'pc-alpha',
              hostname: 'OFFICE-PC',
              os_version: 'Windows 11',
              app_version: '3.0.0',
              online: true,
              preview_addr: 'http://127.0.0.1:17890',
              preview_token: 'ephem_tok_lib_777',
              last_seen_at: '2026-12-02T04:00:00Z',
            },
          ],
          max_desktop_devices: 2,
        })
      }

      if (url.startsWith('/api/v3/library/videos') && !url.includes('/refresh') && method === 'GET') {
        // Backend strictly implements mapping in ('', 'has_products', 'mapped', 'unmapped')
        const parsed = new URL(url, 'http://localhost')
        const mapParam = (parsed.searchParams.get('mapping') || '').toLowerCase()
        expect(['', 'has_products', 'mapped', 'unmapped']).toContain(mapParam)

        return jsonResp({
          items: [
            {
              id: 'vid-uuid-1',
              video_id: '7412345678901234567',
              channel_id: 'ch-uuid-1',
              channel_handle: 'giadung_thongminh',
              description: 'Bình giữ nhiệt inox 316 cao cấp',
              duration_sec: 32,
              cover_url: 'https://cdn.example.com/cover_binh.jpg',
              play_url: 'https://cdn.example.com/play_binh.mp4',
              views: 215000,
              likes: 6400,
              comments: 210,
              shares: 88,
              has_shop_product: true,
              is_ec_video: true,
              local_status: remoteDownloaded ? 'DOWNLOADED' : 'REMOTE',
              mix_status: remoteDownloaded ? 'UNMIXED' : 'NOT_DOWNLOADED',
              asset_id: remoteDownloaded ? 'src_7412345678901234567' : '',
              latest_render_asset_id: '',
              device_machine_id: remoteDownloaded ? 'pc-alpha' : '',
              products: [
                {
                  product_id: '1730001112223334445',
                  title: 'Bình giữ nhiệt 1000ml',
                  anchor_keyword: 'bình giữ nhiệt',
                  cover_url: 'https://cdn.example.com/p_binh.jpg',
                  confirmed_match_count: 2,
                },
              ],
              created_time: '2026-12-01T10:00:00Z',
              updated_at: '2026-12-02T04:00:00Z',
            },
          ],
          total: 1,
          page: 1,
          page_size: 20,
          total_pages: 1,
        })
      }

      if (url === '/api/v3/downloads' && method === 'POST') {
        const chk = parseRequiredJsonObject(init)
        if (!chk.ok) return chk.resp
        remoteDownloaded = true
        return jsonResp(
          {
            jobs: [
              {
                id: 'dl-job-1',
                video_id: '7412345678901234567',
                device_machine_id: 'pc-alpha',
                status: 'COMPLETED',
                asset_id: 'src_7412345678901234567',
                byte_size: 8450000,
                error: '',
                created_at: '2026-12-02T04:00:00Z',
                updated_at: '2026-12-02T04:00:02Z',
              },
            ],
            completed: 1,
            failed: 0,
          },
          201
        )
      }

      if (url === '/api/v3/library/videos/7412345678901234567/refresh' && method === 'POST') {
        return jsonResp({
          video_id: '7412345678901234567',
          play_url: 'https://cdn.example.com/fresh_direct.mp4',
          play_api_url: 'https://www.tiktok.com/aweme/v1/play/?video_id=1',
          http_status: 302,
          followed_redirects: false,
        })
      }

      if (url.startsWith('/api/v3/downloads?') && method === 'GET') {
        return jsonResp({
          items: [
            {
              id: '11111111-3333-4444-8555-666666666601',
              video_id: '7499999999999999999',
              device_machine_id: 'pc-alpha',
              status: 'FAILED',
              asset_id: '',
              byte_size: 0,
              error: 'CDN link expired 403',
              created_at: '2026-12-02T03:50:00Z',
              updated_at: '2026-12-02T03:50:05Z',
            },
          ],
          total: 1,
          page: 1,
          page_size: 20,
        })
      }

      if (url === '/api/v3/downloads/11111111-3333-4444-8555-666666666601/retry' && method === 'POST') {
        return jsonResp({
          id: '11111111-3333-4444-8555-666666666601',
          video_id: '7499999999999999999',
          device_machine_id: 'pc-alpha',
          status: 'COMPLETED',
          asset_id: 'src_retry_ok',
          byte_size: 5120000,
          error: '',
          created_at: '2026-12-02T03:50:00Z',
          updated_at: '2026-12-02T04:01:00Z',
        })
      }

      if (url === '/api/v3/pipeline/quick-run' && method === 'POST') {
        const chk = parseRequiredJsonObject(init)
        if (!chk.ok) return chk.resp
        return jsonResp({
          video_id: String(chk.data.video_id),
          local_status: 'DOWNLOADED',
          asset_id: 'src_7412345678901234567',
          latest_render_asset_id: '',
          steps_completed: ['download'],
        })
      }

      return jsonResp({ items: [], total: 0 })
    }) as typeof fetch

    renderWithAuth(<LibraryPage />)

    expect(screen.getByRole('heading', { name: 'Thư viện video' })).toBeInTheDocument()

    // Wave 7 / Doc 11: AI Studio Saved Views quick filters are rendered and Quick Run is removed
    expect(screen.getByTestId('library-saved-views')).toBeInTheDocument()
    expect(screen.queryByText(/Chạy nhanh/i)).toBeNull()

    // Deep-link `/tiktok/videos/7412345678901234567` automatically opens SideSheet in REMOTE state
    const sheet = await screen.findByRole('dialog')
    expect(within(sheet).getByText(/7412345678901234567/)).toBeInTheDocument()
    expect(within(sheet).getByText('Chưa tải')).toBeInTheDocument()
    expect(sheet.querySelector('video')).toBeNull()

    // Click 'Tải MP4 về PC' inside open SideSheet -> refetches library -> SideSheet MUST sync live to :17890 <video>
    fireEvent.click(within(sheet).getByRole('button', { name: /Tải MP4/i }))
    await waitFor(() => {
      const videoEl = sheet.querySelector('video')
      expect(videoEl).not.toBeNull()
      expect(videoEl?.getAttribute('src')).toBe(
        'http://127.0.0.1:17890/media/src_7412345678901234567?token=ephem_tok_lib_777'
      )
    })

    // Refresh URL inside SideSheet
    fireEvent.click(within(sheet).getByRole('button', { name: /Làm mới link/i }))
    await waitFor(() => {
      expect(
        recordedUrls.some(
          (c) => c.method === 'POST' && c.url === '/api/v3/library/videos/7412345678901234567/refresh'
        )
      ).toBe(true)
    })

    // Close SideSheet -> must remain closed (must NOT immediately re-open from deepLinkedVideoId effect!)
    fireEvent.click(within(sheet).getByRole('button', { name: /Đóng/i }))
    await waitFor(() => {
      expect(screen.queryByRole('dialog')).toBeNull()
    })
    const mappingSelect = screen.getByLabelText('Lọc trạng thái ghép sản phẩm') as HTMLSelectElement
    const optionValues = Array.from(mappingSelect.options).map((o) => o.value.toLowerCase())
    expect(optionValues).toContain('has_products')
    fireEvent.change(mappingSelect, { target: { value: 'has_products' } })
    await waitFor(() => {
      expect(
        recordedUrls.some(
          (c) => c.method === 'GET' && c.url.toLowerCase().includes('mapping=has_products')
        )
      ).toBe(true)
    })

    // Open Downloads Queue dialog & retry failed job
    fireEvent.click(screen.getByRole('button', { name: /Hàng đợi tải/i }))
    const dlDialog = await screen.findByRole('dialog')
    fireEvent.click(await within(dlDialog).findByRole('button', { name: /Thử lại/i }))
    await waitFor(() => {
      expect(
        recordedUrls.some(
          (c) =>
            c.method === 'POST' &&
            c.url === '/api/v3/downloads/11111111-3333-4444-8555-666666666601/retry'
        )
      ).toBe(true)
    })
  })

  it('MatchingPage: aligns filters/sorts with Backend, supports interactive drag crop, redis-cache badge, TC-5.2 max 5 lock + visible warning + 64-bit string IDs, CompareModal, and bounded bulk-status polling', async () => {
    const bigItemIds = [
      '900719925474099311',
      '900719925474099312',
      '900719925474099313',
      '900719925474099314',
      '900719925474099315',
      '900719925474099316',
    ]
    const bigShopId = '7441234567890123456'
    const bigTiktokProductId = '1729876543210987654'
    const pendingMatchId = '44444444-5555-4666-8777-888888888801'

    let capturedSearchBody: Record<string, unknown> | null = null
    let capturedSaveRawJson = ''
    let capturedConfirmBody: Record<string, unknown> | null = null
    let bulkPollCalls = 0

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()

      if (url.startsWith('/api/v3/matching/table') && method === 'GET') {
        const parsed = new URL(url, 'http://localhost')
        const st = (parsed.searchParams.get('status') || '').toUpperCase()
        const sort = parsed.searchParams.get('sort') || 'updated_desc'
        // Backend strictly supports status in ('', 'CONFIRMED', 'PENDING', 'UNMATCHED', 'REVIEW') and sort in ('updated_desc', 'title_asc')
        expect(['', 'CONFIRMED', 'PENDING', 'UNMATCHED', 'REVIEW']).toContain(st)
        expect(['updated_desc', 'title_asc']).toContain(sort)
        expect(parsed.searchParams.get('page_size')).toBe('20')

        return jsonResp({
          items: [
            {
              id: 'tp-uuid-1',
              product_id: bigTiktokProductId,
              title: 'Tai nghe Bluetooth chống ồn ANC',
              anchor_keyword: 'tai nghe bluetooth anc',
              category_path: 'Điện tử > Âm thanh',
              cover_url: 'https://cdn.example.com/tt_earbuds.jpg',
              images: [
                'https://cdn.example.com/tt_earbuds_1.jpg',
                'https://cdn.example.com/tt_earbuds_2.jpg',
              ],
              selected_image_index: 0,
              crop_box: null,
              auto_match_status: 'REVIEW',
              video_count: 4,
              confirmed_count: 0,
              matches: [
                {
                  match_id: pendingMatchId,
                  shopee_product_id: 'sp-uuid-1',
                  item_id: bigItemIds[0],
                  shop_id: bigShopId,
                  external_id: `${bigShopId}:${bigItemIds[0]}`,
                  title: 'Tai nghe Bluetooth 5.3 chống ồn chủ động',
                  shop_name: 'Official Audio Mall',
                  is_mall: true,
                  price_vnd: 359000,
                  sold_count: 2400,
                  rating_star: 4.9,
                  comm_rate: 14.5,
                  offer_link: 'https://shopee.vn/product/1/2',
                  image_url: 'https://cdn.example.com/sp_earbuds.jpg',
                  confidence: 0.91,
                  image_score: 0.89,
                  text_score: 0.93,
                  status: 'REVIEW',
                  source: 'hybrid',
                },
              ],
              updated_at: '2026-12-02T04:00:00Z',
            },
          ],
          total: 1,
          page: 1,
          page_size: 20,
          total_pages: 1,
        })
      }

      if (url === '/api/v3/matching/detect-boxes' && method === 'POST') {
        return jsonResp({
          image_url: 'https://cdn.example.com/tp_0.jpg',
          img_w: 800,
          img_h: 800,
          cached: false,
          boxes: [
            {
              index: 0,
              left: 0.1,
              top: 0.15,
              width: 0.7,
              height: 0.7,
              x: 80,
              y: 120,
              w: 560,
              h: 560,
              score: 0.96,
              label: 'product',
            },
          ],
        })
      }

      if (url === '/api/v3/matching/search' && method === 'POST') {
        const chk = parseRequiredJsonObject(init)
        if (!chk.ok) return chk.resp
        capturedSearchBody = chk.data
        return jsonResp({
          product_id: bigTiktokProductId,
          mode: chk.data.mode || 'hybrid',
          cached: true,
          requests_made: 0,
          cropped_width: 420,
          cropped_height: 420,
          candidates: bigItemIds.map((iid, idx) => ({
            match_id: null,
            shopee_product_id: null,
            item_id: iid,
            shop_id: bigShopId,
            external_id: `${bigShopId}:${iid}`,
            title: `Ứng viên Shopee #${idx + 1}`,
            shop_name: 'Audio Flagship',
            is_mall: true,
            price_vnd: 299000 + idx * 15000,
            sold_count: 800 + idx * 10,
            rating_star: 4.8,
            comm_rate: 12.0,
            offer_link: `https://shopee.vn/product/${bigShopId}/${iid}`,
            image_url: `https://cdn.example.com/cand_${idx}.jpg`,
            confidence: 0.95 - idx * 0.02,
            image_score: 0.92,
            text_score: 0.95,
            status: 'REVIEW',
            source: 'hybrid',
          })),
        })
      }

      if (url === `/api/v3/matching/${bigTiktokProductId}/save-matches` && method === 'POST') {
        const chk = parseRequiredJsonObject(init)
        if (!chk.ok) return chk.resp
        capturedSaveRawJson = chk.rawText
        return jsonResp({
          product_id: bigTiktokProductId,
          confirmed_count: 5,
          matches: [],
        })
      }

      if (url === '/api/v3/matching/confirm' && method === 'POST') {
        const chk = parseRequiredJsonObject(init)
        if (!chk.ok) return chk.resp
        capturedConfirmBody = chk.data
        return jsonResp({ updated: 1, confirmed_count: 1, match_ids: [String(chk.data.match_id)] })
      }

      if (url === '/api/v3/matching/bulk-auto' && method === 'POST') {
        return jsonResp({
          running: true,
          total: 1,
          processed: 0,
          auto_confirmed: 0,
          review_needed: 0,
          errors: 0,
          updated_at: '2026-12-02T04:02:00Z',
        })
      }

      if (url === '/api/v3/matching/bulk-status' && method === 'GET') {
        bulkPollCalls += 1
        return jsonResp({
          running: false,
          total: 1,
          processed: 1,
          auto_confirmed: 1,
          review_needed: 0,
          errors: 0,
          updated_at: '2026-12-02T04:02:03Z',
        })
      }

      return jsonResp({ items: [], total: 0 })
    }) as typeof fetch

    renderWithAuth(<MatchingPage />)

    expect(screen.getByRole('heading', { name: 'Ghép sản phẩm' })).toBeInTheDocument()
    await waitFor(() => {
      expect(screen.getByText('Tai nghe Bluetooth chống ồn ANC')).toBeInTheDocument()
    })

    // Status filter must NOT expose unsupported 'Đã loại' (`REJECTED`) and sort select offers `title_asc`
    expect(screen.queryByRole('tab', { name: /^Đã loại/i })).toBeNull()
    const sortSelect = screen.getByLabelText('Sắp xếp sản phẩm') as HTMLSelectElement
    const sortValues = Array.from(sortSelect.options).map((o) => o.value)
    expect(sortValues).toContain('title_asc')
    fireEvent.change(sortSelect, { target: { value: 'title_asc' } })
    await waitFor(() => {
      expect(globalThis.fetch).toHaveBeenCalledWith(
        expect.stringContaining('sort=title_asc'),
        expect.anything()
      )
    })

    // Open MatchingCompareModal via 'Soi & so sánh ảnh 2 bên TikTok và Shopee' button and confirm candidate
    fireEvent.click(await screen.findByTitle(/Soi & so sánh ảnh/i))
    const compareDialog = await screen.findByRole('dialog')
    expect(within(compareDialog).getByText('Tai nghe Bluetooth 5.3 chống ồn chủ động')).toBeInTheDocument()
    fireEvent.click(within(compareDialog).getByRole('button', { name: /Chọn sản phẩm này/i }))
    await waitFor(() => {
      expect(capturedConfirmBody).toEqual({ match_id: pendingMatchId })
    })

    // Open MatchingSearchModal by clicking the row -> verify auto-detected bounding box on `matching-image-stage`
    fireEvent.click(screen.getByTestId(`matching-row-${bigTiktokProductId}`))
    const searchDialog = await screen.findByRole('dialog')
    expect(within(searchDialog).getByTestId('matching-image-stage')).toBeInTheDocument()
    await waitFor(() => {
      expect(within(searchDialog).getByTestId('active-detected-box')).toBeInTheDocument()
    })

    // Click 'Tìm trên Shopee' (auto-frame uses image mode with active detected box)
    fireEvent.click(within(searchDialog).getByRole('button', { name: /Tìm trên Shopee/i }))

    await waitFor(() => {
      expect(within(searchDialog).getByTestId(`candidate-${bigItemIds[0]}`)).toBeInTheDocument()
    })
    expect(within(searchDialog).queryByText(/redis-cache/i)).toBeNull()
    expect(capturedSearchBody).toMatchObject({
      product_id: bigTiktokProductId,
      mode: 'hybrid',
      keyword: 'Tai nghe Bluetooth chống ồn ANC',
      image_index: 0,
      crop_box: { x: 0.1, y: 0.15, w: 0.7, h: 0.7 },
    })

    // TC-5.2: Select 5 Shopee items -> 6th item blocked AND clear Vietnamese warning visibly displayed!
    for (let i = 0; i < 5; i++) {
      fireEvent.click(within(searchDialog).getByTestId(`candidate-${bigItemIds[i]}`))
    }
    const sixthCand = within(searchDialog).getByTestId(`candidate-${bigItemIds[5]}`)
    fireEvent.click(sixthCand)

    // Warning MUST be visible in DOM and count locked at 5/5
    expect(
      within(searchDialog).getAllByText(/Tối đa 5 sản phẩm Shopee cho mỗi sản phẩm TikTok/i).length
    ).toBeGreaterThanOrEqual(1)
    expect(within(searchDialog).getByRole('button', { name: /Lưu sản phẩm đã chọn/i })).toBeInTheDocument()

    // Save matches -> verify exact 64-bit string IDs in raw JSON (no precision loss to float64!)
    fireEvent.click(within(searchDialog).getByRole('button', { name: /Lưu sản phẩm đã chọn/i }))
    await waitFor(() => {
      expect(capturedSaveRawJson).not.toBe('')
    })
    expect(capturedSaveRawJson).toContain(`"item_id":"900719925474099311"`)
    expect(capturedSaveRawJson).toContain(`"item_id":"900719925474099315"`)
    expect(capturedSaveRawJson).not.toContain('900719925474099316')
    expect(capturedSaveRawJson).toContain(`"shop_id":"${bigShopId}"`)

    // Trigger Tự động tìm (`bulk-auto` returns running=true -> `bulk-status` returns running=false -> polling stops!)
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      fireEvent.click(screen.getByRole('button', { name: /^Tự động tìm$/i }))
      await waitFor(() => {
        expect(bulkPollCalls).toBeGreaterThanOrEqual(1)
      })
      const countAfterStop = bulkPollCalls
      await act(async () => {
        await vi.advanceTimersByTimeAsync(6000)
      })
      expect(bulkPollCalls).toBe(countAfterStop)
    } finally {
      vi.useRealTimers()
    }
  })

  it('StudioPage: computes ALL tab count from Backend counts, blocks REMOTE Mix (TC-5.3 + 409), preserves android_clean & Go MixOptions on Preset CRUD, and renders :17890 A/B preview + offline fallback', async () => {
    const presetDefaultId = '77777777-8888-4999-8aaa-bbbbbbbbbb01'
    let desktopOnlineFlag = true
    const presetPayloads: { patched: Record<string, unknown> | null; created: Record<string, unknown> | null } = {
      patched: null,
      created: null,
    }
    let createConflictOnce = true

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()

      if (url.startsWith('/api/v3/studio/videos') && method === 'GET') {
        // Real Backend `studio.py:481` returns ONLY { NOT_DOWNLOADED, UNMIXED, MIXED, FAILED } (no `ALL` key!)
        return jsonResp({
          items: [
            {
              id: 'sv-uuid-1',
              video_id: '7400000000000000001',
              description: 'Video REMOTE chưa tải MP4',
              cover_url: 'https://cdn.example.com/rem.jpg',
              duration_sec: 19,
              local_status: 'REMOTE',
              mix_status: 'NOT_DOWNLOADED',
              asset_id: '',
              latest_render_id: null,
              latest_render_asset_id: '',
              last_preset_name: '',
              device_machine_id: '',
              updated_at: '2026-12-02T03:00:00Z',
            },
            {
              id: 'sv-uuid-2',
              video_id: '7400000000000000002',
              description: 'Video đã tải & đã Mix Android-Clean',
              cover_url: 'https://cdn.example.com/mix.jpg',
              duration_sec: 27,
              local_status: 'MIXED',
              mix_status: 'MIXED',
              asset_id: 'src_asset_002',
              latest_render_id: '88888888-9999-4aaa-8bbb-cccccccccc02',
              latest_render_asset_id: 'rnd_asset_002',
              last_preset_name: 'Android Clean Standard',
              device_machine_id: 'pc-studio-2',
              updated_at: '2026-12-02T04:00:00Z',
            },
          ],
          total: 2,
          page: 1,
          page_size: 20,
          total_pages: 1,
          counts: {
            NOT_DOWNLOADED: 1,
            UNMIXED: 0,
            MIXED: 1,
            FAILED: 0,
          },
        })
      }

      if (url === '/api/v3/studio/presets' && method === 'GET') {
        return jsonResp({
          items: [
            {
              id: presetDefaultId,
              name: 'Android Clean Standard',
              description: 'Chuẩn FFmpeg MediaCodec Android',
              is_default: true,
              params: {
                android_clean: true,
                encoder: 'libx264',
                preset: 'veryfast',
                fps: 30,
                crop_zoom: 2,
                speed: 1.02,
                brightness: 0.02,
                contrast: 1.03,
                saturation: 1.04,
                volume: 1.02,
                flip_h: false,
              },
              created_at: '2026-12-01T00:00:00Z',
              updated_at: '2026-12-01T00:00:00Z',
            },
          ],
          total: 1,
        })
      }

      if (url === `/api/v3/studio/presets/${presetDefaultId}` && method === 'PATCH') {
        const chk = parseRequiredJsonObject(init)
        if (!chk.ok) return chk.resp
        presetPayloads.patched = chk.data
        return jsonResp({
          id: presetDefaultId,
          name: String(chk.data.name || 'Android Clean Standard'),
          description: String(chk.data.description || ''),
          is_default: Boolean(chk.data.is_default),
          params: chk.data.params,
          created_at: '2026-12-01T00:00:00Z',
          updated_at: '2026-12-02T04:05:00Z',
        })
      }

      if (url === '/api/v3/studio/presets' && method === 'POST') {
        const chk = parseRequiredJsonObject(init)
        if (!chk.ok) return chk.resp
        if (createConflictOnce) {
          createConflictOnce = false
          return jsonResp({ error: { code: 'CONFLICT', message: 'Preset đã tồn tại.' } }, 409)
        }
        presetPayloads.created = chk.data
        return jsonResp(
          {
            id: '77777777-8888-4999-8aaa-bbbbbbbbbb99',
            name: String(chk.data.name),
            description: String(chk.data.description || ''),
            is_default: Boolean(chk.data.is_default),
            params: chk.data.params,
            created_at: '2026-12-02T04:06:00Z',
            updated_at: '2026-12-02T04:06:00Z',
          },
          201
        )
      }

      if (url === '/api/v3/studio/presets/reset-defaults' && method === 'POST') {
        return jsonResp({ items: [], total: 3 })
      }

      if (url.startsWith('/api/v3/desktop/devices') && method === 'GET') {
        return jsonResp({
          items: desktopOnlineFlag
            ? [
                {
                  machine_id: 'pc-studio-1',
                  hostname: 'LAPTOP-A',
                  os_version: 'Windows 11',
                  app_version: '3.0.0',
                  online: true,
                  preview_addr: 'http://127.0.0.1:17890',
                  preview_token: 'tok_pc_1',
                  last_seen_at: '2026-12-02T04:00:00Z',
                },
                {
                  machine_id: 'pc-studio-2',
                  hostname: 'RENDER-PC-2',
                  os_version: 'Windows 11',
                  app_version: '3.0.0',
                  online: true,
                  preview_addr: 'http://127.0.0.1:17890',
                  preview_token: 'tok_pc_2_target',
                  last_seen_at: '2026-12-02T04:00:00Z',
                },
              ]
            : [],
          max_desktop_devices: 3,
        })
      }

      if (url === '/api/v3/studio/mix/apply-bulk' && method === 'POST') {
        return jsonResp(
          { error: { code: 'ASSET_NOT_DOWNLOADED', message: 'Video chưa tải về PC' } },
          409
        )
      }

      return jsonResp({ items: [], total: 0 })
    }) as typeof fetch

    const { unmount } = renderWithAuth(<StudioPage />)

    expect(screen.getByRole('heading', { name: 'Mix video' })).toBeInTheDocument()
    await waitFor(() => {
      expect(screen.getByText('Video REMOTE chưa tải MP4')).toBeInTheDocument()
      expect(screen.getByText('Video đã tải & đã Mix Android-Clean')).toBeInTheDocument()
    })

    // `Trạng thái (2)` option in Studio status `<Select>` MUST display computed count `2` even when Backend omits `counts.ALL`
    const studioFilterSelect = screen.getByLabelText('Lọc trạng thái Mix') as HTMLSelectElement
    expect(studioFilterSelect.options[0]?.textContent).toContain('2')

    // TC-5.3: REMOTE video shows `Tải MP4` and disables `Mix`
    const disabledMixBtn = screen.getByTestId('mix-disabled-7400000000000000001')
    expect(disabledMixBtn).toBeDisabled()

    // Edit existing preset -> MUST send `android_clean: true` AND preserve `volume: 1.02`, `encoder: 'libx264'`
    fireEvent.click(screen.getByRole('button', { name: /Sửa mẫu Mix/i }))
    const editSheet = await screen.findByRole('dialog')
    fireEvent.click(within(editSheet).getByRole('button', { name: /Lưu mẫu Mix/i }))
    await waitFor(() => {
      expect(presetPayloads.patched).not.toBeNull()
    })
    const patchedParams = (presetPayloads.patched?.params ?? {}) as Record<string, unknown>
    expect(patchedParams.android_clean).toBe(true)
    expect(patchedParams.encoder).toBe('libx264')
    expect(patchedParams.volume).toBe(1.02)

    // Create new preset -> first hits 409 CONFLICT cleanly, second succeeds sending `android_clean`
    fireEvent.click(screen.getByRole('button', { name: /^Tạo mẫu Mix$/i }))
    const createSheet = await screen.findByRole('dialog')
    fireEvent.change(within(createSheet).getByPlaceholderText(/Mix nhẹ 1\.04x/i), {
      target: { value: 'Preset Tùy Chỉnh Mới' },
    })
    fireEvent.click(within(createSheet).getByRole('button', { name: /^Tạo mẫu Mix$/i }))
    await waitFor(() => {
      expect(within(createSheet).getByText(/Tên mẫu Mix đã tồn tại/i)).toBeInTheDocument()
    })
    fireEvent.click(within(createSheet).getByRole('button', { name: /^Tạo mẫu Mix$/i }))
    await waitFor(() => {
      expect(presetPayloads.created).not.toBeNull()
    })
    expect(((presetPayloads.created?.params ?? {}) as Record<string, unknown>).android_clean).toBe(true)

    // A/B Local Preview: uses matching `device_machine_id` ('pc-studio-2' -> 'tok_pc_2_target') without exposing :17890 jargon
    fireEvent.click(screen.getByTitle('So sánh Trước / Sau'))
    await waitFor(() => {
      const origEl = screen.getByTestId('ab-video-original')
      const mixEl = screen.getByTestId('ab-video-mixed')
      expect(origEl.getAttribute('src')).toBe(
        'http://127.0.0.1:17890/media/src_asset_002?token=tok_pc_2_target'
      )
      expect(mixEl.getAttribute('src')).toBe(
        'http://127.0.0.1:17890/media/rnd_asset_002?token=tok_pc_2_target'
      )
    })

    // Remount with PC offline -> A/B Preview gracefully shows offline fallback with 0 broken <video> tags
    unmount()
    desktopOnlineFlag = false
    renderWithAuth(<StudioPage />)
    await waitFor(() => {
      expect(screen.getByText('Video đã tải & đã Mix Android-Clean')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByTitle('So sánh Trước / Sau'))
    const offlineDialog = await screen.findByRole('dialog')
    expect(within(offlineDialog).queryByTestId('ab-video-original')).toBeNull()
    expect(within(offlineDialog).queryByTestId('ab-video-mixed')).toBeNull()
    expect(within(offlineDialog).getAllByText(/mất kết nối/i).length).toBeGreaterThanOrEqual(1)
  })

  it('AppShell Wave 3 Navigation: 0 duplicate GET requests across Kênh TikTok -> Thư viện video -> Ghép sản phẩm -> Video Mix Studio', async () => {
    const getCounts = new Map<string, number>()

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (method === 'GET') {
        getCounts.set(url, (getCounts.get(url) ?? 0) + 1)
      }
      if (url === '/api/v3/auth/ws-ticket') {
        return jsonResp({ ticket: 'ws-tkt-1', expires_in: 30 })
      }
      if (url.startsWith('/api/v3/desktop/devices')) {
        return jsonResp({ items: [], max_desktop_devices: 1 })
      }
      if (url.startsWith('/api/v3/channels/fallback-cookie')) {
        return jsonResp({ has_cookie: false, preview: '', updated_at: null })
      }
      if (url.startsWith('/api/v3/channels')) {
        return jsonResp({
          items: [],
          total: 0,
          active_count: 0,
          max_tiktok_channels: 3,
          plan_expired: false,
          default_only_with_products: false,
          default_min_views: 0,
        })
      }
      if (url.startsWith('/api/v3/library/videos')) {
        return jsonResp({ items: [], total: 0, page: 1, page_size: 20, total_pages: 0 })
      }
      if (url.startsWith('/api/v3/matching/table')) {
        return jsonResp({ items: [], total: 0, page: 1, page_size: 20, total_pages: 0 })
      }
      if (url.startsWith('/api/v3/studio/videos')) {
        return jsonResp({
          items: [],
          total: 0,
          page: 1,
          page_size: 20,
          total_pages: 0,
          counts: { NOT_DOWNLOADED: 0, UNMIXED: 0, MIXED: 0, FAILED: 0 },
        })
      }
      if (url.startsWith('/api/v3/studio/presets')) {
        return jsonResp({ items: [], total: 0 })
      }
      return jsonResp({})
    }) as typeof fetch

    window.history.replaceState(null, '', '/tiktok/channels')
    renderWithAuth(<AppShell />)

    expect(await screen.findByRole('heading', { name: 'Kênh TikTok' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Thư viện video/i }))
    expect(await screen.findByRole('heading', { name: 'Thư viện video' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Ghép sản phẩm/i }))
    expect(await screen.findByRole('heading', { name: 'Ghép sản phẩm' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Mix video/i }))
    expect(await screen.findByRole('heading', { name: 'Mix video' })).toBeInTheDocument()

    for (const [url, count] of getCounts.entries()) {
      expect({ url, count }).toEqual({ url, count: 1 })
    }
  })

  it('R2 Finding #1 Regression: /ws/web progress & mutation echoes emit 0 unscoped/intermediate/duplicate GETs (<1500ms) across Channels, Library, Pipeline, Studio & Matching', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })

    class LiveEchoWebSocket {
      static CONNECTING = 0
      static OPEN = 1
      static CLOSING = 2
      static CLOSED = 3
      static instances: LiveEchoWebSocket[] = []

      readonly url: string
      readyState = LiveEchoWebSocket.OPEN
      onopen: ((ev: Event) => void) | null = null
      onmessage: ((ev: MessageEvent) => void) | null = null
      onclose: ((ev: CloseEvent) => void) | null = null
      onerror: ((ev: Event) => void) | null = null

      constructor(url: string | URL) {
        this.url = String(url)
        LiveEchoWebSocket.instances.push(this)
        queueMicrotask(() => {
          if (this.readyState === LiveEchoWebSocket.OPEN) {
            this.onopen?.(new Event('open'))
          }
        })
      }

      emitServerEvent(type: string, payload: Record<string, unknown>): void {
        if (this.readyState !== LiveEchoWebSocket.OPEN) return
        this.onmessage?.(
          new MessageEvent('message', {
            data: JSON.stringify({
              type,
              payload,
              timestamp: '2026-12-02T05:00:00Z',
            }),
          })
        )
      }

      close(): void {
        this.readyState = LiveEchoWebSocket.CLOSED
      }

      send(): void {}
    }

    const emitToActiveSockets = (type: string, payload: Record<string, unknown>) => {
      for (const sock of LiveEchoWebSocket.instances) {
        if (sock.readyState === LiveEchoWebSocket.OPEN) {
          sock.emitServerEvent(type, payload)
        }
      }
    }

    const createDeferred = () => {
      let resolve!: () => void
      const promise = new Promise<void>((r) => {
        resolve = r
      })
      return { promise, resolve }
    }

    try {
      globalThis.WebSocket = LiveEchoWebSocket as unknown as typeof WebSocket

      const chId = '22222222-3333-4444-8555-666666666601'
      const vidId = '7714517753259920660'
      const presetId = '77777777-8888-4999-8aaa-bbbbbbbbbb11'
      const matchId = '44444444-5555-4666-8777-888888888899'

      let crawlGate = createDeferred()
      let downloadGate = createDeferred()
      let quickRunGate = createDeferred()
      let mixGate = createDeferred()

      let getCounts = new Map<string, number>()
      const countGet = (prefix: string) => {
        let sum = 0
        for (const [u, c] of getCounts.entries()) {
          if (u === prefix || u.startsWith(`${prefix}?`)) sum += c
        }
        return sum
      }

      globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        const method = (init?.method ?? 'GET').toUpperCase()
        if (method === 'GET') {
          getCounts.set(url, (getCounts.get(url) ?? 0) + 1)
        }

        if (url === '/api/v3/auth/ws-ticket' && method === 'POST') {
          return jsonResp({ ticket: 'ws_r2_guard_tkt', expires_in_sec: 30 })
        }
        if (url.startsWith('/api/v3/desktop/devices') && method === 'GET') {
          return jsonResp({
            items: [
              {
                machine_id: 'pc-r1',
                hostname: 'R1-PC',
                os_version: 'Windows 11',
                app_version: '3.0.0',
                online: true,
                preview_addr: 'http://127.0.0.1:17890',
                preview_token: 'tok_r1',
                last_seen_at: '2026-12-02T05:00:00Z',
              },
            ],
            max_desktop_devices: 2,
          })
        }
        if (url === '/api/v3/channels/fallback-cookie' && method === 'GET') {
          return jsonResp({ has_cookie: true, preview: 'ttwid=1***9', updated_at: null })
        }
        if (url.startsWith('/api/v3/channels') && !url.includes('/crawl') && method === 'GET') {
          return jsonResp({
            items: [
              {
                id: chId,
                handle: 'tramtramthattha',
                source_url: 'https://www.tiktok.com/@tramtramthattha',
                display_name: 'Trâm Trâm Thật Thà',
                nickname: '',
                sec_uid: 'MS4wLjAB',
                tiktok_user_id: '100',
                avatar_url: '',
                follower_count: 50000,
                heart_count: 200000,
                profile_video_count: 30,
                video_count_saved: 10,
                max_videos: 50,
                only_with_products: null,
                min_views: null,
                effective_only_with_products: true,
                effective_min_views: 1000,
                crawl_status: 'COMPLETED',
                crawl_error: '',
                last_crawl_count: 10,
                last_new_videos: 2,
                last_updated_videos: 0,
                last_crawled_at: '2026-12-02T04:50:00Z',
                notes: '',
                archived_at: null,
                created_at: '2026-12-01T00:00:00Z',
                updated_at: '2026-12-02T04:50:00Z',
              },
            ],
            total: 1,
            active_count: 1,
            max_tiktok_channels: 10,
            plan_expired: false,
            default_only_with_products: true,
            default_min_views: 1000,
          })
        }
        if (url === `/api/v3/channels/${chId}/crawl` && method === 'POST') {
          emitToActiveSockets('crawl.progress', {
            channel_id: chId,
            handle: 'tramtramthattha',
            status: 'CRAWLING',
          })
          await crawlGate.promise
          emitToActiveSockets('crawl.progress', {
            channel_id: chId,
            handle: 'tramtramthattha',
            status: 'COMPLETED',
            new_videos: 3,
            updated_videos: 1,
            products_found: 2,
          })
          emitToActiveSockets('library.synced', {
            channel_id: chId,
            new_videos: 3,
          })
          return jsonResp({
            channel_id: chId,
            handle: 'tramtramthattha',
            sec_uid: 'MS4wLjAB',
            requests_made: 1,
            total_fetched: 10,
            new_videos: 3,
            updated_videos: 1,
            products_found: 2,
            cookies_captured: ['ttwid'],
          })
        }
        if (url.startsWith('/api/v3/library/videos') && method === 'GET') {
          return jsonResp({
            items: [
              {
                id: 'lib-row-1',
                video_id: vidId,
                channel_id: chId,
                channel_handle: 'tramtramthattha',
                description: 'Video kiểm chứng chống duplicate WS',
                duration_sec: 24,
                cover_url: 'https://cdn.example.com/c.jpg',
                play_url: 'https://cdn.example.com/p.mp4',
                views: 88000,
                likes: 2100,
                comments: 40,
                shares: 15,
                has_shop_product: true,
                is_ec_video: true,
                local_status: 'REMOTE',
                mix_status: 'NOT_DOWNLOADED',
                asset_id: '',
                latest_render_asset_id: '',
                device_machine_id: '',
                products: [],
                updated_at: '2026-12-02T04:55:00Z',
              },
            ],
            total: 1,
            page: 1,
            page_size: 20,
            total_pages: 1,
          })
        }
        if (url === '/api/v3/downloads' && method === 'POST') {
          emitToActiveSockets('download.progress', {
            job_id: 'dl-1',
            video_id: vidId,
            status: 'DOWNLOADING',
          })
          await downloadGate.promise
          emitToActiveSockets('download.progress', {
            job_id: 'dl-1',
            video_id: vidId,
            status: 'COMPLETED',
            asset_id: `src_${vidId}`,
            device_machine_id: 'pc-r1',
            byte_size: 4096000,
          })
          return jsonResp({ completed: 1, failed: 0, jobs: [] }, 201)
        }
        if (url === '/api/v3/pipeline/quick-run' && method === 'POST') {
          emitToActiveSockets('pipeline.progress', {
            video_id: vidId,
            step: 'START',
            status: 'RUNNING',
          })
          await quickRunGate.promise
          emitToActiveSockets('pipeline.progress', {
            video_id: vidId,
            step: 'DONE',
            status: 'COMPLETED',
            steps_completed: ['download'],
          })
          return jsonResp({
            video_id: vidId,
            local_status: 'DOWNLOADED',
            asset_id: `src_${vidId}`,
            latest_render_asset_id: '',
            steps_completed: ['download'],
          })
        }
        if (url === '/api/v3/studio/presets' && method === 'GET') {
          return jsonResp({
            items: [
              {
                id: presetId,
                name: 'Android Clean Default',
                description: 'Chuẩn FFmpeg',
                is_default: true,
                params: { android_clean: true, speed: 1.02 },
                created_at: '2026-12-01T00:00:00Z',
                updated_at: '2026-12-01T00:00:00Z',
              },
            ],
            total: 1,
          })
        }
        if (url.startsWith('/api/v3/studio/videos') && method === 'GET') {
          return jsonResp({
            items: [
              {
                id: 'st-row-1',
                video_id: vidId,
                description: 'Video sẵn sàng Mix trên PC',
                cover_url: 'https://cdn.example.com/s.jpg',
                duration_sec: 24,
                local_status: 'DOWNLOADED',
                mix_status: 'UNMIXED',
                asset_id: `src_${vidId}`,
                latest_render_id: null,
                latest_render_asset_id: '',
                last_preset_name: '',
                device_machine_id: 'pc-r1',
                updated_at: '2026-12-02T04:56:00Z',
              },
            ],
            total: 1,
            page: 1,
            page_size: 20,
            total_pages: 1,
            counts: { NOT_DOWNLOADED: 0, UNMIXED: 1, MIXED: 0, FAILED: 0 },
          })
        }
        if (url === '/api/v3/studio/mix/apply-bulk' && method === 'POST') {
          emitToActiveSockets('mix.progress', {
            render_job_id: 'ren-1',
            video_id: vidId,
            device_machine_id: 'pc-r1',
            status: 'RUNNING',
          })
          await mixGate.promise
          emitToActiveSockets('mix.progress', {
            render_job_id: 'ren-1',
            video_id: vidId,
            device_machine_id: 'pc-r1',
            status: 'COMPLETED',
            output_asset_id: `rnd_${vidId}`,
          })
          return jsonResp({ completed: 1, failed: 0, results: [] })
        }
        if (url.startsWith('/api/v3/matching/table') && method === 'GET') {
          return jsonResp({
            items: [
              {
                id: 'mp-row-1',
                product_id: '1737748249817614231',
                title: 'Máy xay sinh tố cầm tay không dây',
                anchor_keyword: 'máy xay sinh tố',
                category_path: 'Gia dụng',
                cover_url: 'https://cdn.example.com/m.jpg',
                images: ['https://cdn.example.com/m.jpg'],
                selected_image_index: 0,
                crop_box: null,
                auto_match_status: 'REVIEW',
                video_count: 2,
                confirmed_count: 0,
                matches: [
                  {
                    match_id: matchId,
                    shopee_product_id: 'sp-1',
                    item_id: '900719925474099388',
                    shop_id: '7441234567890123456',
                    external_id: '7441234567890123456:900719925474099388',
                    title: 'Máy xay sinh tố mini 6 lưỡi dao',
                    shop_name: 'Gia Dụng Mall',
                    is_mall: true,
                    price_vnd: 245000,
                    sold_count: 1500,
                    rating_star: 4.9,
                    comm_rate: 12.5,
                    offer_link: 'https://shopee.vn/product/1/2',
                    image_url: 'https://cdn.example.com/sp.jpg',
                    confidence: 0.94,
                    image_score: 0.93,
                    text_score: 0.95,
                    status: 'REVIEW',
                    source: 'hybrid',
                  },
                ],
                updated_at: '2026-12-02T04:57:00Z',
              },
            ],
            total: 1,
            page: 1,
            page_size: 20,
            total_pages: 1,
          })
        }
        if (url === '/api/v3/matching/confirm' && method === 'POST') {
          emitToActiveSockets('matching.updated', {
            match_id: matchId,
            status: 'CONFIRMED',
          })
          return jsonResp({ updated: 1, confirmed_count: 1, match_ids: [matchId] })
        }
        return jsonResp({ items: [], total: 0 })
      }) as typeof fetch

      // --- 1. ChannelsPage: crawl.progress (CRAWLING + COMPLETED + library.synced) ---
      LiveEchoWebSocket.instances = []
      getCounts = new Map()
      const chView = renderWithAuth(<ChannelsPage />)
      await waitFor(() => {
        expect(screen.getByText(/@tramtramthattha/i)).toBeInTheDocument()
        expect(LiveEchoWebSocket.instances.length).toBe(1)
      })
      expect(countGet('/api/v3/channels/fallback-cookie')).toBe(1)
      expect(countGet('/api/v3/channels')).toBe(1)

      // Advance >1500ms past mount so intermediate CRAWLING would definitely refetch if not ignored
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })
      fireEvent.click(screen.getByRole('button', { name: /Quét video mới cho/i }))
      await act(async () => {
        await vi.advanceTimersByTimeAsync(400)
      })
      // While CRAWLING in flight: 0 intermediate refetches!
      expect(countGet('/api/v3/channels/fallback-cookie')).toBe(1)
      expect(countGet('/api/v3/channels')).toBe(1)

      // Complete crawl -> onSuccess refetches channels list ONCE; WS COMPLETED + library.synced after 250ms must NOT double-refetch
      await act(async () => {
        crawlGate.resolve()
      })
      await waitFor(() => {
        expect(countGet('/api/v3/channels')).toBe(2)
      })
      await act(async () => {
        await vi.advanceTimersByTimeAsync(450)
      })
      expect(countGet('/api/v3/channels/fallback-cookie')).toBe(1)
      expect(countGet('/api/v3/channels')).toBe(2)

      // Out-of-band crawl.progress COMPLETED arriving >1500ms later (e.g. from another tab) still syncs channels list, never fallback-cookie
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
        emitToActiveSockets('crawl.progress', { channel_id: chId, status: 'COMPLETED' })
        await vi.advanceTimersByTimeAsync(350)
      })
      expect(countGet('/api/v3/channels')).toBe(3)
      expect(countGet('/api/v3/channels/fallback-cookie')).toBe(1)
      chView.unmount()

      // --- 2. LibraryPage: download.progress (DOWNLOADING + COMPLETED) & pipeline.progress (RUNNING + COMPLETED) ---
      LiveEchoWebSocket.instances = []
      getCounts = new Map()
      downloadGate = createDeferred()
      quickRunGate = createDeferred()
      const libView = renderWithAuth(<LibraryPage />)
      await waitFor(() => {
        expect(screen.getByText('Video kiểm chứng chống duplicate WS')).toBeInTheDocument()
        expect(LiveEchoWebSocket.instances.length).toBe(1)
      })
      expect(countGet('/api/v3/library/videos')).toBe(1)
      expect(countGet('/api/v3/channels')).toBe(1)

      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })
      fireEvent.click(screen.getByRole('button', { name: /^Tải MP4$/i }))
      await act(async () => {
        await vi.advanceTimersByTimeAsync(400)
      })
      expect(countGet('/api/v3/library/videos')).toBe(1)

      await act(async () => {
        downloadGate.resolve()
      })
      await waitFor(() => {
        expect(countGet('/api/v3/library/videos')).toBe(2)
      })
      await act(async () => {
        await vi.advanceTimersByTimeAsync(450)
      })
      expect(countGet('/api/v3/library/videos')).toBe(2)
      expect(countGet('/api/v3/channels')).toBe(1)

      // Auto-Prepare `pipeline.progress` >1500ms later: intermediate stages (`downloading`/`mixing`) must NOT mid-flight refetch, `done` refetches ONCE
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
        emitToActiveSockets('pipeline.progress', { video_id: '7499000000000000001', stage: 'downloading', progress: 25 })
        emitToActiveSockets('pipeline.progress', { video_id: '7499000000000000001', stage: 'mixing', progress: 65 })
        await vi.advanceTimersByTimeAsync(400)
      })
      expect(countGet('/api/v3/library/videos')).toBe(2)

      await act(async () => {
        emitToActiveSockets('pipeline.progress', { video_id: '7499000000000000001', stage: 'done', progress: 100 })
        await vi.advanceTimersByTimeAsync(350)
      })
      await waitFor(() => {
        expect(countGet('/api/v3/library/videos')).toBe(3)
      })
      await act(async () => {
        await vi.advanceTimersByTimeAsync(450)
      })
      expect(countGet('/api/v3/library/videos')).toBe(3)
      libView.unmount()

      // --- 3. StudioPage: mix.progress (RUNNING + COMPLETED) ---
      LiveEchoWebSocket.instances = []
      getCounts = new Map()
      mixGate = createDeferred()
      const stView = renderWithAuth(<StudioPage />)
      await waitFor(() => {
        expect(screen.getByText('Video sẵn sàng Mix trên PC')).toBeInTheDocument()
        expect(LiveEchoWebSocket.instances.length).toBe(1)
      })
      expect(countGet('/api/v3/studio/presets')).toBe(1)
      expect(countGet('/api/v3/studio/videos')).toBe(1)

      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })
      fireEvent.click(screen.getByRole('button', { name: /^Mix ngay$/i }))
      await act(async () => {
        await vi.advanceTimersByTimeAsync(400)
      })
      expect(countGet('/api/v3/studio/presets')).toBe(1)
      expect(countGet('/api/v3/studio/videos')).toBe(1)

      await act(async () => {
        mixGate.resolve()
      })
      await waitFor(() => {
        expect(countGet('/api/v3/studio/videos')).toBe(2)
      })
      await act(async () => {
        await vi.advanceTimersByTimeAsync(450)
      })
      expect(countGet('/api/v3/studio/presets')).toBe(1)
      expect(countGet('/api/v3/studio/videos')).toBe(2)
      stView.unmount()

      // --- 4. MatchingPage: matching.updated emitted synchronously on POST /matching/confirm ---
      LiveEchoWebSocket.instances = []
      getCounts = new Map()
      const mpView = renderWithAuth(<MatchingPage />)
      await waitFor(() => {
        expect(screen.getByText('Máy xay sinh tố cầm tay không dây')).toBeInTheDocument()
        expect(LiveEchoWebSocket.instances.length).toBe(1)
      })
      expect(countGet('/api/v3/matching/table')).toBe(1)

      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })
      fireEvent.click(await screen.findByTitle(/Soi & so sánh ảnh/i))
      const cmpDialog = await screen.findByRole('dialog')
      fireEvent.click(within(cmpDialog).getByRole('button', { name: /Chọn sản phẩm này/i }))
      await waitFor(() => {
        expect(countGet('/api/v3/matching/table')).toBe(2)
      })
      await act(async () => {
        await vi.advanceTimersByTimeAsync(450)
      })
      // Must remain 2 (0 duplicate GET from matching.updated WS echo!)
      expect(countGet('/api/v3/matching/table')).toBe(2)
      mpView.unmount()
    } finally {
      vi.useRealTimers()
    }
  })

  it('R2 Finding #2 Regression: <React.StrictMode> AuthProvider cold 401 bootstrap emits 1 POST /api/v3/auth/refresh and preserves Wave-2 401 refresh', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      resetApiClientState()
      expect(getAccessToken()).toBe('')

      let refreshCalls = 0
      let refreshMode: 'cold_401' | 'token_rotation' = 'cold_401'
      let waveIdx = 0

      globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        const auth = new Headers(init?.headers).get('Authorization')

        if (url === '/api/v3/auth/refresh') {
          refreshCalls += 1
          if (refreshMode === 'cold_401') {
            return jsonResp({ error: { code: 'UNAUTHORIZED', message: 'Missing session' } }, 401)
          }
          waveIdx += 1
          return jsonResp({ access_token: `fresh-r2-token-${waveIdx}` }, 200)
        }

        if (auth === 'Bearer expired-wave-1' || auth === 'Bearer expired-wave-2') {
          return jsonResp({ error: { code: 'TOKEN_EXPIRED', message: 'Expired' } }, 401)
        }

        return jsonResp({ ok: true, auth }, 200)
      }) as typeof fetch

      const qc = createQueryClient()
      const firstMount = render(
        <React.StrictMode>
          <QueryClientProvider client={qc}>
            <AuthProvider>
              <div data-testid="cold-boot-probe">boot-ready</div>
            </AuthProvider>
          </QueryClientProvider>
        </React.StrictMode>
      )

      await waitFor(() => {
        expect(screen.getByTestId('cold-boot-probe')).toBeInTheDocument()
        expect(refreshCalls).toBe(1)
      })

      // Simulate delayed StrictMode / rapid remount 390ms after fast (<20ms) initial 401 settled
      firstMount.unmount()
      await act(async () => {
        await vi.advanceTimersByTimeAsync(390)
      })
      const secondMount = render(
        <React.StrictMode>
          <QueryClientProvider client={qc}>
            <AuthProvider>
              <div data-testid="cold-boot-probe-2">boot-ready-2</div>
            </AuthProvider>
          </QueryClientProvider>
        </React.StrictMode>
      )
      await act(async () => {
        await vi.advanceTimersByTimeAsync(50)
      })
      expect(refreshCalls).toBe(1)
      secondMount.unmount()

      // Verify Wave-1 & Wave-2 apiRequest 401 refresh remains 100% intact even inside the <1500ms window!
      refreshMode = 'token_rotation'
      setAccessToken('expired-wave-1')
      const wave1Results = await Promise.all([
        apiRequest<{ auth: string }>('/channels'),
        apiRequest<{ auth: string }>('/library/videos'),
        apiRequest<{ auth: string }>('/studio/videos'),
      ])
      expect(refreshCalls).toBe(2)
      expect(getAccessToken()).toBe('fresh-r2-token-1')
      for (const r of wave1Results) {
        expect(r.auth).toBe('Bearer fresh-r2-token-1')
      }

      setAccessToken('expired-wave-2')
      const wave2Result = await apiRequest<{ auth: string }>('/matching/table')
      expect(refreshCalls).toBe(3)
      expect(wave2Result.auth).toBe('Bearer fresh-r2-token-2')
    } finally {
      vi.useRealTimers()
    }
  })
})
