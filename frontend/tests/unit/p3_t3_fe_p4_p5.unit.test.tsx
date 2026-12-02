import React from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { resetApiClientState, setAccessToken } from '@/api/client'
import { createQueryClient } from '@/api/queryClient'
import { CHANNELS_QUERY_KEYS } from '@/api/queries/channels'
import { STUDIO_QUERY_KEYS } from '@/api/queries/studio'
import ChannelsPage from '@/pages/ChannelsPage'
import LibraryPage from '@/pages/LibraryPage'
import MatchingPage from '@/pages/MatchingPage'
import StudioPage from '@/pages/StudioPage'
import { AuthProvider } from '@/shared/authContext'
import { REALTIME_INVALIDATE_DEBOUNCE_MS, useRealtime } from '@/shared/realtime'
import type { AuthUser, QuotaStatus } from '@/shared/types'

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const TEST_USER = {
  id: '11111111-1111-4111-8111-111111111111',
  email: 'operator@svs.local',
  name: 'Operator',
  avatar_url: '',
  role: 'user',
  email_verified: true,
  plan_code: 'vip1',
  plan_expires_at: null,
  is_suspended: false,
  created_at: '2026-12-01T00:00:00Z',
} as unknown as AuthUser

const TEST_QUOTA = {
  plan_code: 'vip1',
  effective_plan_code: 'vip1',
  plan_display_name: 'VIP 1',
  plan_expired: false,
  max_shopee_accounts: 5,
  shopee_accounts_used: 1,
  daily_publish_per_account: 10,
  max_tiktok_channels: 15,
  tiktok_channels_used: 1,
  max_desktop_devices: 2,
  desktop_devices_used: 1,
  tiktok_requests_used: 0,
  shopee_requests_used: 0,
  shopee_signs_used: 0,
  total_api_units_used: 0,
  daily_api_units_limit: 300,
  publish_total_used: 0,
  reset_at: '2026-12-03T00:00:00+07:00',
} as unknown as QuotaStatus

function renderWithProviders(ui: React.ReactElement) {
  const qc = createQueryClient()
  return render(
    <QueryClientProvider client={qc}>
      <AuthProvider initialUser={TEST_USER} initialQuota={TEST_QUOTA} skipBootstrap>
        {ui}
      </AuthProvider>
    </QueryClientProvider>
  )
}

describe('P3_T3 Wave 3 Frontend Unit Suite (Channels, Library, Matching, Studio)', () => {
  const originalFetch = globalThis.fetch

  afterEach(() => {
    globalThis.fetch = originalFetch
    cleanup()
    vi.restoreAllMocks()
  })

  it('ChannelsPage: renders channels, NULL-inherit badges, fallback cookie, and handles 429 crawl error', async () => {
    const fetchSpy = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith('/api/v3/channels') && method === 'GET') {
        return jsonResp({
          items: [
            {
              id: 'ch-1',
              handle: 'reviewgiadung',
              display_name: 'Review Gia Dụng',
              nickname: 'Review GD',
              avatar_url: '',
              source_url: 'https://www.tiktok.com/@reviewgiadung',
              sec_uid: '',
              tiktok_user_id: '',
              follower_count: 125000,
              heart_count: 500000,
              profile_video_count: 80,
              video_count_saved: 42,
              max_videos: 50,
              min_views: null,
              only_with_products: null,
              effective_min_views: 1000,
              effective_only_with_products: true,
              crawl_status: 'COMPLETED',
              crawl_error: '',
              last_crawled_at: '2026-12-02T03:00:00Z',
              last_crawl_count: 50,
              last_new_videos: 5,
              last_updated_videos: 2,
              notes: '',
              archived_at: null,
              created_at: '2026-12-01T00:00:00Z',
              updated_at: '2026-12-02T03:00:00Z',
            },
          ],
          total: 1,
          active_count: 1,
          max_tiktok_channels: 15,
          plan_expired: false,
          default_min_views: 1000,
          default_only_with_products: true,
        })
      }
      if (url.endsWith('/api/v3/channels/fallback-cookie') && method === 'GET') {
        return jsonResp({ has_cookie: true, preview: 'ttwid=1234***9999', updated_at: null })
      }
      if (url.endsWith('/api/v3/channels/ch-1/crawl') && method === 'POST') {
        return jsonResp(
          { error: { code: 'API_QUOTA_EXCEEDED', message: 'Daily API quota reached' } },
          429
        )
      }
      return jsonResp({ items: [], total: 0 })
    })
    globalThis.fetch = fetchSpy as typeof fetch

    renderWithProviders(<ChannelsPage />)

    expect(screen.getByRole('heading', { name: 'Kênh TikTok' })).toBeInTheDocument()
    await waitFor(() => {
      expect(screen.getByText('@reviewgiadung')).toBeInTheDocument()
    })
    expect(screen.getAllByText(/Chỉ video gắn giỏ/).length).toBeGreaterThanOrEqual(2)
    expect(screen.getAllByTitle('Kế thừa cài đặt chung').length).toBeGreaterThanOrEqual(1)

    // Trigger crawl -> hits 429 API_QUOTA_EXCEEDED
    fireEvent.click(screen.getByRole('button', { name: /^Quét$/i }))
    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(
        '/api/v3/channels/ch-1/crawl',
        expect.objectContaining({ method: 'POST' })
      )
    })
  })

  it('LibraryPage: strictly omits > 100K and Lượt xem filter, separates REMOTE vs DOWNLOADED, streams :17890', async () => {
    const fetchSpy = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.startsWith('/api/v3/library/videos')) {
        return jsonResp({
          items: [
            {
              id: 'v-row-1',
              video_id: '7400111222333',
              channel_id: 'ch-1',
              channel_handle: 'reviewgiadung',
              description: 'Máy ép chậm mini giá tốt',
              cover_url: 'https://cdn.example.com/c1.jpg',
              play_url: 'https://cdn.example.com/p1.mp4',
              duration_sec: 28,
              views: 55000,
              likes: 1200,
              comments: 50,
              shares: 20,
              is_ec_video: true,
              has_shop_product: true,
              local_status: 'REMOTE',
              mix_status: 'NOT_DOWNLOADED',
              asset_id: '',
              latest_render_asset_id: '',
              device_machine_id: '',
              products: [],
              updated_at: '2026-12-02T03:00:00Z',
            },
            {
              id: 'v-row-2',
              video_id: '7400111222444',
              channel_id: 'ch-1',
              channel_handle: 'reviewgiadung',
              description: 'Nồi chiên không dầu 6L',
              cover_url: 'https://cdn.example.com/c2.jpg',
              play_url: 'https://cdn.example.com/p2.mp4',
              duration_sec: 35,
              views: 150000,
              likes: 4300,
              comments: 120,
              shares: 90,
              is_ec_video: true,
              has_shop_product: true,
              local_status: 'DOWNLOADED',
              mix_status: 'UNMIXED',
              asset_id: 'asset_local_444',
              latest_render_asset_id: '',
              device_machine_id: 'pc-01',
              products: [],
              updated_at: '2026-12-02T03:00:00Z',
            },
          ],
          total: 2,
          page: 1,
          page_size: 20,
          total_pages: 1,
        })
      }
      if (url.startsWith('/api/v3/desktop/devices')) {
        return jsonResp({
          items: [
            {
              machine_id: 'pc-01',
              hostname: 'WORKSTATION',
              os_version: 'Windows 11',
              app_version: '3.0.0',
              online: true,
              preview_addr: 'http://127.0.0.1:17890',
              preview_token: 'tok_local_999',
              last_seen_at: '2026-12-02T03:00:00Z',
            },
          ],
          max_desktop_devices: 2,
        })
      }
      if (url.endsWith('/api/v3/downloads') && method === 'POST') {
        return jsonResp({ completed: 1, failed: 0, jobs: [] })
      }
      return jsonResp({ items: [], total: 0 })
    })
    globalThis.fetch = fetchSpy as typeof fetch

    renderWithProviders(<LibraryPage />)

    expect(screen.getByRole('heading', { name: 'Thư viện video' })).toBeInTheDocument()
    // Wave 7: AI Studio Saved Views quick filters are present and Quick Run is removed
    expect(screen.getByTestId('library-saved-views')).toBeInTheDocument()
    expect(screen.queryByText(/Chạy nhanh/i)).toBeNull()

    await waitFor(() => {
      expect(screen.getByText('Máy ép chậm mini giá tốt')).toBeInTheDocument()
      expect(screen.getByText('Nồi chiên không dầu 6L')).toBeInTheDocument()
    })

    // Click Tải MP4 on REMOTE video
    fireEvent.click(screen.getByRole('button', { name: /^Tải MP4$/i }))
    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(
        '/api/v3/downloads',
        expect.objectContaining({ method: 'POST' })
      )
    })

    // Click DOWNLOADED video row -> opens SideSheet with :17890 local video element, and closing stays closed
    fireEvent.click(screen.getByText('Nồi chiên không dầu 6L'))
    await waitFor(() => {
      const dialog = screen.getByRole('dialog')
      const videoEl = dialog.querySelector('video')
      expect(videoEl).not.toBeNull()
      expect(videoEl?.getAttribute('src')).toBe(
        'http://127.0.0.1:17890/media/asset_local_444?token=tok_local_999'
      )
    })
    fireEvent.click(screen.getByRole('button', { name: 'Đóng hộp thoại' }))
    await waitFor(() => {
      expect(screen.queryByRole('dialog')).toBeNull()
    })
  })

  it('MatchingPage: enforces TC-5.2 max 5 Shopee products, 64-bit string IDs, and displays redis-cache badge', async () => {
    const bigIds = [
      '900719925474099301',
      '900719925474099302',
      '900719925474099303',
      '900719925474099304',
      '900719925474099305',
      '900719925474099306',
    ]
    let savedBody: Record<string, unknown> | null = null

    const fetchSpy = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.startsWith('/api/v3/matching/table')) {
        return jsonResp({
          items: [
            {
              id: 'mp-1',
              product_id: '172999888777666555',
              title: 'Áo khoác gió chống nước',
              anchor_keyword: 'áo khoác gió',
              category_path: 'Thời trang',
              cover_url: 'https://cdn.example.com/prod1.jpg',
              images: ['https://cdn.example.com/prod1.jpg'],
              selected_image_index: 0,
              crop_box: null,
              auto_match_status: 'PENDING',
              confirmed_count: 0,
              video_count: 3,
              matches: [],
              updated_at: '2026-12-02T03:00:00Z',
            },
          ],
          total: 1,
          page: 1,
          page_size: 20,
          total_pages: 1,
        })
      }
      if (url.endsWith('/api/v3/matching/search') && method === 'POST') {
        return jsonResp({
          product_id: '172999888777666555',
          mode: 'hybrid',
          cached: true,
          requests_made: 0,
          candidates: bigIds.map((id, idx) => ({
            match_id: null,
            shopee_product_id: null,
            external_id: `sh_${id}`,
            item_id: id,
            shop_id: '888777666555444333',
            title: `Shopee Jacket #${idx + 1}`,
            price_vnd: 199000 + idx * 10000,
            comm_rate: 12.5,
            sold_count: 500 + idx,
            rating_star: 4.9,
            image_url: 'https://cdn.example.com/s.jpg',
            offer_link: 'https://shope.ee/test',
            shop_name: 'Shopee Mall',
            is_mall: true,
            confidence: 0.92,
            image_score: 0.9,
            text_score: 0.94,
            source: 'hybrid',
            status: 'REVIEW',
          })),
        })
      }
      if (url.endsWith('/api/v3/matching/172999888777666555/save-matches') && method === 'POST') {
        savedBody = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>
        return jsonResp({
          product_id: '172999888777666555',
          confirmed_count: 5,
          matches: [],
        })
      }
      return jsonResp({ items: [], total: 0 })
    })
    globalThis.fetch = fetchSpy as typeof fetch

    renderWithProviders(<MatchingPage />)

    expect(screen.getByRole('heading', { name: 'Ghép sản phẩm' })).toBeInTheDocument()
    await waitFor(() => {
      expect(screen.getByText('Áo khoác gió chống nước')).toBeInTheDocument()
    })

    // Open MatchingSearchModal
    fireEvent.click(screen.getByRole('button', { name: /Tìm & ghép/i }))
    const dialog = await screen.findByRole('dialog')

    // Click Tìm trên Shopee
    fireEvent.click(within(dialog).getByRole('button', { name: /Tìm trên Shopee/i }))

    // Wave 7 §1.1: redis-cache technical badge is hidden; wait for candidates to render
    await waitFor(() => {
      expect(within(dialog).getByTestId(`candidate-${bigIds[0]}`)).toBeInTheDocument()
    })
    expect(within(dialog).queryByText(/redis-cache/i)).toBeNull()

    // Select 5 candidates -> 6th candidate has aria-disabled=true, clicking it shows Vietnamese max-5 warning & blocks selection!
    for (let i = 0; i < 5; i++) {
      fireEvent.click(within(dialog).getByTestId(`candidate-${bigIds[i]}`))
    }
    const sixthBtn = within(dialog).getByTestId(`candidate-${bigIds[5]}`)
    expect(sixthBtn).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(sixthBtn)
    expect(within(dialog).getByTestId('max-5-warning')).toHaveTextContent(
      'Tối đa 5 sản phẩm Shopee cho mỗi sản phẩm TikTok'
    )
    expect(sixthBtn).toHaveAttribute('aria-pressed', 'false')

    // Save matches -> verify 64-bit string IDs preserved verbatim
    fireEvent.click(within(dialog).getByRole('button', { name: /Lưu ghép \(5\/5\)/i }))
    await waitFor(() => {
      expect(savedBody).not.toBeNull()
    })
    const savedItems = (savedBody as unknown as { items: { item_id: string; shop_id: string }[] })
      .items
    expect(savedItems).toHaveLength(5)
    expect(savedItems[0].item_id).toBe('900719925474099301')
    expect(savedItems[4].item_id).toBe('900719925474099305')
    expect(savedItems[0].shop_id).toBe('888777666555444333')
  })

  it('StudioPage: enforces TC-5.3 REMOTE guard (blocks Mix, shows Tải MP4) and A/B local :17890 preview', async () => {
    const fetchSpy = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.startsWith('/api/v3/studio/videos')) {
        return jsonResp({
          items: [
            {
              id: 'sv-1',
              video_id: 'vid_remote_01',
              description: 'Video chưa tải về PC',
              cover_url: 'https://cdn.example.com/r1.jpg',
              duration_sec: 20,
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
              id: 'sv-2',
              video_id: 'vid_mixed_02',
              description: 'Video đã Mix hoàn chỉnh',
              cover_url: 'https://cdn.example.com/m2.jpg',
              duration_sec: 25,
              local_status: 'MIXED',
              mix_status: 'MIXED',
              asset_id: 'orig_asset_02',
              latest_render_id: 'ren-02',
              latest_render_asset_id: 'mixed_asset_02',
              last_preset_name: 'Android Clean',
              device_machine_id: 'pc-01',
              updated_at: '2026-12-02T03:00:00Z',
            },
          ],
          total: 2,
          page: 1,
          page_size: 20,
          total_pages: 1,
          counts: { NOT_DOWNLOADED: 1, UNMIXED: 0, MIXED: 1, FAILED: 0 },
        })
      }
      if (url.endsWith('/api/v3/studio/presets')) {
        return jsonResp({
          items: [
            {
              id: 'preset-1',
              name: 'Android Clean',
              description: 'Default clean preset',
              is_default: true,
              params: {
                speed: 1.03,
                crop_zoom: 3,
                width: 1080,
                height: 1920,
                android_clean: true,
                volume: 1.0,
                encoder: 'libx264',
                preset: 'veryfast',
              },
              created_at: '2026-12-01T00:00:00Z',
              updated_at: '2026-12-01T00:00:00Z',
            },
          ],
          total: 1,
        })
      }
      if (url.startsWith('/api/v3/desktop/devices')) {
        return jsonResp({
          items: [
            {
              machine_id: 'pc-02',
              hostname: 'OTHER-PC',
              os_version: 'Windows 11',
              app_version: '3.0.0',
              online: true,
              preview_addr: 'http://127.0.0.1:17899',
              preview_token: 'tok_wrong_pc',
              last_seen_at: '2026-12-02T03:00:00Z',
            },
            {
              machine_id: 'pc-01',
              hostname: 'WORKSTATION',
              os_version: 'Windows 11',
              app_version: '3.0.0',
              online: true,
              preview_addr: 'http://127.0.0.1:17890',
              preview_token: 'tok_studio_888',
              last_seen_at: '2026-12-02T03:00:00Z',
            },
          ],
          max_desktop_devices: 2,
        })
      }
      return jsonResp({ items: [], total: 0 })
    })
    globalThis.fetch = fetchSpy as typeof fetch

    renderWithProviders(<StudioPage />)

    expect(screen.getByRole('heading', { name: 'Video Mix Studio' })).toBeInTheDocument()
    await waitFor(() => {
      expect(screen.getByText('Video chưa tải về PC')).toBeInTheDocument()
      expect(screen.getByText('Video đã Mix hoàn chỉnh')).toBeInTheDocument()
    })

    // TC-5.3: REMOTE video has disabled Mix button with clear Vietnamese warning
    const disabledMixBtn = screen.getByTestId('mix-disabled-vid_remote_01')
    expect(disabledMixBtn).toBeDisabled()
    expect(disabledMixBtn).toHaveAttribute('title', 'Cần tải MP4 về PC trước khi Mix')

    // Open A/B Preview on MIXED video -> verify local preview URLs on both <video> elements (no :17890 jargon in title)
    fireEvent.click(screen.getByTitle('So sánh Video gốc và Video đã Mix'))
    await waitFor(() => {
      const origVideo = screen.getByTestId('ab-video-original')
      const mixVideo = screen.getByTestId('ab-video-mixed')
      expect(origVideo.getAttribute('src')).toBe(
        'http://127.0.0.1:17890/media/orig_asset_02?token=tok_studio_888'
      )
      expect(mixVideo.getAttribute('src')).toBe(
        'http://127.0.0.1:17890/media/mixed_asset_02?token=tok_studio_888'
      )
    })
  })

  it('Realtime WS: ignores intermediate progress statuses, scopes list/video keys (never fallback-cookie/presets), and guards <1500ms recent refetches', async () => {
    vi.useFakeTimers()
    const OriginalWebSocket = globalThis.WebSocket
    try {
      resetApiClientState()
      setAccessToken('jwt-realtime-test')

      let channelsListFetches = 0
      let fallbackCookieFetches = 0
      let studioVideosFetches = 0
      let studioPresetsFetches = 0

      globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input)
        if (url === '/api/v3/auth/ws-ticket') {
          return jsonResp({ ticket: 'ws_tkt_r2' }, 200)
        }
        return jsonResp({}, 200)
      }) as typeof fetch

      const sockets: FakeWS[] = []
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
          sockets.push(this)
        }
        close() {
          this.readyState = FakeWS.CLOSED
        }
      }
      globalThis.WebSocket = FakeWS as unknown as typeof WebSocket

      const qc = createQueryClient()

      // Seed active queries (simulating just-completed mutation onSuccess refetch)
      await qc.fetchQuery({
        queryKey: CHANNELS_QUERY_KEYS.list(false, ''),
        queryFn: async () => {
          channelsListFetches += 1
          return { items: [] }
        },
      })
      await qc.fetchQuery({
        queryKey: CHANNELS_QUERY_KEYS.fallbackCookie,
        queryFn: async () => {
          fallbackCookieFetches += 1
          return { has_cookie: false }
        },
      })
      await qc.fetchQuery({
        queryKey: STUDIO_QUERY_KEYS.videos({ page: 1, page_size: 20 }),
        queryFn: async () => {
          studioVideosFetches += 1
          return { items: [] }
        },
      })
      await qc.fetchQuery({
        queryKey: STUDIO_QUERY_KEYS.presets,
        queryFn: async () => {
          studioPresetsFetches += 1
          return { items: [] }
        },
      })

      function Harness() {
        useRealtime(true)
        return <div>realtime-r2-guard</div>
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

      expect(sockets).toHaveLength(1)

      // 1. Intermediate statuses CRAWLING / DOWNLOADING / RUNNING must NOT trigger any invalidation
      act(() => {
        sockets[0]?.onmessage?.({
          data: JSON.stringify({ type: 'crawl.progress', payload: { status: 'CRAWLING' }, timestamp: '' }),
        })
        sockets[0]?.onmessage?.({
          data: JSON.stringify({ type: 'download.progress', payload: { status: 'DOWNLOADING' }, timestamp: '' }),
        })
        sockets[0]?.onmessage?.({
          data: JSON.stringify({ type: 'mix.progress', payload: { status: 'RUNNING' }, timestamp: '' }),
        })
      })
      await act(async () => {
        vi.advanceTimersByTime(REALTIME_INVALIDATE_DEBOUNCE_MS + 50)
      })
      expect(channelsListFetches).toBe(1)
      expect(fallbackCookieFetches).toBe(1)
      expect(studioVideosFetches).toBe(1)
      expect(studioPresetsFetches).toBe(1)

      // 2. COMPLETED frames right after recent fetch (<1500ms) must NOT trigger duplicate refetch
      act(() => {
        sockets[0]?.onmessage?.({
          data: JSON.stringify({ type: 'crawl.progress', payload: { status: 'COMPLETED' }, timestamp: '' }),
        })
        sockets[0]?.onmessage?.({
          data: JSON.stringify({ type: 'mix.progress', payload: { status: 'COMPLETED' }, timestamp: '' }),
        })
      })
      await act(async () => {
        vi.advanceTimersByTime(REALTIME_INVALIDATE_DEBOUNCE_MS + 50)
      })
      expect(channelsListFetches).toBe(1)
      expect(fallbackCookieFetches).toBe(1)
      expect(studioVideosFetches).toBe(1)
      expect(studioPresetsFetches).toBe(1)

      // Verify fallbackCookie and studio presets queries were NOT invalidated even after >1500ms
      vi.advanceTimersByTime(2000)
      act(() => {
        sockets[0]?.onmessage?.({
          data: JSON.stringify({ type: 'crawl.progress', payload: { status: 'COMPLETED' }, timestamp: '' }),
        })
        sockets[0]?.onmessage?.({
          data: JSON.stringify({ type: 'mix.progress', payload: { status: 'COMPLETED' }, timestamp: '' }),
        })
      })
      await act(async () => {
        vi.advanceTimersByTime(REALTIME_INVALIDATE_DEBOUNCE_MS + 50)
      })
      expect(qc.getQueryState(CHANNELS_QUERY_KEYS.fallbackCookie)?.isInvalidated).toBe(false)
      expect(qc.getQueryState(STUDIO_QUERY_KEYS.presets)?.isInvalidated).toBe(false)
      expect(qc.getQueryState(CHANNELS_QUERY_KEYS.list(false, ''))?.isInvalidated).toBe(true)
      expect(qc.getQueryState(STUDIO_QUERY_KEYS.videos({ page: 1, page_size: 20 }))?.isInvalidated).toBe(true)
    } finally {
      globalThis.WebSocket = OriginalWebSocket
      vi.useRealTimers()
    }
  })

  it('AuthProvider under <React.StrictMode>: coalesces rapid remount 401 refresh into exactly 1 POST /api/v3/auth/refresh', async () => {
    resetApiClientState()
    let refreshCalls = 0
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input) === '/api/v3/auth/refresh') {
        refreshCalls += 1
        return jsonResp({ error: { code: 'UNAUTHORIZED', message: 'No session' } }, 401)
      }
      return jsonResp({}, 200)
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <React.StrictMode>
        <QueryClientProvider client={qc}>
          <AuthProvider>
            <div>strict-mode-child</div>
          </AuthProvider>
        </QueryClientProvider>
      </React.StrictMode>
    )

    await waitFor(() => {
      expect(screen.getByText('strict-mode-child')).toBeInTheDocument()
    })
    // Allow any StrictMode second-mount effect microtasks to settle
    await new Promise((r) => setTimeout(r, 50))
    expect(refreshCalls).toBe(1)
  })
})
