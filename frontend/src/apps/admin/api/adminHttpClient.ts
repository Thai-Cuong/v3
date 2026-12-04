export const ADMIN_API_BASE = '/api/v3/admin'

export class AdminApiError extends Error {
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
    this.name = 'AdminApiError'
    this.status = status
    this.code = code
    this.details = details
    this.requestId = requestId
  }
}

function generateAdminRequestId(): string {
  if (typeof globalThis.crypto !== 'undefined' && typeof globalThis.crypto.randomUUID === 'function') {
    return globalThis.crypto.randomUUID()
  }
  return `adm_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 12)}`
}

function normalizeAdminApiError(status: number, payload: unknown): AdminApiError {
  if (payload && typeof payload === 'object') {
    const rec = payload as Record<string, unknown>
    if (rec.error && typeof rec.error === 'object') {
      const errObj = rec.error as Record<string, unknown>
      const code = typeof errObj.code === 'string' && errObj.code ? errObj.code : `HTTP_${status}`
      const message =
        typeof errObj.message === 'string' && errObj.message
          ? errObj.message
          : `Yêu cầu quản trị thất bại (HTTP ${status})`
      const details =
        errObj.details && typeof errObj.details === 'object'
          ? (errObj.details as Record<string, unknown>)
          : {}
      const requestId = typeof errObj.request_id === 'string' ? errObj.request_id : ''
      return new AdminApiError(status, code, message, details, requestId)
    }
    if (typeof rec.detail === 'string') return new AdminApiError(status, `HTTP_${status}`, rec.detail)
    if (typeof rec.message === 'string') return new AdminApiError(status, `HTTP_${status}`, rec.message)
  }
  return new AdminApiError(status, `HTTP_${status}`, `Yêu cầu quản trị thất bại (HTTP ${status})`)
}

export interface AdminRequestOptions extends Omit<RequestInit, 'body'> {
  body?: unknown
  skipAuthRefresh?: boolean
}

let adminAccessToken = ''
let adminAuthGeneration = 0
let onAdminSessionExpired: (() => void) | null = null
let adminRefreshInFlight: Promise<string | null> | null = null
let lastAdminBootstrapFailAt = 0

const ADMIN_BOOTSTRAP_COOLDOWN_MS = 1500
const WRITE_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE'])

export function setAdminAccessToken(token: string): void {
  const next = token || ''
  adminAuthGeneration += 1
  if (!next) {
    adminRefreshInFlight = null
  }
  adminAccessToken = next
  if (adminAccessToken) {
    lastAdminBootstrapFailAt = 0
  }
}

export function getAdminAccessToken(): string {
  return adminAccessToken
}

export function setOnAdminSessionExpired(cb: (() => void) | null): void {
  onAdminSessionExpired = cb
}

export function resetAdminApiClientState(): void {
  adminAuthGeneration += 1
  adminAccessToken = ''
  onAdminSessionExpired = null
  adminRefreshInFlight = null
  lastAdminBootstrapFailAt = 0
}

function buildAdminUrl(path: string): string {
  if (/^https?:\/\//i.test(path)) return path
  if (path.startsWith(ADMIN_API_BASE)) return path
  const clean = path.startsWith('/') ? path : `/${path}`
  return `${ADMIN_API_BASE}${clean}`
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

export async function refreshAdminSession(): Promise<string | null> {
  if (adminRefreshInFlight) {
    return adminRefreshInFlight
  }
  const startGen = adminAuthGeneration
  let current: Promise<string | null> | null = null
  current = (async () => {
    try {
      const resp = await fetch(`${ADMIN_API_BASE}/auth/refresh`, {
        method: 'POST',
        credentials: 'include',
        headers: { Accept: 'application/json' },
      })
      if (adminAuthGeneration !== startGen) return null
      if (!resp.ok) {
        if (resp.status === 401 || resp.status === 403) {
          adminAccessToken = ''
          onAdminSessionExpired?.()
        }
        return null
      }
      const data = (await parseJsonSafe(resp)) as Record<string, unknown> | null
      if (adminAuthGeneration !== startGen) return null
      const nextToken = data && typeof data.access_token === 'string' ? data.access_token : ''
      if (!nextToken) {
        adminAccessToken = ''
        onAdminSessionExpired?.()
        return null
      }
      adminAccessToken = nextToken
      return nextToken
    } catch {
      return null
    } finally {
      if (adminRefreshInFlight === current) {
        adminRefreshInFlight = null
      }
    }
  })()
  adminRefreshInFlight = current
  return current
}

export async function bootstrapAdminRefreshSession(
  cooldownMs = ADMIN_BOOTSTRAP_COOLDOWN_MS
): Promise<string | null> {
  if (adminAccessToken) return adminAccessToken
  if (adminRefreshInFlight) return adminRefreshInFlight
  if (lastAdminBootstrapFailAt > 0 && Date.now() - lastAdminBootstrapFailAt < cooldownMs) {
    return null
  }
  const token = await refreshAdminSession()
  if (!token) {
    lastAdminBootstrapFailAt = Date.now()
  } else {
    lastAdminBootstrapFailAt = 0
  }
  return token
}

export async function adminApiRequest<T = unknown>(
  path: string,
  options: AdminRequestOptions = {}
): Promise<T> {
  const { body, skipAuthRefresh = false, headers: rawHeaders, ...rest } = options
  const url = buildAdminUrl(path)
  const method = String(rest.method || 'GET').toUpperCase()
  const isAuthEndpoint =
    url.endsWith('/auth/refresh') ||
    url.endsWith('/auth/login') ||
    url.endsWith('/auth/change-password')
  const isWrite = WRITE_METHODS.has(method)

  const execute = async (tokenOverride?: string, isRetry = false): Promise<Response> => {
    const headers = new Headers(rawHeaders)
    if (!headers.has('Accept')) headers.set('Accept', 'application/json')
    if (isWrite) {
      if (isRetry || !headers.has('X-Request-Id')) headers.set('X-Request-Id', generateAdminRequestId())
      if (isRetry || !headers.has('X-Request-Timestamp')) {
        headers.set('X-Request-Timestamp', String(Math.floor(Date.now() / 1000)))
      }
    }
    const token = tokenOverride !== undefined ? tokenOverride : adminAccessToken
    if (token && !headers.has('Authorization')) {
      headers.set('Authorization', `Bearer ${token}`)
    }
    let finalBody: BodyInit | undefined
    if (body !== undefined && body !== null) {
      if (typeof body === 'string' || body instanceof FormData || body instanceof Blob) {
        finalBody = body
      } else {
        if (!headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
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
  if (resp.status === 401 && !skipAuthRefresh && !isAuthEndpoint) {
    const refreshed = await refreshAdminSession()
    if (refreshed) {
      resp = await execute(refreshed, true)
    }
  }
  if (resp.status === 204) return undefined as T

  const parsed = await parseJsonSafe(resp)
  if (!resp.ok) {
    throw normalizeAdminApiError(resp.status, parsed)
  }
  return parsed as T
}

export { AdminApiError as ApiError }
