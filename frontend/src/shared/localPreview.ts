/**
 * Local preview helper connecting directly to `ShopeeVideo.exe` (127.0.0.1:17890)
 * using the ephemeral session `preview_token` delivered privately over the authenticated WSS tunnel.
 */

export const DEFAULT_LOCAL_PREVIEW_BASE = 'http://127.0.0.1:17890'

export interface LocalImportResult {
  asset_id: string
  file_size: number
  sha256: string
  md5: string
  duration_ms: number
  width: number
  height: number
}

export interface LocalPreviewSession {
  previewAddr: string
  previewToken: string
}

let activeSession: LocalPreviewSession = {
  previewAddr: DEFAULT_LOCAL_PREVIEW_BASE,
  previewToken: '',
}

function normalizeBase(base?: string): string {
  return (base || DEFAULT_LOCAL_PREVIEW_BASE).replace(/\/+$/, '')
}

export function syncLocalPreviewSession(previewAddr?: string, previewToken?: string): void {
  activeSession = {
    previewAddr: normalizeBase(previewAddr),
    previewToken: previewToken || '',
  }
}

export function getLocalPreviewSession(): LocalPreviewSession {
  return { ...activeSession }
}

export function clearLocalPreviewSession(): void {
  activeSession = {
    previewAddr: DEFAULT_LOCAL_PREVIEW_BASE,
    previewToken: '',
  }
}

export async function checkLocalPreviewOnline(base?: string): Promise<boolean> {
  try {
    const ctl = new AbortController()
    const timer = window.setTimeout(() => ctl.abort(), 1500)
    const resp = await fetch(`${normalizeBase(base || activeSession.previewAddr)}/health`, {
      signal: ctl.signal,
    })
    window.clearTimeout(timer)
    return resp.ok
  } catch {
    return false
  }
}

export function buildLocalMediaUrl(
  assetId: string,
  previewToken?: string,
  base?: string
): string {
  if (!assetId) return ''
  const root = normalizeBase(base ?? activeSession.previewAddr)
  const tok = previewToken !== undefined ? previewToken : activeSession.previewToken
  const q = tok ? `?token=${encodeURIComponent(tok)}` : ''
  return `${root}/media/${encodeURIComponent(assetId)}${q}`
}

export function buildLocalThumbUrl(
  assetId: string,
  previewToken?: string,
  base?: string
): string {
  if (!assetId) return ''
  const root = normalizeBase(base ?? activeSession.previewAddr)
  const tok = previewToken !== undefined ? previewToken : activeSession.previewToken
  const q = tok ? `?token=${encodeURIComponent(tok)}` : ''
  return `${root}/thumb/${encodeURIComponent(assetId)}${q}`
}

export function buildLocalFrameUrl(
  assetId: string,
  sec = 0.5,
  previewToken?: string,
  base?: string
): string {
  if (!assetId) return ''
  const root = normalizeBase(base ?? activeSession.previewAddr)
  const tok = previewToken !== undefined ? previewToken : activeSession.previewToken
  const safeSec = Number.isFinite(sec) && sec >= 0 ? sec : 0.5
  const params = new URLSearchParams({ t: String(Number(safeSec.toFixed(2))) })
  if (tok) params.set('token', tok)
  return `${root}/frame/${encodeURIComponent(assetId)}?${params.toString()}`
}

export async function uploadLocalVideo(
  file: Blob | File,
  previewToken?: string,
  base?: string
): Promise<LocalImportResult> {
  const tok = previewToken !== undefined ? previewToken : activeSession.previewToken
  if (!tok) {
    throw new Error('Chưa có mã xác thực cục bộ (preview_token). Vui lòng bật ShopeeVideo.exe.')
  }
  const resp = await fetch(`${normalizeBase(base ?? activeSession.previewAddr)}/local/import`, {
    method: 'POST',
    headers: {
      'X-Local-Token': tok,
      'Content-Type': 'application/octet-stream',
    },
    body: file,
  })
  const text = await resp.text()
  let parsed: Record<string, unknown> = {}
  if (text) {
    try {
      parsed = JSON.parse(text) as Record<string, unknown>
    } catch {
      parsed = { error: text }
    }
  }
  if (!resp.ok) {
    throw new Error(
      String(parsed.detail || parsed.message || parsed.error || `Không thể nhập video cục bộ (HTTP ${resp.status})`)
    )
  }
  return parsed as unknown as LocalImportResult
}
