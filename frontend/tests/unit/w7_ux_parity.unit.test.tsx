import React from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { resetApiClientState, setAccessToken } from '@/shared/api/httpClient'
import { AuthProvider, PRIVACY_MODE_STORAGE_KEY } from '@/apps/customer/shell/CustomerProviders'
import { formatShopeeCaption } from '@/shared/caption'
import { BackgroundJobTray } from '@/apps/customer/shell/BackgroundJobTray'
import { CaptionVariableChips } from '@/shared/ui'
import { GlobalCommandPalette } from '@/apps/customer/shell/modals'
import StudioPage from '@/apps/customer/features/studio/StudioPage'
import PublishingPage from '@/apps/customer/features/publishing/PublishingPage'
import AccountDetailDrawer from '@/apps/customer/features/accounts/drawer/AccountDetailDrawer'
import { MatchingSearchModal } from '@/apps/customer/features/matching/SearchModal'
import { MatchingCompareModal } from '@/apps/customer/features/matching/CompareModal'
import type { MatchingTableRow } from '@/api/queries/matching'
import type { AuthUser, QuotaStatus } from '@/shared/types'

const TEST_USER: AuthUser = {
  id: 'u-w7',
  email: 'w7@example.com',
  name: 'Wave 7 Tester',
  email_verified: true,
  plan_code: 'vip_pro',
  plan_expires_at: '2027-01-01T00:00:00Z',
}

const TEST_QUOTA: QuotaStatus = {
  plan_code: 'vip_pro',
  plan_display_name: 'VIP Pro',
  plan_expires_at: '2027-01-01T00:00:00Z',
  plan_expired: false,
  daily_api_units_limit: 5000,
  tiktok_requests_used: 10,
  shopee_requests_used: 20,
  total_api_units_used: 30,
  max_shopee_accounts: 20,
  max_tiktok_channels: 20,
  max_desktop_devices: 3,
  daily_publish_per_account: 50,
}

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function renderWithProviders(ui: React.ReactNode) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  return render(
    <QueryClientProvider client={qc}>
      <AuthProvider initialUser={TEST_USER} initialQuota={TEST_QUOTA} skipBootstrap>
        {ui}
      </AuthProvider>
    </QueryClientProvider>
  )
}

describe('Wave 7 Frontend UX Parity & Pro Workflow (W7-1 -> W7-7)', () => {
  const originalFetch = globalThis.fetch

  beforeEach(() => {
    resetApiClientState()
    setAccessToken('jwt-w7-test')
    window.localStorage.clear()
    window.history.replaceState({}, '', '/')
  })

  afterEach(() => {
    cleanup()
    globalThis.fetch = originalFetch
    vi.restoreAllMocks()
  })

  it('W7-3 StudioPage: renders 4 FFmpeg controls (trim_start, trim_end, float sharpen 0..1.5, mute) and zero forbidden overlays/jargon', async () => {
    let savedPresetBody: Record<string, unknown> | null = null
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      if (url.startsWith('/api/v3/studio/videos')) {
        return jsonResp({ items: [], total: 0, page: 1, page_size: 20, total_pages: 1, counts: {} })
      }
      if (url.endsWith('/api/v3/studio/presets') && method === 'GET') {
        return jsonResp({ items: [], total: 0 })
      }
      if (url.endsWith('/api/v3/studio/presets') && method === 'POST') {
        savedPresetBody = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
        return jsonResp({ id: 'p-w7', ...savedPresetBody, created_at: '', updated_at: '' }, 201)
      }
      if (url.startsWith('/api/v3/desktop/devices')) {
        return jsonResp({ items: [], max_desktop_devices: 2 })
      }
      return jsonResp({})
    }) as typeof fetch

    renderWithProviders(<StudioPage />)
    expect(screen.queryByText(/SafeZone|Text Overlay|:17890|Asset gốc|0-byte VPS/i)).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: /^Tạo mẫu Mix$/i }))
    const sheet = await screen.findByRole('dialog')

    fireEvent.change(within(sheet).getByPlaceholderText(/Mix nhẹ/i), {
      target: { value: 'Preset Pro W7' },
    })
    fireEvent.change(within(sheet).getByTestId('studio-trim-start'), { target: { value: '1.5' } })
    fireEvent.change(within(sheet).getByTestId('studio-trim-end'), { target: { value: '2.0' } })
    fireEvent.change(within(sheet).getByTestId('studio-sharpen'), { target: { value: '0.8' } })
    fireEvent.click(within(sheet).getByRole('switch', { name: /Tắt tiếng gốc/i }))

    fireEvent.click(within(sheet).getByRole('button', { name: /^Tạo mẫu Mix$/i }))
    await waitFor(() => {
      expect(savedPresetBody).not.toBeNull()
    })

    const params = (savedPresetBody as unknown as { params: Record<string, unknown> }).params
    expect(params.trim_start).toBe(1.5)
    expect(params.trim_end).toBe(2)
    expect(typeof params.sharpen).toBe('number')
    expect(params.sharpen).toBe(0.8)
    expect(params.mute).toBe(true)
    expect(params.mute_audio).toBe(true)
  })

  it('W7-2 MatchingSearchModal & MatchingCompareModal: auto-detect Camera icon lock/preservation & multi-image carousel', async () => {
    let resolveSearch!: (resp: Response) => void
    let searchCalls = 0

    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      if (url === '/api/v3/matching/detect-boxes' && method === 'POST') {
        return Promise.resolve(
          jsonResp({
            image_url: 'https://cdn.example.com/tk1.jpg',
            cached: false,
            boxes: [
              { x: 0.1, y: 0.1, w: 0.35, h: 0.4, score: 0.95 },
              { x: 0.55, y: 0.45, w: 0.35, h: 0.4, score: 0.88 },
            ],
          })
        )
      }
      if (url === '/api/v3/matching/search' && method === 'POST') {
        searchCalls += 1
        return new Promise<Response>((resolve) => {
          resolveSearch = resolve
        })
      }
      if (url === '/api/v3/matching/shopee-item/222/111/images') {
        return Promise.resolve(
          jsonResp({
            shop_id: '222',
            item_id: '111',
            images: [
              'https://cdn.shopee.vn/p1.jpg',
              'https://cdn.shopee.vn/p2.jpg',
              'https://cdn.shopee.vn/p3.jpg',
            ],
            source: 'shopee_pdp',
          })
        )
      }
      return Promise.resolve(jsonResp({}))
    }) as typeof fetch

    const mockRow = {
      id: 'row-1',
      product_id: 'tk_prod_1',
      title: 'Bộ chăm sóc da',
      anchor_keyword: 'serum b5',
      category_path: 'Làm đẹp',
      cover_url: 'https://cdn.example.com/tk1.jpg',
      images: ['https://cdn.example.com/tk1.jpg', 'https://cdn.example.com/tk2.jpg'],
      selected_image_index: 0,
      crop_box: null,
      auto_match_status: 'PENDING',
      video_count: 2,
      confirmed_count: 0,
      matches: [],
      updated_at: '2026-12-03T00:00:00Z',
    } as unknown as MatchingTableRow

    renderWithProviders(<MatchingSearchModal row={mockRow} onClose={vi.fn()} />)

    // Default mode MUST be 'hybrid' (Ảnh + Từ khóa) and keyword MUST be full product title (not anchor_keyword)
    expect(screen.getByLabelText('Chế độ tìm kiếm')).toHaveValue('hybrid')
    expect(screen.getByLabelText('Từ khóa tìm sản phẩm Shopee')).toHaveValue('Bộ chăm sóc da')

    // Exactly 2 mode buttons (Tự chọn vùng & Cả ảnh), ZERO "Vị trí 1/2" buttons
    expect(screen.getByTestId('frame-mode-auto')).toHaveTextContent('Tự chọn vùng')
    expect(screen.getByTestId('frame-mode-full')).toHaveTextContent('Cả ảnh')
    expect(screen.queryByText(/Vị trí 1|Vị trí 2/i)).toBeNull()

    // Active box #0 + Camera icon for box #1
    const camBtn1 = await screen.findByTestId('box-camera-btn-1')
    expect(screen.getByTestId('active-detected-box')).toHaveAttribute('data-box-index', '0')

    // Click Camera #1 -> jumps active box to #1, dims & locks stage while search in-flight
    fireEvent.click(camBtn1)
    expect(screen.getByTestId('active-detected-box')).toHaveAttribute('data-box-index', '1')
    await waitFor(() => {
      expect(screen.getByTestId('matching-image-stage')).toHaveAttribute('data-locked', 'true')
      expect(screen.getByTestId('stage-loading-badge')).toBeInTheDocument()
    })
    expect(searchCalls).toBe(1)

    // Finish search -> unlocks AND preserves detected boxes so Camera #0 is clickable
    resolveSearch(jsonResp({ candidates: [], cached: false }))
    await waitFor(() => {
      expect(screen.getByTestId('matching-image-stage')).toHaveAttribute('data-locked', 'false')
    })
    expect(screen.getByTestId('box-camera-btn-0')).toBeInTheDocument()

    // Verify MatchingCompareModal lazy multi-image carousel
    cleanup()
    renderWithProviders(
      <MatchingCompareModal
        state={{
          row: mockRow,
          candidate: {
            match_id: 'm-1',
            shopee_product_id: 'sp-1',
            item_id: '111',
            shop_id: '222',
            external_id: '222:111',
            title: 'Serum B5 Chính Hãng',
            shop_name: 'Mall Store',
            is_mall: true,
            price_vnd: 250000,
            sold_count: 1200,
            rating_star: 4.9,
            comm_rate: 12.5,
            offer_link: 'https://shopee.vn/product/222/111',
            image_url: 'https://cdn.shopee.vn/p1.jpg',
            confidence: 0.92,
            image_score: 0.9,
            text_score: 0.9,
            status: 'REVIEW',
            source: 'image',
          },
        }}
        onClose={vi.fn()}
        onConfirm={vi.fn()}
        onReject={vi.fn()}
      />
    )
    await waitFor(() => {
      expect(screen.getByTestId('compare-shopee-counter')).toHaveTextContent('1/3')
    })
    fireEvent.click(screen.getByTestId('compare-shopee-next'))
    expect(screen.getByTestId('compare-shopee-counter')).toHaveTextContent('2/3')
    fireEvent.click(screen.getByTestId('compare-tiktok-next'))
    expect(screen.getByTestId('compare-tiktok-counter')).toHaveTextContent('2/2')
  })

  it('W7-5 PublishingPage: Lịch tự động copy, no redundant Lên lịch button, preview slots + red <5 min warning, 7-day calendar account filter', async () => {
    const todayIso = new Date().toISOString()
    const todayYmdStr = new Intl.DateTimeFormat('en-CA', {
      timeZone: 'Asia/Ho_Chi_Minh',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
    }).format(new Date())

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      if (url.startsWith('/api/v3/publishing/overview')) {
        return jsonResp({
          jobs: [
            {
              id: 'j1',
              idempotency_key: 'ik1',
              account_id: 'acc-1',
              account_name: 'Shop Gia Dụng A',
              campaign_id: null,
              video_id: 'vid-1',
              local_asset_id: 'a1',
              caption: 'Bài lịch tài khoản A',
              products: [],
              status: 'SCHEDULED',
              checkpoint: 'QUEUED',
              attempt_count: 0,
              next_retry_at: null,
              target_date: todayYmdStr,
              scheduled_at: todayIso,
              executed_at: null,
              published_post_id: '',
              published_post_url: '',
              response_code: null,
              error_code: '',
              error_message: '',
              created_at: todayIso,
              updated_at: todayIso,
              transitions: [],
            },
          ],
          campaigns: [
            {
              id: 'c1',
              name: 'Lịch Gia Dụng Sáng',
              account_id: 'acc-1',
              account_name: 'Shop Gia Dụng A',
              channel_handles: ['giadung'],
              daily_quota: 5,
              start_time_hhmm: '08:00',
              end_time_hhmm: '22:00',
              jitter_minutes: 15,
              caption_template: '{product_name} {hashtags}',
              auto_attach_product: true,
              enabled: true,
              published_today: 0,
              scheduled_count: 1,
              created_at: todayIso,
              updated_at: todayIso,
            },
          ],
          accounts: [
            {
              id: 'acc-1',
              name: 'Shop Gia Dụng A',
              spc_u: '1001',
              username: 'shopa',
              nickname: 'Shop A',
              cookie_status: 'LIVE',
              enabled: true,
              can_post_video: true,
              can_attach_cart: true,
              no_cart_policy: 'block',
              daily_quota: 20,
              published_today: 0,
              scheduled_pending: 1,
            },
          ],
          channels: [],
          ready_videos: [],
          daily_quota_by_account: [],
        })
      }
      if (url === '/api/v3/publishing/preview-slots' && method === 'POST') {
        const body = JSON.parse(String(init?.body || '{}')) as { count?: number }
        const count = body.count ?? 5
        const tooDense = count > 20
        return jsonResp({
          slots: Array.from({ length: Math.min(count, 10) }, (_, i) => `08:${String(i * 3).padStart(2, '0')}`),
          effective_jitter: tooDense ? 0 : 10,
          avg_gap_minutes: tooDense ? 2.0 : 120.0,
          too_dense: tooDense,
          warning: tooDense
            ? 'Mật độ đăng quá dày (< 5 phút/video). Hãy giãn khung giờ hoặc giảm số bài/ngày.'
            : null,
        })
      }
      if (url === '/api/v3/settings') return jsonResp({ revision: 1, values: {} })
      return jsonResp({})
    }) as typeof fetch

    renderWithProviders(<PublishingPage />)
    await screen.findByText('Bài lịch tài khoản A')

    // Zero "Chiến dịch", zero Cookie modal
    expect(screen.queryByText(/Chiến dịch/i)).toBeNull()
    expect(screen.queryByText(/Cập nhật Cookie/i)).toBeNull()

    // Switch to Lịch tự động tab -> NO redundant "Lên lịch" button next to "Sửa"
    fireEvent.click(screen.getByRole('tab', { name: /Lịch tự động/i }))
    const card = await screen.findByTestId('auto-schedule-card-c1')
    expect(within(card).queryByRole('button', { name: /Lên lịch/i })).toBeNull()
    expect(within(card).getByRole('button', { name: /Sửa/i })).toBeInTheDocument()

    // Open Create Lịch tự động modal -> preview slots & red alert on <5 min/video
    fireEvent.click(screen.getByRole('button', { name: /Tạo lịch tự động/i }))
    const modal = await screen.findByRole('dialog')
    expect(within(modal).getAllByTestId('preview-slot-pill').length).toBeGreaterThan(0)

    fireEvent.change(within(modal).getByTestId('auto-schedule-daily-quota'), {
      target: { value: '30' },
    })
    fireEvent.change(within(modal).getByTestId('auto-schedule-start-time'), {
      target: { value: '08:00' },
    })
    fireEvent.change(within(modal).getByTestId('auto-schedule-end-time'), {
      target: { value: '09:00' },
    })
    await waitFor(() => {
      const alert = within(modal).getByTestId('too-dense-warning')
      expect(alert).toHaveTextContent(/5 phút/i)
    })

    // Close modal & verify 7-day calendar has Shopee account filter + no < 60 min warning
    fireEvent.click(within(modal).getByRole('button', { name: /Hủy/i }))
    fireEvent.click(screen.getByRole('tab', { name: /Lịch 7 ngày/i }))
    expect(await screen.findByTestId('calendar-account-filter')).toBeInTheDocument()
    expect(screen.queryByText(/60 phút/i)).toBeNull()
  })

  it('W7-7 Global UX: Ctrl+Shift+H privacy mode, Ctrl+K Command Palette nav, BackgroundJobTray live WS, Caption Variable Chips', async () => {
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/api/v3/events/summary') {
        return jsonResp({
          total: 0,
          level_counts: {},
          area_counts: {},
          active_tasks: {
            downloads_active: 0,
            mix_active: 0,
            publish_running: 0,
            publish_scheduled: 2,
          },
        })
      }
      if (url.includes('/detail')) {
        return jsonResp({
          account: {
            id: 'acc-p1',
            name: 'Shop Privacy',
            spc_u: '555',
            cookie_status: 'LIVE',
            daily_quota: 5,
            published_today: 0,
          },
          device: null,
          finance: {},
          permissions: {},
        })
      }
      return jsonResp({ items: [], accounts: [], channels: [], videos: [], matching_rows: [], publish_jobs: [] })
    }) as typeof fetch

    function ChipsHarness() {
      const [val, setVal] = React.useState('Mua ngay')
      return (
        <div>
          <CaptionVariableChips value={val} onChange={setVal} />
          <div data-testid="chip-output">{val}</div>
        </div>
      )
    }

    renderWithProviders(
      <div>
        <BackgroundJobTray />
        <GlobalCommandPalette />
        <AccountDetailDrawer accountId="acc-p1" open onOpenChange={vi.fn()} />
        <ChipsHarness />
      </div>
    )

    // 1. Privacy Mode Ctrl+Shift+H hides sensitive drawer tabs and persists svs_privacy_mode
    expect(screen.getByTestId('drawer-tab-performance')).toBeInTheDocument()
    expect(screen.getByTestId('drawer-tab-videos')).toBeInTheDocument()
    fireEvent.keyDown(window, { key: 'H', ctrlKey: true, shiftKey: true })
    await waitFor(() => {
      expect(window.localStorage.getItem(PRIVACY_MODE_STORAGE_KEY)).toBe('1')
      expect(screen.queryByTestId('drawer-tab-performance')).toBeNull()
      expect(screen.queryByTestId('drawer-tab-videos')).toBeNull()
    })

    // 2. BackgroundJobTray reacts to real pipeline.progress WS event
    window.dispatchEvent(
      new CustomEvent('svs:realtime-event', {
        detail: {
          type: 'pipeline.progress',
          timestamp: new Date().toISOString(),
          payload: {
            video_id: '749999001',
            stage: 'mixing',
            progress: 72,
            message: 'Đang Mix video tự động...',
            updated_at: new Date().toISOString(),
          },
        },
      })
    )
    await waitFor(() => {
      expect(screen.getByTestId('background-job-tray-trigger')).toHaveTextContent('Đang chạy · 72%')
    })
    fireEvent.click(screen.getByTestId('background-job-tray-trigger'))
    expect(screen.getByText('Đang Mix video tự động...')).toBeInTheDocument()

    // 3. GlobalCommandPalette Ctrl+K + ArrowDown + Escape
    fireEvent.keyDown(window, { key: 'k', ctrlKey: true })
    const palette = await screen.findByTestId('command-palette')
    const input = within(palette).getByTestId('command-palette-input')
    fireEvent.keyDown(input, { key: 'ArrowDown' })
    expect(within(palette).getByTestId('command-item-page_accounts')).toHaveAttribute(
      'data-active',
      'true'
    )
    fireEvent.keyDown(input, { key: 'Escape' })
    await waitFor(() => {
      expect(screen.queryByTestId('command-palette')).toBeNull()
    })

    // 4. CaptionVariableChips insertion + alias expansion in formatShopeeCaption
    fireEvent.click(screen.getByTestId('caption-chip-product_name'))
    fireEvent.click(screen.getByTestId('caption-chip-hashtags'))
    fireEvent.click(screen.getByTestId('caption-chip-video_desc'))
    expect(screen.getByTestId('chip-output')).toHaveTextContent(
      'Mua ngay {product_name} {hashtags} {video_desc}'
    )
    const rendered = formatShopeeCaption({
      template: '{product_name} · {video_desc} {hashtags}',
      productTitle: 'Bàn chải điện',
      videoCaption: 'Review siêu sạch',
      defaultHashtags: '#shopeevideo',
    })
    expect(rendered.text).toBe('Bàn chải điện · Review siêu sạch #shopeevideo')
  })
})
