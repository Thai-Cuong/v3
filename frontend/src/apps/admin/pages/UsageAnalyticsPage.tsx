import React, { useState } from 'react'
import { Activity, RefreshCw } from 'lucide-react'
import { fmtInt } from '@/shared/format'
import { Button, StatusText } from '@/components/ui'
import { useAdminUsageQuery, type AdminSystemHealthResponse } from '../api/adminQueries'

interface Props {
  health?: AdminSystemHealthResponse
}

const ACTION_LABELS: Record<string, string> = {
  'tiktok:tiktok.embed.channel_info': 'Quét thông tin kênh',
  'tiktok:tiktok.video.page_detail': 'Đọc chi tiết video',
  'tiktok:tiktok.creator.item_list': 'Quét danh sách video',
  'tiktok:tiktok.video.resolve_play_url': 'Lấy link tải MP4',
  'tiktok:crawl_channel': 'Quét kênh TikTok',
  'shopee:account_sync': 'Đồng bộ tài khoản',
  'shopee:performance_report': 'Đồng bộ hoa hồng',
  'shopee:product_search': 'Tìm sản phẩm Shopee',
  'shopee:image_search': 'Tìm kiếm bằng ảnh',
  'shopee:publish_video': 'Đăng video Shopee',
}

function formatUsageAction(provider: string, action: string, units: number): string {
  const key = `${provider}:${action}`
  const cleanLabel =
    ACTION_LABELS[key] ||
    action
      .replace(/^[a-z0-9_-]+:/i, '')
      .replace(/^(tiktok|shopee)\./, '')
      .replace(/[._-]+/g, ' ')
      .trim()
  return `${cleanLabel} (${fmtInt(units)})`
}

export function UsageAnalyticsPage({ health }: Props) {
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')

  const usageQ = useAdminUsageQuery({
    date_from: dateFrom || undefined,
    date_to: dateTo || undefined,
  })
  const data = usageQ.data

  return (
    <div data-testid="admin-usage-page" className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-[18px] font-bold text-ink">Mức sử dụng & Tình trạng hệ thống</h1>
          <p className="text-[12.5px] text-ink-muted">
            Thống kê API TikTok, Shopee, lượt ký 76B và số bài đăng toàn hệ thống
          </p>
        </div>
        <div className="flex items-center gap-2">
          <input
            type="date"
            data-testid="admin-usage-date-from"
            value={dateFrom}
            onChange={(e) => setDateFrom(e.target.value)}
            className="rounded-lg border border-line bg-surface px-2.5 py-1.5 text-[12.5px]"
          />
          <input
            type="date"
            data-testid="admin-usage-date-to"
            value={dateTo}
            onChange={(e) => setDateTo(e.target.value)}
            className="rounded-lg border border-line bg-surface px-2.5 py-1.5 text-[12.5px]"
          />
          <Button variant="secondary" size="sm" onClick={() => void usageQ.refetch()}>
            <RefreshCw className="h-3.5 w-3.5" />
            Làm mới
          </Button>
        </div>
      </div>

      {health && (
        <div
          data-testid="admin-system-health-card"
          className="flex flex-wrap items-center gap-3 rounded-xl border border-line bg-surface p-3.5 text-[12.5px]"
        >
          <div className="flex items-center gap-1.5 font-semibold text-ink">
            <Activity className="h-4 w-4 text-brand" />
            <span>Hạ tầng:</span>
          </div>
          <StatusText tone={health.postgres_ok ? 'success' : 'danger'}>PostgreSQL</StatusText>
          <StatusText tone={health.redis_queue_ok ? 'success' : 'danger'}>Redis Queue</StatusText>
          <StatusText tone={health.redis_cache_ok ? 'success' : 'danger'}>Redis Cache</StatusText>
          <StatusText tone={health.signer_pool_ok ? 'success' : 'warning'}>Signer Pool</StatusText>
          <span className="ml-auto text-ink-muted">
            Admin hoạt động: <b>{health.active_admins}</b> · Khách hàng: <b>{health.total_customers}</b> · PC Online:{' '}
            <b>{health.online_desktops}</b>
          </span>
        </div>
      )}

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <div className="rounded-xl border border-line bg-surface p-3.5">
          <div className="text-[11.5px] text-ink-muted">TikTok Requests</div>
          <div className="mt-1 text-[20px] font-bold">{fmtInt(data?.total_tiktok_requests ?? 0)}</div>
        </div>
        <div className="rounded-xl border border-line bg-surface p-3.5">
          <div className="text-[11.5px] text-ink-muted">Shopee API Units</div>
          <div className="mt-1 text-[20px] font-bold">{fmtInt(data?.total_shopee_requests ?? 0)}</div>
        </div>
        <div className="rounded-xl border border-line bg-surface p-3.5">
          <div className="text-[11.5px] text-ink-muted">Shopee Signs 76B</div>
          <div className="mt-1 text-[20px] font-bold">{fmtInt(data?.total_shopee_signs ?? 0)}</div>
        </div>
        <div className="rounded-xl border border-line bg-surface p-3.5">
          <div className="text-[11.5px] text-ink-muted">Tổng bài đã đăng</div>
          <div className="mt-1 text-[20px] font-bold">{fmtInt(data?.total_publish_used ?? 0)}</div>
        </div>
      </div>

      <div className="overflow-x-auto rounded-xl border border-line bg-surface">
        <table className="w-full border-collapse text-left text-[12.5px]">
          <thead>
            <tr className="border-b border-line bg-surface-subtle text-[11.5px] font-semibold text-ink-muted">
              <th className="px-3.5 py-2.5">Ngày</th>
              <th className="px-3.5 py-2.5">Khách hàng</th>
              <th className="px-3.5 py-2.5">Gói</th>
              <th className="px-3.5 py-2.5">TikTok</th>
              <th className="px-3.5 py-2.5">Shopee API</th>
              <th className="px-3.5 py-2.5">Ký 76B</th>
              <th className="px-3.5 py-2.5">Bài đăng</th>
              <th className="px-3.5 py-2.5">Tác vụ nổi bật</th>
            </tr>
          </thead>
          <tbody>
            {(data?.items ?? []).length === 0 ? (
              <tr>
                <td colSpan={8} className="px-4 py-8 text-center text-ink-muted">
                  Chưa có dữ liệu sử dụng trong khoảng ngày này.
                </td>
              </tr>
            ) : (
              (data?.items ?? []).map((row) => (
                <tr key={`${row.usage_date}_${row.user_id}`} className="border-b border-line last:border-b-0">
                  <td className="px-3.5 py-2.5">{row.usage_date}</td>
                  <td className="px-3.5 py-2.5 font-medium">{row.email}</td>
                  <td className="px-3.5 py-2.5">{row.plan_code}</td>
                  <td className="px-3.5 py-2.5">{fmtInt(row.tiktok_requests_used)}</td>
                  <td className="px-3.5 py-2.5">{fmtInt(row.shopee_requests_used)}</td>
                  <td className="px-3.5 py-2.5">{fmtInt(row.shopee_signs_used)}</td>
                  <td className="px-3.5 py-2.5">{fmtInt(row.publish_total_used)}</td>
                  <td className="px-3.5 py-2.5 text-[11.5px] text-ink-muted">
                    {row.top_actions && row.top_actions.length > 0
                      ? row.top_actions
                          .slice(0, 3)
                          .map((a) =>
                            formatUsageAction(
                              String(a.provider ?? ''),
                              String(a.action ?? ''),
                              Number(a.units ?? 0)
                            )
                          )
                          .join(' · ')
                      : '—'}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  )
}
