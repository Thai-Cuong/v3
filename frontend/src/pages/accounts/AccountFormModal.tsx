import React, { useEffect, useMemo, useState } from 'react'
import { AlertCircle, AlertTriangle, CheckCircle2, Globe, XCircle } from 'lucide-react'
import { ApiError } from '@/api/client'
import {
  useBulkImportAccounts,
  useCreateAccount,
  useParseCookie,
  useTestProxy,
  useUpdateAccount,
  type AccountPerfRange,
  type BulkImportAccountsResponse,
  type CreateAccountRequest,
  type ParseCookieResponse,
  type ShopeeAccountRow,
  type UpdateAccountRequest,
} from '@/api/queries/accounts'
import { useAuth } from '@/shared/authContext'
import { cn, fmtShortDateTime } from '@/shared/format'
import {
  Button,
  Dialog,
  FormField,
  Input,
  SegmentedControl,
  Select,
  Textarea,
} from '@/components/ui'

export const SHOPEE_WHITELIST_KEYS = [
  'SPC_U',
  'SPC_ST',
  'SPC_F',
  'SPC_CLIENTID',
  'SPC_EC',
  'csrftoken',
] as const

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

/**
 * Smart bulk line parser.
 * Preferred format: `Proxy | Tên hiển thị | Cookie`
 * Also auto-detects:
 * - `| Tên hiển thị | Cookie` or `No proxy | Tên hiển thị | Cookie`
 * - `Tên hiển thị | Cookie | Proxy`
 * - `Proxy | Cookie` or `Cookie | Proxy`
 * - `Tên hiển thị | Cookie`
 * - `Cookie`
 */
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

  // Fallback: if no segment matched SPC_ pattern, treat the last non-proxy segment as cookie so backend returns a clear validation error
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

export function formatAccountApiError(err: unknown): string {
  if (err instanceof ApiError) {
    const details = err.details || {}
    const maskedEmail = typeof details.owner_email_masked === 'string' ? details.owner_email_masked : ''
    const spcU = typeof details.spc_u === 'string' ? details.spc_u : ''
    const cooldownUntil = typeof details.cooldown_until === 'string' ? details.cooldown_until : ''

    switch (err.code) {
      case 'SHOPEE_UID_ALREADY_BOUND':
        return maskedEmail
          ? `Tài khoản Shopee${spcU ? ` (${spcU})` : ''} đã liên kết với người dùng khác (${maskedEmail}). Vui lòng liên hệ hỗ trợ.`
          : err.message || 'Tài khoản Shopee này đã liên kết với người dùng khác.'
      case 'SHOPEE_UID_DUPLICATE_IN_WORKSPACE':
        return `Tài khoản Shopee${spcU ? ` (${spcU})` : ''} đã có trong danh sách của bạn.`
      case 'SHOPEE_UID_MISMATCH':
        return 'Cookie mới không khớp với tài khoản Shopee hiện tại. Vui lòng dán đúng Cookie của tài khoản này.'
      case 'SHOPEE_UID_COOLDOWN':
        return `Tài khoản Shopee đang trong thời gian chờ 24h sau khi gỡ${cooldownUntil ? ` (đến ${fmtShortDateTime(cooldownUntil)})` : ''}.`
      case 'ACCOUNT_LIMIT_REACHED':
        return err.message || 'Bạn đã đạt giới hạn số tài khoản Shopee của gói hiện tại.'
      default:
        return err.message || `Có lỗi xảy ra (HTTP ${err.status})`
    }
  }
  return err instanceof Error ? err.message : 'Có lỗi xảy ra, vui lòng thử lại.'
}

export default function AccountFormModal({
  open,
  onOpenChange,
  editing,
  initialMode = 'single',
  defaultDailyQuota = 50,
  defaultPerfRange = '7d',
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  editing: ShopeeAccountRow | null
  initialMode?: 'single' | 'bulk'
  defaultDailyQuota?: number
  defaultPerfRange?: AccountPerfRange
}) {
  const { pushToast } = useAuth()

  const parseCookieMutation = useParseCookie()
  const testProxyMutation = useTestProxy()
  const createAccountMutation = useCreateAccount()
  const updateAccountMutation = useUpdateAccount()
  const bulkImportMutation = useBulkImportAccounts()

  const [mode, setMode] = useState<'single' | 'bulk'>(initialMode)
  const [name, setName] = useState('')
  const [cookieInput, setCookieInput] = useState('')
  const [egressMode, setEgressMode] = useState<'pc_tunnel' | 'proxy'>('pc_tunnel')
  const [proxyUrl, setProxyUrl] = useState('')
  const [proxyDirty, setProxyDirty] = useState(false)
  const [dailyQuota, setDailyQuota] = useState(String(defaultDailyQuota))
  const [perfRange, setPerfRange] = useState<AccountPerfRange>(defaultPerfRange)
  const [noCartPolicy, setNoCartPolicy] = useState<'inherit' | 'block' | 'post_without_cart'>('inherit')
  const [notes, setNotes] = useState('')

  // Bulk import state
  const [bulkLines, setBulkLines] = useState('')
  const [bulkResult, setBulkResult] = useState<BulkImportAccountsResponse | null>(null)

  // Live parse & proxy test & error banner
  const [parseInfo, setParseInfo] = useState<ParseCookieResponse | null>(null)
  const [parseError, setParseError] = useState('')
  const [proxyTestMsg, setProxyTestMsg] = useState<string | null>(null)
  const [proxyTestError, setProxyTestError] = useState(false)
  const [submitError, setSubmitError] = useState('')

  useEffect(() => {
    if (!open) return
    setMode(editing ? 'single' : initialMode)
    setParseInfo(null)
    setParseError('')
    setProxyTestMsg(null)
    setProxyTestError(false)
    setSubmitError('')
    setBulkLines('')
    setBulkResult(null)
    setProxyDirty(false)

    if (editing) {
      setName(editing.name || '')
      setCookieInput('')
      setEgressMode(editing.egress_mode === 'proxy' || editing.proxy_url ? 'proxy' : 'pc_tunnel')
      setProxyUrl(editing.proxy_url || '')
      setDailyQuota(String(editing.daily_quota ?? defaultDailyQuota))
      setPerfRange(
        editing.perf_range === 'yesterday' ? '2d' : editing.perf_range || defaultPerfRange
      )
      setNoCartPolicy(editing.no_cart_policy || 'inherit')
      setNotes(editing.notes || '')
    } else {
      setName('')
      setCookieInput('')
      setEgressMode('pc_tunnel')
      setProxyUrl('')
      setDailyQuota(String(defaultDailyQuota))
      setPerfRange(defaultPerfRange === 'yesterday' ? '2d' : defaultPerfRange)
      setNoCartPolicy('inherit')
      setNotes('')
    }
  }, [open, editing, initialMode, defaultDailyQuota, defaultPerfRange])

  // Debounced instant cookie parse (250ms)
  useEffect(() => {
    if (!open || mode !== 'single') return
    const trimmed = cookieInput.trim()
    if (!trimmed) {
      setParseInfo(null)
      setParseError('')
      return
    }
    let cancelled = false
    const timer = window.setTimeout(() => {
      void parseCookieMutation
        .mutateAsync({ cookie: trimmed })
        .then((res) => {
          if (cancelled) return
          setParseInfo(res)
          setParseError('')
        })
        .catch((err) => {
          if (cancelled) return
          setParseInfo(null)
          setParseError(formatAccountApiError(err))
        })
    }, 250)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cookieInput, open, mode])

  const parsedBulkRows = useMemo<ParsedBulkAccountLine[]>(() => {
    const rawLines = bulkLines
      .split(/\r?\n/)
      .map((l) => l.trim())
      .filter(Boolean)
    return rawLines.map((line, idx) => parseBulkAccountLine(line, idx + 1))
  }, [bulkLines])

  const bulkSummary = useMemo(() => {
    let withProxy = 0
    let noProxy = 0
    let missingCookie = 0
    for (const row of parsedBulkRows) {
      if (row.proxy) withProxy += 1
      else noProxy += 1
      if (!row.valid) missingCookie += 1
    }
    return { total: parsedBulkRows.length, withProxy, noProxy, missingCookie }
  }, [parsedBulkRows])

  const handleTestProxy = async () => {
    if (!proxyUrl.trim()) {
      pushToast('warning', 'Vui lòng nhập thông tin Proxy trước khi kiểm tra.')
      return
    }
    setProxyTestMsg(null)
    setProxyTestError(false)
    try {
      const res = await testProxyMutation.mutateAsync({ proxy_url: proxyUrl.trim() })
      if (!res.ok || res.proxy_status === 'ERROR') {
        setProxyTestError(true)
        setProxyTestMsg(res.error || 'Proxy không phản hồi hoặc sai thông tin đăng nhập.')
      } else if (res.proxy_status === 'DIRECT') {
        setProxyTestMsg('No proxy (Dùng mạng máy tính)')
      } else {
        const ispPart = res.proxy_isp ? ` (${res.proxy_isp})` : ''
        const latencyPart = res.proxy_latency_ms ? ` · ${res.proxy_latency_ms}ms` : ''
        setProxyTestMsg(`Kết nối tốt · IP ${res.proxy_ip || '—'}${ispPart}${latencyPart}`)
      }
    } catch (err) {
      setProxyTestError(true)
      setProxyTestMsg(formatAccountApiError(err))
    }
  }

  const handleSubmit = async (e?: React.FormEvent) => {
    if (e) e.preventDefault()
    setSubmitError('')

    if (!editing && mode === 'bulk') {
      if (parsedBulkRows.length === 0) {
        setSubmitError('Vui lòng dán ít nhất 1 dòng tài khoản để nhập.')
        return
      }
      const parsedQuota = Number(dailyQuota)
      const safeQuota = Number.isFinite(parsedQuota) && parsedQuota >= 1 ? parsedQuota : null

      const items: CreateAccountRequest[] = parsedBulkRows.map((row) => ({
        name: row.name,
        cookie: row.cookie,
        egress_mode: row.proxy ? 'proxy' : 'pc_tunnel',
        proxy_url: row.proxy || null,
        daily_quota: safeQuota,
        perf_range: perfRange,
        no_cart_policy: noCartPolicy,
        notes: '',
        enabled: true,
        min_interval_sec: 0,
        requires_approval: false,
      }))

      try {
        const res = await bulkImportMutation.mutateAsync({ items })
        setBulkResult(res)
        if (res.created_count > 0) {
          pushToast(
            res.failed_count > 0 ? 'warning' : 'success',
            `Đã nhập ${res.created_count} tài khoản${res.failed_count > 0 ? `, ${res.failed_count} dòng lỗi` : ''}.`
          )
        } else {
          setSubmitError(`Không nhập được tài khoản nào (${res.failed_count} dòng lỗi).`)
        }
        if (res.failed_count === 0) {
          onOpenChange(false)
        }
      } catch (err) {
        setSubmitError(formatAccountApiError(err))
      }
      return
    }

    if (!editing && !cookieInput.trim()) {
      setSubmitError('Vui lòng dán chuỗi Cookie Shopee hợp lệ.')
      return
    }

    const parsedQuota = Number(dailyQuota)
    const safeQuota = Number.isFinite(parsedQuota) && parsedQuota >= 1 ? parsedQuota : null

    try {
      if (editing) {
        const trimmedProxy = proxyUrl.trim()
        const initialProxy = (editing.proxy_url || '').trim()
        const isUnchangedProxy =
          egressMode === 'proxy' &&
          (!proxyDirty || (trimmedProxy === initialProxy && trimmedProxy.includes('***:***')))

        const updateBody: Partial<UpdateAccountRequest> = {
          name: name.trim() || editing.name,
          cookie: cookieInput.trim() || undefined,
          egress_mode: egressMode,
          daily_quota: safeQuota,
          perf_range: perfRange,
          no_cart_policy: noCartPolicy,
          notes: notes.trim(),
        }
        if (egressMode === 'pc_tunnel') {
          if (initialProxy || proxyDirty) {
            updateBody.proxy_url = ''
          }
        } else if (!isUnchangedProxy) {
          updateBody.proxy_url = trimmedProxy
        }

        await updateAccountMutation.mutateAsync({
          accountId: editing.id,
          body: updateBody,
        })
        pushToast('success', `Đã lưu tài khoản "${name.trim() || editing.name}"`)
      } else {
        await createAccountMutation.mutateAsync({
          name: name.trim(),
          cookie: cookieInput.trim(),
          egress_mode: egressMode,
          proxy_url: egressMode === 'proxy' ? proxyUrl.trim() || null : null,
          daily_quota: safeQuota,
          perf_range: perfRange,
          no_cart_policy: noCartPolicy,
          notes: notes.trim(),
          enabled: true,
          min_interval_sec: 0,
          requires_approval: false,
        })
        pushToast('success', `Đã thêm tài khoản "${name.trim() || 'Shopee'}"`)
      }
      onOpenChange(false)
    } catch (err) {
      setSubmitError(formatAccountApiError(err))
    }
  }

  const busy =
    createAccountMutation.isPending ||
    updateAccountMutation.isPending ||
    bulkImportMutation.isPending

  const renderUidWarning = () => {
    if (!parseInfo) return null
    if (submitError && parseInfo.uid_status !== 'REBIND_SELF') return null
    if (
      parseInfo.uid_status === 'DUPLICATE_IN_WORKSPACE' &&
      editing &&
      parseInfo.spc_u &&
      parseInfo.spc_u === editing.spc_u
    ) {
      return null
    }
    if (parseInfo.uid_status === 'DUPLICATE_IN_WORKSPACE') {
      return (
        <div
          data-testid="parse-cookie-uid-warning"
          className="mt-2 flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12px] text-red-700"
        >
          <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <span>Tài khoản Shopee ({parseInfo.spc_u}) đã có trong danh sách của bạn.</span>
        </div>
      )
    }
    if (parseInfo.uid_status === 'BOUND_OTHER_USER') {
      return (
        <div
          data-testid="parse-cookie-uid-warning"
          className="mt-2 flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12px] text-red-700"
        >
          <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <span>
            Tài khoản Shopee ({parseInfo.spc_u}) đã liên kết với người dùng khác (
            <strong>{parseInfo.owner_email_masked || 'ẩn'}</strong>).
          </span>
        </div>
      )
    }
    if (parseInfo.uid_status === 'COOLDOWN_OTHER_USER') {
      return (
        <div
          data-testid="parse-cookie-uid-warning"
          className="mt-2 flex items-start gap-2 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-[12px] text-amber-900"
        >
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700" />
          <span>
            Tài khoản Shopee ({parseInfo.spc_u}) đang trong thời gian chờ 24h
            {parseInfo.cooldown_until ? ` (đến ${fmtShortDateTime(parseInfo.cooldown_until)})` : ''}.
          </span>
        </div>
      )
    }
    if (parseInfo.uid_status === 'REBIND_SELF') {
      return (
        <div
          data-testid="parse-cookie-uid-warning"
          className="mt-2 flex items-start gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-[12px] text-emerald-800"
        >
          <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-600" />
          <span>Tài khoản này từng thuộc về bạn và có thể thêm lại ngay.</span>
        </div>
      )
    }
    return null
  }

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={editing ? `Sửa tài khoản — ${editing.name}` : 'Thêm tài khoản Shopee'}
      size="lg"
      footer={
        <>
          <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
            Hủy
          </Button>
          <Button
            type="button"
            variant="primary"
            data-testid="account-form-submit"
            loading={busy}
            onClick={() => void handleSubmit()}
          >
            {editing ? 'Lưu' : mode === 'bulk' ? 'Nhập danh sách' : 'Thêm tài khoản'}
          </Button>
        </>
      }
    >
      <form onSubmit={(e) => void handleSubmit(e)} className="flex flex-col gap-4" data-testid="account-form-modal">
        {!editing && (
          <div className="flex items-center justify-between">
            <SegmentedControl
              value={mode}
              onChange={(v) => {
                setMode(v)
                setSubmitError('')
                setBulkResult(null)
              }}
              options={[
                { value: 'single', label: 'Thêm 1 tài khoản' },
                { value: 'bulk', label: 'Nhập nhiều tài khoản' },
              ]}
            />
          </div>
        )}

        {submitError && (
          <div
            data-testid="account-form-error"
            className="flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-[12.5px] text-red-700"
          >
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
            <span>{submitError}</span>
          </div>
        )}

        {!editing && mode === 'bulk' ? (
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
                onChange={(e) => {
                  setBulkLines(e.target.value)
                  if (submitError) setSubmitError('')
                }}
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
        ) : (
          <>
            <FormField label="Tên tài khoản">
              <Input
                data-testid="account-name-input"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Ví dụ: Shop Gia Dụng 01"
              />
            </FormField>

            <FormField
              label={editing ? 'Cookie mới (để trống nếu giữ nguyên)' : 'Cookie Shopee'}
              hint="Dán chuỗi Cookie có chứa SPC_U và SPC_ST."
              required={!editing}
            >
              <Textarea
                rows={3}
                data-testid="account-cookie-input"
                value={cookieInput}
                onChange={(e) => {
                  setCookieInput(e.target.value)
                  if (submitError) setSubmitError('')
                }}
                placeholder="SPC_U=...; SPC_ST=..."
                className="font-mono text-xs"
              />
            </FormField>

            {(parseInfo || parseError) && (
              <div className="rounded-xl border border-line bg-surface-subtle/60 p-3 text-[12px]">
                {parseError ? (
                  <div className="text-red-700">{parseError}</div>
                ) : parseInfo ? (
                  <div>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="font-medium text-ink-muted">UID Shopee:</span>
                        <span
                          data-testid="parse-cookie-spc-u"
                          className="rounded bg-surface px-2 py-0.5 font-mono font-semibold text-ink"
                        >
                          {parseInfo.spc_u || 'Không tìm thấy'}
                        </span>
                      </div>
                      <span
                        className={cn(
                          'font-semibold',
                          parseInfo.has_spc_st ? 'text-emerald-700' : 'text-red-600'
                        )}
                      >
                        {parseInfo.has_spc_st ? 'Cookie hợp lệ' : 'Thiếu SPC_ST'}
                      </span>
                    </div>

                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {SHOPEE_WHITELIST_KEYS.map((k) => {
                        const present = parseInfo.whitelist_keys.includes(k)
                        return (
                          <span
                            key={k}
                            className={cn(
                              'rounded px-1.5 py-0.5 font-mono text-[11px]',
                              present
                                ? 'bg-emerald-100 text-emerald-800'
                                : 'bg-surface text-ink-faint line-through'
                            )}
                          >
                            {k}
                          </span>
                        )
                      })}
                    </div>

                    {renderUidWarning()}

                    {parseInfo.warnings.length > 0 && (
                      <ul className="mt-2 list-disc pl-4 text-amber-800">
                        {parseInfo.warnings.map((w, idx) => (
                          <li key={idx}>{w}</li>
                        ))}
                      </ul>
                    )}
                  </div>
                ) : null}
              </div>
            )}

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <FormField label="Số bài / ngày">
                <Input
                  type="number"
                  min={1}
                  max={200}
                  data-testid="account-daily-quota-input"
                  value={dailyQuota}
                  onChange={(e) => setDailyQuota(e.target.value)}
                  placeholder="50"
                />
              </FormField>

              <FormField label="Thống kê hiệu suất">
                <Select
                  value={perfRange}
                  onChange={(e) => setPerfRange(e.target.value as AccountPerfRange)}
                >
                  <option value="2d">2 ngày gần nhất</option>
                  <option value="7d">7 ngày</option>
                  <option value="30d">30 ngày</option>
                </Select>
              </FormField>
            </div>

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <FormField label="Proxy">
                <Select
                  data-testid="account-egress-select"
                  value={egressMode}
                  onChange={(e) => setEgressMode(e.target.value as 'pc_tunnel' | 'proxy')}
                >
                  <option value="pc_tunnel">No proxy (Dùng mạng máy tính)</option>
                  <option value="proxy">Dùng Proxy riêng</option>
                </Select>
              </FormField>

              <FormField label="Khi không có giỏ">
                <Select
                  value={noCartPolicy}
                  onChange={(e) =>
                    setNoCartPolicy(e.target.value as 'inherit' | 'block' | 'post_without_cart')
                  }
                >
                  <option value="inherit">Theo cài đặt chung</option>
                  <option value="block">Không đăng</option>
                  <option value="post_without_cart">Vẫn đăng (không giỏ)</option>
                </Select>
              </FormField>
            </div>

            {egressMode === 'proxy' && (
              <FormField label="Thông tin Proxy">
                <div className="flex gap-2">
                  <Input
                    data-testid="account-proxy-input"
                    value={proxyUrl}
                    onChange={(e) => {
                      setProxyUrl(e.target.value)
                      setProxyDirty(true)
                    }}
                    placeholder="ip:port:user:pass hoặc http://user:pass@ip:port"
                    className="font-mono text-xs"
                  />
                  <Button
                    type="button"
                    variant="secondary"
                    data-testid="account-test-proxy-btn"
                    loading={testProxyMutation.isPending}
                    onClick={() => void handleTestProxy()}
                  >
                    <Globe className="h-3.5 w-3.5" /> Kiểm tra
                  </Button>
                </div>
                {proxyTestMsg && (
                  <span
                    data-testid="account-proxy-test-result"
                    className={cn(
                      'mt-1 text-[12px] font-medium',
                      proxyTestError ? 'text-red-600' : 'text-emerald-700'
                    )}
                  >
                    {proxyTestMsg}
                  </span>
                )}
              </FormField>
            )}
          </>
        )}
      </form>
    </Dialog>
  )
}
