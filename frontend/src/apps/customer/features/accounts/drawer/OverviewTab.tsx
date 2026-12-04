import React from 'react'
import type { AccountPerfRange, AccountPerformanceResponse, ShopeeAccountRow } from '@/api/queries/accounts'
import { fmtCompact, fmtInt, fmtVndFull } from '@/shared/format'
import { KeyValueGrid, SegmentedControl } from '@/shared/ui'

export function OverviewTab({
  acc,
  range,
  onRangeChange,
  perfLoading,
  perfData,
}: {
  acc: ShopeeAccountRow
  range: AccountPerfRange
  onRangeChange: (next: AccountPerfRange) => void
  perfLoading: boolean
  perfData?: AccountPerformanceResponse
}) {
  const ordersVal = perfData?.orders ?? acc.orders_30d ?? 0
  const clicksVal = perfData?.clicks ?? acc.clicks_30d ?? 0
  const gmvVal = perfData?.gmv ?? acc.gmv_30d ?? 0
  const estCommVal = perfData?.est_commission ?? acc.est_commission_30d ?? 0
  const netCommVal = perfData?.net_commission ?? acc.net_commission_30d ?? 0
  const latestDataDate = perfData?.latest_data_date || ''
  const convRate = clicksVal > 0 ? ((ordersVal / clicksVal) * 100).toFixed(2) : '0.00'

  return (
    <div className="flex flex-col gap-4" data-testid="drawer-panel-performance">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <SegmentedControl
          value={range}
          onChange={onRangeChange}
          options={[
            { value: '2d', label: '2 ngày gần nhất' },
            { value: '7d', label: '7 ngày' },
            { value: '30d', label: '30 ngày' },
          ]}
        />
        <div className="flex flex-wrap items-center gap-3 font-mono text-[12px] text-ink-muted tabular-nums">
          {latestDataDate && (
            <span>
              Dữ liệu mới nhất: <strong className="text-ink">{latestDataDate}</strong>
            </span>
          )}
          <span>
            Tổng lượt xem kênh:{' '}
            <strong className="text-ink">{fmtCompact(acc.channel_total_views)}</strong>
          </span>
        </div>
      </div>

      {perfLoading ? (
        <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3">
          {[1, 2, 3, 4, 5, 6].map((i) => (
            <div key={i} className="h-16 rounded-lg svs-skeleton" />
          ))}
        </div>
      ) : (
        <KeyValueGrid
          cols={3}
          items={[
            { label: 'Hoa hồng ước tính', value: fmtVndFull(estCommVal), mono: true },
            {
              label: 'Hoa hồng thực nhận',
              value: (
                <span className="text-emerald-700" data-testid="perf-net-commission">
                  {fmtVndFull(netCommVal)}
                </span>
              ),
              mono: true,
            },
            { label: 'Doanh số (GMV)', value: fmtVndFull(gmvVal), mono: true },
            {
              label: 'Số đơn hàng',
              value: <span data-testid="perf-orders">{fmtInt(ordersVal)} đơn</span>,
              mono: true,
            },
            { label: 'Lượt bấm giỏ', value: `${fmtInt(clicksVal)} lượt`, mono: true },
            { label: 'Tỷ lệ chuyển đổi', value: `${convRate}%`, mono: true },
          ]}
        />
      )}
    </div>
  )
}
