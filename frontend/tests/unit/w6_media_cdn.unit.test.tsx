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
import { AuthProvider } from '@/apps/customer/shell/CustomerProviders'
import type { AuthUser, QuotaStatus } from '@/shared/types'

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const TEST_USER: AuthUser = {
  id: '22222222-2222-4222-8222-222222222222',
  email: 'w6-unit@svs.local',
  name: 'W6 Unit Tester',
  email_verified: true,
  is_suspended: false,
  plan_code: 'vip2',
  plan_expires_at: '2027-12-31T00:00:00Z',
  created_at: '2026-12-01T00:00:00Z',
}

const TEST_QUOTA: QuotaStatus = {
  plan_code: 'vip2',
  effective_plan_code: 'vip2',
  plan_display_name: 'VIP 2',
  plan_expired: false,
  plan_expires_at: '2027-12-31T00:00:00Z',
  max_shopee_accounts: 5,
  shopee_accounts_used: 1,
  daily_publish_per_account: 20,
  max_tiktok_channels: 10,
  tiktok_channels_used: 1,
  max_desktop_devices: 2,
  desktop_devices_used: 1,
  tiktok_requests_used: 0,
  shopee_requests_used: 0,
  shopee_signs_used: 0,
  total_api_units_used: 0,
  daily_api_units_limit: 1000,
  publish_total_used: 0,
  reset_at: '2026-12-03T00:00:00+07:00',
}

function renderWithProviders(ui: React.ReactElement, qc = createQueryClient()) {
  const result = render(
    <QueryClientProvider client={qc}>
      <AuthProvider initialUser={TEST_USER} initialQuota={TEST_QUOTA} skipBootstrap>
        {ui}
      </AuthProvider>
    </QueryClientProvider>
  )
  return { ...result, qc }
}

describe('Wave 6 Frontend: M4 Product Media Refresh, Library Cross-Invalidation & M5 Protected Cleanup', () => {
  const originalFetch = globalThis.fetch
  const originalWebSocket = globalThis.WebSocket

  beforeEach(() => {
    resetApiClientState()
    setAccessToken('w6-unit-jwt-token')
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
    }
    globalThis.WebSocket = InertWebSocket as unknown as typeof WebSocket
  })

  afterEach(() => {
    cleanup()
    globalThis.fetch = originalFetch
    globalThis.WebSocket = originalWebSocket
    resetApiClientState()
    vi.restoreAllMocks()
  })

  describe('M4.3: MatchingSearchModal refresh-media button, onError hint & placeholder filtering', () => {
    const baseRow: MatchingTableRow = {
      product_id: '1729650123456789012',
      title: 'Áo khoác chống nắng UV',
      cover_url: 'https://p16-oec-sg.ibyteimg.com/old-broken.jpeg',
      images: ['https://p16-oec-sg.ibyteimg.com/old-broken.jpeg'],
      price_vnd: 159000,
      video_count: 1,
      anchor_keyword: 'áo khoác chống nắng',
      selected_image_index: 0,
      crop_box: { x: 0.1, y: 0.1, w: 0.6, h: 0.6 },
      row_status: 'PENDING',
      confirmed_count: 0,
      matches: [],
    } as unknown as MatchingTableRow

    it('renders Làm mới ảnh next to Toàn ảnh, shows onError hint, refreshes live strip & invalidates matching', async () => {
      const qc = createQueryClient()
      const invalidateSpy = vi.spyOn(qc, 'invalidateQueries')

      const refreshedUrls = [
        'https://p16-oec-sg.ibyteimg.com/tos-alisg-i-aphluv4xwc-sg/aaa111~tplv-aphluv4xwc-resize-jpeg:800:800.jpeg',
        'https://p16-oec-sg.ibyteimg.com/tos-alisg-i-aphluv4xwc-sg/bbb222~tplv-aphluv4xwc-resize-jpeg:800:800.jpeg',
      ]

      const calledUrls: string[] = []
      globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        const method = (init?.method || 'GET').toUpperCase()
        calledUrls.push(`${method} ${url}`)
        if (
          url === '/api/v3/matching/products/1729650123456789012/refresh-media' &&
          method === 'POST'
        ) {
          return jsonResp({
            product_id: '1729650123456789012',
            cover_url: refreshedUrls[0],
            images: refreshedUrls,
            refreshed_from_video_id: '7444000000000000001',
          })
        }
        return jsonResp({})
      }) as typeof fetch

      renderWithProviders(<MatchingSearchModal row={baseRow} onClose={vi.fn()} />, qc)

      // Both Cả ảnh and Làm mới ảnh are present
      expect(screen.getByRole('button', { name: /Cả ảnh/i })).toBeInTheDocument()
      const refreshBtn = screen.getByTestId('refresh-product-media-btn')
      expect(refreshBtn).toHaveTextContent(/Làm mới ảnh/i)

      // Trigger image onError -> shows Vietnamese hint
      const stage = screen.getByTestId('matching-image-stage')
      const stageImg = within(stage).getByRole('img')
      fireEvent.error(stageImg)

      const hint = await screen.findByTestId('product-image-error-hint')
      expect(hint).toHaveTextContent(/Làm mới ảnh/i)

      // Wait for initial detect-boxes to settle so button is unlocked
      await waitFor(() => {
        expect(refreshBtn).not.toBeDisabled()
      })

      // Click Làm mới ảnh -> POST /refresh-media, live image strip updates, error hint disappears
      fireEvent.click(refreshBtn)

      await waitFor(() => {
        expect(calledUrls).toContain(
          'POST /api/v3/matching/products/1729650123456789012/refresh-media'
        )
      })

      await waitFor(() => {
        expect(screen.queryByTestId('product-image-error-hint')).not.toBeInTheDocument()
      })

      const updatedImg = within(screen.getByTestId('matching-image-stage')).getByRole('img')
      expect(updatedImg).toHaveAttribute('src', refreshedUrls[0])

      // 2 thumbnail buttons rendered in the live strip
      expect(screen.getByAltText('Ảnh 1')).toHaveAttribute('src', refreshedUrls[0])
      expect(screen.getByAltText('Ảnh 2')).toHaveAttribute('src', refreshedUrls[1])

      // Invalidated ['matching']
      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['matching'] })
    })

    it('filters out legacy 6805474799129724943shopify.png placeholder icon gracefully', () => {
      const legacyRow: MatchingTableRow = {
        ...baseRow,
        cover_url: 'https://p16-oec-sg.ibyteimg.com/6805474799129724943shopify.png',
        images: ['https://p16-oec-sg.ibyteimg.com/6805474799129724943shopify.png'],
      } as unknown as MatchingTableRow

      renderWithProviders(<MatchingSearchModal row={legacyRow} onClose={vi.fn()} />)

      const stage = screen.getByTestId('matching-image-stage')
      expect(within(stage).queryByRole('img')).not.toBeInTheDocument()
      expect(screen.getByTestId('product-image-error-hint')).toBeInTheDocument()
    })
  })

  describe('M4.3 / M2: LibraryPage useRefreshLibraryVideoUrl cross-invalidates library & matching', () => {
    it('calls POST /library/videos/{id}/refresh and invalidates both [library] and [matching]', async () => {
      const qc = createQueryClient()
      const invalidateSpy = vi.spyOn(qc, 'invalidateQueries')

      let refreshPayload: Record<string, unknown> | null = null
      globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        const method = (init?.method || 'GET').toUpperCase()
        if (url.startsWith('/api/v3/library/videos/7450000000000000001/refresh') && method === 'POST') {
          refreshPayload = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
          return jsonResp({
            video_id: '7450000000000000001',
            play_url: 'https://v16-web-newkey.tiktokcdn.com/fresh.mp4',
            play_api_url: 'https://www.tiktok.com/aweme/v1/play/?video_id=fresh',
            cover_url: 'https://p16-common-sign.tiktokcdn.com/fresh-cover.jpeg',
            products_refreshed: 2,
            refreshed_via: 'video_page',
            http_status: 302,
            followed_redirects: false,
          })
        }
        if (url.startsWith('/api/v3/library/videos')) {
          return jsonResp({
            items: [
              {
                id: 'lv-w6-1',
                video_id: '7450000000000000001',
                channel_handle: 'tramtramthattha',
                description: 'Video Wave 6 test',
                cover_url: 'https://p16-common-sign.tiktokcdn.com/old-cover.jpeg',
                play_url: 'https://v16-web-newkey.tiktokcdn.com/old.mp4',
                duration_sec: 18,
                views: 5000,
                likes: 200,
                local_status: 'REMOTE',
                asset_id: '',
                latest_render_asset_id: '',
                products: [],
                updated_at: '2026-12-02T00:00:00Z',
              },
            ],
            total: 1,
            page: 1,
            page_size: 20,
            total_pages: 1,
          })
        }
        if (url.startsWith('/api/v3/channels')) return jsonResp({ items: [], total: 0 })
        if (url.startsWith('/api/v3/desktop/devices')) return jsonResp({ items: [], max_desktop_devices: 2 })
        return jsonResp({})
      }) as typeof fetch

      renderWithProviders(<LibraryPage />, qc)

      const rowText = await screen.findByText(/Video Wave 6 test/i)
      fireEvent.click(rowText)

      const refreshBtn = await screen.findByRole('button', { name: /Làm mới link & ảnh/i })
      fireEvent.click(refreshBtn)

      await waitFor(() => {
        expect(refreshPayload).toEqual({ force_page_refetch: true })
      })

      await waitFor(() => {
        expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['library'] })
        expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['matching'] })
      })
    })
  })

  describe('M5.3: SettingsPage protected cleanup button, dialog copy & 3-key invalidation', () => {
    it('shows Dọn tệp tạm & Mix cũ PC, confirmation text about scheduled jobs & auto-sync, and invalidates diagnostics + library + studio/videos', async () => {
      const qc = createQueryClient()
      const invalidateSpy = vi.spyOn(qc, 'invalidateQueries')

      let cleanupCalled = false
      globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        const method = (init?.method || 'GET').toUpperCase()
        if (url === '/api/v3/settings/schema') {
          return jsonResp({ sections: ['Lưu trữ & Cảnh báo'], items: [] })
        }
        if (url === '/api/v3/settings') {
          return jsonResp({ revision: 1, values: { 'storage.retention_days': 14 } })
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
            ffmpeg_path: 'C:\\ffmpeg.exe',
            storage: {
              media_bytes: 1024,
              renders_bytes: 2048,
              orphan_parts_count: 1,
              events_count: 10,
            },
          })
        }
        if (url.startsWith('/api/v3/system/cleanup-storage') && method === 'POST') {
          cleanupCalled = true
          return jsonResp({
            ok: true,
            parts_removed: 1,
            renders_removed: 2,
            freed_bytes: 4096,
            message: 'Đã dọn sạch tệp tạm & Mix cũ.',
          })
        }
        return jsonResp({})
      }) as typeof fetch

      renderWithProviders(<SettingsPage />, qc)

      const cleanupBtn = await screen.findByRole('button', {
        name: /^Dọn bộ nhớ$/i,
      })
      fireEvent.click(cleanupBtn)

      const dialog = await screen.findByRole('dialog')
      expect(dialog).toHaveTextContent(
        /Các video đang có lịch đăng sẽ được giữ nguyên\./i
      )

      fireEvent.click(within(dialog).getByRole('button', { name: /Dọn ngay/i }))

      await waitFor(() => {
        expect(cleanupCalled).toBe(true)
      })

      await waitFor(() => {
        expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['system', 'diagnostics'] })
        expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['library'] })
        expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['studio', 'videos'] })
      })
    })
  })
})
