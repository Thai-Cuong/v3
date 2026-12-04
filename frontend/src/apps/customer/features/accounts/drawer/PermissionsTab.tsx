import React from 'react'
import { CheckCircle2, Copy, RefreshCw, ShieldCheck, XCircle } from 'lucide-react'
import type { ShopeeAccountRow } from '@/api/queries/accounts'
import { cn, fmtInt } from '@/shared/format'
import { Button, FormField, KeyValueGrid, Textarea } from '@/shared/ui'
import { SHOPEE_WHITELIST_KEYS } from '../CookieProxySection'

export interface LiveIpState {
  status: 'idle' | 'loading' | 'ok' | 'offline' | 'error'
  ip: string
  isp: string
  country: string
  error: string
}

export function PermissionsTab({
  acc,
  desktopOnline,
  liveIp,
  checkingIp,
  quickCookie,
  onQuickCookieChange,
  savingCookie,
  copyingCookie,
  prechecking,
  onRefreshIp,
  onCopyProxy,
  onSaveQuickCookie,
  onCopyCookie,
  onFullPrecheck,
}: {
  acc: ShopeeAccountRow
  desktopOnline: boolean
  liveIp: LiveIpState
  checkingIp: boolean
  quickCookie: string
  onQuickCookieChange: (v: string) => void
  savingCookie: boolean
  copyingCookie: boolean
  prechecking: boolean
  onRefreshIp: () => void
  onCopyProxy: () => void
  onSaveQuickCookie: () => void
  onCopyCookie: () => void
  onFullPrecheck: () => void
}) {
  const renderIpValue = () => {
    const isPcOffline = acc.egress_mode === 'pc_tunnel' && (!desktopOnline || liveIp.status === 'offline')
    const canRefresh = acc.egress_mode === 'proxy' || desktopOnline
    const isLoading = liveIp.status === 'loading' || checkingIp

    let textEl: React.ReactNode
    let titleText = ''
    if (isPcOffline) {
      textEl = <span className="font-sans text-[12.5px] font-normal text-ink-muted">Chưa kết nối App máy tính</span>
    } else if (isLoading) {
      textEl = <span className="font-sans text-[12.5px] font-normal text-ink-muted">Đang lấy IP...</span>
    } else if (liveIp.status === 'ok' && liveIp.ip) {
      const meta = [liveIp.isp, liveIp.country].filter(Boolean).join(' · ')
      titleText = [liveIp.ip, meta].filter(Boolean).join(' · ')
      textEl = (
        <span className="inline-flex min-w-0 items-baseline gap-1.5">
          <span data-testid="account-live-ip">{liveIp.ip}</span>
          {meta && <span className="truncate font-sans text-[11.5px] font-normal text-ink-muted">· {meta}</span>}
        </span>
      )
    } else if (liveIp.status === 'error') {
      titleText = liveIp.error
      textEl = <span className="font-sans text-[12.5px] font-normal text-red-600">Không lấy được IP</span>
    } else if (acc.proxy_ip && (acc.egress_mode === 'proxy' || desktopOnline)) {
      const meta = [acc.proxy_isp, acc.proxy_country].filter(Boolean).join(' · ')
      titleText = [acc.proxy_ip, meta].filter(Boolean).join(' · ')
      textEl = (
        <span className="inline-flex min-w-0 items-baseline gap-1.5">
          <span data-testid="account-live-ip">{acc.proxy_ip}</span>
          {meta && <span className="truncate font-sans text-[11.5px] font-normal text-ink-muted">· {meta}</span>}
        </span>
      )
    } else {
      textEl = <span className="text-ink-muted">—</span>
    }

    return (
      <div className="flex items-center justify-between gap-2" title={titleText || undefined}>
        <span className="min-w-0 truncate">{textEl}</span>
        {canRefresh && (
          <button
            type="button"
            data-testid="account-refresh-ip-btn"
            disabled={isLoading}
            onClick={onRefreshIp}
            title="Kiểm tra lại IP"
            aria-label="Kiểm tra lại IP"
            className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-ink-muted transition-colors hover:bg-surface-subtle hover:text-ink disabled:opacity-50"
          >
            <RefreshCw className={cn('h-3.5 w-3.5', isLoading && 'animate-spin')} />
          </button>
        )}
      </div>
    )
  }

  return (
    <div className="flex flex-col gap-4" data-testid="drawer-panel-overview">
      {acc.cookie_error && (
        <div className="rounded-xl border border-red-200 bg-red-50/80 px-4 py-3 text-[13px] text-red-800">
          {acc.cookie_error}
        </div>
      )}

      <KeyValueGrid
        items={[
          {
            label: 'Proxy',
            value:
              acc.egress_mode === 'proxy' && acc.proxy_url ? (
                <div className="flex items-center justify-between gap-2">
                  <span
                    data-testid="account-proxy-display"
                    className="min-w-0 break-all font-mono text-[12.5px]"
                  >
                    {acc.proxy_url}
                  </span>
                  <button
                    type="button"
                    onClick={onCopyProxy}
                    title="Sao chép Proxy"
                    aria-label="Sao chép Proxy"
                    className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-ink-muted transition-colors hover:bg-surface-subtle hover:text-ink"
                  >
                    <Copy className="h-3.5 w-3.5" />
                  </button>
                </div>
              ) : (
                <span data-testid="account-proxy-display" className="text-ink-secondary">
                  No proxy
                </span>
              ),
          },
          {
            label: 'IP',
            value: renderIpValue(),
            mono: true,
          },
          {
            label: 'Quyền',
            value: (
              <div className="flex flex-wrap items-center gap-3 text-[12.5px]" data-testid="account-permissions-display">
                <span
                  className={cn(
                    'font-medium',
                    acc.can_post_video ? 'text-emerald-700' : 'text-red-600'
                  )}
                >
                  {acc.can_post_video ? '✓ Đăng video' : '✕ Đăng video'}
                </span>
                <span
                  className={cn(
                    'font-medium',
                    acc.can_attach_cart === true ? 'text-emerald-700' : 'text-red-600'
                  )}
                >
                  {acc.can_attach_cart === true ? '✓ Giỏ hàng' : '✕ Giỏ hàng'}
                </span>
              </div>
            ),
          },
          {
            label: 'Đã đăng hôm nay',
            value: `${fmtInt(acc.published_today)} / ${fmtInt(acc.daily_quota)} bài`,
            mono: true,
          },
          {
            label: 'Email / SĐT',
            value:
              acc.email_masked || acc.phone_masked
                ? `${acc.email_masked || '—'} · ${acc.phone_masked || '—'}`
                : 'Chưa đồng bộ',
            span: 2,
          },
        ]}
      />

      <div>
        <div className="mb-2 text-[12.5px] font-medium text-ink-secondary">
          Các khóa Cookie
        </div>
        <div className="flex flex-wrap gap-3 text-[12.5px]">
          {SHOPEE_WHITELIST_KEYS.map((k) => {
            const has = (acc.cookie_keys || []).includes(k)
            return (
              <span
                key={k}
                className={cn(
                  'inline-flex items-center gap-1 font-mono text-[12px]',
                  has
                    ? 'font-medium text-emerald-700'
                    : k === 'SPC_ST'
                      ? 'font-semibold text-red-600'
                      : 'text-ink-faint'
                )}
              >
                {has ? (
                  <CheckCircle2 className="h-3.5 w-3.5" />
                ) : (
                  <XCircle className="h-3.5 w-3.5" />
                )}
                {k}
              </span>
            )
          })}
        </div>
      </div>

      <FormField label="Cập nhật Cookie mới">
        <Textarea
          rows={3}
          value={quickCookie}
          onChange={(e) => onQuickCookieChange(e.target.value)}
          placeholder="Dán Cookie mới (có SPC_U và SPC_ST)..."
          className="font-mono text-[12px]"
        />
      </FormField>

      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="primary"
          size="sm"
          loading={savingCookie}
          disabled={!quickCookie.trim()}
          onClick={onSaveQuickCookie}
        >
          Lưu &amp; Kiểm tra
        </Button>
        <Button
          variant="secondary"
          size="sm"
          data-testid="copy-cookie"
          loading={copyingCookie}
          onClick={onCopyCookie}
        >
          <Copy className="h-3.5 w-3.5" /> Sao chép Cookie
        </Button>
        <Button
          variant="secondary"
          size="sm"
          data-testid="full-precheck"
          loading={prechecking}
          onClick={onFullPrecheck}
        >
          <ShieldCheck className="h-3.5 w-3.5" /> Kiểm tra đầy đủ
        </Button>
      </div>
    </div>
  )
}
