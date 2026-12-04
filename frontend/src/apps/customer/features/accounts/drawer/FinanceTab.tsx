import React from 'react'
import type { ShopeeAccountRow } from '@/api/queries/accounts'
import { Button, KeyValueGrid } from '@/shared/ui'

export interface ParsedMcnInvite {
  mcn_id: string
  mcn_name: string
  request_id: string
  request_type: string
  fee_rate?: number
  message?: string
}

const DIGITS_ONLY_RE = /^\d+$/

export function statusLabelPaymentTax(status: string | undefined, isPayment: boolean): string {
  switch (status) {
    case 'APPROVED':
      return 'Đã duyệt'
    case 'PENDING':
      return 'Chờ duyệt'
    case 'REJECTED':
      return 'Từ chối'
    case 'UNSUBMITTED':
      return isPayment ? 'Chưa nộp hồ sơ' : 'Chưa nộp'
    default:
      return 'Chưa kiểm tra'
  }
}

export function extractMcnInvites(
  finance?: Record<string, unknown>,
  permissions?: Record<string, unknown>
): ParsedMcnInvite[] {
  const rawList =
    (Array.isArray(finance?.mcn_pending) ? finance.mcn_pending : null) ??
    (Array.isArray(permissions?.mcn_pending) ? permissions.mcn_pending : null) ??
    []

  const parsed: ParsedMcnInvite[] = []
  for (const item of rawList) {
    if (!item || typeof item !== 'object') continue
    const rec = item as Record<string, unknown>
    const basic = (rec.mcnBasicInfo as Record<string, unknown> | undefined) ?? {}
    const detail = (rec.invitationDetail as Record<string, unknown> | undefined) ?? {}
    const mcnId = String(rec.mcn_id ?? basic.mcnId ?? '').trim()
    const requestId = String(rec.request_id ?? detail.requestId ?? '').trim()
    if (!DIGITS_ONLY_RE.test(mcnId) || !DIGITS_ONLY_RE.test(requestId)) continue
    parsed.push({
      mcn_id: mcnId,
      mcn_name: String(rec.mcn_name ?? basic.mcnName ?? `MCN #${mcnId}`),
      request_id: requestId,
      request_type: String(rec.request_type ?? detail.requestType ?? '1').trim() || '1',
      fee_rate:
        typeof rec.fee_rate === 'number'
          ? rec.fee_rate
          : typeof detail.feeRate === 'number'
            ? detail.feeRate
            : undefined,
      message: typeof rec.message === 'string' ? rec.message : undefined,
    })
  }

  return parsed
}

export function FinanceTab({
  acc,
  mcnInvites,
  replyPending,
  onMcnReply,
}: {
  acc: ShopeeAccountRow
  mcnInvites: ParsedMcnInvite[]
  replyPending: boolean
  onMcnReply: (invite: ParsedMcnInvite, isAccept: boolean) => void
}) {
  return (
    <div className="flex flex-col gap-4" data-testid="drawer-mcn-section">
      {acc.affiliate_frozen_reason && (
        <div className="rounded-xl border border-amber-200 bg-amber-50/80 px-4 py-3 text-[13px] text-amber-900">
          <strong>Lưu ý hồ sơ Affiliate:</strong> {acc.affiliate_frozen_reason}
        </div>
      )}
      <KeyValueGrid
        items={[
          {
            label: 'Thanh toán',
            value: statusLabelPaymentTax(acc.payment_status, true),
          },
          {
            label: 'Thuế',
            value: statusLabelPaymentTax(acc.tax_status, false),
          },
          {
            label: 'Mã số thuế / CCCD',
            value: acc.tax_code_tin || 'Chưa cập nhật',
            mono: true,
          },
          {
            label: 'Chủ tài khoản',
            value: acc.bank_account_name || 'Chưa cập nhật',
          },
          {
            label: 'MCN',
            value:
              acc.mcn_status === 'linked' && acc.mcn_name
                ? acc.mcn_name
                : 'Không liên kết',
          },
          {
            label: 'Phí MCN',
            value:
              acc.mcn_status === 'linked'
                ? `${acc.mcn_fee_rate}%${acc.mcn_end_at ? ` · hết hạn ${acc.mcn_end_at}` : ''}`
                : '0%',
          },
        ]}
      />

      {mcnInvites.length > 0 && (
        <div className="rounded-xl border border-line bg-surface p-4">
          <div className="text-[13px] font-semibold text-ink">
            Lời mời liên kết MCN đang chờ ({mcnInvites.length})
          </div>
          <div className="mt-3 space-y-2">
            {mcnInvites.map((inv) => (
              <div
                key={`${inv.mcn_id}_${inv.request_id}`}
                data-testid="mcn-invite-item"
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-surface-subtle/60 px-3.5 py-2.5"
              >
                <div className="min-w-0">
                  <div className="text-[13px] font-semibold text-ink">{inv.mcn_name}</div>
                  <div className="text-[11.5px] text-ink-muted">
                    Mã MCN: {inv.mcn_id}
                    {inv.fee_rate !== undefined ? ` · Phí chia sẻ ${inv.fee_rate}%` : ''}
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  <Button
                    size="sm"
                    variant="primary"
                    data-testid="mcn-reply-accept"
                    loading={replyPending}
                    onClick={() => onMcnReply(inv, true)}
                  >
                    Đồng ý MCN
                  </Button>
                  <Button
                    size="sm"
                    variant="secondary"
                    data-testid="mcn-reply-reject"
                    loading={replyPending}
                    onClick={() => onMcnReply(inv, false)}
                  >
                    Từ chối
                  </Button>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
