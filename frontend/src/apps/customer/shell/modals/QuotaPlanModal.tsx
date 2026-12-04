import React, { useMemo } from 'react'
import { AlertTriangle } from 'lucide-react'
import { cn, fmtInt } from '@/shared/format'
import { normalizeQuota } from '@/shared/types'
import { Button, Dialog } from '@/shared/ui'
import { useCustomerAuth } from '../CustomerAuthProvider'
import { useShellUI } from '../ShellUIProvider'

export function QuotaPlanModal() {
  const { quota } = useCustomerAuth()
  const { quotaModalOpen, closeQuotaModal } = useShellUI()
  const q = normalizeQuota(quota)
  const limit = q.dailyApiUnitsLimit > 0 ? q.dailyApiUnitsLimit : 30
  const shopeePct = Math.min(100, Math.round((q.shopeeRequestsUsed / limit) * 100))
  const tiktokPct = Math.min(100, Math.round((q.tiktokRequestsUsed / limit) * 100))

  const barTone = (pct: number) =>
    pct >= 90 ? 'bg-red-500' : pct >= 70 ? 'bg-amber-500' : 'bg-brand'

  const accountsPct = Math.min(
    100,
    Math.round((q.shopeeAccountsUsed / Math.max(1, q.maxShopeeAccounts)) * 100)
  )
  const channelsPct = Math.min(
    100,
    Math.round((q.tiktokChannelsUsed / Math.max(1, q.maxTiktokChannels)) * 100)
  )
  const devicesPct = Math.min(
    100,
    Math.round((q.desktopDevicesUsed / Math.max(1, q.maxDesktopDevices)) * 100)
  )

  const planBadgeLabel = /^gói\s+/i.test(q.displayName.trim())
    ? q.displayName.trim()
    : `Gói ${q.displayName.trim()}`

  const statusMeta = useMemo(() => {
    if (q.planExpired) {
      return { dotClass: 'bg-amber-500', text: 'Đã hết hạn' }
    }
    if (!q.planExpiresAt) {
      return { dotClass: 'bg-emerald-500', text: 'Đang hoạt động · Vĩnh viễn' }
    }
    const expMs = new Date(q.planExpiresAt).getTime()
    if (Number.isNaN(expMs)) {
      return { dotClass: 'bg-emerald-500', text: 'Đang hoạt động · Vĩnh viễn' }
    }
    const diffMs = expMs - Date.now()
    if (diffMs <= 0) {
      return { dotClass: 'bg-amber-500', text: 'Đã hết hạn' }
    }
    const daysLeft = Math.max(1, Math.ceil(diffMs / 86_400_000))
    return {
      dotClass: 'bg-emerald-500',
      text: `Đang hoạt động · còn ${fmtInt(daysLeft)} ngày`,
    }
  }, [q.planExpired, q.planExpiresAt])

  const rawPlanCode = quota?.plan_code || q.planCode

  return (
    <Dialog
      open={quotaModalOpen}
      onOpenChange={(open) => {
        if (!open) closeQuotaModal()
      }}
      title="Gói dịch vụ"
      description="Thông tin gói đang dùng và mức sử dụng hôm nay."
      size="md"
      footer={
        <Button variant="primary" onClick={closeQuotaModal}>
          Đóng
        </Button>
      }
    >
      <div data-testid="quota-modal" className="flex flex-col gap-5">
        {q.planExpired && (
          <div
            data-testid="quota-plan-expired-banner"
            className="flex items-start gap-2.5 rounded-xl border border-amber-300 bg-amber-50 px-3.5 py-2.5 text-[12.5px] text-amber-900"
          >
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
            <span>
              {rawPlanCode !== 'free'
                ? 'Gói VIP đã hết hạn, tài khoản đang áp dụng giới hạn gói mặc định. Dữ liệu cũ vẫn được giữ nguyên.'
                : 'Gói dịch vụ đã hết hạn. Dữ liệu cũ vẫn được giữ nguyên; vui lòng liên hệ hỗ trợ để gia hạn.'}
            </span>
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-line bg-surface-subtle/60 px-4 py-3">
          <div className="flex flex-wrap items-center gap-2.5">
            <span
              data-testid="quota-plan-name"
              className="inline-flex items-center rounded-md border border-brand-border bg-brand-soft px-2.5 py-1 text-[13px] font-semibold text-brand"
            >
              {planBadgeLabel}
            </span>
            <span
              data-testid="quota-plan-status"
              className="inline-flex items-center gap-1.5 text-[13px] text-ink-secondary"
            >
              <span className={cn('h-2 w-2 rounded-full', statusMeta.dotClass)} />
              <span>{statusMeta.text}</span>
            </span>
          </div>
        </div>

        <div className="flex flex-col gap-2">
          <div className="text-[11.5px] font-semibold tracking-wide text-ink-muted uppercase">
            SỬ DỤNG HÔM NAY{' '}
            <span className="font-normal normal-case text-ink-muted">(Đặt lại lúc 00:00)</span>
          </div>

          <div className="overflow-hidden rounded-xl border border-line bg-surface">
            <div className="flex flex-col gap-2 px-4 py-3.5">
              <div className="flex items-baseline justify-between gap-2 text-[13px]">
                <span className="font-medium text-ink">Lượt gọi Shopee hôm nay</span>
                <span className="font-mono text-[13px] font-semibold text-ink tabular-nums">
                  <span data-testid="quota-total-value">
                    <span data-testid="quota-shopee-value">{fmtInt(q.shopeeRequestsUsed)}</span> / {fmtInt(limit)}
                  </span>{' '}
                  <span className="font-sans text-[12.5px] font-normal text-ink-muted">lượt</span>
                </span>
              </div>
              <div
                data-testid="quota-total-bar"
                className="h-2 w-full overflow-hidden rounded-full bg-surface-hover"
              >
                <div
                  className={`h-full rounded-full transition-all ${barTone(shopeePct)}`}
                  style={{ width: `${shopeePct}%` }}
                />
              </div>
              <span data-testid="quota-tiktok-bar" className="sr-only">
                <span style={{ width: `${tiktokPct}%` }} />
              </span>
              <span data-testid="quota-shopee-bar" className="sr-only">
                <span style={{ width: `${shopeePct}%` }} />
              </span>
            </div>

            <div className="grid grid-cols-2 divide-x divide-line border-t border-line bg-surface-subtle/35">
              <div className="px-4 py-3">
                <div className="text-[12px] text-ink-muted">Số bài đăng tối đa</div>
                <div className="mt-0.5 text-[13px] font-semibold text-ink">
                  <span className="font-mono tabular-nums" data-testid="quota-limit-publish">
                    {fmtInt(q.dailyPublishPerAccount)}
                  </span>{' '}
                  <span className="font-normal text-ink-secondary">bài / TK / ngày</span>
                </div>
              </div>

              <div className="px-4 py-3">
                <div className="text-[12px] text-ink-muted">Lượt quét TikTok hôm nay</div>
                <div className="mt-0.5 text-[13px] font-semibold text-ink">
                  <span className="font-mono tabular-nums" data-testid="quota-tiktok-value">
                    {fmtInt(q.tiktokRequestsUsed)}
                  </span>{' '}
                  <span className="font-normal text-ink-secondary">lượt</span>
                </div>
              </div>
            </div>
          </div>
        </div>

        <div className="flex flex-col gap-2.5">
          <div className="text-[11.5px] font-semibold tracking-wide text-ink-muted uppercase">
            GIỚI HẠN SỬ DỤNG
          </div>

          <div className="flex flex-col gap-2.5">
            <div className="grid grid-cols-[148px_1fr_auto] items-center gap-3 text-[13px]">
              <div className="flex items-center gap-2 text-ink-secondary">
                <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-ink-muted" />
                <span>Tài khoản Shopee</span>
              </div>
              <div className="h-2 w-full overflow-hidden rounded-full bg-surface-hover">
                <div
                  className={`h-full rounded-full transition-all ${barTone(accountsPct)}`}
                  style={{ width: `${accountsPct}%` }}
                />
              </div>
              <div className="min-w-[118px] text-right font-mono text-[12.5px] font-semibold text-ink tabular-nums">
                <span data-testid="quota-limit-accounts">
                  {fmtInt(q.shopeeAccountsUsed)} / {fmtInt(q.maxShopeeAccounts)}
                </span>{' '}
                <span className="font-sans font-normal text-ink-muted">tài khoản</span>
              </div>
            </div>

            <div className="grid grid-cols-[148px_1fr_auto] items-center gap-3 text-[13px]">
              <div className="flex items-center gap-2 text-ink-secondary">
                <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-ink-muted" />
                <span>Kênh TikTok</span>
              </div>
              <div className="h-2 w-full overflow-hidden rounded-full bg-surface-hover">
                <div
                  className={`h-full rounded-full transition-all ${barTone(channelsPct)}`}
                  style={{ width: `${channelsPct}%` }}
                />
              </div>
              <div className="min-w-[118px] text-right font-mono text-[12.5px] font-semibold text-ink tabular-nums">
                <span data-testid="quota-limit-channels">
                  {fmtInt(q.tiktokChannelsUsed)} / {fmtInt(q.maxTiktokChannels)}
                </span>{' '}
                <span className="font-sans font-normal text-ink-muted">kênh</span>
              </div>
            </div>

            <div className="grid grid-cols-[148px_1fr_auto] items-center gap-3 text-[13px]">
              <div className="flex items-center gap-2 text-ink-secondary">
                <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-ink-muted" />
                <span>Máy tính kết nối</span>
              </div>
              <div className="h-2 w-full overflow-hidden rounded-full bg-surface-hover">
                <div
                  className={`h-full rounded-full transition-all ${barTone(devicesPct)}`}
                  style={{ width: `${devicesPct}%` }}
                />
              </div>
              <div className="min-w-[118px] text-right font-mono text-[12.5px] font-semibold text-ink tabular-nums">
                <span data-testid="quota-limit-devices">
                  {fmtInt(q.desktopDevicesUsed)} / {fmtInt(q.maxDesktopDevices)}
                </span>{' '}
                <span className="font-sans font-normal text-ink-muted">máy</span>
              </div>
            </div>
          </div>
        </div>
      </div>
    </Dialog>
  )
}
