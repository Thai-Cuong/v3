import React, { useEffect, useMemo, useState } from 'react'
import { AlertCircle } from 'lucide-react'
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
import { useShellUI } from '@/apps/customer/shell/ShellUIProvider'
import { Button, Dialog, SegmentedControl } from '@/shared/ui'
import {
  BulkImportModal,
  parseBulkAccountLine,
  type ParsedBulkAccountLine,
} from './BulkImportModal'
import {
  CookieProxySection,
  SHOPEE_WHITELIST_KEYS,
  formatAccountApiError,
} from './CookieProxySection'

export { SHOPEE_WHITELIST_KEYS, formatAccountApiError, parseBulkAccountLine }
export type { ParsedBulkAccountLine }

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
  const { pushToast } = useShellUI()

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

  const [bulkLines, setBulkLines] = useState('')
  const [bulkResult, setBulkResult] = useState<BulkImportAccountsResponse | null>(null)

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
          <BulkImportModal
            bulkLines={bulkLines}
            onBulkLinesChange={(v) => {
              setBulkLines(v)
              if (submitError) setSubmitError('')
            }}
            parsedBulkRows={parsedBulkRows}
            bulkSummary={bulkSummary}
            bulkResult={bulkResult}
          />
        ) : (
          <CookieProxySection
            editing={editing}
            name={name}
            onNameChange={setName}
            cookieInput={cookieInput}
            onCookieInputChange={(v) => {
              setCookieInput(v)
              if (submitError) setSubmitError('')
            }}
            parseInfo={parseInfo}
            parseError={parseError}
            submitError={submitError}
            dailyQuota={dailyQuota}
            onDailyQuotaChange={setDailyQuota}
            perfRange={perfRange}
            onPerfRangeChange={setPerfRange}
            egressMode={egressMode}
            onEgressModeChange={setEgressMode}
            noCartPolicy={noCartPolicy}
            onNoCartPolicyChange={setNoCartPolicy}
            proxyUrl={proxyUrl}
            onProxyUrlChange={(v) => {
              setProxyUrl(v)
              setProxyDirty(true)
            }}
            proxyTestPending={testProxyMutation.isPending}
            proxyTestMsg={proxyTestMsg}
            proxyTestError={proxyTestError}
            onTestProxy={() => void handleTestProxy()}
          />
        )}
      </form>
    </Dialog>
  )
}
