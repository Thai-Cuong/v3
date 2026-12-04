import React from 'react'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { resetApiClientState, setAccessToken } from '@/shared/api/httpClient'
import { createQueryClient } from '@/shared/api/queryClient'
import DashboardPage from '@/apps/customer/features/dashboard/DashboardPage'
import LogsPage from '@/apps/customer/features/logs/LogsPage'
import PublishingPage from '@/apps/customer/features/publishing/PublishingPage'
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
  id: '44444444-4444-4444-8444-444444444444',
  email: 'operator@svs.local',
  name: 'Nguyễn Văn Vận Hành',
  email_verified: true,
  is_suspended: false,
  plan_code: 'vip1',
  plan_expires_at: '2027-01-01T00:00:00Z',
  created_at: '2026-12-01T00:00:00Z',
}

const TEST_QUOTA: QuotaStatus = {
  plan_code: 'vip1',
  effective_plan_code: 'vip1',
  plan_display_name: 'VIP 1',
  plan_expired: false,
  plan_expires_at: '2027-01-01T00:00:00Z',
  max_shopee_accounts: 5,
  shopee_accounts_used: 1,
  daily_publish_per_account: 10,
  max_tiktok_channels: 15,
  tiktok_channels_used: 2,
  max_desktop_devices: 2,
  desktop_devices_used: 1,
  tiktok_requests_used: 10,
  shopee_requests_used: 25,
  shopee_signs_used: 4,
  total_api_units_used: 35,
  daily_api_units_limit: 300,
  publish_total_used: 2,
  reset_at: '2026-12-03T00:00:00+07:00',
}

function renderPage(ui: React.ReactElement, quota: QuotaStatus = TEST_QUOTA) {
  const qc = createQueryClient()
  return render(
    <QueryClientProvider client={qc}>
      <AuthProvider initialUser={TEST_USER} initialQuota={quota} skipBootstrap>
        {ui}
      </AuthProvider>
    </QueryClientProvider>
  )
}

describe('P4_T1 Wave 4 Frontend Unit Tests', () => {
  const originalFetch = globalThis.fetch

  beforeEach(() => {
    resetApiClientState()
    setAccessToken('test-jwt-token')
    window.history.replaceState(null, '', '/publishing')
  })

  afterEach(() => {
    globalThis.fetch = originalFetch
    cleanup()
    vi.restoreAllMocks()
  })

  it('PublishingPage: creates job with Idempotency-Key, runs dry-run, handles OUTCOME_UNKNOWN review, and previews/imports Sheets', async () => {
    let seenIdemKey = ''
    let seenOutcomeDecision = ''
    let seenSheetUrl = ''

    const overviewPayload = {
      jobs: [
        {
          id: 'job-1',
          idempotency_key: 'ik-1',
          account_id: 'acc-1',
          account_name: 'Shop Gia Dụng',
          campaign_id: null,
          video_id: '7399112233445566778',
          local_asset_id: 'asset-1',
          caption: 'Máy sấy tóc siêu êm #shopeevideo',
          products: [
            {
              item_id: '24567890123',
              shop_id: '987654321',
              title: 'Máy sấy tóc ion âm',
              custom_name: '',
              image_url: '',
              price_vnd: 250000,
              comm_rate: 8.5,
              shop_name: 'Gia Dụng Pro',
              offer_link: '',
              source_tab: 2,
              mcn_campaign_token: '',
            },
          ],
          status: 'SCHEDULED',
          checkpoint: 'QUEUED',
          attempt_count: 0,
          next_retry_at: null,
          target_date: '2026-12-02',
          scheduled_at: '2026-12-02T10:00:00+07:00',
          executed_at: null,
          published_post_id: '',
          published_post_url: '',
          response_code: null,
          error_code: '',
          error_message: '',
          created_at: '2026-12-02T01:00:00Z',
          updated_at: '2026-12-02T01:00:00Z',
          transitions: [],
        },
        {
          id: 'job-unk',
          idempotency_key: 'ik-2',
          account_id: 'acc-1',
          account_name: 'Shop Gia Dụng',
          campaign_id: null,
          video_id: '7399112233445566779',
          local_asset_id: 'asset-2',
          caption: 'Video chờ đối soát kết quả',
          products: [],
          status: 'OUTCOME_UNKNOWN',
          checkpoint: 'PUBLISH_SENT',
          attempt_count: 1,
          next_retry_at: null,
          target_date: '2026-12-02',
          scheduled_at: '2026-12-02T11:00:00+07:00',
          executed_at: null,
          published_post_id: '',
          published_post_url: '',
          response_code: null,
          error_code: '',
          error_message: 'Timeout sau khi gửi publish',
          created_at: '2026-12-02T01:00:00Z',
          updated_at: '2026-12-02T01:00:00Z',
          transitions: [],
        },
      ],
      campaigns: [
        {
          id: 'camp-1',
          name: 'Chiến dịch sáng',
          account_id: 'acc-1',
          account_name: 'Shop Gia Dụng',
          account_username: 'giadung',
          account_cookie_status: 'LIVE',
          channel_handles: ['reviewhay'],
          daily_quota: 5,
          start_time_hhmm: '08:00',
          end_time_hhmm: '22:00',
          jitter_minutes: 15,
          caption_template: '{product_title} {hashtags}',
          auto_attach_product: true,
          enabled: true,
          published_today: 1,
          scheduled_count: 2,
          created_at: '2026-12-01T00:00:00Z',
          updated_at: '2026-12-01T00:00:00Z',
        },
      ],
      accounts: [
        {
          id: 'acc-1',
          name: 'Shop Gia Dụng',
          spc_u: '123456',
          username: 'giadung',
          nickname: 'Gia Dụng',
          cookie_status: 'LIVE',
          enabled: true,
          can_post_video: true,
          can_attach_cart: true,
          no_cart_policy: 'block',
          daily_quota: 10,
          published_today: 1,
          scheduled_pending: 2,
        },
      ],
      channels: [{ id: 'ch-1', handle: 'reviewhay', display_name: 'Review Hay', nickname: '' }],
      ready_videos: [
        {
          id: 'rv-1',
          video_id: '7399112233445566778',
          channel_handle: 'reviewhay',
          description: 'Review máy sấy tóc',
          cover_url: '',
          duration_sec: 22,
          local_status: 'MIXED',
          asset_id: 'asset-1',
          latest_render_asset_id: 'render-1',
          mix_status: 'MIXED',
          matched_products: [],
        },
      ],
      daily_quota_by_account: [
        {
          account_id: 'acc-1',
          account_name: 'Shop Gia Dụng',
          target_date: '2026-12-02',
          published_count: 1,
          pending_count: 2,
          used_or_reserved: 3,
          effective_limit: 10,
          remaining: 7,
        },
      ],
    }

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()

      if (url.startsWith('/api/v3/publishing/overview')) {
        return jsonResp(overviewPayload)
      }
      if (url === '/api/v3/publishing/jobs' && method === 'POST') {
        seenIdemKey = new Headers(init?.headers).get('Idempotency-Key') || ''
        return jsonResp({ ...overviewPayload.jobs[0], id: 'job-new' }, 201)
      }
      if (url === '/api/v3/publishing/jobs/job-1/execute?dry_run=true' && method === 'POST') {
        return jsonResp({
          ok: true,
          dry_run: true,
          job: { ...overviewPayload.jobs[0], status: 'DRYRUN_OK' },
          steps_completed: ['PRECHECK_OK', 'CART_VALIDATED'],
        })
      }
      if (url === '/api/v3/publishing/jobs/job-unk/outcome-review' && method === 'POST') {
        const body = JSON.parse(String(init?.body || '{}')) as { decision?: string }
        seenOutcomeDecision = body.decision || ''
        return jsonResp({ ...overviewPayload.jobs[1], status: 'PUBLISHED', published_post_id: 'post_999' })
      }
      if (url === '/api/v3/publishing/sheets/preview' && method === 'POST') {
        const body = JSON.parse(String(init?.body || '{}')) as { google_sheet_url?: string }
        seenSheetUrl = body.google_sheet_url || ''
        return jsonResp({
          ok: true,
          source_type: 'google_sheets',
          total_rows: 1,
          valid_rows: 1,
          warning_rows: 0,
          error_rows: 0,
          rows: [
            {
              row_number: 2,
              account_name: 'Shop Gia Dụng',
              account_id: 'acc-1',
              video_source: '7399112233445566778',
              video_id: '7399112233445566778',
              shop_id: '987654321',
              item_id: '24567890123',
              caption: 'Caption sheet',
              preset_mix: 'KHONG_MIX',
              scheduled_raw: '2026-12-03 09:00',
              scheduled_at: '2026-12-03T09:00:00+07:00',
              target_date: '2026-12-03',
              idempotency_note: '',
              validation_status: 'VALID',
              errors: [],
              warnings: [],
            },
          ],
          issues: [],
        })
      }
      return jsonResp({ ok: true })
    }) as typeof fetch

    renderPage(<PublishingPage />)

    await waitFor(() => {
      expect(screen.getByText('Máy sấy tóc siêu êm #shopeevideo')).toBeInTheDocument()
    })

    // Dry-run execution via RowActionMenu
    fireEvent.click(screen.getAllByLabelText('Thao tác khác')[0]!)
    fireEvent.click(await screen.findByRole('button', { name: /Chạy thử/i }))
    await waitFor(() => {
      expect(screen.getAllByText(/Chạy thử OK/i).length).toBeGreaterThan(0)
    })

    // Create Job modal -> sends Idempotency-Key
    fireEvent.click(screen.getByRole('button', { name: /Tạo bài đăng/i }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: /Lưu bài đăng/i }))
    await waitFor(() => {
      expect(seenIdemKey.length).toBeGreaterThan(5)
    })

    // OUTCOME_UNKNOWN review
    fireEvent.click(screen.getAllByRole('button', { name: 'Xác nhận kết quả' })[0]!)
    const reviewDialog = await screen.findByRole('dialog')
    fireEvent.change(within(reviewDialog).getByPlaceholderText(/Nhập mã bài đăng/i), {
      target: { value: 'post_999' },
    })
    fireEvent.click(within(reviewDialog).getByRole('button', { name: /Xác nhận kết quả/i }))
    await waitFor(() => {
      expect(seenOutcomeDecision).toBe('PUBLISHED')
    })

    // Switch to Sheets tab and preview Google Sheet
    fireEvent.click(screen.getByRole('tab', { name: /Nhập Excel \/ Sheets/i }))
    const urlInput = await screen.findByPlaceholderText(/docs\.google\.com\/spreadsheets/i)
    fireEvent.change(urlInput, {
      target: { value: 'https://docs.google.com/spreadsheets/d/abc123/edit' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Xem trước/i }))
    await waitFor(() => {
      expect(seenSheetUrl).toContain('docs.google.com/spreadsheets')
      expect(screen.getByText('Caption sheet')).toBeInTheDocument()
    })
  })

  it('DashboardPage: issues exactly 1 GET /api/v3/dashboard and renders pipeline + expired quota alert', async () => {
    let dashCalls = 0
    const expiredQuota: QuotaStatus = { ...TEST_QUOTA, plan_expired: true }

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/api/v3/dashboard') {
        dashCalls += 1
        return jsonResp({
          accounts_total: 2,
          accounts_live: 1,
          accounts_expired: 1,
          channels_total: 3,
          videos_total: 40,
          ec_videos_total: 30,
          videos_downloaded: 15,
          products_total: 20,
          matches_confirmed: 12,
          matches_pending: 8,
          mixed_videos: 10,
          presets_count: 4,
          campaigns_active: 1,
          published_today: 3,
          live_published: 3,
          dryrun_ok_count: 1,
          scheduled_pending: 5,
          failed_jobs: 1,
          desktop_online_count: 1,
          daily_quota: expiredQuota,
          pipeline_steps: [
            { step: 1, key: 'channels', label: 'Kênh TikTok', total: 3, ready: 3, completed: true },
          ],
          accounts_digest: [],
          channels_digest: [],
          video_progress_cards: [],
          recent_events: [],
        })
      }
      return jsonResp({})
    }) as typeof fetch

    renderPage(<DashboardPage />, expiredQuota)

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Tổng quan' })).toBeInTheDocument()
      expect(screen.getAllByText(/1 tài khoản hết hạn Cookie/i).length).toBeGreaterThan(0)
      expect(screen.getByText(/đã hết hạn/i)).toBeInTheDocument()
    })
    expect(dashCalls).toBe(1)
  })

  it('LogsPage: renders summary + events, expands JSON detail, and prunes logs', async () => {
    let pruneCalled = false
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      if (url === '/api/v3/events/summary') {
        return jsonResp({
          total: 1,
          area_counts: { publish: 1 },
          level_counts: { ERROR: 1 },
          active_tasks: {
            downloads_active: 1,
            mix_active: 0,
            publish_running: 1,
            publish_scheduled: 2,
            total_running: 2,
          },
        })
      }
      if (url.startsWith('/api/v3/events?')) {
        return jsonResp({
          items: [
            {
              id: 101,
              level: 'ERROR',
              area: 'publish',
              action_status: 'NO_CART_BLOCKED',
              message: 'Tài khoản chưa mở quyền gắn giỏ hàng',
              account_name: 'Shop Test',
              video_id: '739911',
              job_id: null,
              response_code: 400,
              created_at: '2026-12-02T05:00:00Z',
            },
          ],
          total: 1,
          page: 1,
          page_size: 20,
        })
      }
      if (url.startsWith('/api/v3/system/prune-logs') && method === 'POST') {
        pruneCalled = true
        return jsonResp({ ok: true, days: 30, deleted_count: 5 })
      }
      return jsonResp({})
    }) as typeof fetch

    renderPage(<LogsPage />)

    await waitFor(() => {
      expect(screen.getByText('Tài khoản chưa mở quyền gắn giỏ hàng')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByText('Tài khoản chưa mở quyền gắn giỏ hàng'))
    await waitFor(() => {
      expect(screen.getByText(/Chi tiết kỹ thuật/i)).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole('button', { name: /Xóa nhật ký cũ/i }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: /Xác nhận xóa/i }))
    await waitFor(() => {
      expect(pruneCalled).toBe(true)
    })
  })

  it('SettingsPage: patches only dirty keys with base_revision and displays webhook SSRF error', async () => {
    let patchedBody: Record<string, unknown> | null = null

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      if (url === '/api/v3/settings/schema') {
        return jsonResp({
          total: 2,
          sections: ['Thu thập TikTok', 'Lưu trữ & Cảnh báo'],
          items: [
            {
              key: 'tiktok.default_video_count',
              section: 'Thu thập TikTok',
              label: 'Số video mặc định mỗi lần quét kênh',
              type: 'integer',
              step: 1,
              effect: 'Số lượng video tối đa',
              editable: true,
              default: 50,
              bounds: [1, 500],
            },
            {
              key: 'alerts.webhook_url',
              section: 'Lưu trữ & Cảnh báo',
              label: 'Webhook nhận cảnh báo',
              type: 'string',
              effect: 'Chỉ chấp nhận HTTPS công khai',
              editable: true,
              default: '',
            },
          ],
        })
      }
      if (url === '/api/v3/settings' && method === 'GET') {
        return jsonResp({
          revision: 3,
          values: {
            'tiktok.default_video_count': 50,
            'alerts.webhook_url': 'http://127.0.0.1/hook',
          },
        })
      }
      if (url === '/api/v3/settings' && method === 'PATCH') {
        patchedBody = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
        return jsonResp({
          revision: 4,
          values: {
            'tiktok.default_video_count': 80,
            'alerts.webhook_url': 'http://127.0.0.1/hook',
          },
        })
      }
      if (url === '/api/v3/system/diagnostics') {
        return jsonResp({
          ok: true,
          version: '3.0.0',
          postgres_ok: true,
          redis_queue_ok: true,
          redis_cache_ok: true,
          signer_ok: true,
          desktop_online: true,
          desktop_online_count: 1,
          ffmpeg_ok: true,
          ffmpeg_path: 'C:\\ffmpeg\\ffmpeg.exe',
          ffprobe_ok: true,
          storage: {
            media_bytes: 1024 * 1024,
            renders_bytes: 2048 * 1024,
            total_bytes: 3072 * 1024,
            orphan_parts_count: 2,
            events_count: 15,
          },
          checked_at: '2026-12-02T00:00:00Z',
        })
      }
      if (url === '/api/v3/system/test-webhook' && method === 'POST') {
        return jsonResp(
          {
            error: {
              code: 'VALIDATION_ERROR',
              message: 'Webhook URL bị chặn bởi SSRF Guard: loopback address',
            },
          },
          422
        )
      }
      return jsonResp({})
    }) as typeof fetch

    renderPage(<SettingsPage />)

    const countInput = await screen.findByLabelText(/Số video mặc định mỗi lần quét kênh/i)
    fireEvent.change(countInput, { target: { value: '80' } })
    fireEvent.click(screen.getByRole('button', { name: /Lưu thay đổi \(1\)/i }))

    await waitFor(() => {
      expect(patchedBody).toEqual({
        base_revision: 3,
        changes: { 'tiktok.default_video_count': 80 },
      })
    })

    // Trạng thái máy tính & Bộ nhớ MUST NOT appear on Quét kênh TikTok; switch to Hệ thống & Bộ nhớ
    expect(screen.queryByText('Trạng thái máy tính & Bộ nhớ')).toBeNull()
    fireEvent.click(screen.getByRole('tab', { name: /Hệ thống & Bộ nhớ/i }))
    expect(screen.getByText('Trạng thái máy tính & Bộ nhớ')).toBeInTheDocument()

    // Test Webhook SSRF error display
    fireEvent.click(screen.getByRole('button', { name: /Thử Webhook/i }))
    await waitFor(() => {
      expect(screen.getByText(/SSRF Guard/i)).toBeInTheDocument()
    })
  })

  it('R1 remediation: syncs ?q= deep-link, persists dirty no_cart_policy, preserves transitions, and emits 1 overview GET on sheet import', async () => {
    window.history.replaceState(null, '', '/publishing?q=DeepLinkTarget')
    let overviewCalls = 0
    let accountPatchBody: Record<string, unknown> | null = null

    const baseJob = {
      id: 'job-r1',
      idempotency_key: 'ik-r1',
      account_id: 'acc-1',
      account_name: 'Shop Gia Dụng',
      campaign_id: null,
      video_id: '7399000111222333444',
      local_asset_id: 'asset-r1',
      caption: 'DeepLinkTarget video caption',
      products: [],
      status: 'SCHEDULED',
      checkpoint: 'QUEUED',
      attempt_count: 0,
      next_retry_at: null,
      target_date: '2026-12-02',
      scheduled_at: '2026-12-02T10:00:00+07:00',
      executed_at: null,
      published_post_id: '',
      published_post_url: '',
      response_code: null,
      error_code: '',
      error_message: '',
      created_at: '2026-12-02T01:00:00Z',
      updated_at: '2026-12-02T01:00:00Z',
      transitions: [],
    }

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      if (url.startsWith('/api/v3/publishing/overview')) {
        overviewCalls += 1
        return jsonResp({
          jobs: [baseJob],
          campaigns: [],
          accounts: [
            {
              id: 'acc-1',
              name: 'Shop Gia Dụng',
              spc_u: '123456',
              username: 'giadung',
              nickname: 'Gia Dụng',
              cookie_status: 'LIVE',
              enabled: true,
              can_post_video: true,
              can_attach_cart: true,
              no_cart_policy: 'block',
              daily_quota: 10,
              published_today: 0,
              scheduled_pending: 1,
            },
          ],
          channels: [],
          ready_videos: [
            {
              id: 'rv-1',
              video_id: '7399000111222333444',
              channel_handle: 'reviewhay',
              description: 'Review máy sấy',
              cover_url: '',
              duration_sec: 15,
              local_status: 'MIXED',
              asset_id: 'asset-r1',
              latest_render_asset_id: 'render-r1',
              mix_status: 'MIXED',
              matched_products: [
                {
                  item_id: '998877665544',
                  shop_id: '112233',
                  title: 'Quạt mini cầm tay',
                  custom_name: '',
                  image_url: '',
                  price_vnd: 99000,
                  comm_rate: 5,
                  shop_name: 'Shop Mini',
                  offer_link: '',
                  source_tab: 2,
                  mcn_campaign_token: '',
                },
              ],
            },
          ],
          daily_quota_by_account: [],
        })
      }
      if (url === '/api/v3/accounts/acc-1' && method === 'PATCH') {
        accountPatchBody = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
        return jsonResp({ id: 'acc-1', no_cart_policy: 'post_without_cart' })
      }
      if (url === '/api/v3/publishing/jobs' && method === 'POST') {
        return jsonResp({ ...baseJob, id: 'job-created' }, 201)
      }
      if (url === '/api/v3/publishing/jobs/job-r1/execute?dry_run=true' && method === 'POST') {
        return jsonResp({
          ok: true,
          dry_run: true,
          job: {
            ...baseJob,
            status: 'DRYRUN_OK',
            transitions: [
              {
                id: 1,
                from_status: 'SCHEDULED',
                to_status: 'DRYRUN_OK',
                checkpoint: 'PRECHECKED',
                note: 'Dry run passed',
                created_at: '2026-12-02T03:00:00Z',
              },
            ],
          },
          steps_completed: ['PRECHECK_OK'],
        })
      }
      if (url === '/api/v3/publishing/sheets/preview' && method === 'POST') {
        return jsonResp({
          ok: true,
          source_type: 'google_sheets',
          total_rows: 1,
          valid_rows: 1,
          warning_rows: 0,
          error_rows: 0,
          rows: [
            {
              row_number: 2,
              account_name: 'Shop Gia Dụng',
              account_id: 'acc-1',
              video_source: '7399000111222333444',
              video_id: '7399000111222333444',
              shop_id: '112233',
              item_id: '998877665544',
              caption: 'Sheet row',
              preset_mix: 'KHONG_MIX',
              scheduled_raw: '',
              scheduled_at: null,
              target_date: '2026-12-02',
              idempotency_note: '',
              validation_status: 'VALID',
              errors: [],
              warnings: [],
            },
          ],
          issues: [],
        })
      }
      if (url === '/api/v3/publishing/sheets/import' && method === 'POST') {
        return jsonResp({
          ok: true,
          source_type: 'google_sheets',
          total_rows: 1,
          created_count: 1,
          skipped_count: 0,
          quota_blocked_count: 0,
          error_count: 0,
          jobs: [baseJob],
          results: [{ row_number: 2, ok: true, job_id: 'job-r1', target_date: '2026-12-02' }],
        })
      }
      return jsonResp({ ok: true })
    }) as typeof fetch

    renderPage(<PublishingPage />)

    // Deep-link ?q= populates search bar
    const searchInput = await screen.findByPlaceholderText(/Tìm tài khoản, mô tả/i)
    expect((searchInput as HTMLInputElement).value).toBe('DeepLinkTarget')
    await screen.findByText('DeepLinkTarget video caption')

    // Execute dry-run via RowActionMenu -> open detail sheet by clicking row -> cached transition stays visible
    fireEvent.click(screen.getByLabelText('Thao tác khác'))
    fireEvent.click(await screen.findByRole('button', { name: /Chạy thử/i }))
    await waitFor(() => {
      expect(screen.getAllByText(/Chạy thử OK/i).length).toBeGreaterThan(0)
    })
    fireEvent.click(screen.getByText('DeepLinkTarget video caption'))
    await waitFor(() => {
      expect(screen.getByText(/Lịch sử trạng thái \(1\)/i)).toBeInTheDocument()
      expect(screen.getByText('Dry run passed')).toBeInTheDocument()
    })
    fireEvent.keyDown(window, { key: 'Escape' })

    // Create Job Modal shows matched cart item preview & persists dirty no_cart_policy
    fireEvent.click(screen.getByRole('button', { name: /Tạo bài đăng/i }))
    const createDialog = await screen.findByRole('dialog')
    expect(within(createDialog).getByText('Quạt mini cầm tay')).toBeInTheDocument()
    expect(within(createDialog).getByText('998877665544')).toBeInTheDocument()
    fireEvent.change(within(createDialog).getByLabelText('Khi không có giỏ'), {
      target: { value: 'post_without_cart' },
    })
    fireEvent.click(within(createDialog).getByRole('button', { name: /Lưu bài đăng/i }))
    await waitFor(() => {
      expect(accountPatchBody).toEqual({ no_cart_policy: 'post_without_cart' })
    })

    // Sheet import emits only 1 overview refetch (no duplicate GET)
    fireEvent.click(screen.getByRole('tab', { name: /Nhập Excel \/ Sheets/i }))
    const urlInput = await screen.findByPlaceholderText(/docs\.google\.com\/spreadsheets/i)
    fireEvent.change(urlInput, {
      target: { value: 'https://docs.google.com/spreadsheets/d/xyz/edit' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Xem trước/i }))
    const importBtn = await screen.findByRole('button', { name: /Nhập lịch đăng \(1\)/i })
    const callsBeforeImport = overviewCalls
    fireEvent.click(importBtn)
    await waitFor(() => {
      expect(screen.getByText(/Kết quả nhập:/i)).toBeInTheDocument()
    })
    expect(overviewCalls - callsBeforeImport).toBe(1)
  })
})
