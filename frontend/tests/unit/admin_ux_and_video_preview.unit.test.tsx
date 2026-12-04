import React from 'react'
import { QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AdminAuthProvider } from '@/apps/admin/AdminAuthProvider'
import { AdminShell } from '@/apps/admin/AdminShell'
import { resetAdminApiClientState, setAdminAccessToken } from '@/apps/admin/api/adminHttpClient'
import { TimelineTab } from '@/apps/customer/features/accounts/drawer/TimelineTab'
import { createQueryClient } from '@/shared/api/queryClient'
import { ShopeeVideoPreviewModal, DateRangePicker, type ShopeeChannelVideoPreview } from '@/shared/ui'

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const SUPER_ADMIN = {
  id: 'adm-ux-1',
  email: 'super@svs.local',
  full_name: 'Super Admin',
  role: 'super_admin' as const,
  is_active: true,
  last_login_at: '2026-12-05T00:00:00Z',
  created_at: '2026-12-01T00:00:00Z',
}

describe('Admin UX Redesign, Shopee Account 5-Tab Detail & Video Preview', () => {
  const originalFetch = globalThis.fetch

  beforeEach(() => {
    resetAdminApiClientState()
    window.localStorage.clear()
    window.history.replaceState({}, '', '/admin/users')
  })

  afterEach(() => {
    globalThis.fetch = originalFetch
    cleanup()
    vi.restoreAllMocks()
  })

  it('opens video preview modal from Customer TimelineTab with native player and external link', async () => {
    function Harness() {
      const [preview, setPreview] = React.useState<ShopeeChannelVideoPreview | null>(null)
      return (
        <>
          <TimelineTab
            videoItems={[
              {
                post_id: 'post-watch-1',
                video_id: 'vn-watch-01',
                caption: 'Video review máy hút bụi',
                cover_url: 'https://cf.shopee.vn/file/cover.jpg',
                video_url: 'https://down-aka-vn.vod.susercontent.com/api/v4/demo/watch.mp4',
                published_post_url: '',
                views: 1500,
                likes: 88,
                comments: 9,
                shares: 4,
                products_count: 2,
                create_time: 1764800000,
              },
            ]}
            currentVideoPageNum={1}
            canPrevPage={false}
            hasMoreVideos={false}
            loading={false}
            fetching={false}
            bulkDeleting={false}
            selectedPostIds={[]}
            allOnPageSelected={false}
            onToggleSelectAll={() => {}}
            onToggleSelectVideo={() => {}}
            onClearSelection={() => {}}
            onRefreshVideos={() => {}}
            onPreviewVideo={setPreview}
            onRequestDeleteSingle={() => {}}
            onRequestBulkDelete={() => {}}
            onPrevPage={() => {}}
            onNextPage={() => {}}
          />
          <ShopeeVideoPreviewModal
            video={preview}
            open={Boolean(preview)}
            onOpenChange={(open) => !open && setPreview(null)}
          />
        </>
      )
    }

    render(<Harness />)
    expect(screen.queryByTestId('preview-video-post-watch-1')).toBeNull()
    fireEvent.click(screen.getByTestId('drawer-video-row-post-watch-1'))

    const modal = await screen.findByTestId('shopee-video-preview-modal')
    expect(within(modal).getByTestId('shopee-video-preview-player')).toHaveAttribute(
      'src',
      'https://down-aka-vn.vod.susercontent.com/api/v4/demo/watch.mp4'
    )
    expect(within(modal).getByTestId('shopee-video-preview-open-external')).toHaveAttribute(
      'href',
      'https://down-aka-vn.vod.susercontent.com/api/v4/demo/watch.mp4'
    )
  })

  it('supports Admin row-click UX, Workspace usage overview, filtered jump to Shopee Accounts, and 5-tab Account Detail with video preview', async () => {
    setAdminAccessToken('adm-jwt-ux')
    const requestedUrls: string[] = []

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      requestedUrls.push(url)

      if (url === '/api/v3/admin/system/health') {
        return jsonResp({
          status: 'ok',
          postgres_ok: true,
          redis_queue_ok: true,
          redis_cache_ok: true,
          signer_pool_ok: true,
          active_admins: 1,
          total_customers: 2,
          online_desktops: 1,
          checked_at: '2026-12-05T00:00:00Z',
        })
      }
      if (url.startsWith('/api/v3/admin/users?')) {
        return jsonResp({
          items: [
            {
              id: 'u-lime',
              email: 'limepleasant@fldubai.com',
              name: 'Lime Pleasant',
              email_verified: true,
              plan_code: 'vip1',
              plan_display_name: 'VIP 1',
              plan_expires_at: null,
              is_suspended: false,
              suspended_reason: '',
              created_at: '2026-12-01T00:00:00Z',
              shopee_accounts_count: 1,
              tiktok_requests_used: 4,
              shopee_requests_used: 12,
              shopee_signs_used: 3,
              publish_total_used: 2,
              daily_api_units_limit: 500,
              custom_limits: {},
              abuse_flags: [],
            },
          ],
          total: 1,
          limit: 25,
          offset: 0,
          usage_date: '2026-12-05',
        })
      }
      if (url === '/api/v3/admin/users/u-lime/workspace') {
        return jsonResp({
          user: {
            id: 'u-lime',
            email: 'limepleasant@fldubai.com',
            name: 'Lime Pleasant',
            email_verified: true,
            plan_code: 'vip1',
            plan_display_name: 'VIP 1',
            plan_expires_at: null,
            custom_limits: {},
            is_suspended: false,
            suspended_reason: '',
            created_at: '2026-12-01T00:00:00Z',
          },
          summary: {
            orders_30d: 18,
            clicks_30d: 320,
            gmv_30d: 9_200_000,
            est_commission_30d: 640_000,
            net_commission_30d: 510_000,
            shopee_accounts_count: 1,
            tiktok_channels_count: 1,
            total_videos_count: 42,
          },
          usage: {
            usage_date: '2026-12-05',
            tiktok_requests_used: 4,
            shopee_requests_used: 12,
            shopee_signs_used: 3,
            publish_total_used: 2,
            daily_api_units_limit: 500,
            max_shopee_accounts: 10,
            max_tiktok_channels: 20,
            max_desktop_devices: 3,
            daily_publish_per_account: 50,
            max_new_channels_per_day: 5,
            tiktok_crawls_per_hour: 15,
          },
          shopee_accounts: [
            {
              id: 'acc-lime-1',
              name: 'Shop Lime Main',
              username: 'limemain',
              nickname: 'Lime',
              spc_u: '6638062355',
              shop_id: '112233',
              affiliate_id: '998877',
              cookie_status: 'LIVE',
              can_post_video: true,
              can_attach_cart: true,
              can_live: false,
              affiliate_frozen_reason: '',
              payment_status: 'APPROVED',
              tax_status: 'APPROVED',
              egress_mode: 'pc_tunnel',
              device_model: 'SM-S908U1',
              daily_quota: 50,
              published_today: 2,
              orders_30d: 18,
              clicks_30d: 320,
              gmv_30d: 9_200_000,
              est_commission_30d: 640_000,
              net_commission_30d: 510_000,
              channel_video_count: 1,
              channel_total_views: 8900,
              channel_total_likes: 340,
              unread_notifications: 1,
              last_synced_at: '2026-12-05T00:00:00Z',
              recent_videos: [],
            },
          ],
          tiktok_channels: [],
          desktop_devices: [],
        })
      }
      if (url.startsWith('/api/v3/admin/shopee-accounts')) {
        return jsonResp({
          items: [
            {
              id: 'acc-lime-1',
              owner_user_id: 'u-lime',
              owner_email: 'limepleasant@fldubai.com',
              owner_name: 'Lime Pleasant',
              owner_plan_code: 'vip1',
              name: 'Shop Lime Main',
              username: 'limemain',
              nickname: 'Lime',
              spc_u: '6638062355',
              shop_id: '112233',
              affiliate_id: '998877',
              cookie_status: 'LIVE',
              can_post_video: true,
              can_attach_cart: true,
              can_live: false,
              egress_mode: 'pc_tunnel',
              device_model: 'SM-S908U1',
              channel_video_count: 1,
              channel_total_views: 8900,
              channel_total_likes: 340,
              orders_30d: 18,
              clicks_30d: 320,
              gmv_30d: 9_200_000,
              est_commission_30d: 640_000,
              net_commission_30d: 510_000,
              last_synced_at: '2026-12-05T00:00:00Z',
              updated_at: '2026-12-05T00:00:00Z',
            },
          ],
          total: 1,
          limit: 25,
          offset: 0,
        })
      }
      if (url === '/api/v3/admin/users/u-lime/shopee-accounts/acc-lime-1') {
        return jsonResp({
          owner: {
            id: 'u-lime',
            email: 'limepleasant@fldubai.com',
            name: 'Lime Pleasant',
            email_verified: true,
            plan_code: 'vip1',
            plan_display_name: 'VIP 1',
            plan_expires_at: null,
            custom_limits: {},
            is_suspended: false,
            suspended_reason: '',
            created_at: '2026-12-01T00:00:00Z',
          },
          account: {
            id: 'acc-lime-1',
            name: 'Shop Lime Main',
            username: 'limemain',
            nickname: 'Lime',
            avatar_url: '',
            spc_u: '6638062355',
            shop_id: '112233',
            affiliate_id: '998877',
            email_masked: 'li***@fldubai.com',
            phone_masked: '09***99',
            notes: '',
            enabled: true,
            cookie_status: 'LIVE',
            cookie_error: '',
            cookie_keys: ['SPC_U', 'SPC_ST'],
            has_spc_st: true,
            egress_mode: 'pc_tunnel',
            proxy_status: 'DIRECT',
            proxy_ip: '14.161.10.99',
            proxy_isp: 'FPT',
            proxy_country: 'VN',
            device_profile_name: 'pw_s22u_5051cf12',
            device_model: 'SM-S908U1',
            device_android_id: '2a0da8368ae19246361dfc5c05d7fab5',
            can_post_video: true,
            can_attach_cart: true,
            can_live: false,
            affiliate_frozen_reason: '',
            payment_status: 'APPROVED',
            tax_status: 'APPROVED',
            tax_code_tin: '0987654321',
            bank_account_name: 'LIME PLEASANT',
            mcn_status: 'none',
            mcn_name: '',
            mcn_fee_rate: 0,
            mcn_end_at: '',
            mcn_pending: [],
            daily_quota: 50,
            published_today: 2,
            perf_range: '30d',
            no_cart_policy: 'inherit',
            orders_30d: 18,
            clicks_30d: 320,
            gmv_30d: 9_200_000,
            est_commission_30d: 640_000,
            net_commission_30d: 510_000,
            channel_video_count: 1,
            channel_total_views: 8900,
            channel_total_likes: 340,
            unread_notifications: 1,
            videos: [
              {
                post_id: 'post-admin-1',
                video_id: 'vn-admin-01',
                caption: 'Áo khoác gió 2 mặt Lime',
                cover_url: '',
                video_url: 'https://down-aka-vn.vod.susercontent.com/api/v4/demo/lime.mp4',
                products_count: 1,
                views: 8900,
                likes: 340,
                comments: 12,
                shares: 5,
                create_time: 1764800000,
                posted_at: '2026-12-05T00:00:00Z',
              },
            ],
            notifications: [
              {
                action_id: 'n-lime-1',
                title: 'Thông báo hoa hồng',
                content: 'Hoa hồng tháng 12 đã cập nhật.',
                createtime: 1764800000,
                is_unread: true,
              },
            ],
          },
        })
      }
      if (url === '/api/v3/admin/plans') {
        return jsonResp({
          items: [
            {
              code: 'free',
              display_name: 'Free',
              max_shopee_accounts: 2,
              daily_publish_per_account: 5,
              daily_api_units_limit: 200,
              max_tiktok_channels: 5,
              max_desktop_devices: 1,
              price_vnd_monthly: 0,
              is_active: true,
              duration_days: null,
              users_count: 1,
              fair_use_json: {},
              created_at: '2026-12-01T00:00:00Z',
            },
          ],
        })
      }
      return jsonResp({ items: [], total: 0 })
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AdminAuthProvider initialAdmin={SUPER_ADMIN} initialRoute="users" skipBootstrap>
          <AdminShell />
        </AdminAuthProvider>
      </QueryClientProvider>
    )

    // 1. UsersPage: NO "Workspace" button and NO "Làm mới" button; clicking row opens Workspace Drawer directly
    await screen.findByText('limepleasant@fldubai.com')
    expect(screen.queryByRole('button', { name: /Workspace/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /Làm mới/i })).toBeNull()
    expect(screen.getByTestId('admin-edit-user-u-lime')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('admin-inspect-workspace-u-lime'))
    const ws = await screen.findByTestId('admin-workspace-drawer')
    expect(await within(ws).findByTestId('admin-workspace-usage-section')).toHaveTextContent('12 / 500')

    // 2. Click "Xem tài khoản Shopee" -> navigates to shopee-accounts filtered strictly by user_id=u-lime
    fireEvent.click(screen.getByTestId('admin-workspace-view-shopee-accounts'))
    expect(await screen.findByTestId('admin-shopee-accounts-user-filter-chip')).toHaveTextContent(
      'limepleasant@fldubai.com'
    )
    await waitFor(() => {
      expect(
        requestedUrls.some((u) => u.includes('/api/v3/admin/shopee-accounts') && u.includes('user_id=u-lime'))
      ).toBe(true)
    })

    // 3. GlobalShopeeAccountsPage: NO row button; clicking row opens 5-tab AdminShopeeAccountDrawer
    const shopRow = await screen.findByTestId('admin-shopee-account-row-acc-lime-1')
    expect(within(shopRow).queryByRole('button')).toBeNull()
    fireEvent.click(shopRow)

    const drawer = await screen.findByTestId('admin-shopee-account-drawer')
    expect(await within(drawer).findByTestId('admin-account-panel-performance')).toHaveTextContent('18 đơn')

    // Videos tab + Watch preview modal
    fireEvent.click(within(drawer).getByTestId('admin-account-tab-videos'))
    fireEvent.click(await within(drawer).findByTestId('admin-account-video-row-post-admin-1'))
    const modal = await screen.findByTestId('shopee-video-preview-modal')
    expect(within(modal).getByTestId('shopee-video-preview-player')).toHaveAttribute(
      'src',
      'https://down-aka-vn.vod.susercontent.com/api/v4/demo/lime.mp4'
    )
    fireEvent.keyDown(window, { key: 'Escape' })

    // Finance, Overview, Notifications tabs
    fireEvent.click(within(drawer).getByTestId('admin-account-tab-finance'))
    expect(within(drawer).getByTestId('admin-account-panel-finance')).toHaveTextContent('0987654321')

    fireEvent.click(within(drawer).getByTestId('admin-account-tab-overview'))
    expect(within(drawer).getByTestId('admin-account-panel-overview')).toHaveTextContent('pw_s22u_5051cf12')

    fireEvent.click(within(drawer).getByTestId('admin-account-tab-notifications'))
    expect(within(drawer).getByTestId('admin-account-panel-notifications')).toHaveTextContent('Thông báo hoa hồng')
  })

  it('renders single DateRangePicker input, dual-month popover, blocks future dates, and formats range with ~', async () => {
    function PickerHarness() {
      const [from, setFrom] = React.useState('2026-12-03')
      const [to, setTo] = React.useState('2026-12-03')
      return (
        <DateRangePicker
          startDate={from}
          endDate={to}
          maxDate="2026-12-05"
          testId="test-range-picker"
          onChange={(f, t) => {
            setFrom(f)
            setTo(t)
          }}
        />
      )
    }

    render(<PickerHarness />)

    // Single day display (Image 1)
    const trigger = screen.getByTestId('test-range-picker')
    expect(trigger).toHaveTextContent('03-12-2026')
    expect(trigger.textContent).not.toContain('~')

    // Click opens dual-month popover (Image 2) with future dates disabled
    fireEvent.click(trigger)
    const pop = await screen.findByTestId('date-range-popover')
    expect(within(pop).getByText('Thg 11 2026')).toBeInTheDocument()
    expect(within(pop).getByText('Thg 12 2026')).toBeInTheDocument()
    expect(within(pop).getByTestId('date-cell-2026-12-06')).toBeDisabled()
    expect(within(pop).getByTestId('date-cell-2026-12-10')).toBeDisabled()

    // Select range 01-12-2026 -> 03-12-2026 -> formats as Image 3
    fireEvent.click(within(pop).getByTestId('date-cell-2026-12-01'))
    fireEvent.click(within(pop).getByTestId('date-cell-2026-12-03'))
    expect(screen.queryByTestId('date-range-popover')).toBeNull()
    expect(trigger).toHaveTextContent('01-12-2026~03-12-2026')
  })
})
