import React from 'react'
import { CheckCheck, RefreshCw } from 'lucide-react'
import type { AccountNotificationsResponse } from '@/api/queries/accounts'
import { cn, fmtShortDateTime, parseSafeBoldSegments } from '@/shared/format'
import { Button } from '@/shared/ui'

export function NotificationsTab({
  data,
  loading,
  refreshing,
  markingRead,
  onRefresh,
  onMarkRead,
}: {
  data?: AccountNotificationsResponse
  loading: boolean
  refreshing: boolean
  markingRead: boolean
  onRefresh: () => void
  onMarkRead: () => void
}) {
  return (
    <div className="flex flex-col gap-3" data-testid="drawer-panel-notifications">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-[12.5px] font-medium text-ink-muted">
          {data?.unread_count ?? 0} thông báo chưa đọc
        </span>
        <div className="flex items-center gap-2">
          <Button
            size="sm"
            variant="secondary"
            data-testid="refresh-notifications"
            loading={refreshing}
            onClick={onRefresh}
          >
            <RefreshCw className="h-3.5 w-3.5" /> Làm mới
          </Button>
          <Button
            size="sm"
            variant="secondary"
            data-testid="mark-notifications-read"
            loading={markingRead}
            onClick={onMarkRead}
          >
            <CheckCheck className="h-3.5 w-3.5" /> Đánh dấu đã đọc
          </Button>
        </div>
      </div>

      {loading ? (
        <div className="h-24 rounded-xl svs-skeleton" />
      ) : (data?.items ?? []).length === 0 ? (
        <p className="rounded-xl border border-line-subtle bg-surface-subtle/50 px-4 py-6 text-center text-[13px] text-ink-muted">
          Không có thông báo mới từ Shopee cho tài khoản này.
        </p>
      ) : (
        <div className="flex flex-col gap-2.5">
          {(data?.items ?? []).map((n) => (
            <div
              key={n.action_id}
              className={cn(
                'rounded-xl border border-line p-4',
                n.is_unread ? 'bg-brand-soft/25' : 'bg-surface'
              )}
            >
              <div className="flex items-baseline justify-between gap-2">
                <span className="text-[13.5px] font-semibold text-ink">
                  {(() => {
                    const segs = parseSafeBoldSegments(n.title)
                    if (segs.length === 0) return 'Thông báo Shopee'
                    return segs.map((seg, sIdx) =>
                      seg.bold ? (
                        <strong key={sIdx} className="font-bold text-ink">
                          {seg.text}
                        </strong>
                      ) : (
                        <React.Fragment key={sIdx}>{seg.text}</React.Fragment>
                      )
                    )
                  })()}
                </span>
                <span className="shrink-0 font-mono text-[11.5px] text-ink-muted tabular-nums">
                  {fmtShortDateTime(n.createtime)}
                </span>
              </div>
              {n.content && (
                <p className="mt-1 text-[13px] leading-relaxed text-ink-secondary">
                  {parseSafeBoldSegments(n.content).map((seg, sIdx) =>
                    seg.bold ? (
                      <strong key={sIdx} className="font-semibold text-ink">
                        {seg.text}
                      </strong>
                    ) : (
                      <React.Fragment key={sIdx}>{seg.text}</React.Fragment>
                    )
                  )}
                </p>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
