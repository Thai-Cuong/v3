import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { resetApiClientState, setAccessToken } from '@/shared/api/httpClient'
import { exportSheetJobs } from '@/api/queries/publishing'

describe('Wave 1 P0 — exportSheetJobs anti-replay headers & fresh 401 retry', () => {
  beforeEach(() => {
    resetApiClientState()
    setAccessToken('expired-token-1')
  })

  afterEach(() => {
    vi.restoreAllMocks()
    resetApiClientState()
  })

  it('sends X-Request-Id and X-Request-Timestamp and generates a NEW X-Request-Id on 401 retry', async () => {
    const seenExportHeaders: Array<{ reqId: string | null; reqTs: string | null; auth: string | null }> = []
    let exportCalls = 0

    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (url.endsWith('/api/v3/auth/refresh')) {
        return new Response(JSON.stringify({ access_token: 'fresh-token-2' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      if (url.endsWith('/api/v3/publishing/sheets/export')) {
        exportCalls += 1
        const h = new Headers(init?.headers)
        seenExportHeaders.push({
          reqId: h.get('X-Request-Id'),
          reqTs: h.get('X-Request-Timestamp'),
          auth: h.get('Authorization'),
        })
        if (exportCalls === 1) {
          return new Response(JSON.stringify({ error: { code: 'TOKEN_EXPIRED', message: 'Expired' } }), {
            status: 401,
            headers: { 'Content-Type': 'application/json' },
          })
        }
        return new Response(new Blob(['xlsx-bytes']), {
          status: 200,
          headers: { 'Content-Type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' },
        })
      }
      throw new Error(`Unexpected fetch URL: ${url}`)
    })

    const blob = await exportSheetJobs({ status: 'PUBLISHED' })
    expect(blob.size).toBeGreaterThan(0)
    expect(fetchMock).toHaveBeenCalled()
    expect(seenExportHeaders).toHaveLength(2)

    const [first, retry] = seenExportHeaders
    expect(first.auth).toBe('Bearer expired-token-1')
    expect(retry.auth).toBe('Bearer fresh-token-2')
    expect(first.reqId).toBeTruthy()
    expect(retry.reqId).toBeTruthy()
    // Trap #3 guard: retry MUST NOT reuse the first attempt's X-Request-Id
    expect(retry.reqId).not.toBe(first.reqId)
    expect(Number(first.reqTs)).toBeGreaterThan(1_700_000_000)
    expect(Number(retry.reqTs)).toBeGreaterThan(1_700_000_000)
  })
})
