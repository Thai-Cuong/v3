import React from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { resetApiClientState, setAccessToken } from '@/shared/api/httpClient'
import { AuthProvider } from '@/apps/customer/shell/CustomerProviders'
import { BackgroundJobTray } from '@/apps/customer/shell/BackgroundJobTray'
import LogsPage from '@/apps/customer/features/logs/LogsPage'
import type { AuthUser, QuotaStatus } from '@/shared/types'

const USER_A: AuthUser = {
  id: 'u-tray-a',
  email: 'tray-a@example.com',
  name: 'Tray User A',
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
  tiktok_requests_used: 0,
  shopee_requests_used: 0,
  total_api_units_used: 0,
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

function renderWithUser(ui: React.ReactNode, user: AuthUser = USER_A) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  return render(
    <QueryClientProvider client={qc}>
      <AuthProvider initialUser={user} initialQuota={TEST_QUOTA} skipBootstrap>
        {ui}
      </AuthProvider>
    </QueryClientProvider>
  )
}

function emitRealtime(type: string, payload: Record<string, unknown>) {
  act(() => {
    window.dispatchEvent(
      new CustomEvent('svs:realtime-event', {
        detail: {
          type,
          timestamp: new Date().toISOString(),
          payload,
        },
      })
    )
  })
}

describe('Unified Progress Dialog (/api/v3/tasks SSOT) & Synced LogsPage', () => {
  const originalFetch = globalThis.fetch

  beforeEach(() => {
    resetApiClientState()
    setAccessToken('test-token')
  })

  afterEach(() => {
    globalThis.fetch = originalFetch
    cleanup()
    vi.restoreAllMocks()
  })

  it('BackgroundJobTray: hydrates all 3 tabs from /api/v3/tasks, calls DELETE /tasks/finished, ignores silent_tray, and prevents zombie resurrection', async () => {
    let deleteCalled = 0
    const nowMs = Date.now()
    const nowIso = new Date(nowMs).toISOString()

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      if (url === '/api/v3/tasks' && method === 'GET') {
        return jsonResp({
          items: [
            {
              id: 'download_7500001',
              kind: 'download',
              label: 'Tải MP4 #500001',
              detail: 'Đang xếp hàng chờ luồng tải MP4...',
              status: 'queued',
              progress: 0,
              updated_at: nowIso,
              updated_ms: nowMs - 1000,
            },
            {
              id: 'mix_7500002',
              kind: 'mix',
              label: 'Mix video #500002',
              detail: 'Đang ghép khung hình FFmpeg...',
              status: 'running',
              progress: 45,
              updated_at: nowIso,
              updated_ms: nowMs - 500,
            },
            {
              id: 'acc_bulk_check_1',
              kind: 'account',
              label: 'Kiểm tra 5 tài khoản Shopee',
              detail: 'Kiểm tra hoàn tất: 5 hoạt động.',
              status: 'done',
              progress: 100,
              updated_at: nowIso,
              updated_ms: nowMs - 200,
            },
          ],
          queued_count: 1,
          running_count: 1,
          finished_count: 1,
          error_count: 0,
        })
      }
      if (url === '/api/v3/tasks/finished' && method === 'DELETE') {
        deleteCalled += 1
        return jsonResp({ ok: true, cleared_count: 2 })
      }
      return jsonResp({})
    }) as typeof fetch

    renderWithUser(<BackgroundJobTray />)

    // Hydrated directly from GET /api/v3/tasks (F5 safe!)
    await waitFor(() => {
      expect(screen.getByTestId('background-job-tray-trigger')).toHaveTextContent(
        'Đang chạy (1) · 1 chờ'
      )
    })

    // Live task.updated error event + silent_tray matching event (must be ignored)
    emitRealtime('task.updated', {
      id: 'publish_fail9',
      kind: 'publish',
      label: 'Đăng bài #fail9',
      status: 'error',
      progress: 100,
      detail: 'Cookie Shopee đã hết hạn',
      updated_ms: nowMs + 100,
    })
    emitRealtime('matching.updated', {
      match_id: 'm-1',
      status: 'CONFIRMED',
      silent_tray: true,
    })

    fireEvent.click(screen.getByTestId('background-job-tray-trigger'))
    const popover = screen.getByTestId('background-job-tray-popover')

    expect(within(popover).getByTestId('tray-tab-queued')).toHaveTextContent('Chờ xử lý1')
    expect(within(popover).getByTestId('tray-tab-running')).toHaveTextContent('Đang xử lý1')
    expect(within(popover).getByTestId('tray-tab-done')).toHaveTextContent('Hoàn thành2')
    expect(within(popover).getByText('Đang ghép khung hình FFmpeg...')).toBeInTheDocument()

    // Check Hoàn thành tab has both server-hydrated done item and live error item, NO silent_tray item
    fireEvent.click(within(popover).getByTestId('tray-tab-done'))
    expect(within(popover).getByText('Kiểm tra hoàn tất: 5 hoạt động.')).toBeInTheDocument()
    expect(within(popover).getByText('Cookie Shopee đã hết hạn')).toBeInTheDocument()
    expect(within(popover).queryByTestId('tray-job-matching_batch')).toBeNull()

    // Click Xóa đã xong -> calls DELETE /api/v3/tasks/finished and clears ONLY Hoàn thành
    fireEvent.click(within(popover).getByTestId('background-job-tray-clear'))
    await waitFor(() => {
      expect(deleteCalled).toBe(1)
      expect(within(popover).getByTestId('tray-tab-done')).toHaveTextContent('Hoàn thành0')
      expect(within(popover).getByTestId('tray-tab-queued')).toHaveTextContent('Chờ xử lý1')
      expect(within(popover).getByTestId('tray-tab-running')).toHaveTextContent('Đang xử lý1')
    })
  })

  it('BackgroundJobTray: monotonic updated_ms guard prevents stale HTTP response from overwriting newer WS completion & syncs multi-tab task.cleared', async () => {
    const baseMs = Date.now()
    let resolveTasksFetch!: (resp: Response) => void
    const pendingTasksPromise = new Promise<Response>((resolve) => {
      resolveTasksFetch = resolve
    })

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/api/v3/tasks') {
        return pendingTasksPromise
      }
      return jsonResp({})
    }) as typeof fetch

    renderWithUser(<BackgroundJobTray />)

    // Newer WS task.updated arrives BEFORE slow GET /api/v3/tasks finishes!
    emitRealtime('task.updated', {
      id: 'mix_race1',
      kind: 'mix',
      label: 'Mix video #race1',
      status: 'done',
      progress: 100,
      detail: 'Đã Mix xong 100%',
      updated_ms: baseMs + 5000,
    })

    // Now the OLDER HTTP /api/v3/tasks response arrives claiming mix_race1 is still running at 40%
    await act(async () => {
      resolveTasksFetch(
        jsonResp({
          items: [
            {
              id: 'mix_race1',
              kind: 'mix',
              label: 'Mix video #race1',
              detail: 'Đang nén cũ 40%...',
              status: 'running',
              progress: 40,
              updated_at: new Date(baseMs).toISOString(),
              updated_ms: baseMs,
            },
            {
              id: 'download_q2',
              kind: 'download',
              label: 'Tải MP4 #q2',
              detail: 'Đang chờ...',
              status: 'queued',
              progress: 0,
              updated_at: new Date(baseMs).toISOString(),
              updated_ms: baseMs,
            },
          ],
          queued_count: 1,
          running_count: 1,
          finished_count: 0,
          error_count: 0,
        })
      )
      await Promise.resolve()
    })

    // mix_race1 MUST remain 'done' (Hoàn thành 1), NOT overwritten back to 'running'!
    fireEvent.click(screen.getByTestId('background-job-tray-trigger'))
    const pop = screen.getByTestId('background-job-tray-popover')
    await waitFor(() => {
      expect(within(pop).getByTestId('tray-tab-running')).toHaveTextContent('Đang xử lý0')
      expect(within(pop).getByTestId('tray-tab-queued')).toHaveTextContent('Chờ xử lý1')
      expect(within(pop).getByTestId('tray-tab-done')).toHaveTextContent('Hoàn thành1')
    })

    // Multi-tab task.cleared broadcast immediately clears Hoàn thành without touching Chờ xử lý
    emitRealtime('task.cleared', {
      cleared_count: 1,
      cleared_at_ms: baseMs + 6000,
    })
    await waitFor(() => {
      expect(within(pop).getByTestId('tray-tab-done')).toHaveTextContent('Hoàn thành0')
      expect(within(pop).getByTestId('tray-tab-queued')).toHaveTextContent('Chờ xử lý1')
    })
  })

  it('LogsPage: renders Bảo mật (auth) area with counts, syncs /events/summary?days=7 with time filter, and preserves exact /events/summary for all-time', async () => {
    const requestedUrls: string[] = []
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      requestedUrls.push(url)
      if (url === '/api/v3/events/summary') {
        return jsonResp({
          total: 9,
          area_counts: {
            publish: 3,
            download: 1,
            mix: 1,
            matching: 1,
            tiktok: 1,
            account: 0,
            system: 1,
            auth: 1,
          },
          level_counts: { SUCCESS: 5, INFO: 2, WARNING: 2, ERROR: 0 },
          active_tasks: {
            downloads_active: 0,
            mix_active: 0,
            publish_running: 0,
            publish_scheduled: 0,
            total_running: 0,
            live_tasks: [],
          },
        })
      }
      if (url === '/api/v3/events/summary?days=7') {
        return jsonResp({
          total: 2,
          area_counts: {
            publish: 0,
            download: 0,
            mix: 0,
            matching: 0,
            tiktok: 0,
            account: 0,
            system: 1,
            auth: 1,
          },
          level_counts: { SUCCESS: 0, INFO: 1, WARNING: 1, ERROR: 0 },
          active_tasks: {
            downloads_active: 0,
            mix_active: 0,
            publish_running: 0,
            publish_scheduled: 0,
            total_running: 0,
            live_tasks: [],
          },
        })
      }
      if (url.startsWith('/api/v3/events?')) {
        return jsonResp({
          items: [
            {
              id: 701,
              level: 'WARNING',
              area: 'auth',
              action_status: 'REFRESH_TOKEN_REUSE',
              message: 'Phát hiện tái sử dụng phiên đăng nhập cũ.',
              account_name: '',
              video_id: '',
              job_id: null,
              response_code: null,
              created_at: '2026-12-04T04:00:00Z',
            },
            {
              id: 702,
              level: 'INFO',
              area: 'system',
              action_status: 'ADMIN_UPDATED',
              message: 'Quản trị viên đã cập nhật gói vip1.',
              account_name: '',
              video_id: '',
              job_id: null,
              response_code: null,
              created_at: '2026-12-04T03:00:00Z',
            },
          ],
          total: 2,
          page: 1,
          page_size: 20,
        })
      }
      return jsonResp({})
    }) as typeof fetch

    renderWithUser(<LogsPage />)

    await waitFor(() => {
      expect(screen.getByText('Cảnh báo phiên đăng nhập')).toBeInTheDocument()
      expect(screen.getByText('Quản trị viên cập nhật')).toBeInTheDocument()
    })

    // Exact /api/v3/events/summary called for Mọi thời gian
    expect(requestedUrls).toContain('/api/v3/events/summary')
    const areaSelect = screen.getByLabelText('Lọc theo khu vực')
    expect(within(areaSelect).getByRole('option', { name: 'Bảo mật (1)' })).toBeInTheDocument()
    expect(within(areaSelect).getByRole('option', { name: 'Lịch đăng (3)' })).toBeInTheDocument()

    // Select 7 ngày qua -> fetches BOTH /events/summary?days=7 AND /events?...days=7, updating area counts!
    fireEvent.change(screen.getByLabelText('Lọc theo thời gian'), { target: { value: '7' } })

    await waitFor(() => {
      expect(requestedUrls).toContain('/api/v3/events/summary?days=7')
      expect(within(areaSelect).getByRole('option', { name: 'Lịch đăng (0)' })).toBeInTheDocument()
      expect(within(areaSelect).getByRole('option', { name: 'Bảo mật (1)' })).toBeInTheDocument()
    })

    // Clicking Đặt lại clears days back to all-time
    fireEvent.click(screen.getByRole('button', { name: /Đặt lại/i }))
    await waitFor(() => {
      expect(within(areaSelect).getByRole('option', { name: 'Lịch đăng (3)' })).toBeInTheDocument()
    })
  })
})
