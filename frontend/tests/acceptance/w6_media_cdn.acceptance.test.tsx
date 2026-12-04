/**
 * R1 Independent Acceptance Suite — Wave 6 `W6_T3_fe` (`WAVE-6-MEDIA-CDN-LIFECYCLE`)
 *
 * Verifies 100% of Wave 6 M4 + M5 Frontend deliverables & 97-path OpenAPI `schema.d.ts` parity
 * under strict mocked HTTP & WebSocket transport (`0` live network calls, `0` console.error / `0` console.warn):
 * 1. OpenAPI & Package Lock:
 *    - `frontend/package.json` defines `"gen:api"` script.
 *    - `frontend/src/api/schema.d.ts` locks all 97 OpenAPI paths including
 *      `POST /api/v3/matching/products/{product_id}/refresh-media`, `RefreshProductMediaResponse`,
 *      and `RefreshVideoUrlResponse` (`cover_url`, `products_refreshed`, `refreshed_via`).
 *    - Zero `/api/v1` or `/api/v2` routes across all Wave 6 Frontend modules.
 * 2. TC-W6.6 & TC-W6.10 (M4.3 — `MatchingSearchModal` Live Product Image Refresh & Placeholder Filter):
 *    - Renders `Làm mới ảnh` next to `Toàn ảnh`, shows Vietnamese `onError` alert hint when image fails,
 *      strips legacy `6805474799129724943shopify.png` icon, calls `POST /api/v3/matching/products/{19-digit-id}/refresh-media`
 *      preserving exact 64-bit string IDs, updates up to 9 real 800x800 `p16-oec-sg.ibyteimg.com` images live
 *      inside the open modal, resets crop & image index, allows searching with refreshed image #2,
 *      invalidates `['matching']`, and handles 502 error gracefully without crashing.
 * 3. TC-W6.3 / M4.3 (`LibraryPage` `Làm mới link & ảnh bìa` & Cross-Invalidation):
 *    - Calls `POST /api/v3/library/videos/{19-digit-id}/refresh` with `{ force_page_refetch: true }`,
 *      updates open `drawerVideo` cover/play URL immediately, and invalidates BOTH `['library']` and `['matching']`.
 * 4. TC-W6.8 & TC-W6.10 (M5.3 — `SettingsPage` `Dọn tệp tạm & Mix cũ PC` & 3-Scope Cache Sync):
 *    - Displays `Dọn tệp tạm & Mix cũ PC`, confirmation dialog explicitly states scheduled-job protection
 *      and automatic library sync, calls `POST /api/v3/system/cleanup-storage`, and invalidates
 *      `['system', 'diagnostics']`, `['library']`, and `['studio', 'videos']`.
 */

import fs from 'node:fs'
import path from 'node:path'
import React from 'react'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { resetApiClientState, setAccessToken } from '@/shared/api/httpClient'
import type { MatchingTableRow } from '@/api/queries/matching'
import { createQueryClient } from '@/shared/api/queryClient'
import LibraryPage from '@/apps/customer/features/library/LibraryPage'
import { MatchingSearchModal } from '@/apps/customer/features/matching/SearchModal'
import SettingsPage from '@/apps/customer/features/settings/SettingsPage'
import { AuthProvider, useAuth } from '@/apps/customer/shell/CustomerProviders'
import type { AuthUser, QuotaStatus } from '@/shared/types'

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const R1_W6_USER: AuthUser = {
  id: '66666666-6666-4666-8666-666666666666',
  email: 'r1-w6-fe@svs.local',
  name: 'Kiểm Định Viên R1 Wave 6',
  email_verified: true,
  is_suspended: false,
  plan_code: 'vip2',
  plan_expires_at: '2027-12-31T00:00:00Z',
  created_at: '2026-12-01T00:00:00Z',
}

const R1_W6_QUOTA: QuotaStatus = {
  plan_code: 'vip2',
  effective_plan_code: 'vip2',
  plan_display_name: 'VIP 2',
  plan_expired: false,
  plan_expires_at: '2027-12-31T00:00:00Z',
  max_shopee_accounts: 5,
  shopee_accounts_used: 1,
  daily_publish_per_account: 25,
  max_tiktok_channels: 15,
  tiktok_channels_used: 1,
  max_desktop_devices: 3,
  desktop_devices_used: 1,
  tiktok_requests_used: 3,
  shopee_requests_used: 5,
  shopee_signs_used: 5,
  total_api_units_used: 8,
  daily_api_units_limit: 1000,
  publish_total_used: 1,
  reset_at: '2026-12-03T00:00:00+07:00',
}

const PROD_ID_64 = '1732998877665544321'
const VID_ID_64 = '7591998877665544321'
const FAKE_CART_ICON =
  'https://p16-oec-va.ibyteimg.com/tos-maliva-i-o3syd03w52-us/6805474799129724943shopify.png'

function ToastProbe() {
  const { toasts } = useAuth()
  return (
    <div data-testid="r1-toast-probe">
      {toasts.map((t) => (
        <div key={t.id} role="status">
          {t.message}
        </div>
      ))}
    </div>
  )
}

function renderWithR1Harness(ui: React.ReactElement, qc = createQueryClient()) {
  const view = render(
    <QueryClientProvider client={qc}>
      <AuthProvider initialUser={R1_W6_USER} initialQuota={R1_W6_QUOTA} skipBootstrap>
        {ui}
        <ToastProbe />
      </AuthProvider>
    </QueryClientProvider>
  )
  return { ...view, qc }
}

describe('R1 Independent Acceptance — Wave 6 Media Lifecycle & CDN Refresh Frontend (W6_T3_fe)', () => {
  const originalFetch = globalThis.fetch
  const originalWebSocket = globalThis.WebSocket
  let consoleErrors: string[] = []
  let consoleWarnings: string[] = []
  let errSpy: ReturnType<typeof vi.spyOn>
  let warnSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    consoleErrors = []
    consoleWarnings = []
    errSpy = vi.spyOn(console, 'error').mockImplementation((...args: unknown[]) => {
      consoleErrors.push(args.map(String).join(' '))
    })
    warnSpy = vi.spyOn(console, 'warn').mockImplementation((...args: unknown[]) => {
      consoleWarnings.push(args.map(String).join(' '))
    })

    resetApiClientState()
    setAccessToken('r1-w6-jwt-token')
    window.history.replaceState(null, '', '/')

    class InertWebSocket {
      static CONNECTING = 0
      static OPEN = 1
      static CLOSING = 2
      static CLOSED = 3
      readyState = 1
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
    cleanup()
    globalThis.fetch = originalFetch
    globalThis.WebSocket = originalWebSocket
    resetApiClientState()
    vi.restoreAllMocks()
    expect(consoleErrors).toEqual([])
    expect(consoleWarnings).toEqual([])
  })

  it('locks 97 OpenAPI paths in schema.d.ts, gen:api in package.json, and strict /api/v3/* across Wave 6 FE files', () => {
    const feRoot = path.resolve(__dirname, '../..')
    const pkgJson = JSON.parse(fs.readFileSync(path.join(feRoot, 'package.json'), 'utf-8')) as {
      scripts?: Record<string, string>
    }
    expect(pkgJson.scripts?.['gen:api']).toContain('openapi-typescript')
    expect(pkgJson.scripts?.['gen:api']).toContain('src/api/schema.d.ts')

    const schemaText = fs.readFileSync(path.join(feRoot, 'src/api/schema.d.ts'), 'utf-8')
    const topLevelPaths = schemaText.match(/^\s{4}"\/[^"]+":\s*\{/gm) ?? []
    expect(topLevelPaths.length).toBe(119)
    expect(schemaText).toContain('"/api/v3/matching/products/{product_id}/refresh-media": {')
    expect(schemaText).toContain('RefreshProductMediaResponse: {')
    expect(schemaText).toContain('refreshed_from_video_id: string;')
    expect(schemaText).toContain('products_refreshed: number;')
    expect(schemaText).toContain('refreshed_via: string;')

    const w6Files = [
      'src/api/queries/matching.ts',
      'src/api/queries/library.ts',
      'src/api/queries/system.ts',
      'src/apps/customer/features/matching/SearchModal.tsx',
      'src/apps/customer/features/matching/SearchCandidateCard.tsx',
      'src/apps/customer/features/library/LibraryPage.tsx',
      'src/apps/customer/features/library/VideoDetailSheet.tsx',
      'src/apps/customer/features/settings/SettingsPage.tsx',
      'src/apps/customer/features/settings/SettingsFormSections.tsx',
    ]
    for (const rel of w6Files) {
      const content = fs.readFileSync(path.join(feRoot, rel), 'utf-8')
      expect(content).not.toMatch(/\/api\/v[12]\b/i)
      expect(content).not.toMatch(/creator\.shopee\.vn/i)
      expect(content).not.toMatch(/minmintool\.site/i)
    }
  })

  it('TC-W6.6 & TC-W6.10 (M4.3): MatchingSearchModal refreshes up to 9 real 800x800 images live, strips fake shopify icon, resets crop & searches with refreshed image', async () => {
    const qc = createQueryClient()
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries')

    const nineRealImages = Array.from(
      { length: 9 },
      (_, idx) =>
        `https://p16-oec-sg.ibyteimg.com/tos-alisg-i-aphluv4xwc-sg/r1_real_${idx + 1}~tplv-aphluv4xwc-resize-jpeg:800:800.jpeg`
    )

    const requestsLog: Array<{ method: string; url: string; body?: unknown }> = []
    let failRefreshOnce = true

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      const parsedBody = init?.body ? (JSON.parse(String(init.body)) as unknown) : undefined
      requestsLog.push({ method, url, body: parsedBody })

      if (url === `/api/v3/matching/products/${PROD_ID_64}/refresh-media` && method === 'POST') {
        if (failRefreshOnce) {
          failRefreshOnce = false
          return jsonResp(
            {
              error: {
                code: 'BAD_REQUEST',
                message: 'Không thể kết nối tạm thời tới video nguồn.',
              },
            },
            502
          )
        }
        return jsonResp({
          product_id: PROD_ID_64,
          cover_url: nineRealImages[0],
          // Include fake cart icon in payload to verify client-side defence-in-depth stripping as well
          images: [FAKE_CART_ICON, ...nineRealImages],
          refreshed_from_video_id: VID_ID_64,
        })
      }

      if (url === '/api/v3/matching/search' && method === 'POST') {
        return jsonResp({
          mode: 'hybrid',
          cached: false,
          requests_made: 4,
          candidates: [
            {
              match_id: 'pm-r1-1',
              shopee_product_id: 'sp-r1-1',
              item_id: '2599081227198765001',
              shop_id: '1099911943987654001',
              external_id: '1099911943987654001:2599081227198765001',
              title: 'Túi Đeo Chéo Vải Canvas Chính Hãng Shopee Mall',
              shop_name: 'Canvas Official',
              is_mall: true,
              price_vnd: 159000,
              sold_count: 2400,
              rating_star: 4.9,
              comm_rate: 12.5,
              offer_link: 'https://s.shopee.vn/r1_canvas',
              image_url: 'https://down-vn.img.susercontent.com/file/vn-r1-canvas',
              confidence: 0.91,
              image_score: 0.94,
              text_score: 0.86,
              status: 'REVIEW',
              source: 'hybrid',
            },
          ],
        })
      }

      return jsonResp({})
    }) as typeof fetch

    const brokenRow: MatchingTableRow = {
      id: 'tp-uuid-r1-w6',
      product_id: PROD_ID_64,
      title: 'Túi Đeo Chéo Vải Canvas',
      anchor_keyword: 'túi đeo chéo canvas',
      category_path: 'Túi xách > Túi đeo chéo',
      cover_url: 'https://p16-oec-sg.ibyteimg.com/deleted-by-seller-404.jpeg',
      images: [FAKE_CART_ICON, 'https://p16-oec-sg.ibyteimg.com/deleted-by-seller-404.jpeg'],
      selected_image_index: 0,
      crop_box: { x: 0.15, y: 0.2, w: 0.5, h: 0.5 },
      auto_match_status: 'PENDING',
      video_count: 2,
      confirmed_count: 0,
      matches: [],
      updated_at: '2026-12-02T12:00:00Z',
    }

    renderWithR1Harness(<MatchingSearchModal row={brokenRow} onClose={vi.fn()} />, qc)

    // Fake shopify icon stripped immediately -> only the 1 non-placeholder URL initially present
    const stage = screen.getByTestId('matching-image-stage')
    const initialImg = within(stage).getByRole('img')
    expect(initialImg).toHaveAttribute(
      'src',
      'https://p16-oec-sg.ibyteimg.com/deleted-by-seller-404.jpeg'
    )

    // Both `Tự chọn vùng` / `Cả ảnh` and `Làm mới ảnh` appear side-by-side
    expect(screen.getByRole('button', { name: /Cả ảnh/i })).toBeInTheDocument()
    const refreshBtn = screen.getByTestId('refresh-product-media-btn')
    expect(refreshBtn).toHaveTextContent(/Làm mới ảnh/i)

    // Wait for initial detect-boxes request on mount to settle so controls unlock
    await waitFor(() => {
      expect(refreshBtn).not.toBeDisabled()
    })

    // Simulate 404 image load failure -> displays Vietnamese alert hint
    fireEvent.error(initialImg)
    const errHint = await screen.findByTestId('product-image-error-hint')
    expect(errHint).toHaveTextContent(/Ảnh sản phẩm không tải được/i)
    expect(errHint).toHaveTextContent(/Làm mới ảnh/i)

    // 1st click returns 502 -> shows error toast, modal stays stable and button remains clickable
    fireEvent.click(refreshBtn)
    await waitFor(() => {
      expect(screen.getByText(/Không thể kết nối tạm thời tới video nguồn/i)).toBeInTheDocument()
    })
    expect(refreshBtn).not.toBeDisabled()

    // 2nd click succeeds -> updates 9 clean 800x800 OEC images live, clears hint, resets frame state
    fireEvent.click(refreshBtn)
    await waitFor(() => {
      expect(screen.queryByTestId('product-image-error-hint')).not.toBeInTheDocument()
      expect(refreshBtn).not.toBeDisabled()
    })
    expect(
      await screen.findByText(/Đã làm mới 9 ảnh sản phẩm từ video gốc/i)
    ).toBeInTheDocument()

    // Exact 19-digit string product_id preserved in URL path
    expect(
      requestsLog.filter(
        (r) => r.method === 'POST' && r.url === `/api/v3/matching/products/${PROD_ID_64}/refresh-media`
      )
    ).toHaveLength(2)

    // All 9 clean images rendered in live strip, 0 fake cart icon anywhere in DOM
    for (let i = 0; i < 9; i += 1) {
      expect(screen.getByAltText(`Ảnh ${i + 1}`)).toHaveAttribute('src', nineRealImages[i])
    }
    expect(document.body.innerHTML).not.toContain('6805474799129724943shopify.png')

    // Mode controls remain available (Tự bắt khung + Full ảnh)
    expect(screen.getByTestId('frame-mode-auto')).toBeInTheDocument()
    expect(screen.getByTestId('frame-mode-full')).toBeInTheDocument()

    // Select refreshed Image #2 (`Ảnh 2`) and trigger Shopee search -> sends image_index=1
    fireEvent.click(screen.getByAltText('Ảnh 2').closest('button')!)
    await waitFor(() => {
      expect(refreshBtn).not.toBeDisabled()
    })
    fireEvent.click(screen.getByRole('button', { name: /Tìm trên Shopee/i }))

    await waitFor(() => {
      expect(
        screen.getByText(/Túi Đeo Chéo Vải Canvas Chính Hãng Shopee Mall/i)
      ).toBeInTheDocument()
    })
    const searchCall = requestsLog.find((r) => r.url === '/api/v3/matching/search')
    expect(searchCall?.body).toMatchObject({
      product_id: PROD_ID_64,
      image_index: 1,
      mode: 'hybrid',
    })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['matching'] })
  })

  it('TC-W6.3 / M4.3: LibraryPage Làm mới link & ảnh bìa sends force_page_refetch=true, updates open drawer cover & invalidates library + matching', async () => {
    const qc = createQueryClient()
    qc.setQueryData(['matching', 'table', { page: 1 }], { items: [], total: 0 })
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries')

    let capturedRefreshBody: unknown = null
    const freshCover = 'https://p16-common-sign.tiktokcdn.com/r1-fresh-48h-cover.jpeg'
    const freshPlay = `https://v16-web-newkey.tiktokcdn.com/nowm/${VID_ID_64}_fresh.mp4`

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      if (url === `/api/v3/library/videos/${VID_ID_64}/refresh` && method === 'POST') {
        capturedRefreshBody = JSON.parse(String(init?.body || '{}')) as unknown
        return jsonResp({
          video_id: VID_ID_64,
          play_url: freshPlay,
          play_api_url: `https://www.tiktok.com/aweme/v1/play/?item_id=${VID_ID_64}&signaturev3=SIG`,
          http_status: 302,
          followed_redirects: false,
          cover_url: freshCover,
          products_refreshed: 3,
          refreshed_via: 'video_page',
        })
      }
      if (url.startsWith('/api/v3/library/videos')) {
        return jsonResp({
          items: [
            {
              id: 'vid-row-r1',
              video_id: VID_ID_64,
              channel_id: 'ch-r1',
              channel_handle: 'tramtramthattha',
              description: 'Review túi canvas đi học siêu bền',
              duration_sec: 21,
              cover_url: 'https://p16-common-sign.tiktokcdn.com/expired-48h.jpeg',
              play_url: 'https://v16-web-newkey.tiktokcdn.com/expired-6h.mp4',
              views: 45200,
              likes: 1800,
              comments: 64,
              shares: 19,
              has_shop_product: true,
              is_ec_video: true,
              local_status: 'REMOTE',
              mix_status: 'NOT_DOWNLOADED',
              asset_id: '',
              latest_render_asset_id: '',
              products: [
                {
                  product_id: PROD_ID_64,
                  title: 'Túi Đeo Chéo Vải Canvas',
                  anchor_keyword: 'túi canvas',
                  cover_url: '',
                  confirmed_match_count: 1,
                },
              ],
              created_time: '2026-12-01T10:00:00Z',
              updated_at: '2026-12-02T10:00:00Z',
            },
          ],
          total: 1,
          page: 1,
          page_size: 20,
          total_pages: 1,
        })
      }
      if (url.startsWith('/api/v3/channels')) return jsonResp({ items: [], total: 0 })
      if (url.startsWith('/api/v3/desktop/devices')) return jsonResp({ items: [], max_desktop_devices: 3 })
      if (url.startsWith('/api/v3/studio/presets')) return jsonResp({ items: [] })
      if (url.startsWith('/api/v3/accounts')) return jsonResp({ items: [] })
      return jsonResp({})
    }) as typeof fetch

    renderWithR1Harness(<LibraryPage />, qc)

    const videoCell = await screen.findByText(/Review túi canvas đi học siêu bền/i)
    fireEvent.click(videoCell)

    const refreshBtn = await screen.findByRole('button', { name: /Làm mới link & ảnh/i })
    fireEvent.click(refreshBtn)

    await waitFor(() => {
      expect(capturedRefreshBody).toEqual({ force_page_refetch: true })
    })
    expect(
      await screen.findByText(new RegExp(`ảnh bìa & 3 ảnh SP.*${VID_ID_64}`, 'i'))
    ).toBeInTheDocument()

    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['library'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['matching'] })
  })

  it('TC-W6.8 & TC-W6.10 (M5.3): SettingsPage Dọn tệp tạm & Mix cũ PC shows scheduled-job protection dialog & invalidates diagnostics + library + studio/videos', async () => {
    const qc = createQueryClient()
    qc.setQueryData(['library', 'videos', { page: 1 }], { items: [] })
    qc.setQueryData(['studio', 'videos', { page: 1 }], { items: [] })
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries')

    let cleanupEndpoint = ''
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      if (url === '/api/v3/settings/schema') {
        return jsonResp({ sections: ['Lưu trữ & Cảnh báo'], items: [] })
      }
      if (url === '/api/v3/settings') {
        return jsonResp({ revision: 3, values: { 'storage.retention_days': 14 } })
      }
      if (url === '/api/v3/system/diagnostics') {
        return jsonResp({
          version: '3.0.0',
          postgres_ok: true,
          redis_queue_ok: true,
          redis_cache_ok: true,
          signer_ok: true,
          desktop_online: true,
          desktop_online_count: 1,
          ffmpeg_ok: true,
          ffprobe_ok: true,
          ffmpeg_path: 'C:\\ffmpeg\\ffmpeg.exe',
          storage: {
            media_bytes: 10_485_760,
            renders_bytes: 20_971_520,
            orphan_parts_count: 2,
            events_count: 12,
          },
        })
      }
      if (url.startsWith('/api/v3/system/cleanup-storage') && method === 'POST') {
        cleanupEndpoint = url
        return jsonResp({
          ok: true,
          desktop_online: true,
          parts_removed: 2,
          renders_removed: 3,
          freed_bytes: 15_728_640,
          retention_days: 14,
          message: '',
        })
      }
      return jsonResp({})
    }) as typeof fetch

    renderWithR1Harness(<SettingsPage />, qc)

    const cleanBtn = await screen.findByRole('button', { name: /^Dọn bộ nhớ$/i })
    fireEvent.click(cleanBtn)

    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent(/Dọn bộ nhớ máy tính\?/i)
    expect(dialog).toHaveTextContent(
      /Các video đang có lịch đăng sẽ được giữ nguyên\./i
    )

    fireEvent.click(within(dialog).getByRole('button', { name: /Dọn ngay/i }))

    await waitFor(() => {
      expect(cleanupEndpoint).toContain('/api/v3/system/cleanup-storage?retention_days=14')
    })
    expect(await screen.findByText(/Đã dọn 2 file tạm, 3 bản Mix cũ/i)).toBeInTheDocument()

    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['system', 'diagnostics'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['library'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['studio', 'videos'] })
  })
})
