import fs from 'node:fs'
import path from 'node:path'
import React, { useEffect } from 'react'
import { QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AuthViews } from '@/apps/customer/features/auth/AuthViews'
import PublishingPage from '@/apps/customer/features/publishing/PublishingPage'
import SettingsPage from '@/apps/customer/features/settings/SettingsPage'
import { useCustomerAuth } from '@/apps/customer/shell/CustomerAuthProvider'
import { CustomerProviders } from '@/apps/customer/shell/CustomerProviders'
import { useJobTray } from '@/apps/customer/shell/JobTrayProvider'
import { useShellUI } from '@/apps/customer/shell/ShellUIProvider'
import {
  ApiError,
  apiBlobRequest,
  apiRequest,
  getAccessToken,
  resetApiClientState,
  setAccessToken,
} from '@/shared/api/httpClient'
import { createQueryClient } from '@/shared/api/queryClient'
import type { RealtimeEvent } from '@/shared/realtime'
import type { AuthUser, QuotaStatus } from '@/shared/types'

const TEST_USER: AuthUser = {
  id: 'usr-phase3-1',
  email: 'phase3@example.com',
  name: 'Phase 3 User',
  plan_code: 'pro',
  email_verified: true,
}

const TEST_QUOTA: QuotaStatus = {
  plan_code: 'pro',
  plan_display_name: 'Pro',
  plan_expired: false,
  daily_api_units_limit: 500,
  tiktok_requests_used: 0,
  shopee_requests_used: 0,
  total_api_units_used: 0,
  max_shopee_accounts: 20,
  max_tiktok_channels: 50,
  daily_publish_per_account: 100,
  max_desktop_devices: 3,
}

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function walkSourceFiles(dir: string): string[] {
  const out: string[] = []
  if (!fs.existsSync(dir)) return out
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) out.push(...walkSourceFiles(full))
    else if (/\.(ts|tsx)$/.test(entry.name)) out.push(full)
  }
  return out
}

describe('Phase 3 Frontend Feature Modules & Shared SSOT Verification (TC-R3.1..TC-R3.4)', () => {
  const originalFetch = globalThis.fetch

  beforeEach(() => {
    resetApiClientState()
    window.localStorage.clear()
    window.history.replaceState({}, '', '/')
  })

  afterEach(() => {
    globalThis.fetch = originalFetch
    cleanup()
    vi.restoreAllMocks()
  })

  it('TC-R3.1: isolates CustomerAuthProvider renders from ShellUI/JobTray mutations and resets all 3 providers synchronously on session expiry', async () => {
    const qc = createQueryClient()
    setAccessToken('valid-token-r31')

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/v3/auth/refresh')) {
        return jsonResp({ error: { code: 'REFRESH_EXPIRED', message: 'Expired' } }, 401)
      }
      if (url.includes('/api/v3/auth/me')) {
        return jsonResp({ error: { code: 'UNAUTHORIZED', message: 'Expired' } }, 401)
      }
      return jsonResp({ ok: true })
    })

    let authRenderCount = 0
    const latestState: {
      user: AuthUser | null
      commandOpen: boolean
      desktopModalOpen: boolean
      quotaModalOpen: boolean
      toastCount: number
      jobCount: number
      autoPrepCount: number
    } = {
      user: null,
      commandOpen: false,
      desktopModalOpen: false,
      quotaModalOpen: false,
      toastCount: 0,
      jobCount: 0,
      autoPrepCount: 0,
    }

    const AuthSubscriber = React.memo(function AuthSubscriber() {
      const { user } = useCustomerAuth()
      authRenderCount += 1
      latestState.user = user
      return <div data-testid="auth-user-email">{user?.email ?? 'signed-out'}</div>
    })

    let controlsRef: {
      openDesktopModal: () => void
      closeDesktopModal: () => void
      openQuotaModal: () => void
      setCommandOpen: (open: boolean) => void
      togglePrivacyMode: () => void
      pushToast: (tone: 'info' | 'success', msg: string) => void
      ingestRealtimeEvent: (ev: RealtimeEvent<Record<string, unknown>>) => void
    } | null = null

    function UiAndJobObserver() {
      const ui = useShellUI()
      const tray = useJobTray()
      latestState.commandOpen = ui.commandOpen
      latestState.desktopModalOpen = ui.desktopModalOpen
      latestState.quotaModalOpen = ui.quotaModalOpen
      latestState.toastCount = ui.toasts.length
      latestState.jobCount = tray.backgroundJobs.length
      latestState.autoPrepCount = Object.keys(tray.autoPrepareByVideo).length

      useEffect(() => {
        controlsRef = {
          openDesktopModal: ui.openDesktopModal,
          closeDesktopModal: ui.closeDesktopModal,
          openQuotaModal: ui.openQuotaModal,
          setCommandOpen: ui.setCommandOpen,
          togglePrivacyMode: ui.togglePrivacyMode,
          pushToast: ui.pushToast,
          ingestRealtimeEvent: tray.ingestRealtimeEvent,
        }
      }, [ui, tray])

      return (
        <div>
          <span data-testid="toast-count">{ui.toasts.length}</span>
          <span data-testid="job-count">{tray.backgroundJobs.length}</span>
          <span data-testid="command-open">{String(ui.commandOpen)}</span>
        </div>
      )
    }

    render(
      <QueryClientProvider client={qc}>
        <CustomerProviders initialUser={TEST_USER} initialQuota={TEST_QUOTA} skipBootstrap>
          <AuthSubscriber />
          <UiAndJobObserver />
        </CustomerProviders>
      </QueryClientProvider>
    )

    expect(screen.getByTestId('auth-user-email').textContent).toBe(TEST_USER.email)
    const baselineRenders = authRenderCount

    // Mutate ShellUI and JobTray state repeatedly -> AuthSubscriber must have ZERO extra renders
    act(() => {
      controlsRef?.openDesktopModal()
      controlsRef?.openQuotaModal()
      controlsRef?.setCommandOpen(true)
      controlsRef?.togglePrivacyMode()
      controlsRef?.pushToast('info', 'Tác vụ nền đang chạy')
      controlsRef?.ingestRealtimeEvent({
        type: 'download.progress',
        payload: { video_id: '7399001122334455667', progress: 45, status: 'RUNNING' },
        timestamp: new Date().toISOString(),
      })
      controlsRef?.ingestRealtimeEvent({
        type: 'pipeline.progress',
        payload: { video_id: '7399001122334455667', stage: 'mixing', progress: 65, message: 'Đang mix' },
        timestamp: new Date().toISOString(),
      })
    })

    expect(screen.getByTestId('toast-count').textContent).toBe('1')
    expect(screen.getByTestId('job-count').textContent).toBe('2')
    expect(screen.getByTestId('command-open').textContent).toBe('true')
    expect(latestState.autoPrepCount).toBe(1)
    expect(authRenderCount).toBe(baselineRenders)

    // Trigger real 401 -> failed refresh -> onSessionExpired resets all 3 providers synchronously
    await act(async () => {
      await expect(apiRequest('/auth/me')).rejects.toMatchObject({
        status: 401,
        code: 'UNAUTHORIZED',
      })
    })

    await waitFor(() => {
      expect(screen.getByTestId('auth-user-email').textContent).toBe('signed-out')
    })
    expect(latestState.user).toBeNull()
    expect(latestState.commandOpen).toBe(false)
    expect(latestState.desktopModalOpen).toBe(false)
    expect(latestState.quotaModalOpen).toBe(false)
    expect(latestState.toastCount).toBe(0)
    expect(latestState.jobCount).toBe(0)
    expect(latestState.autoPrepCount).toBe(0)
  })

  it('TC-R3.2: shares single-flight 401 refresh across concurrent JSON + Blob requests, rotates X-Request-Id on write retry, and blocks stale refresh via authGeneration on logout', async () => {
    setAccessToken('expired-token-r32')
    let refreshCalls = 0
    const postRequestIds: string[] = []

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const headers = new Headers(init?.headers)
      const auth = headers.get('Authorization')

      if (url.includes('/api/v3/auth/refresh')) {
        refreshCalls += 1
        await new Promise((r) => setTimeout(r, 15))
        return jsonResp({ access_token: 'fresh-token-r32' }, 200)
      }

      if (url.includes('/api/v3/publish/jobs')) {
        const reqId = headers.get('X-Request-Id') || ''
        if (reqId) postRequestIds.push(reqId)
      }

      if (auth === 'Bearer expired-token-r32') {
        return jsonResp({ error: { code: 'TOKEN_EXPIRED', message: 'Expired' } }, 401)
      }

      if (auth === 'Bearer fresh-token-r32') {
        if (url.includes('/api/v3/publish/sheet/template')) {
          return new Response(new Blob(['xlsx-binary-content'], { type: 'application/octet-stream' }), {
            status: 200,
            headers: {
              'Content-Disposition': 'attachment; filename="mau-lich-dang.xlsx"',
            },
          })
        }
        return jsonResp({ ok: true, url })
      }

      return jsonResp({ error: { code: 'UNAUTHORIZED', message: 'Bad auth' } }, 401)
    })

    const [jsonGet, jsonPost, blobRes] = await Promise.all([
      apiRequest<{ ok: boolean }>('/accounts'),
      apiRequest<{ ok: boolean }>('/publish/jobs', {
        method: 'POST',
        body: { video_id: 'v-123' },
      }),
      apiBlobRequest('/publish/sheet/template'),
    ])

    expect(refreshCalls).toBe(1)
    expect(jsonGet.ok).toBe(true)
    expect(jsonPost.ok).toBe(true)
    expect(blobRes).toBeInstanceOf(Blob)
    expect(blobRes.size).toBeGreaterThan(0)
    expect(postRequestIds).toHaveLength(2)
    expect(postRequestIds[0]).not.toBe(postRequestIds[1])

    // authGeneration logout guard: logout mid-refresh must discard stale refreshed token
    resetApiClientState()
    setAccessToken('before-logout-token')
    let resolveRefresh!: (resp: Response) => void
    const refreshDeferred = new Promise<Response>((resolve) => {
      resolveRefresh = resolve
    })

    let accountFetchCount = 0
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/v3/auth/refresh')) {
        return refreshDeferred
      }
      accountFetchCount += 1
      return jsonResp({ error: { code: 'TOKEN_EXPIRED', message: 'Expired' } }, 401)
    })

    const pendingReq = apiRequest('/accounts')
    await new Promise((r) => setTimeout(r, 10))

    // Simulate user logout while refresh is in-flight
    setAccessToken('')
    resolveRefresh(jsonResp({ access_token: 'stale-refreshed-token' }, 200))

    await expect(pendingReq).rejects.toMatchObject({
      status: 401,
      code: 'TOKEN_EXPIRED',
    })
    expect(accountFetchCount).toBe(1)
    expect(getAccessToken()).toBe('')
  })

  it('TC-R3.3: preserves 100% Vietnamese UI/UX copy and key interactive controls across refactored AuthViews, PublishingPage, and SettingsPage', async () => {
    const qc = createQueryClient()
    setAccessToken('valid-token-r33')

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/v3/publishing/overview')) {
        return jsonResp({
          jobs: [],
          campaigns: [],
          accounts: [
            {
              id: 'acc-1',
              name: 'Shopee VN Main',
              username: 'shopeevn',
              cookie_status: 'LIVE',
              no_cart_policy: 'post_without_cart',
              daily_quota: 50,
              published_today: 2,
              scheduled_pending: 1,
            },
          ],
          channels: [],
          ready_videos: [],
        })
      }
      if (url.includes('/api/v3/settings/schema')) {
        return jsonResp({
          sections: ['Lịch đăng', 'Hệ thống & Bộ nhớ'],
          items: [
            {
              key: 'publish.default_daily_quota',
              section: 'Lịch đăng',
              label: 'Giới hạn đăng mặc định / ngày',
              effect: 'Số bài tối đa mặc định khi tạo lịch mới.',
              type: 'int',
              default: 50,
            },
            {
              key: 'storage.retention_days',
              section: 'Hệ thống & Bộ nhớ',
              label: 'Tự động xóa file tạm sau (ngày)',
              effect: 'Số ngày lưu trữ file tạm trên máy tính.',
              type: 'int',
              default: 7,
            },
          ],
        })
      }
      if (url.includes('/api/v3/settings')) {
        return jsonResp({
          values: { 'publish.default_daily_quota': 50 },
        })
      }
      if (url.includes('/api/v3/system/diagnostics')) {
        return jsonResp({
          desktop_online: false,
          devices_online: 0,
          storage_bytes: 0,
          checks: [],
        })
      }
      return jsonResp({ items: [] })
    })

    // 1) AuthViews Vietnamese modes
    const authView = render(
      <QueryClientProvider client={qc}>
        <CustomerProviders initialUser={null} skipBootstrap>
          <AuthViews />
        </CustomerProviders>
      </QueryClientProvider>
    )
    expect(screen.getByRole('button', { name: 'Đăng nhập' })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Quên mật khẩu?' }))
    expect(screen.getByRole('heading', { name: 'Quên mật khẩu' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Đặt lại mật khẩu' })).toBeTruthy()
    authView.unmount()

    // 2) PublishingPage 4 Vietnamese tabs & Auto-Schedule modal (ZERO "Chiến dịch")
    const pubView = render(
      <QueryClientProvider client={qc}>
        <CustomerProviders initialUser={TEST_USER} initialQuota={TEST_QUOTA} skipBootstrap>
          <PublishingPage />
        </CustomerProviders>
      </QueryClientProvider>
    )
    await screen.findByText('Lịch đăng')
    expect(screen.getByText('Bài đăng')).toBeTruthy()
    expect(screen.getByText('Lịch tự động')).toBeTruthy()
    expect(screen.getByText('Lịch 7 ngày')).toBeTruthy()
    expect(screen.getByText('Nhập Excel / Sheets')).toBeTruthy()
    expect(document.body.textContent).not.toContain('Chiến dịch')

    fireEvent.click(screen.getByRole('button', { name: /Tạo lịch tự động/ }))
    const campDialog = await screen.findByRole('dialog')
    expect(await within(campDialog).findByTestId('auto-schedule-daily-quota')).toBeTruthy()
    expect(await within(campDialog).findByText('Shopee VN Main')).toBeTruthy()
    expect(within(campDialog).getAllByTestId('preview-slot-pill').length).toBeGreaterThan(0)
    pubView.unmount()

    // 3) SettingsPage Vietnamese copy & storage cleanup control in Hệ thống & Bộ nhớ tab
    render(
      <QueryClientProvider client={qc}>
        <CustomerProviders initialUser={TEST_USER} initialQuota={TEST_QUOTA} skipBootstrap>
          <SettingsPage />
        </CustomerProviders>
      </QueryClientProvider>
    )
    expect(await screen.findByText('Cài đặt')).toBeTruthy()
    fireEvent.click(await screen.findByRole('tab', { name: /Hệ thống & Bộ nhớ/ }))
    const cleanupBtn = await screen.findByRole('button', { name: /Dọn bộ nhớ/ })
    expect(cleanupBtn).toBeTruthy()
    fireEvent.click(cleanupBtn)
    expect(await screen.findByRole('dialog')).toBeTruthy()
  })

  it('TC-R3.4: enforces <= 650 lines on all manual frontend/src files, keeps schema.d.ts in place, removes legacy files, eliminates duplicate blob fetch, and splits AdminApp chunk', () => {
    const feRoot = path.resolve(__dirname, '../..')
    const srcRoot = path.join(feRoot, 'src')

    // 1) schema.d.ts kept in place
    expect(fs.existsSync(path.join(srcRoot, 'api', 'schema.d.ts'))).toBe(true)

    // 2) Legacy files completely removed (Chốt 3 zero split-brain)
    for (const obsolete of [
      'api/client.ts',
      'api/queryClient.ts',
      'shared/authContext.tsx',
      'shared/context.tsx',
      'components',
      'pages',
    ]) {
      expect(fs.existsSync(path.join(srcRoot, obsolete))).toBe(false)
    }

    // 3) Every manual TS/TSX file in frontend/src (excluding schema.d.ts) <= 650 lines
    const oversized: string[] = []
    for (const file of walkSourceFiles(srcRoot)) {
      const rel = path.relative(srcRoot, file).replace(/\\/g, '/')
      if (rel === 'api/schema.d.ts') continue
      const lines = fs.readFileSync(file, 'utf-8').split(/\r?\n/).length
      if (lines > 650) {
        oversized.push(`${rel} (${lines} lines)`)
      }
    }
    expect(oversized).toEqual([])

    // 4) Zero duplicate blob fetch in publishing.ts — uses unified downloadBlob SSOT
    const pubQuerySrc = fs.readFileSync(path.join(srcRoot, 'api/queries/publishing.ts'), 'utf-8')
    expect(pubQuerySrc).toContain("from '@/shared/api/httpClient'")
    expect(pubQuerySrc).toContain('downloadBlob')
    expect(pubQuerySrc).not.toMatch(/\bfetch\s*\(/)

    // 5) App.tsx dynamically splits AdminApp & CustomerApp chunks
    const appSrc = fs.readFileSync(path.join(srcRoot, 'App.tsx'), 'utf-8')
    expect(appSrc).toContain("import('@/apps/admin/AdminApp')")
    expect(appSrc).toContain("import('@/apps/customer/CustomerApp')")

    // If production dist/assets already exists, assert AdminApp is a separate chunk from CustomerApp
    const distAssetsDir = path.join(feRoot, 'dist', 'assets')
    if (fs.existsSync(distAssetsDir)) {
      const assetFiles = fs.readdirSync(distAssetsDir)
      const adminChunk = assetFiles.find((f) => /^AdminApp-.*\.js$/.test(f))
      const customerChunk = assetFiles.find((f) => /^CustomerApp-.*\.js$/.test(f))
      expect(adminChunk).toBeTruthy()
      expect(customerChunk).toBeTruthy()
      expect(adminChunk).not.toBe(customerChunk)
    }
  })
})
