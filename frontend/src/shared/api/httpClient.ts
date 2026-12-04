export const API_BASE = '/api/v3'

export interface ApiErrorBody {
  code: string
  message: string
  details?: Record<string, unknown>
  request_id?: string
}

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly details: Record<string, unknown>
  readonly requestId: string

  constructor(
    status: number,
    code: string,
    message: string,
    details: Record<string, unknown> = {},
    requestId = ''
  ) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.details = details
    this.requestId = requestId
  }
}

export interface ApiRequestOptions extends Omit<RequestInit, 'body'> {
  body?: unknown
  skipAuthRefresh?: boolean
}

export interface BlobDownloadOptions extends ApiRequestOptions {
  filename?: string
}

let accessToken = ''
let authGeneration = 0
let onSessionExpiredCallback: (() => void) | null = null
let refreshInFlight: Promise<string | null> | null = null
let lastBootstrapRefreshFailAt = 0

export const BOOTSTRAP_REFRESH_COOLDOWN_MS = 1500

export function setAccessToken(token: string): void {
  const next = token || ''
  authGeneration += 1
  if (!next) {
    refreshInFlight = null
  }
  accessToken = next
  if (accessToken) {
    lastBootstrapRefreshFailAt = 0
  }
}

export function getAccessToken(): string {
  return accessToken
}

export function getAuthGeneration(): number {
  return authGeneration
}

export function setOnSessionExpired(cb: (() => void) | null): void {
  onSessionExpiredCallback = cb
}

export function clearBootstrapRefreshCooldown(): void {
  lastBootstrapRefreshFailAt = 0
}

export function resetApiClientState(): void {
  authGeneration += 1
  accessToken = ''
  onSessionExpiredCallback = null
  refreshInFlight = null
  lastBootstrapRefreshFailAt = 0
}

function buildUrl(path: string): string {
  if (/^https?:\/\//i.test(path)) return path
  if (path.startsWith(API_BASE)) return path
  const clean = path.startsWith('/') ? path : `/${path}`
  return `${API_BASE}${clean}`
}

async function parseJsonSafe(resp: Response): Promise<unknown> {
  const text = await resp.text()
  if (!text) return null
  try {
    return JSON.parse(text) as unknown
  } catch {
    return { message: text }
  }
}

export function normalizeApiError(status: number, payload: unknown): ApiError {
  if (payload && typeof payload === 'object') {
    const rec = payload as Record<string, unknown>
    if (rec.error && typeof rec.error === 'object') {
      const errObj = rec.error as Record<string, unknown>
      const code = typeof errObj.code === 'string' && errObj.code ? errObj.code : `HTTP_${status}`
      const message =
        typeof errObj.message === 'string' && errObj.message
          ? errObj.message
          : `Yêu cầu thất bại (HTTP ${status})`
      const details =
        errObj.details && typeof errObj.details === 'object'
          ? (errObj.details as Record<string, unknown>)
          : {}
      const requestId = typeof errObj.request_id === 'string' ? errObj.request_id : ''
      return new ApiError(status, code, message, details, requestId)
    }
    if (typeof rec.detail === 'string') {
      return new ApiError(status, `HTTP_${status}`, rec.detail)
    }
    if (typeof rec.message === 'string') {
      return new ApiError(status, `HTTP_${status}`, rec.message)
    }
  }
  return new ApiError(status, `HTTP_${status}`, `Yêu cầu thất bại (HTTP ${status})`)
}

/**
 * Single-flight refresh: concurrent JSON & Blob 401 callers share exactly one POST /api/v3/auth/refresh.
 * `authGeneration` guards against stale refresh responses overwriting token after logout/login.
 */
export async function refreshSession(): Promise<string | null> {
  if (refreshInFlight) {
    return refreshInFlight
  }

  const startGen = authGeneration
  let current: Promise<string | null> | null = null
  current = (async () => {
    try {
      const resp = await fetch(`${API_BASE}/auth/refresh`, {
        method: 'POST',
        credentials: 'include',
        headers: {
          Accept: 'application/json',
        },
      })
      if (authGeneration !== startGen) {
        return null
      }
      if (!resp.ok) {
        if (resp.status === 401 || resp.status === 403) {
          accessToken = ''
          onSessionExpiredCallback?.()
        }
        return null
      }
      const data = (await parseJsonSafe(resp)) as Record<string, unknown> | null
      if (authGeneration !== startGen) {
        return null
      }
      const nextToken = data && typeof data.access_token === 'string' ? data.access_token : ''
      if (!nextToken) {
        accessToken = ''
        onSessionExpiredCallback?.()
        return null
      }
      accessToken = nextToken
      return nextToken
    } catch {
      // Transient network error (Wi-Fi blip, AbortError, DNS failure):
      // preserve existing accessToken and session state so callers (e.g. useRealtime) retry with backoff.
      return null
    } finally {
      if (refreshInFlight === current) {
        refreshInFlight = null
      }
    }
  })()
  refreshInFlight = current

  return current
}

/**
 * StrictMode-safe cold bootstrap refresh: coalesces rapid remounts after an initial 401
 * within `BOOTSTRAP_REFRESH_COOLDOWN_MS` (1500ms) so cold unauthenticated page loads emit
 * at most 1 POST /api/v3/auth/refresh.
 */
export async function bootstrapRefreshSession(
  cooldownMs = BOOTSTRAP_REFRESH_COOLDOWN_MS
): Promise<string | null> {
  if (accessToken) return accessToken
  if (refreshInFlight) return refreshInFlight
  if (lastBootstrapRefreshFailAt > 0 && Date.now() - lastBootstrapRefreshFailAt < cooldownMs) {
    return null
  }
  const token = await refreshSession()
  if (!token) {
    lastBootstrapRefreshFailAt = Date.now()
  } else {
    lastBootstrapRefreshFailAt = 0
  }
  return token
}

const WRITE_HTTP_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE'])

export function generateRequestId(): string {
  if (typeof globalThis.crypto !== 'undefined' && typeof globalThis.crypto.randomUUID === 'function') {
    return globalThis.crypto.randomUUID()
  }
  return `req_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 12)}`
}

async function executeWithAuthRefresh(
  path: string,
  options: ApiRequestOptions = {},
  defaultAccept?: string
): Promise<Response> {
  const { body, skipAuthRefresh = false, headers: rawHeaders, ...rest } = options
  const url = buildUrl(path)
  const method = String(rest.method || 'GET').toUpperCase()
  const isRefreshEndpoint = url.endsWith('/auth/refresh') || url.endsWith('/auth/login')
  const isWriteMethod = WRITE_HTTP_METHODS.has(method)
  const startGen = authGeneration

  const execute = async (tokenOverride?: string, isRetry = false): Promise<Response> => {
    const headers = new Headers(rawHeaders)
    if (defaultAccept && !headers.has('Accept')) {
      headers.set('Accept', defaultAccept)
    }
    if (isWriteMethod) {
      // Fresh anti-replay headers on EVERY retry to avoid 409 REPLAY_DETECTED
      if (isRetry || !headers.has('X-Request-Id')) {
        headers.set('X-Request-Id', generateRequestId())
      }
      if (isRetry || !headers.has('X-Request-Timestamp')) {
        headers.set('X-Request-Timestamp', String(Math.floor(Date.now() / 1000)))
      }
    }
    const token = tokenOverride !== undefined ? tokenOverride : accessToken
    if (token && !headers.has('Authorization')) {
      headers.set('Authorization', `Bearer ${token}`)
    }

    let finalBody: BodyInit | undefined
    if (body !== undefined && body !== null) {
      if (
        body instanceof FormData ||
        body instanceof Blob ||
        body instanceof URLSearchParams ||
        typeof body === 'string'
      ) {
        finalBody = body
      } else {
        if (!headers.has('Content-Type')) {
          headers.set('Content-Type', 'application/json')
        }
        finalBody = JSON.stringify(body)
      }
    }

    return fetch(url, {
      ...rest,
      headers,
      body: finalBody,
      credentials: 'include',
    })
  }

  let resp = await execute()

  if (resp.status === 401 && !skipAuthRefresh && !isRefreshEndpoint) {
    if (authGeneration !== startGen) {
      return resp
    }
    const newToken = await refreshSession()
    if (newToken && authGeneration === startGen) {
      resp = await execute(newToken, true)
    }
  }

  return resp
}

export async function apiRequest<T = unknown>(
  path: string,
  options: ApiRequestOptions = {}
): Promise<T> {
  const resp = await executeWithAuthRefresh(path, options, 'application/json')

  if (resp.status === 204) {
    return undefined as T
  }

  const parsed = await parseJsonSafe(resp)
  if (!resp.ok) {
    throw normalizeApiError(resp.status, parsed)
  }

  return parsed as T
}

export async function apiBlobRequest(
  path: string,
  options: ApiRequestOptions = {}
): Promise<Blob> {
  const resp = await executeWithAuthRefresh(path, options)

  if (!resp.ok) {
    const parsed = await parseJsonSafe(resp)
    throw normalizeApiError(resp.status, parsed)
  }

  return resp.blob()
}

export async function downloadBlob(
  path: string,
  options: BlobDownloadOptions = {}
): Promise<Blob> {
  const { filename, ...reqOpts } = options
  const blob = await apiBlobRequest(path, reqOpts)

  if (
    filename &&
    typeof window !== 'undefined' &&
    typeof URL !== 'undefined' &&
    typeof URL.createObjectURL === 'function'
  ) {
    const objectUrl = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = objectUrl
    a.download = filename
    document.body.appendChild(a)
    a.click()
    a.remove()
    window.setTimeout(() => {
      if (typeof URL.revokeObjectURL === 'function') {
        URL.revokeObjectURL(objectUrl)
      }
    }, 1000)
  }

  return blob
}

export async function fetchWSTicket(): Promise<string> {
  const data = await apiRequest<{ ticket?: string }>('/auth/ws-ticket', {
    method: 'POST',
  })
  return data?.ticket || ''
}
