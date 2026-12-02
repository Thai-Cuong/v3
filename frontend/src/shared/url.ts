/**
 * Validate external URLs before rendering them in `<a href>` sinks.
 * Only permits explicit `http:` and `https:` schemes, rejecting `javascript:`,
 * `data:`, `vbscript:`, protocol-relative, and malformed URLs.
 */
export function safeExternalHttpUrl(raw?: string | null): string | undefined {
  if (typeof raw !== 'string') return undefined
  const trimmed = raw.trim()
  if (!trimmed) return undefined
  try {
    const parsed = new URL(trimmed)
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
      return parsed.toString()
    }
    return undefined
  } catch {
    return undefined
  }
}
