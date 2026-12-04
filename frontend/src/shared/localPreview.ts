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

export interface LocalHealthProbeResult {
  ok: boolean
  machine_id: string
  version: string
  base: string
}

let activeSession: LocalPreviewSession = {
  previewAddr: DEFAULT_LOCAL_PREVIEW_BASE,
  previewToken: '',
}

export function normalizeBase(base?: string): string {
  const raw = (base || '').trim()
  if (!raw) return DEFAULT_LOCAL_PREVIEW_BASE
  try {
    const parsed = new URL(raw)
    const host = parsed.hostname.toLowerCase()
    const portNum = parsed.port ? Number(parsed.port) : 0
    if (
      parsed.protocol === 'http:' &&
      (host === '127.0.0.1' || host === 'localhost') &&
      !parsed.username &&
      !parsed.password &&
      (parsed.pathname === '' || parsed.pathname === '/') &&
      !parsed.search &&
      !parsed.hash &&
      Number.isInteger(portNum) &&
      portNum >= 1 &&
      portNum <= 65535
    ) {
      return `http://${host}:${portNum}`
    }
  } catch {
    // Fall back safely to default loopback origin
  }
  return DEFAULT_LOCAL_PREVIEW_BASE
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

export async function probeLocalDesktopHealth(base?: string): Promise<LocalHealthProbeResult> {
  const root = normalizeBase(base || activeSession.previewAddr)
  const ctl = new AbortController()
  const timer = window.setTimeout(() => ctl.abort(), 1500)
  try {
    const resp = await fetch(`${root}/health`, {
      signal: ctl.signal,
    })
    if (!resp.ok) {
      return { ok: false, machine_id: '', version: '', base: root }
    }
    const data = (await resp.json().catch(() => ({}))) as Record<string, unknown>
    return {
      ok: true,
      machine_id: typeof data.machine_id === 'string' ? data.machine_id.trim() : '',
      version: typeof data.version === 'string' ? data.version.trim() : '',
      base: root,
    }
  } catch {
    return { ok: false, machine_id: '', version: '', base: root }
  } finally {
    window.clearTimeout(timer)
  }
}

export async function checkLocalPreviewOnline(base?: string): Promise<boolean> {
  const res = await probeLocalDesktopHealth(base)
  return res.ok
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
  const ctl = new AbortController()
  const timer = window.setTimeout(() => ctl.abort(), 5 * 60 * 1000)
  let resp: Response
  try {
    resp = await fetch(`${normalizeBase(base ?? activeSession.previewAddr)}/local/import`, {
      method: 'POST',
      headers: {
        'X-Local-Token': tok,
        'Content-Type': 'application/octet-stream',
      },
      body: file,
      signal: ctl.signal,
    })
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') {
      throw new Error('Quá thời gian tải video cục bộ (5 phút). Vui lòng thử lại.')
    }
    throw new Error(
      'Không thể kết nối tới ShopeeVideo.exe cục bộ (127.0.0.1). Hãy kiểm tra app đang mở và trình duyệt cho phép truy cập mạng nội bộ.'
    )
  } finally {
    window.clearTimeout(timer)
  }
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
