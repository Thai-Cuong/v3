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

let accessToken = ''
let onSessionExpiredCallback: (() => void) | null = null
let refreshInFlight: Promise<string | null> | null = null
let lastBootstrapRefreshFailAt = 0

export const BOOTSTRAP_REFRESH_COOLDOWN_MS = 1500

export function setAccessToken(token: string): void {
  accessToken = token || ''
  if (accessToken) {
    lastBootstrapRefreshFailAt = 0
  }
}

export function getAccessToken(): string {
  return accessToken
}

export function setOnSessionExpired(cb: (() => void) | null): void {
  onSessionExpiredCallback = cb
}

export function clearBootstrapRefreshCooldown(): void {
  lastBootstrapRefreshFailAt = 0
}

export function resetApiClientState(): void {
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
 * Single-flight refresh: concurrent 401 callers share exactly one POST /api/v3/auth/refresh.
 */
export async function refreshSession(): Promise<string | null> {
  if (refreshInFlight) {
    return refreshInFlight
  }

  refreshInFlight = (async () => {
    try {
      const resp = await fetch(`${API_BASE}/auth/refresh`, {
        method: 'POST',
        credentials: 'include',
        headers: {
          Accept: 'application/json',
        },
      })
      if (!resp.ok) {
        if (resp.status === 401 || resp.status === 403) {
          accessToken = ''
          onSessionExpiredCallback?.()
        }
        return null
      }
      const data = (await parseJsonSafe(resp)) as Record<string, unknown> | null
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
      refreshInFlight = null
    }
  })()

  return refreshInFlight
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

export async function apiRequest<T = unknown>(
  path: string,
  options: ApiRequestOptions = {}
): Promise<T> {
  const { body, skipAuthRefresh = false, headers: rawHeaders, ...rest } = options
  const url = buildUrl(path)
  const isRefreshEndpoint = url.endsWith('/auth/refresh') || url.endsWith('/auth/login')

  const execute = async (tokenOverride?: string): Promise<Response> => {
    const headers = new Headers(rawHeaders)
    if (!headers.has('Accept')) {
      headers.set('Accept', 'application/json')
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
    const newToken = await refreshSession()
    if (newToken) {
      resp = await execute(newToken)
    }
  }

  if (resp.status === 204) {
    return undefined as T
  }

  const parsed = await parseJsonSafe(resp)
  if (!resp.ok) {
    throw normalizeApiError(resp.status, parsed)
  }

  return parsed as T
}

export async function fetchWSTicket(): Promise<string> {
  const data = await apiRequest<{ ticket?: string }>('/auth/ws-ticket', {
    method: 'POST',
  })
  return data?.ticket || ''
}
