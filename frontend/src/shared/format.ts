export function cn(...classes: (string | false | null | undefined)[]): string {
  return classes.filter(Boolean).join(' ')
}

const DISPLAY_JUNK_RE = /[\uFFFC\u200B-\u200F\u2060\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]+/g

export function cleanDisplayText(raw: string | null | undefined): string {
  if (!raw) return ''
  return String(raw).replace(DISPLAY_JUNK_RE, '').replace(/[ \t]{2,}/g, ' ').trim()
}

export interface SafeTextSegment {
  text: string
  bold: boolean
}

export function parseSafeBoldSegments(raw: string | null | undefined): SafeTextSegment[] {
  if (!raw) return []
  const normalized = String(raw)
    .replace(DISPLAY_JUNK_RE, '')
    .replace(/<br\s*\/?>/gi, ' ')
    .replace(/&nbsp;/gi, ' ')
    .replace(/&amp;/gi, '&')
    .replace(/&lt;/gi, '<')
    .replace(/&gt;/gi, '>')
    .replace(/&quot;/gi, '"')
    .replace(/&#39;/gi, "'")

  const segments: SafeTextSegment[] = []
  const boldRe = /<(b|strong)\b[^>]*>([\s\S]*?)<\/\1>/gi
  let lastIndex = 0
  let match: RegExpExecArray | null

  const pushCleaned = (chunk: string, bold: boolean) => {
    const stripped = chunk.replace(/<\/?[a-z][^>]*>/gi, '')
    if (stripped) segments.push({ text: stripped, bold })
  }

  while ((match = boldRe.exec(normalized)) !== null) {
    if (match.index > lastIndex) {
      pushCleaned(normalized.slice(lastIndex, match.index), false)
    }
    pushCleaned(match[2] ?? '', true)
    lastIndex = match.index + match[0].length
  }
  if (lastIndex < normalized.length) {
    pushCleaned(normalized.slice(lastIndex), false)
  }
  return segments
}

export function fmtCompact(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return '—'
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1).replace(/\.0$/, '')}M`
  if (n >= 1_000) return `${(n / 1_000).toFixed(1).replace(/\.0$/, '')}K`
  return n.toLocaleString('vi-VN')
}

export function fmtInt(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return '—'
  return Math.round(n).toLocaleString('vi-VN')
}

export function fmtVnd(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return '—'
  if (n >= 1_000_000) {
    return `${(n / 1_000_000).toFixed(2).replace(/\.?0+$/, '')}tr ₫`
  }
  return `${Math.round(n).toLocaleString('vi-VN')} ₫`
}

export function fmtVndFull(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return '—'
  return `${Math.round(n).toLocaleString('vi-VN')} ₫`
}

export function fmtBytes(bytes: number | null | undefined): string {
  if (!bytes || bytes <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  let i = 0
  let v = bytes
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024
    i++
  }
  return `${v.toFixed(i === 0 ? 0 : 1)} ${units[i]}`
}

export function fmtDuration(sec: number | null | undefined): string {
  if (sec == null || Number.isNaN(sec)) return '—'
  const total = Math.max(0, Math.round(sec))
  const m = Math.floor(total / 60)
  const s = total % 60
  return m > 0 ? `${m}:${String(s).padStart(2, '0')}` : `${s}s`
}

export function fmtDateOnly(iso: string | null | undefined, fallback = 'Không giới hạn'): string {
  if (!iso) return fallback
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return fallback
  const dd = String(d.getDate()).padStart(2, '0')
  const mm = String(d.getMonth() + 1).padStart(2, '0')
  const yyyy = d.getFullYear()
  return `${dd}/${mm}/${yyyy}`
}

export function fmtShortDateTime(isoOrSec: string | number | null | undefined): string {
  if (!isoOrSec) return '—'
  const d = typeof isoOrSec === 'number' ? new Date(isoOrSec * 1000) : new Date(isoOrSec)
  if (Number.isNaN(d.getTime())) return '—'
  const dd = String(d.getDate()).padStart(2, '0')
  const mm = String(d.getMonth() + 1).padStart(2, '0')
  const hh = String(d.getHours()).padStart(2, '0')
  const mi = String(d.getMinutes()).padStart(2, '0')
  return `${dd}/${mm} ${hh}:${mi}`
}

export function fmtRelativeTime(iso: string | null | undefined): string {
  if (!iso) return 'Chưa cập nhật'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  const diffMin = Math.round((Date.now() - d.getTime()) / 60000)
  if (diffMin < 1) return 'Vừa xong'
  if (diffMin < 60) return `${diffMin} phút trước`
  const diffHr = Math.round(diffMin / 60)
  if (diffHr < 24) return `${diffHr} giờ trước`
  const diffDay = Math.round(diffHr / 24)
  return `${diffDay} ngày trước`
}

export function toDatetimeLocalValue(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const pad = (x: number) => String(x).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export { safeExternalHttpUrl } from './url'
