import React from 'react'
import { QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiRequest, resetApiClientState } from '@/shared/api/httpClient'
import { DESKTOP_QUERY_KEYS } from '@/api/queries/desktop'
import { createQueryClient } from '@/shared/api/queryClient'
import { QuotaPlanModal } from '@/apps/customer/shell/modals'
import { VideoPreviewModal } from '@/apps/customer/shell/VideoPreviewModal'
import { AdminAuthProvider } from '@/apps/admin/AdminAuthProvider'
import { AdminShell } from '@/apps/admin/AdminShell'
import { setAdminAccessToken } from '@/apps/admin/api/adminHttpClient'
import type { AdminProfile } from '@/apps/admin/api/adminQueries'
import { MatchingSearchModal } from '@/apps/customer/features/matching/SearchModal'
import { AuthProvider, useStudio } from '@/apps/customer/shell/CustomerProviders'
import type { AuthUser, QuotaStatus } from '@/shared/types'

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const ADMIN_USER: AuthUser = {
  id: '88888888-8888-4888-8888-888888888888',
  email: 'customer-w8@svs.local',
  name: 'Customer Wave 8',
  email_verified: true,
  is_suspended: false,
  plan_code: 'vip3',
  plan_expires_at: null,
  created_at: '2026-12-01T00:00:00Z',
}

const PORTAL_ADMIN: AdminProfile = {
  id: '99999999-9999-4999-8999-999999999999',
  email: 'admin-w8@svs.local',
  full_name: 'Admin Wave 8',
  role: 'super_admin',
  is_active: true,
  last_login_at: null,
  created_at: '2026-12-01T00:00:00Z',
}

const W8_QUOTA: QuotaStatus = {
  plan_code: 'vip1',
  effective_plan_code: 'vip1',
  plan_display_name: 'VIP 1',
  plan_expired: false,
  plan_expires_at: '2027-06-01T00:00:00Z',
  max_shopee_accounts: 2,
  shopee_accounts_used: 1,
  daily_publish_per_account: 5,
  max_tiktok_channels: 10,
  tiktok_channels_used: 2,
  max_desktop_devices: 2,
  desktop_devices_used: 1,
  tiktok_requests_used: 95,
  shopee_requests_used: 12,
  shopee_signs_used: 6,
  total_api_units_used: 12,
  daily_api_units_limit: 200,
  publish_total_used: 1,
  reset_at: '2026-12-04T00:00:00+07:00',
}

function PreviewTriggerHarness({
  localAssetId,
}: {
  localAssetId?: string
}) {
  const { openVideoPreview } = useStudio()
  return (
    <>
      <button
        type="button"
        data-testid="open-preview-btn"
        onClick={() =>
          openVideoPreview({
            videoId: '7412345678901234567',
            handle: 'shopreview_vn',
            caption: 'Video review sản phẩm siêu hot',
            thumbnailUrl: 'https://p16.tiktokcdn.com/cover.jpg',
            durationSeconds: 32,
            localAssetId,
          })
        }
      >
        Mở xem trước
      </button>
      <VideoPreviewModal />
    </>
  )
}

function QuotaModalHarness() {
  const { openQuotaModal } = useStudio()
  return (
    <>
      <button type="button" data-testid="open-quota-btn" onClick={openQuotaModal}>
        Mở hạn mức
      </button>
      <QuotaPlanModal />
    </>
  )
}

describe('Wave 8 Frontend — Security Anti-Replay, TikTok Embed Preview, Shopee Quota & Admin Plans', () => {
  const originalFetch = globalThis.fetch

  beforeEach(() => {
    resetApiClientState()
  })

  afterEach(() => {
    globalThis.fetch = originalFetch
    cleanup()
    vi.restoreAllMocks()
  })

  it('TC-W8.5 FE: attaches X-Request-Id & X-Request-Timestamp on write methods and omits on GET', async () => {
    const seenHeaders: Array<{ method: string; reqId: string | null; reqTs: string | null }> = []
    globalThis.fetch = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      const h = new Headers(init?.headers)
      seenHeaders.push({
        method: String(init?.method || 'GET').toUpperCase(),
        reqId: h.get('X-Request-Id'),
        reqTs: h.get('X-Request-Timestamp'),
      })
      return jsonResp({ ok: true })
    }) as typeof fetch

    await apiRequest('/channels')
    await apiRequest('/channels', { method: 'POST', body: { handle: 'shop1' } })
    await apiRequest('/channels/1', { method: 'PATCH', body: { notes: 'ok' } })
    await apiRequest('/channels/1', { method: 'DELETE' })

    expect(seenHeaders[0]).toEqual({ method: 'GET', reqId: null, reqTs: null })
    for (const writeCall of seenHeaders.slice(1)) {
      expect(writeCall.reqId).toBeTruthy()
      expect(writeCall.reqTs).toMatch(/^\d{10,}$/)
    }
    expect(seenHeaders[1].reqId).not.toBe(seenHeaders[2].reqId)
    expect(seenHeaders[2].reqId).not.toBe(seenHeaders[3].reqId)
  })

  it('TC-W8.1 FE: VideoPreviewModal renders official TikTok iframe for REMOTE video & local <video> for downloaded video', async () => {
    const qc = createQueryClient()

    // Case 1: REMOTE video (no localAssetId) -> official TikTok iframe + Mở trên TikTok link
    const { unmount } = render(
      <QueryClientProvider client={qc}>
        <AuthProvider initialUser={ADMIN_USER} initialQuota={W8_QUOTA} skipBootstrap>
          <PreviewTriggerHarness />
        </AuthProvider>
      </QueryClientProvider>
    )

    fireEvent.click(screen.getByTestId('open-preview-btn'))
    const iframe = await screen.findByTestId('tiktok-embed-iframe')
    expect(iframe.tagName).toBe('IFRAME')
    expect(iframe.getAttribute('src')).toBe('https://www.tiktok.com/player/v1/7412345678901234567')
    const originLink = screen.getByTestId('open-tiktok-origin-btn')
    expect(originLink.getAttribute('href')).toBe(
      'https://www.tiktok.com/@shopreview_vn/video/7412345678901234567'
    )
    expect(screen.queryByTestId('preview-local-video')).toBeNull()
    unmount()

    // Case 2: Downloaded video with online PC preview token -> local <video> stream from ShopeeVideo.exe
    const qc2 = createQueryClient()
    qc2.setQueryData(DESKTOP_QUERY_KEYS.devices, {
      items: [
        {
          machine_id: 'pc-1',
          hostname: 'MY-PC',
          online: true,
          preview_token: 'tok-local-123',
          preview_addr: 'http://127.0.0.1:17890',
        },
      ],
      max_desktop_devices: 2,
    })

    render(
      <QueryClientProvider client={qc2}>
        <AuthProvider initialUser={ADMIN_USER} initialQuota={W8_QUOTA} skipBootstrap>
          <PreviewTriggerHarness localAssetId="src_7412345678901234567" />
        </AuthProvider>
      </QueryClientProvider>
    )

    fireEvent.click(screen.getByTestId('open-preview-btn'))
    const vidEl = await screen.findByTestId('preview-local-video')
    expect(vidEl.tagName).toBe('VIDEO')
    expect(vidEl.getAttribute('src')).toContain('/media/src_7412345678901234567')
    expect(vidEl.getAttribute('src')).toContain('token=tok-local-123')
    expect(screen.queryByTestId('tiktok-embed-iframe')).toBeNull()
  })

  it('TC-W8.2 FE: MatchingSearchModal sends workflow-bound tiktok_product_id without raw image_url/image_b64', async () => {
    const calls: Array<{ url: string; body: Record<string, unknown> }> = []
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {}
      calls.push({ url, body })
      if (url.includes('/matching/detect-boxes')) {
        return jsonResp({
          image_url: 'https://p16.tiktokcdn.com/prod-1.jpg',
          img_w: 800,
          img_h: 800,
          cached: false,
          boxes: [{ index: 0, left: 0.1, top: 0.1, width: 0.5, height: 0.5, x: 80, y: 80, w: 400, h: 400, score: 0.9, label: 'product' }],
        })
      }
      if (url.includes('/matching/search')) {
        return jsonResp({ product_id: 'tt-prod-88', mode: 'image', cached: false, requests_made: 1, candidates: [] })
      }
      return jsonResp({ ok: true })
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider initialUser={ADMIN_USER} initialQuota={W8_QUOTA} skipBootstrap>
          <MatchingSearchModal
            row={{
              id: 'tp-uuid-1',
              product_id: 'tt-prod-88',
              title: 'Áo khoác gió unisex',
              anchor_keyword: 'áo khoác gió',
              category_path: '',
              cover_url: 'https://p16.tiktokcdn.com/prod-1.jpg',
              images: ['https://p16.tiktokcdn.com/prod-1.jpg'],
              selected_image_index: 0,
              crop_box: null,
              auto_match_status: 'PENDING',
              video_count: 1,
              confirmed_count: 0,
              matches: [],
              updated_at: '2026-12-03T00:00:00Z',
            }}
            onClose={() => undefined}
          />
        </AuthProvider>
      </QueryClientProvider>
    )

    await waitFor(() => {
      expect(calls.some((c) => c.url.includes('/matching/detect-boxes'))).toBe(true)
    })
    const detectCall = calls.find((c) => c.url.includes('/matching/detect-boxes'))!
    expect(detectCall.body.tiktok_product_id).toBe('tt-prod-88')
    expect('image_url' in detectCall.body).toBe(false)

    fireEvent.click(screen.getByRole('button', { name: /Tìm trên Shopee/i }))
    await waitFor(() => {
      expect(calls.some((c) => c.url.includes('/matching/search'))).toBe(true)
    })
    const searchCall = calls.find((c) => c.url.includes('/matching/search'))!
    expect(searchCall.body.tiktok_product_id).toBe('tt-prod-88')
    expect('image_url' in searchCall.body).toBe(false)
    expect('image_b64' in searchCall.body).toBe(false)
  })

  it('TC-W8.3 FE: QuotaPlanModal displays "Lượt gọi Shopee / ngày" and unlimited TikTok caption', async () => {
    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider initialUser={ADMIN_USER} initialQuota={W8_QUOTA} skipBootstrap>
          <QuotaModalHarness />
        </AuthProvider>
      </QueryClientProvider>
    )

    fireEvent.click(screen.getByTestId('open-quota-btn'))
    const modal = await screen.findByTestId('quota-modal')
    expect(within(modal).getByText('Lượt gọi Shopee hôm nay')).toBeInTheDocument()
    expect(within(modal).getByText('Số bài đăng tối đa')).toBeInTheDocument()
    expect(within(modal).getByText('Lượt quét TikTok hôm nay')).toBeInTheDocument()
    expect(within(modal).getByTestId('quota-total-value')).toHaveTextContent('12 / 200')
    expect(within(modal).getByTestId('quota-tiktok-value')).toHaveTextContent('95')
  })

  it('TC-W8.9 & TC-W8.10 FE: AdminShell creates new plan, displays abuse warnings, and saves custom_limits', async () => {
    const calls: Array<{ method: string; url: string; body?: unknown }> = []
    setAdminAccessToken('w8-admin-jwt')
    let plansState = [
      {
        code: 'free',
        display_name: 'Dùng thử',
        max_shopee_accounts: 1,
        daily_publish_per_account: 2,
        daily_api_units_limit: 30,
        max_tiktok_channels: 3,
        max_desktop_devices: 1,
        price_vnd_monthly: 0,
        is_active: true,
        duration_days: 30,
        users_count: 0,
        created_at: '2026-12-01T00:00:00Z',
      },
      {
        code: 'vip1',
        display_name: 'VIP 1',
        max_shopee_accounts: 2,
        daily_publish_per_account: 5,
        daily_api_units_limit: 200,
        max_tiktok_channels: 10,
        max_desktop_devices: 2,
        price_vnd_monthly: 199000,
        is_active: true,
        duration_days: 30,
        users_count: 1,
        created_at: '2026-12-01T00:00:00Z',
      },
    ]

    const userId = '11111111-1111-4111-8111-111111111111'
    let userCustomLimits: Record<string, number> = { daily_api_units_limit: 500 }

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = String(init?.method || 'GET').toUpperCase()
      const body = init?.body ? JSON.parse(String(init.body)) : undefined
      calls.push({ method, url, body })

      if (url === '/api/v3/admin/system/health' && method === 'GET') {
        return jsonResp({
          status: 'ok',
          postgres_ok: true,
          redis_queue_ok: true,
          redis_cache_ok: true,
          signer_pool_ok: true,
          active_admins: 1,
          total_customers: 1,
          online_desktops: 0,
        })
      }

      if (url.startsWith('/api/v3/admin/users') && method === 'GET') {
        return jsonResp({
          items: [
            {
              id: userId,
              email: 'khach-vip@svs.local',
              name: 'Khách VIP',
              email_verified: true,
              plan_code: 'vip1',
              plan_display_name: 'VIP 1',
              plan_expires_at: null,
              is_suspended: false,
              suspended_reason: '',
              created_at: '2026-12-01T00:00:00Z',
              shopee_accounts_count: 2,
              tiktok_requests_used: 40,
              shopee_requests_used: 120,
              shopee_signs_used: 30,
              publish_total_used: 0,
              daily_api_units_limit: userCustomLimits.daily_api_units_limit ?? 200,
              custom_limits: userCustomLimits,
              abuse_flags: ['Tìm kiếm Shopee cao (65 lượt) nhưng 0 bài đăng trong 7 ngày'],
            },
          ],
          total: 1,
          limit: 50,
          offset: 0,
          usage_date: '2026-12-03',
        })
      }

      if (url === '/api/v3/admin/plans' && method === 'GET') {
        return jsonResp({ items: plansState })
      }

      if (url === '/api/v3/admin/plans' && method === 'POST') {
        const created = {
          ...body,
          users_count: 0,
          is_active: true,
          created_at: '2026-12-03T00:00:00Z',
        }
        plansState = [...plansState, created]
        return jsonResp(created, 201)
      }

      if (url === `/api/v3/admin/users/${userId}/plan` && method === 'PATCH') {
        if (body?.clear_custom_limits) {
          userCustomLimits = {}
        } else if (body?.custom_limits) {
          const next = { ...userCustomLimits }
          for (const [k, v] of Object.entries(body.custom_limits as Record<string, number | null>)) {
            if (v === null) {
              delete next[k]
            } else {
              next[k] = v
            }
          }
          userCustomLimits = next
        }
        return jsonResp({
          user: { ...ADMIN_USER, id: userId, email: 'khach-vip@svs.local', plan_code: body?.plan_code || 'vip1' },
          sessions_revoked: 0,
          ws_disconnected: false,
        })
      }

      return jsonResp({ ok: true, items: [], total: 0 })
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AdminAuthProvider initialAdmin={PORTAL_ADMIN} initialRoute="users" skipBootstrap>
          <AdminShell />
        </AdminAuthProvider>
      </QueryClientProvider>
    )

    // 1. User table shows BOTH "Giới hạn riêng" & "Bất thường" badges with full tooltip
    await screen.findByText('khach-vip@svs.local')
    expect(screen.getByTestId(`admin-user-custom-badge-${userId}`)).toHaveTextContent('Giới hạn riêng')
    const abuseBadge = screen.getByTestId(`admin-user-abuse-badge-${userId}`)
    expect(abuseBadge).toHaveTextContent('Bất thường')
    expect(abuseBadge.getAttribute('title')).toContain('65 lượt')

    // 2. Switch to Plans -> create new plan -> verify 2 sections & ALL 3 Fair-Use fields submitted!
    fireEvent.click(screen.getByTestId('admin-nav-plans'))
    fireEvent.click(await screen.findByTestId('admin-create-plan-btn'))
    const planModal = await screen.findByTestId('admin-plan-modal')
    expect(within(planModal).getByText('Thông số gói')).toBeInTheDocument()
    expect(within(planModal).getByText('Giới hạn quét TikTok')).toBeInTheDocument()

    fireEvent.change(within(planModal).getByTestId('admin-plan-code'), { target: { value: 'agency_pro' } })
    fireEvent.change(within(planModal).getByTestId('admin-plan-display-name'), { target: { value: 'Agency Pro' } })
    fireEvent.change(within(planModal).getByTestId('admin-plan-max-new-channels'), { target: { value: '80' } })
    fireEvent.change(within(planModal).getByTestId('admin-plan-crawl-cooldown'), { target: { value: '30' } })
    fireEvent.change(within(planModal).getByTestId('admin-plan-crawls-per-hour'), { target: { value: '120' } })
    fireEvent.click(within(planModal).getByTestId('admin-plan-save'))

    await waitFor(() => {
      expect(calls.some((c) => c.method === 'POST' && c.url === '/api/v3/admin/plans')).toBe(true)
    })
    const createCall = calls.find((c) => c.method === 'POST' && c.url === '/api/v3/admin/plans')!
    expect(createCall.body).toMatchObject({
      code: 'agency_pro',
      display_name: 'Agency Pro',
      max_new_channels_per_day: 80,
      tiktok_crawl_cooldown_sec: 30,
      tiktok_crawls_per_hour: 120,
    })

    // 3. Switch back to Users -> dynamic dropdown includes "Agency Pro" -> update max_accounts + cooldown=0 + clear single daily_api
    fireEvent.click(screen.getByTestId('admin-nav-users'))
    fireEvent.click(await screen.findByTestId(`admin-edit-user-${userId}`))
    const userModal = await screen.findByTestId('admin-user-modal')
    expect(within(userModal).getByTestId('admin-user-plan-select')).toHaveTextContent('Agency Pro')
    expect(within(userModal).getByTestId('admin-user-custom-limits-panel')).toBeInTheDocument()

    fireEvent.change(within(userModal).getByTestId('admin-user-custom-max-accounts'), { target: { value: '12' } })
    fireEvent.change(within(userModal).getByTestId('admin-user-custom-cooldown'), { target: { value: '0' } })
    fireEvent.change(within(userModal).getByTestId('admin-user-custom-daily-api'), { target: { value: '' } })
    fireEvent.click(within(userModal).getByTestId('admin-edit-user-save'))

    await waitFor(() => {
      expect(calls.some((c) => c.method === 'PATCH' && c.url === `/api/v3/admin/users/${userId}/plan`)).toBe(true)
    })
    const patchCall = calls.find((c) => c.method === 'PATCH' && c.url === `/api/v3/admin/users/${userId}/plan`)!
    expect((patchCall.body as Record<string, unknown>).custom_limits).toEqual({
      max_shopee_accounts: 12,
      daily_api_units_limit: null,
      tiktok_crawl_cooldown_sec: 0,
    })
    setAdminAccessToken('')
  })
})
