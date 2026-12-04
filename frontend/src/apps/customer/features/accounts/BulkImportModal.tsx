import React from 'react'
import type { BulkImportAccountsResponse } from '@/api/queries/accounts'
import { cn } from '@/shared/format'
import { FormField, Textarea } from '@/shared/ui'

export interface ParsedBulkAccountLine {
  lineNumber: number
  raw: string
  name: string
  cookie: string
  proxy: string
  spcU: string
  valid: boolean
}

const COOKIE_PART_RE = /\bSPC_[A-Z0-9_]+\s*=|SPC_U=|SPC_ST=/i
const NO_PROXY_MARKER_RE = /^(?:no\s*proxy|none|direct|trực\s*tiếp|-+)$/i
const HTTP_PROXY_RE = /^https?:\/\/\S+$/i
const USER_AT_HOST_PROXY_RE = /^[^\s@]+:[^\s@]+@(?:[a-zA-Z0-9-]+\.)+[a-zA-Z0-9-]+:[1-9]\d{0,4}$/
const COLON_PROXY_RE = /^(?:[a-zA-Z0-9-]+\.)+[a-zA-Z0-9-]+:[1-9]\d{0,4}(?::[^\s:]+:.+)?$/
const SPC_U_EXTRACT_RE = /(?:^|;\s*)SPC_U\s*=\s*([^;\s]+)/i

function isCookieSegment(val: string): boolean {
  return COOKIE_PART_RE.test(val) || val.includes('SPC_')
}

function isProxySegment(val: string): boolean {
  if (!val || isCookieSegment(val)) return false
  return HTTP_PROXY_RE.test(val) || USER_AT_HOST_PROXY_RE.test(val) || COLON_PROXY_RE.test(val)
}

export function parseBulkAccountLine(line: string, lineNumber: number): ParsedBulkAccountLine {
  const rawParts = line.split('|').map((p) => p.trim())

  let cookie = ''
  let proxy = ''
  const nameCandidates: string[] = []

  for (const part of rawParts) {
    if (!part) continue
    if (!cookie && isCookieSegment(part)) {
      cookie = part
      continue
    }
    if (NO_PROXY_MARKER_RE.test(part)) {
      continue
    }
    if (!proxy && isProxySegment(part)) {
      proxy = part
      continue
    }
    nameCandidates.push(part)
  }

  if (!cookie && nameCandidates.length > 0) {
    cookie = nameCandidates.pop() || ''
  }

  const name = nameCandidates.join(' ').trim()
  const spcMatch = cookie.match(SPC_U_EXTRACT_RE)
  const spcU = spcMatch?.[1]?.trim() || ''

  return {
    lineNumber,
    raw: line,
    name,
    cookie,
    proxy,
    spcU,
    valid: Boolean(cookie && spcU),
  }
}

export function BulkImportModal({
  bulkLines,
  onBulkLinesChange,
  parsedBulkRows,
  bulkSummary,
  bulkResult,
}: {
  bulkLines: string
  onBulkLinesChange: (v: string) => void
  parsedBulkRows: ParsedBulkAccountLine[]
  bulkSummary: { total: number; withProxy: number; noProxy: number; missingCookie: number }
  bulkResult: BulkImportAccountsResponse | null
}) {
  return (
    <div className="flex flex-col gap-3.5" data-testid="account-bulk-import-panel">
      <FormField
        label="Danh sách tài khoản (mỗi dòng 1 tài khoản)"
        hint="Cú pháp: Proxy | Tên hiển thị | Cookie (có thể bỏ trống Proxy hoặc chỉ dán Cookie, tự nhận diện Proxy dạng ip:port:user:pass và http://...)"
        required
      >
        <Textarea
          rows={7}
          data-testid="account-bulk-textarea"
          value={bulkLines}
          onChange={(e) => onBulkLinesChange(e.target.value)}
          placeholder={
            '103.82.10.14:8080:user:pass | Shop Gia Dụng 01 | SPC_U=123456; SPC_ST=.xxx; ...\n' +
            'No proxy | Shop Thời Trang 02 | SPC_U=789012; SPC_ST=.yyy; ...\n' +
            'SPC_U=345678; SPC_ST=.zzz; ...'
          }
          className="font-mono text-[11.5px] leading-relaxed"
        />
      </FormField>

      {bulkSummary.total > 0 && (
        <div
          data-testid="account-bulk-preview"
          className="rounded-xl border border-line bg-surface-subtle/60 p-3 text-[12px]"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold text-ink">
              Nhận diện {bulkSummary.total} tài khoản
            </span>
            <div className="flex flex-wrap items-center gap-2 font-mono text-[11.5px] text-ink-muted tabular-nums">
              <span className="text-emerald-700">{bulkSummary.withProxy} có Proxy</span>
              <span>·</span>
              <span>{bulkSummary.noProxy} No proxy</span>
              {bulkSummary.missingCookie > 0 && (
                <>
                  <span>·</span>
                  <span className="font-semibold text-red-600">
                    {bulkSummary.missingCookie} thiếu SPC_U
                  </span>
                </>
              )}
            </div>
          </div>
          <div className="mt-2 max-h-36 divide-y divide-line-subtle overflow-y-auto rounded-lg border border-line-subtle bg-surface">
            {parsedBulkRows.slice(0, 20).map((row) => (
              <div
                key={row.lineNumber}
                className="grid grid-cols-[28px_minmax(0,1fr)_minmax(0,1.1fr)_96px] items-center gap-2 px-2.5 py-1.5 text-[11.5px]"
              >
                <span className="font-mono text-ink-faint">#{row.lineNumber}</span>
                <span className="truncate font-medium text-ink">
                  {row.name || (row.spcU ? `Shopee ${row.spcU}` : '—')}
                </span>
                <span
                  className={cn(
                    'truncate font-mono',
                    row.proxy ? 'text-ink-secondary' : 'text-ink-muted'
                  )}
                  title={row.proxy || 'No proxy'}
                >
                  {row.proxy || 'No proxy'}
                </span>
                <span
                  className={cn(
                    'truncate text-right font-mono',
                    row.valid ? 'text-emerald-700' : 'text-red-600'
                  )}
                >
                  {row.spcU ? `UID ${row.spcU}` : 'Thiếu SPC_U'}
                </span>
              </div>
            ))}
            {parsedBulkRows.length > 20 && (
              <div className="px-2.5 py-1.5 text-center text-[11px] text-ink-muted">
                ...và {parsedBulkRows.length - 20} dòng khác
              </div>
            )}
          </div>
        </div>
      )}

      {bulkResult && (
        <div
          data-testid="account-bulk-result"
          className="rounded-xl border border-line bg-surface-subtle/60 p-3 text-[12.5px]"
        >
          <div className="font-semibold text-ink">
            Kết quả nhập: <span className="text-emerald-700">{bulkResult.created_count} thành công</span> ·{' '}
            <span className="text-red-600">{bulkResult.failed_count} thất bại</span>
          </div>
          {bulkResult.results.some((r) => !r.ok) && (
            <div className="mt-2 max-h-36 space-y-1 overflow-y-auto text-[12px]">
              {bulkResult.results
                .filter((r) => !r.ok)
                .map((r) => (
                  <div key={r.index} className="text-red-700">
                    Dòng #{r.index + 1}: {r.error_message || r.error_code || 'Lỗi không xác định'}
                  </div>
                ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
