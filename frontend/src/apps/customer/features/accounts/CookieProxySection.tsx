import React from 'react'
import { AlertTriangle, CheckCircle2, Globe, XCircle } from 'lucide-react'
import type {
  AccountPerfRange,
  ParseCookieResponse,
  ShopeeAccountRow,
} from '@/api/queries/accounts'
import { ApiError } from '@/shared/api/httpClient'
import { cn, fmtShortDateTime } from '@/shared/format'
import { Button, FormField, Input, Select, Textarea } from '@/shared/ui'

export const SHOPEE_WHITELIST_KEYS = [
  'SPC_U',
  'SPC_ST',
  'SPC_F',
  'SPC_CLIENTID',
  'SPC_EC',
  'csrftoken',
] as const

export function cookieStatusLabel(status: string | undefined): {
  label: string
  tone: 'success' | 'danger' | 'warning' | 'neutral'
} {
  switch (status) {
    case 'LIVE':
      return { label: 'Hoạt động', tone: 'success' }
    case 'EXPIRED':
      return { label: 'Hết hạn', tone: 'danger' }
    case 'NO_SPC_ST':
      return { label: 'Thiếu SPC_ST', tone: 'danger' }
    case 'ERROR':
      return { label: 'Lỗi', tone: 'danger' }
    case 'UNVERIFIED':
      return { label: 'Chưa kiểm tra', tone: 'warning' }
    default:
      return { label: 'Chưa kiểm tra', tone: 'neutral' }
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

export interface CookieProxySectionProps {
  editing: ShopeeAccountRow | null
  name: string
  onNameChange: (v: string) => void
  cookieInput: string
  onCookieInputChange: (v: string) => void
  parseInfo: ParseCookieResponse | null
  parseError: string
  submitError: string
  dailyQuota: string
  onDailyQuotaChange: (v: string) => void
  perfRange: AccountPerfRange
  onPerfRangeChange: (v: AccountPerfRange) => void
  egressMode: 'pc_tunnel' | 'proxy'
  onEgressModeChange: (v: 'pc_tunnel' | 'proxy') => void
  noCartPolicy: 'inherit' | 'block' | 'post_without_cart'
  onNoCartPolicyChange: (v: 'inherit' | 'block' | 'post_without_cart') => void
  proxyUrl: string
  onProxyUrlChange: (v: string) => void
  proxyTestPending: boolean
  proxyTestMsg: string | null
  proxyTestError: boolean
  onTestProxy: () => void
}

export function CookieProxySection({
  editing,
  name,
  onNameChange,
  cookieInput,
  onCookieInputChange,
  parseInfo,
  parseError,
  submitError,
  dailyQuota,
  onDailyQuotaChange,
  perfRange,
  onPerfRangeChange,
  egressMode,
  onEgressModeChange,
  noCartPolicy,
  onNoCartPolicyChange,
  proxyUrl,
  onProxyUrlChange,
  proxyTestPending,
  proxyTestMsg,
  proxyTestError,
  onTestProxy,
}: CookieProxySectionProps) {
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
    <>
      <FormField label="Tên tài khoản">
        <Input
          data-testid="account-name-input"
          value={name}
          onChange={(e) => onNameChange(e.target.value)}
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
          onChange={(e) => onCookieInputChange(e.target.value)}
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
            onChange={(e) => onDailyQuotaChange(e.target.value)}
            placeholder="50"
          />
        </FormField>

        <FormField label="Thống kê hiệu suất">
          <Select
            value={perfRange}
            onChange={(e) => onPerfRangeChange(e.target.value as AccountPerfRange)}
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
            onChange={(e) => onEgressModeChange(e.target.value as 'pc_tunnel' | 'proxy')}
          >
            <option value="pc_tunnel">No proxy (Dùng mạng máy tính)</option>
            <option value="proxy">Dùng Proxy riêng</option>
          </Select>
        </FormField>

        <FormField label="Khi không có giỏ">
          <Select
            value={noCartPolicy}
            onChange={(e) =>
              onNoCartPolicyChange(e.target.value as 'inherit' | 'block' | 'post_without_cart')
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
              onChange={(e) => onProxyUrlChange(e.target.value)}
              placeholder="ip:port:user:pass hoặc http://user:pass@ip:port"
              className="font-mono text-xs"
            />
            <Button
              type="button"
              variant="secondary"
              data-testid="account-test-proxy-btn"
              loading={proxyTestPending}
              onClick={onTestProxy}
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
  )
}
