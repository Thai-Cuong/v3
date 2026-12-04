import React from 'react'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  getAccessToken,
  refreshSession,
  resetApiClientState,
  setAccessToken,
  setOnSessionExpired,
} from '@/shared/api/httpClient'
import type { ShopeeAccountRow } from '@/api/queries/accounts'
import type { PublishJobResponse } from '@/api/queries/publishing'
import { createQueryClient } from '@/shared/api/queryClient'
import AccountFormModal from '@/apps/customer/features/accounts/AccountFormModal'
import LibraryPage from '@/apps/customer/features/library/LibraryPage'
import { MatchingCompareModal } from '@/apps/customer/features/matching/CompareModal'
import PublishingPage from '@/apps/customer/features/publishing/PublishingPage'
import PublishJobDetailSheet, {
  resolvePublishedPostUrl,
} from '@/apps/customer/features/publishing/JobDetailSheet'
import { AuthProvider } from '@/apps/customer/shell/CustomerProviders'
import { DEFAULT_CAPTION_TEMPLATE, DEFAULT_HASHTAGS } from '@/shared/caption'
import { safeExternalHttpUrl } from '@/shared/url'
import type { AuthUser, QuotaStatus } from '@/shared/types'

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const TEST_USER: AuthUser = {
  id: '11111111-1111-4111-8111-111111111111',
  email: 'w55-unit@svs.local',
  name: 'W55 Unit Tester',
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

describe('Wave 5.5 Frontend P1 Fixes (AUD-012, AUD-018, AUD-029, AUD-032, AUD-037)', () => {
  const originalFetch = globalThis.fetch
  const originalWebSocket = globalThis.WebSocket

  beforeEach(() => {
    resetApiClientState()
    setAccessToken('w55-initial-jwt-token')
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

  describe('AUD-012 & AUD-032 (SOCKS5 UI): AccountFormModal proxy preservation & HTTP/HTTPS labels', () => {
    const maskedAccount: ShopeeAccountRow = {
      id: 'acc-w55-1',
      name: 'Shop Proxy Masked',
      group_name: 'Nhóm A',
      spc_u: '800123456',
      username: 'shop_proxy',
      nickname: 'Shop Proxy',
      avatar_url: '',
      cookie_status: 'LIVE',
      cookie_checked_at: null,
      has_cookie: true,
      can_post_video: true,
      can_attach_cart: true,
      egress_mode: 'proxy',
      proxy_url: 'http://***:***@1.2.3.4:8080',
      proxy_status: 'OK',
      proxy_ip: '1.2.3.4',
      proxy_isp: 'VNPT',
      proxy_latency_ms: 42,
      daily_quota: 5,
      perf_range: '30d',
      no_cart_policy: 'inherit',
      notes: 'Ghi chú cũ',
      enabled: true,
      min_interval_sec: 0,
      requires_approval: false,
      device_profile_id: 'dev-1',
      device_model: 'Pixel',
      published_today: 0,
      scheduled_pending: 0,
      created_at: '2026-12-01T00:00:00Z',
      updated_at: '2026-12-01T00:00:00Z',
    } as unknown as ShopeeAccountRow

    it('omits proxy_url on PATCH when user edits another field without modifying masked ***:*** proxy', async () => {
      const capturedPatchBodies: Record<string, unknown>[] = []
      globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        const method = (init?.method || 'GET').toUpperCase()
        if (url === '/api/v3/accounts/acc-w55-1' && method === 'PATCH') {
          const parsed = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
          capturedPatchBodies.push(parsed)
          return jsonResp({ ...maskedAccount, ...parsed })
        }
        return jsonResp({})
      }) as typeof fetch

      const onOpenChange = vi.fn()
      renderWithProviders(
        <AccountFormModal open onOpenChange={onOpenChange} editing={maskedAccount} />
      )

      // AUD-032: No SOCKS5 labels or hints anywhere in the modal
      expect(screen.getByText('Dùng Proxy riêng')).toBeInTheDocument()
      expect(document.body.textContent || '').not.toMatch(/socks5/i)

      const nameInput = screen.getByTestId('account-name-input')
      fireEvent.change(nameInput, { target: { value: 'Shop Đổi Tên' } })
      fireEvent.click(screen.getByTestId('account-form-submit'))

      await waitFor(() => {
        expect(capturedPatchBodies.length).toBe(1)
      })
      const capturedPatchBody = capturedPatchBodies[0]
      expect(capturedPatchBody.name).toBe('Shop Đổi Tên')
      expect('proxy_url' in capturedPatchBody).toBe(false)
    })

    it('sends proxy_url on PATCH when user explicitly enters a new proxy URL or clears it', async () => {
      const capturedBodies: Record<string, unknown>[] = []
      globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        const method = (init?.method || 'GET').toUpperCase()
        if (url === '/api/v3/accounts/acc-w55-1' && method === 'PATCH') {
          const body = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
          capturedBodies.push(body)
          return jsonResp({ ...maskedAccount, ...body })
        }
        return jsonResp({})
      }) as typeof fetch

      const { unmount } = renderWithProviders(
        <AccountFormModal open onOpenChange={vi.fn()} editing={maskedAccount} />
      )

      fireEvent.change(screen.getByTestId('account-proxy-input'), {
        target: { value: 'http://newuser:newpass@5.6.7.8:9000' },
      })
      fireEvent.click(screen.getByTestId('account-form-submit'))

      await waitFor(() => {
        expect(capturedBodies.length).toBe(1)
      })
      expect(capturedBodies[0].proxy_url).toBe('http://newuser:newpass@5.6.7.8:9000')

      unmount()

      renderWithProviders(
        <AccountFormModal open onOpenChange={vi.fn()} editing={maskedAccount} />
      )
      fireEvent.change(screen.getByTestId('account-proxy-input'), { target: { value: '' } })
      fireEvent.click(screen.getByTestId('account-form-submit'))

      await waitFor(() => {
        expect(capturedBodies.length).toBe(2)
      })
      expect(capturedBodies[1].proxy_url).toBe('')
    })
  })

  describe('AUD-018: safeExternalHttpUrl & all 3 XSS <a href> sinks', () => {
    it('allows only http/https and rejects javascript:, data:, vbscript:, and malformed URLs', () => {
      expect(safeExternalHttpUrl('https://sv.shopee.vn/share-video/123')).toBe(
        'https://sv.shopee.vn/share-video/123'
      )
      expect(safeExternalHttpUrl('  http://example.com/a?b=1  ')).toBe('http://example.com/a?b=1')
      expect(safeExternalHttpUrl('javascript:alert(1)')).toBeUndefined()
      expect(safeExternalHttpUrl('  JAVASCRIPT:alert(1)  ')).toBeUndefined()
      expect(safeExternalHttpUrl('data:text/html,<script>alert(1)</script>')).toBeUndefined()
      expect(safeExternalHttpUrl('vbscript:msgbox(1)')).toBeUndefined()
      expect(safeExternalHttpUrl('ftp://files.example.com/a.mp4')).toBeUndefined()
      expect(safeExternalHttpUrl('not-a-url')).toBeUndefined()
      expect(safeExternalHttpUrl('')).toBeUndefined()
      expect(safeExternalHttpUrl(null)).toBeUndefined()
      expect(safeExternalHttpUrl(undefined)).toBeUndefined()
    })

    it('Sink 1 (PublishJobDetailSheet): blocks javascript: published_post_url and permits https:', () => {
      const baseJob: PublishJobResponse = {
        id: 'job-xss-1',
        idempotency_key: 'ik-1',
        account_id: 'acc-1',
        account_name: 'Shop A',
        campaign_id: null,
        video_id: 'vid-1',
        local_asset_id: 'asset-1',
        caption: 'Test caption',
        products: [],
        status: 'PUBLISHED',
        checkpoint: 'DONE',
        attempt_count: 1,
        next_retry_at: null,
        target_date: '2026-12-02',
        scheduled_at: null,
        executed_at: '2026-12-02T01:00:00Z',
        published_post_id: '',
        published_post_url: 'javascript:alert(1)',
        response_code: 200,
        error_code: '',
        error_message: '',
        created_at: '2026-12-02T00:00:00Z',
        updated_at: '2026-12-02T01:00:00Z',
        transitions: [],
      }

      expect(resolvePublishedPostUrl(baseJob)).toBe('')

      const { rerender } = renderWithProviders(
        <PublishJobDetailSheet
          job={baseJob}
          account={null}
          busy={false}
          onClose={vi.fn()}
          onExecute={vi.fn()}
          onOpenReschedule={vi.fn()}
          onOpenOutcomeReview={vi.fn()}
          onRequestDelete={vi.fn()}
        />
      )
      expect(screen.queryByRole('link', { name: /Mở xem trên Shopee/i })).not.toBeInTheDocument()

      const safeJob: PublishJobResponse = {
        ...baseJob,
        published_post_url: 'https://sv.shopee.vn/share-video/999',
      }
      rerender(
        <QueryClientProvider client={createQueryClient()}>
          <AuthProvider initialUser={TEST_USER} initialQuota={TEST_QUOTA} skipBootstrap>
            <PublishJobDetailSheet
              job={safeJob}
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
      const link = screen.getByRole('link', { name: /Mở xem trên Shopee/i })
      expect(link).toHaveAttribute('href', 'https://sv.shopee.vn/share-video/999')
    })

    it('Sink 2 (LibraryPage): blocks javascript: play_url in video detail drawer', async () => {
      globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input)
        if (url.startsWith('/api/v3/library/videos')) {
          return jsonResp({
            items: [
              {
                id: 'lv-1',
                video_id: '7400000000000000001',
                channel_handle: 'shoptest',
                description: 'Video XSS test',
                cover_url: '',
                play_url: 'javascript:alert(2)',
                duration_sec: 15,
                view_count: 1000,
                like_count: 50,
                comment_count: 2,
                share_count: 1,
                local_status: 'REMOTE',
                asset_id: '',
                latest_render_asset_id: '',
                mix_status: 'UNMIXED',
                products: [],
                created_at: '2026-12-01T00:00:00Z',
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
        if (url.startsWith('/api/v3/accounts')) return jsonResp({ items: [], total: 0 })
        return jsonResp({})
      }) as typeof fetch

      renderWithProviders(<LibraryPage />)
      const titleEl = await screen.findByText(/Video XSS test/i)
      fireEvent.click(titleEl)

      await waitFor(() => {
        expect(screen.getByRole('button', { name: /Làm mới link & ảnh/i })).toBeInTheDocument()
      })
      expect(screen.queryByRole('link', { name: /Mở link nguồn/i })).not.toBeInTheDocument()
    })

    it('Sink 3 (MatchingCompareModal): blocks javascript: offer_link and permits https:', () => {
      const baseState = {
        row: {
          product_id: 'tk-1',
          title: 'Áo thun TikTok',
          image_url: '',
          price_vnd: 99000,
          video_count: 1,
          row_status: 'PENDING',
          confirmed_count: 0,
          matches: [],
        } as unknown as Parameters<typeof MatchingCompareModal>[0]['state'] extends { row: infer R } | null ? R : never,
        candidate: {
          match_id: 'm-1',
          item_id: '12345',
          shop_id: '67890',
          title: 'Áo thun Shopee',
          custom_name: '',
          image_url: '',
          price_vnd: 99000,
          comm_rate: 10,
          rating_star: 4.9,
          sold_count: 500,
          shop_name: 'Shop Official',
          confidence: 92,
          status: 'PENDING',
          offer_link: 'javascript:alert(3)',
          source_tab: 2,
          mcn_campaign_token: '',
        } as unknown as Parameters<typeof MatchingCompareModal>[0]['state'] extends { candidate: infer C } | null ? C : never,
      }

      const { rerender } = renderWithProviders(
        <MatchingCompareModal
          state={baseState}
          onClose={vi.fn()}
          onConfirm={vi.fn()}
          onReject={vi.fn()}
        />
      )
      expect(screen.queryByRole('link', { name: /Mở link sản phẩm Shopee/i })).not.toBeInTheDocument()

      rerender(
        <QueryClientProvider client={createQueryClient()}>
          <AuthProvider initialUser={TEST_USER} initialQuota={TEST_QUOTA} skipBootstrap>
            <MatchingCompareModal
              state={{
                ...baseState,
                candidate: { ...baseState.candidate, offer_link: 'https://shopee.vn/product/67890/12345' },
              }}
              onClose={vi.fn()}
              onConfirm={vi.fn()}
              onReject={vi.fn()}
            />
          </AuthProvider>
        </QueryClientProvider>
      )
      const link = screen.getByRole('link', { name: /Mở link sản phẩm Shopee/i })
      expect(link).toHaveAttribute('href', 'https://shopee.vn/product/67890/12345')
    })
  })

  describe('AUD-029 & AUD-032: PublishingPage local MP4 import & useSettingsValues wiring', () => {
    const baseOverview = {
      jobs: [],
      campaigns: [],
      accounts: [
        {
          id: 'acc-pub-1',
          name: 'Shop Publish W55',
          spc_u: '800999',
          username: 'pub_w55',
          nickname: 'Pub W55',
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
      channels: [],
      ready_videos: [
        {
          id: 'rv-1',
          video_id: '74001122334455',
          channel_handle: 'keng1',
          description: 'Review sản phẩm hot',
          cover_url: '',
          duration_sec: 20,
          local_status: 'MIXED',
          asset_id: 'asset-raw-1',
          latest_render_asset_id: 'asset-mix-1',
          mix_status: 'MIXED',
          matched_products: [
            {
              item_id: '111',
              shop_id: '222',
              title: 'Tai nghe Bluetooth Pro',
              custom_name: '',
              image_url: '',
              price_vnd: 199000,
              comm_rate: 10,
              shop_name: 'Shop Tech',
              offer_link: 'https://shopee.vn/product/222/111',
              source_tab: 2,
              mcn_campaign_token: '',
            },
          ],
        },
      ],
      daily_quota_by_account: [],
    }

    it('wires publish.default_hashtags & publish.caption_template from /api/v3/settings and uploads local MP4 via :17890/local/import', async () => {
      let localImportToken = ''
      let localImportCalled = false
      const createdJobPayloads: Record<string, unknown>[] = []

      globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        const method = (init?.method || 'GET').toUpperCase()
        if (url.startsWith('/api/v3/publishing/overview')) return jsonResp(baseOverview)
        if (url === '/api/v3/settings') {
          return jsonResp({
            revision: 3,
            values: {
              'publish.default_hashtags': '#dealhotw55 #chinhhang',
              'publish.caption_template': 'Săn ngay {product_title} {hashtags}',
            },
          })
        }
        if (url === '/api/v3/desktop/devices') {
          return jsonResp({
            items: [
              {
                machine_id: 'pc-w55',
                hostname: 'DESKTOP-W55',
                online: true,
                preview_addr: 'http://127.0.0.1:17890',
                preview_token: 'tok_w55_local',
              },
            ],
            max_desktop_devices: 2,
          })
        }
        if (url === 'http://127.0.0.1:17890/local/import' && method === 'POST') {
          localImportCalled = true
          localImportToken = new Headers(init?.headers).get('X-Local-Token') || ''
          return jsonResp({
            asset_id: 'asset_local_mp4_w55',
            file_size: 4_200_000,
            sha256: 'abc',
            md5: 'def',
            duration_ms: 18_500,
            width: 1080,
            height: 1920,
          })
        }
        if (url === '/api/v3/publishing/jobs' && method === 'POST') {
          const parsed = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
          createdJobPayloads.push(parsed)
          return jsonResp(
            {
              id: 'job-created-w55',
              idempotency_key: 'ik-w55',
              account_id: 'acc-pub-1',
              account_name: 'Shop Publish W55',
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
              scheduled_at: '2026-12-02T15:00:00Z',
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
        return jsonResp({})
      }) as typeof fetch

      renderWithProviders(<PublishingPage />)

      // Wait for overview + settings to load before opening Create Job modal
      await waitFor(() => {
        expect(globalThis.fetch).toHaveBeenCalledWith(
          '/api/v3/settings',
          expect.anything()
        )
        expect(screen.getByText(/Shop Publish W55/i)).toBeInTheDocument()
      })
      fireEvent.click(screen.getAllByRole('button', { name: /Tạo bài đăng/i })[0])

      const dialog = await screen.findByRole('dialog')
      // AUD-032: Caption template & hashtags come from /api/v3/settings
      const captionTextarea = within(dialog).getByRole('textbox', {
        name: /Mô tả bài đăng/i,
      }) as HTMLTextAreaElement
      await waitFor(() => {
        expect(captionTextarea.value).toBe('Săn ngay {product_title} {hashtags}')
      })
      expect(within(dialog).getByText(/#dealhotw55 #chinhhang/i)).toBeInTheDocument()
      expect(within(dialog).queryByText(DEFAULT_HASHTAGS)).not.toBeInTheDocument()

      // Wait for desktop devices to load, then pick local .mp4 file (AUD-029)
      const fileInput = within(dialog).getByTestId('publishing-local-mp4-input') as HTMLInputElement
      expect(fileInput).toHaveAttribute('type', 'file')
      expect(fileInput).toHaveAttribute('accept', 'video/mp4,video/*')

      await waitFor(() => {
        expect(globalThis.fetch).toHaveBeenCalledWith(
          '/api/v3/desktop/devices',
          expect.anything()
        )
      })

      const mp4File = new File([new Uint8Array([0x00, 0x00, 0x00, 0x18])], 'clip_demo.mp4', {
        type: 'video/mp4',
      })
      fireEvent.change(fileInput, { target: { files: [mp4File] } })

      await waitFor(() => {
        expect(localImportCalled).toBe(true)
        expect(within(dialog).getByTestId('publishing-local-mp4-info')).toHaveTextContent(
          'clip_demo.mp4'
        )
      })
      expect(localImportToken).toBe('tok_w55_local')

      // Submit form -> uses uploaded local_asset_id & custom hashtags caption
      fireEvent.click(within(dialog).getByRole('button', { name: /Lưu bài đăng/i }))
      await waitFor(() => {
        expect(createdJobPayloads.length).toBe(1)
      })
      const createdJobPayload = createdJobPayloads[0]
      expect(createdJobPayload.local_asset_id).toBe('asset_local_mp4_w55')
      expect(String(createdJobPayload.caption || '')).toContain('#dealhotw55')
      expect(String(createdJobPayload.caption || '')).not.toContain(DEFAULT_CAPTION_TEMPLATE)
    })
  })

  describe('AUD-037: refreshSession preserves session on network blip & 5xx/429, clears only on 401/403 or missing token', () => {
    it('does NOT clear accessToken or call onSessionExpired on network TypeError', async () => {
      const expiredSpy = vi.fn()
      setOnSessionExpired(expiredSpy)
      setAccessToken('still-valid-token')

      globalThis.fetch = vi.fn(async () => {
        throw new TypeError('Failed to fetch')
      }) as typeof fetch

      const res = await refreshSession()
      expect(res).toBeNull()
      expect(getAccessToken()).toBe('still-valid-token')
      expect(expiredSpy).not.toHaveBeenCalled()
    })

    it.each([500, 502, 503, 504, 429])(
      'does NOT clear accessToken or call onSessionExpired on HTTP %i',
      async (status) => {
        const expiredSpy = vi.fn()
        setOnSessionExpired(expiredSpy)
        setAccessToken('still-valid-token')

        globalThis.fetch = vi.fn(async () => jsonResp({ detail: 'Transient error' }, status)) as typeof fetch

        const res = await refreshSession()
        expect(res).toBeNull()
        expect(getAccessToken()).toBe('still-valid-token')
        expect(expiredSpy).not.toHaveBeenCalled()
      }
    )

    it.each([401, 403])(
      'clears accessToken and calls onSessionExpired on explicit auth denial HTTP %i',
      async (status) => {
        const expiredSpy = vi.fn()
        setOnSessionExpired(expiredSpy)
        setAccessToken('expired-token')

        globalThis.fetch = vi.fn(async () => jsonResp({ detail: 'Unauthorized' }, status)) as typeof fetch

        const res = await refreshSession()
        expect(res).toBeNull()
        expect(getAccessToken()).toBe('')
        expect(expiredSpy).toHaveBeenCalledTimes(1)
      }
    )

    it('clears accessToken and calls onSessionExpired on 200 payload missing access_token', async () => {
      const expiredSpy = vi.fn()
      setOnSessionExpired(expiredSpy)
      setAccessToken('old-token')

      globalThis.fetch = vi.fn(async () => jsonResp({ ok: true }, 200)) as typeof fetch

      const res = await refreshSession()
      expect(res).toBeNull()
      expect(getAccessToken()).toBe('')
      expect(expiredSpy).toHaveBeenCalledTimes(1)
    })
  })
})
