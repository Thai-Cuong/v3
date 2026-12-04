import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  ApiError,
  apiRequest,
  getAccessToken,
  resetApiClientState,
  setAccessToken,
  setOnSessionExpired,
} from '@/shared/api/httpClient'
import { shouldRetryQuery } from '@/shared/api/queryClient'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('api/client.ts', () => {
  const originalFetch = globalThis.fetch

  beforeEach(() => {
    resetApiClientState()
  })

  afterEach(() => {
    globalThis.fetch = originalFetch
    vi.restoreAllMocks()
  })

  it('executes single-flight 401 refresh: 3 concurrent 401 requests trigger exactly 1 /api/v3/auth/refresh', async () => {
    setAccessToken('tok-expired-1')
    let refreshCalls = 0

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const headers = new Headers(init?.headers)
      const auth = headers.get('Authorization')

      if (url === '/api/v3/auth/refresh') {
        refreshCalls += 1
        await new Promise((r) => setTimeout(r, 20))
        return jsonResponse({ access_token: 'tok-fresh-2' }, 200)
      }

      if (auth === 'Bearer tok-expired-1') {
        return jsonResponse(
          {
            error: {
              code: 'TOKEN_EXPIRED',
              message: 'Phiên đăng nhập đã hết hạn',
              details: {},
              request_id: 'req_expired',
            },
          },
          401
        )
      }

      if (auth === 'Bearer tok-fresh-2') {
        return jsonResponse({ ok: true, endpoint: url }, 200)
      }

      return jsonResponse({ error: { code: 'UNAUTHORIZED', message: 'Unauthorized' } }, 401)
    })

    globalThis.fetch = fetchMock as typeof fetch

    const [r1, r2, r3] = await Promise.all([
      apiRequest<{ ok: boolean; endpoint: string }>('/accounts'),
      apiRequest<{ ok: boolean; endpoint: string }>('/channels'),
      apiRequest<{ ok: boolean; endpoint: string }>('/settings'),
    ])

    expect(refreshCalls).toBe(1)
    expect(getAccessToken()).toBe('tok-fresh-2')
    expect(r1).toEqual({ ok: true, endpoint: '/api/v3/accounts' })
    expect(r2).toEqual({ ok: true, endpoint: '/api/v3/channels' })
    expect(r3).toEqual({ ok: true, endpoint: '/api/v3/settings' })
  })

  it('calls onSessionExpired cleanly once when single-flight refresh fails', async () => {
    setAccessToken('tok-expired-9')
    const onExpired = vi.fn()
    setOnSessionExpired(onExpired)
    let refreshCalls = 0

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/api/v3/auth/refresh') {
        refreshCalls += 1
        return jsonResponse(
          { error: { code: 'UNAUTHORIZED', message: 'Refresh token hết hạn' } },
          401
        )
      }
      return jsonResponse(
        { error: { code: 'TOKEN_EXPIRED', message: 'Token hết hạn', request_id: 'req_401' } },
        401
      )
    })
    globalThis.fetch = fetchMock as typeof fetch

    const results = await Promise.allSettled([
      apiRequest('/accounts'),
      apiRequest('/channels'),
    ])

    expect(refreshCalls).toBe(1)
    expect(onExpired).toHaveBeenCalledTimes(1)
    expect(getAccessToken()).toBe('')
    for (const res of results) {
      expect(res.status).toBe('rejected')
      if (res.status === 'rejected') {
        expect(res.reason).toBeInstanceOf(ApiError)
        expect((res.reason as ApiError).status).toBe(401)
      }
    }
  })

  it('parses structured ApiError for SHOPEE_UID_ALREADY_BOUND (409)', async () => {
    const fetchMock = vi.fn(async () =>
      jsonResponse(
        {
          error: {
            code: 'SHOPEE_UID_ALREADY_BOUND',
            message: 'Tài khoản Shopee (UID 8003605475) đã được liên kết với email ngu***@gmail.com.',
            details: {
              spc_u: '8003605475',
              owner_email_masked: 'ngu***@gmail.com',
            },
            request_id: 'req_uid_409',
          },
        },
        409
      )
    )
    globalThis.fetch = fetchMock as typeof fetch

    await expect(apiRequest('/accounts', { method: 'POST', body: { name: 'Shop A' } })).rejects.toMatchObject({
      name: 'ApiError',
      status: 409,
      code: 'SHOPEE_UID_ALREADY_BOUND',
      requestId: 'req_uid_409',
      details: {
        spc_u: '8003605475',
        owner_email_masked: 'ngu***@gmail.com',
      },
    })
  })

  it('parses structured ApiError for API_QUOTA_EXCEEDED (429)', async () => {
    const fetchMock = vi.fn(async () =>
      jsonResponse(
        {
          error: {
            code: 'API_QUOTA_EXCEEDED',
            message: 'Đã hết hạn mức lượt gọi trong ngày',
            details: {
              tiktok_used: 10,
              shopee_used: 20,
              limit: 30,
              reset_at: '2026-12-03T00:00:00+07:00',
            },
            request_id: 'req_quota_429',
          },
        },
        429
      )
    )
    globalThis.fetch = fetchMock as typeof fetch

    await expect(apiRequest('/channels/1/crawl', { method: 'POST' })).rejects.toMatchObject({
      name: 'ApiError',
      status: 429,
      code: 'API_QUOTA_EXCEEDED',
      requestId: 'req_quota_429',
      details: {
        tiktok_used: 10,
        shopee_used: 20,
        limit: 30,
      },
    })
  })

  it('does not retry non-retryable HTTP statuses in QueryClient', () => {
    for (const status of [401, 403, 404, 409, 429]) {
      expect(shouldRetryQuery(0, new ApiError(status, `ERR_${status}`, 'error'))).toBe(false)
    }
    expect(shouldRetryQuery(0, new ApiError(503, 'UNAVAILABLE', 'server busy'))).toBe(true)
    expect(shouldRetryQuery(1, new ApiError(503, 'UNAVAILABLE', 'server busy'))).toBe(false)
  })
})
