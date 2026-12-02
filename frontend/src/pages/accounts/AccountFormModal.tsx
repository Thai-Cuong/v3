import React, { useEffect, useState } from 'react'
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

export function formatAccountApiError(err: unknown): string {
  if (err instanceof ApiError) {
    const details = err.details || {}
    const maskedEmail = typeof details.owner_email_masked === 'string' ? details.owner_email_masked : ''
    const spcU = typeof details.spc_u === 'string' ? details.spc_u : ''
    const cooldownUntil = typeof details.cooldown_until === 'string' ? details.cooldown_until : ''

    switch (err.code) {
      case 'SHOPEE_UID_ALREADY_BOUND':
        return maskedEmail
          ? `UID Shopee${spcU ? ` (${spcU})` : ''} đã thuộc về tài khoản khác (${maskedEmail}). Vui lòng liên hệ Quản trị viên để mở khóa.`
          : err.message || 'UID Shopee này đã thuộc về người dùng khác.'
      case 'SHOPEE_UID_DUPLICATE_IN_WORKSPACE':
        return `UID Shopee${spcU ? ` (${spcU})` : ''} đã tồn tại trong danh sách tài khoản của bạn.`
      case 'SHOPEE_UID_MISMATCH':
        return 'Cookie cập nhật không khớp UID Shopee (SPC_U) ban đầu. Mỗi tài khoản bị khóa cứng 1 UID với 1 hồ sơ thiết bị 76B.'
      case 'SHOPEE_UID_COOLDOWN':
        return `UID Shopee đang trong thời gian chờ 24h sau khi gỡ bỏ${cooldownUntil ? ` (đến ${fmtShortDateTime(cooldownUntil)})` : ''}.`
      case 'ACCOUNT_LIMIT_REACHED':
        return err.message || 'Bạn đã đạt giới hạn số lượng tài khoản Shopee của gói dịch vụ hiện tại.'
      default:
        return err.message || `Yêu cầu thất bại (HTTP ${err.status})`
    }
  }
  return err instanceof Error ? err.message : 'Đã xảy ra lỗi không xác định.'
}

export default function AccountFormModal({
  open,
  onOpenChange,
  editing,
  initialMode = 'single',
  defaultDailyQuota = 2,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  editing: ShopeeAccountRow | null
  initialMode?: 'single' | 'bulk'
  defaultDailyQuota?: number
}) {
  const { pushToast } = useAuth()

  const parseCookieMutation = useParseCookie()
  const testProxyMutation = useTestProxy()
  const createAccountMutation = useCreateAccount()
  const updateAccountMutation = useUpdateAccount()
  const bulkImportMutation = useBulkImportAccounts()

  const [mode, setMode] = useState<'single' | 'bulk'>(initialMode)
  const [name, setName] = useState('')
  const [groupName, setGroupName] = useState('')
  const [cookieInput, setCookieInput] = useState('')
  const [egressMode, setEgressMode] = useState<'pc_tunnel' | 'proxy'>('pc_tunnel')
  const [proxyUrl, setProxyUrl] = useState('')
  const [proxyDirty, setProxyDirty] = useState(false)
  const [dailyQuota, setDailyQuota] = useState(String(defaultDailyQuota))
  const [perfRange, setPerfRange] = useState<AccountPerfRange>('30d')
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
      setGroupName(editing.group_name || '')
      setCookieInput('')
      setEgressMode(editing.egress_mode === 'proxy' || editing.proxy_url ? 'proxy' : 'pc_tunnel')
      setProxyUrl(editing.proxy_url || '')
      setDailyQuota(String(editing.daily_quota ?? defaultDailyQuota))
      setPerfRange(editing.perf_range || '30d')
      setNoCartPolicy(editing.no_cart_policy || 'inherit')
      setNotes(editing.notes || '')
    } else {
      setName('')
      setGroupName('')
      setCookieInput('')
      setEgressMode('pc_tunnel')
      setProxyUrl('')
      setDailyQuota(String(defaultDailyQuota))
      setPerfRange('30d')
      setNoCartPolicy('inherit')
      setNotes('')
    }
  }, [open, editing, initialMode, defaultDailyQuota])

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

  const handleTestProxy = async () => {
    if (!proxyUrl.trim()) {
      pushToast('warning', 'Vui lòng nhập địa chỉ Proxy trước khi kiểm tra')
      return
    }
    setProxyTestMsg(null)
    setProxyTestError(false)
    try {
      const res = await testProxyMutation.mutateAsync({ proxy_url: proxyUrl.trim() })
      if (!res.ok || res.proxy_status === 'ERROR') {
        setProxyTestError(true)
        setProxyTestMsg(res.error || 'Proxy không phản hồi hoặc sai thông tin đăng nhập')
      } else if (res.proxy_status === 'DIRECT') {
        setProxyTestMsg('Kết nối trực tiếp (không dùng Proxy)')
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
      const lines = bulkLines
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter(Boolean)
      if (lines.length === 0) {
        setSubmitError('Vui lòng dán ít nhất 1 dòng Cookie để nhập hàng loạt.')
        return
      }
      const items: CreateAccountRequest[] = lines.map((line) => {
        const parts = line.split('|').map((p) => p.trim())
        const hasName = parts.length >= 2 && !parts[0].includes('SPC_')
        const itemName = hasName ? parts[0] : ''
        const itemCookie = hasName ? parts[1] : parts[0]
        const itemProxy = hasName ? parts[2] || '' : parts[1] || ''
        return {
          name: itemName,
          cookie: itemCookie,
          group_name: groupName.trim(),
          egress_mode: itemProxy ? 'proxy' : egressMode,
          proxy_url: itemProxy || (egressMode === 'proxy' ? proxyUrl.trim() || null : null),
          daily_quota: Number(dailyQuota) > 0 ? Number(dailyQuota) : null,
          perf_range: perfRange,
          no_cart_policy: noCartPolicy,
          notes: '',
          enabled: true,
          min_interval_sec: 0,
          requires_approval: false,
        }
      })

      try {
        const res = await bulkImportMutation.mutateAsync({ items })
        setBulkResult(res)
        if (res.created_count > 0) {
          pushToast(
            res.failed_count > 0 ? 'warning' : 'success',
            `Nhập hàng loạt hoàn tất: ${res.created_count} thành công, ${res.failed_count} thất bại.`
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
      setSubmitError('Vui lòng dán chuỗi Cookie Mobile có chứa SPC_U và SPC_ST.')
      return
    }

    const parsedQuota = Number(dailyQuota)
    const safeQuota = Number.isFinite(parsedQuota) && parsedQuota >= 1 ? parsedQuota : null

    try {
      if (editing) {
        const trimmedProxy = proxyUrl.trim()
        const initialProxy = (editing.proxy_url || '').trim()
        const isUnchangedMaskedProxy =
          egressMode === 'proxy' &&
          (!proxyDirty || (trimmedProxy === initialProxy && trimmedProxy.includes('***:***')))

        const updateBody: Partial<UpdateAccountRequest> = {
          name: name.trim() || editing.name,
          group_name: groupName.trim(),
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
        } else if (!isUnchangedMaskedProxy) {
          updateBody.proxy_url = trimmedProxy
        }

        await updateAccountMutation.mutateAsync({
          accountId: editing.id,
          body: updateBody,
        })
        pushToast('success', `Đã cập nhật tài khoản "${name.trim() || editing.name}"`)
      } else {
        await createAccountMutation.mutateAsync({
          name: name.trim(),
          group_name: groupName.trim(),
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
        pushToast('success', 'Đã thêm tài khoản Shopee và cấp hồ sơ thiết bị 76B cố định')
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
    if (parseInfo.uid_status === 'DUPLICATE_IN_WORKSPACE') {
      return (
        <div
          data-testid="parse-cookie-uid-warning"
          className="mt-2 flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12px] text-red-700"
        >
          <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <span>UID Shopee ({parseInfo.spc_u}) đã tồn tại trong tài khoản của bạn.</span>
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
            UID Shopee ({parseInfo.spc_u}) đã thuộc về người dùng khác (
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
            UID Shopee ({parseInfo.spc_u}) đang trong thời gian chờ 24h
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
          <span>
            UID ({parseInfo.spc_u}) thuộc lịch sử của bạn — hệ thống sẽ khôi phục hồ sơ thiết bị 76B cố định cũ.
          </span>
        </div>
      )
    }
    return null
  }

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={editing ? `Chỉnh sửa tài khoản: ${editing.name}` : 'Thêm tài khoản Shopee'}
      description={
        editing
          ? `UID Shopee cố định: ${editing.spc_u}. Cập nhật Cookie mới bắt buộc cùng SPC_U để bảo vệ thiết bị 76B.`
          : 'Dán Cookie phiên di động (SPC_ST + SPC_U). Hệ thống tự động cấp và khóa cứng 1 hồ sơ thiết bị 3-Layer 76B.'
      }
      size="lg"
      footer={
        <div className="flex items-center justify-end gap-2">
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
            {editing ? 'Lưu thay đổi' : mode === 'bulk' ? 'Nhập hàng loạt' : 'Thêm tài khoản'}
          </Button>
        </div>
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
                { value: 'single', label: 'Thêm từng tài khoản' },
                { value: 'bulk', label: 'Nhập hàng loạt' },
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
          <div className="flex flex-col gap-3" data-testid="account-bulk-import-panel">
            <FormField
              label="Danh sách Cookie hàng loạt (mỗi dòng 1 tài khoản)"
              hint="Định dạng: Cookie hoặc Tên tài khoản | Cookie hoặc Tên | Cookie | Proxy URL"
              required
            >
              <Textarea
                rows={7}
                data-testid="account-bulk-textarea"
                value={bulkLines}
                onChange={(e) => setBulkLines(e.target.value)}
                placeholder={'Shop Thời Trang 01 | SPC_U=123456; SPC_ST=.xxx; ...\nSPC_U=789012; SPC_ST=.yyy; ...'}
                className="font-mono text-[12px]"
              />
            </FormField>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <FormField label="Nhóm mặc định">
                <Input
                  value={groupName}
                  onChange={(e) => setGroupName(e.target.value)}
                  placeholder="VD: Nhóm Thời Trang"
                />
              </FormField>
              <FormField label="Chế độ mạng mặc định">
                <Select
                  value={egressMode}
                  onChange={(e) => setEgressMode(e.target.value as 'pc_tunnel' | 'proxy')}
                >
                  <option value="pc_tunnel">PC Tunnel (Mạng máy tính cá nhân)</option>
                  <option value="proxy">Proxy riêng</option>
                </Select>
              </FormField>
            </div>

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
                          Dòng #{r.index + 1} {r.spc_u ? `(UID ${r.spc_u})` : ''}:{' '}
                          {r.error_message || r.error_code || 'Lỗi không xác định'}
                        </div>
                      ))}
                  </div>
                )}
              </div>
            )}
          </div>
        ) : (
          <>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <FormField label="Tên hiển thị" hint="Để trống sẽ tự nhận theo tên tài khoản Shopee">
                <Input
                  data-testid="account-name-input"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="VD: Kênh Review Đồ Gia Dụng"
                />
              </FormField>
              <FormField label="Nhóm tài khoản">
                <Input
                  data-testid="account-group-input"
                  value={groupName}
                  onChange={(e) => setGroupName(e.target.value)}
                  placeholder="VD: Gia dụng, Thời trang..."
                />
              </FormField>
            </div>

            <FormField
              label={editing ? 'Cập nhật Cookie mới (để trống nếu giữ nguyên)' : 'Cookie phiên di động (SPC_ST)'}
              required={!editing}
            >
              <Textarea
                rows={4}
                data-testid="account-cookie-input"
                value={cookieInput}
                onChange={(e) => setCookieInput(e.target.value)}
                placeholder="SPC_U=123456789; SPC_ST=.xxx; SPC_F=xxx; SPC_CLIENTID=xxx; SPC_EC=xxx; csrftoken=xxx"
                className="font-mono text-[12px]"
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
                        <span className="font-medium text-ink-muted">UID Shopee (SPC_U):</span>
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
                        {parseInfo.has_spc_st ? 'Có SPC_ST hợp lệ' : 'Thiếu SPC_ST (không thể đăng)'}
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

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <FormField label="Chế độ mạng (Egress Mode)">
                <Select
                  data-testid="account-egress-select"
                  value={egressMode}
                  onChange={(e) => setEgressMode(e.target.value as 'pc_tunnel' | 'proxy')}
                >
                  <option value="pc_tunnel">PC Tunnel (Mạng máy tính cá nhân)</option>
                  <option value="proxy">Proxy riêng (HTTP/HTTPS)</option>
                </Select>
              </FormField>

              <FormField label="Hạn mức đăng/ngày">
                <Input
                  type="number"
                  min={1}
                  max={200}
                  data-testid="account-daily-quota-input"
                  value={dailyQuota}
                  onChange={(e) => setDailyQuota(e.target.value)}
                />
              </FormField>
            </div>

            {egressMode === 'proxy' && (
              <FormField label="Địa chỉ Proxy" hint="VD: http://user:pass@host:port hoặc https://host:port">
                <div className="flex items-center gap-2">
                  <Input
                    data-testid="account-proxy-input"
                    value={proxyUrl}
                    onChange={(e) => {
                      setProxyUrl(e.target.value)
                      setProxyDirty(true)
                    }}
                    placeholder="http://user:pass@host:port"
                    className="font-mono text-[12px]"
                  />
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    data-testid="account-test-proxy-btn"
                    loading={testProxyMutation.isPending}
                    onClick={() => void handleTestProxy()}
                  >
                    <Globe className="h-3.5 w-3.5" />
                    Kiểm tra Proxy
                  </Button>
                </div>
                {proxyTestMsg && (
                  <p
                    data-testid="account-proxy-test-result"
                    className={cn(
                      'mt-1.5 text-[12px]',
                      proxyTestError ? 'text-red-600' : 'text-emerald-700'
                    )}
                  >
                    {proxyTestMsg}
                  </p>
                )}
              </FormField>
            )}

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <FormField label="Khoảng xem hiệu suất mặc định">
                <Select
                  value={perfRange}
                  onChange={(e) => setPerfRange(e.target.value as AccountPerfRange)}
                >
                  <option value="yesterday">Hôm qua</option>
                  <option value="7d">7 ngày</option>
                  <option value="30d">30 ngày</option>
                </Select>
              </FormField>
              <FormField label="Khi tài khoản bị Khóa giỏ">
                <Select
                  value={noCartPolicy}
                  onChange={(e) =>
                    setNoCartPolicy(e.target.value as 'inherit' | 'block' | 'post_without_cart')
                  }
                >
                  <option value="inherit">Theo cài đặt chung</option>
                  <option value="block">Chặn đăng bài</option>
                  <option value="post_without_cart">Vẫn đăng không gắn giỏ</option>
                </Select>
              </FormField>
            </div>

            <FormField label="Ghi chú">
              <Input
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
                placeholder="Ghi chú nội bộ về tài khoản..."
              />
            </FormField>
          </>
        )}
      </form>
    </Dialog>
  )
}
