import React, { useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { fmtShortDateTime, fmtInt } from '@/shared/format'
import { Button, StatusText } from '@/components/ui'
import { useAdminAuditLogsQuery } from '../api/adminQueries'

export function AuditLogsPage() {
  const [targetType, setTargetType] = useState('')
  const [action, setAction] = useState('')
  const [offset, setOffset] = useState(0)
  const limit = 30

  const logsQ = useAdminAuditLogsQuery({ target_type: targetType, action, limit, offset })
  const items = logsQ.data?.items ?? []
  const total = logsQ.data?.total ?? 0

  return (
    <div data-testid="admin-audit-logs-page" className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-[18px] font-bold text-ink">Nhật ký quản trị (Append-Only)</h1>
          <p className="text-[12.5px] text-ink-muted">
            Tổng {fmtInt(total)} sự kiện bất biến · Bị khóa chống sửa/xóa ở tầng PostgreSQL
          </p>
        </div>
        <div className="flex items-center gap-2">
          <select
            value={targetType}
            onChange={(e) => {
              setTargetType(e.target.value)
              setOffset(0)
            }}
            className="rounded-lg border border-line bg-surface px-2.5 py-1.5 text-[12.5px]"
          >
            <option value="">Tất cả đối tượng</option>
            <option value="user">Khách hàng (user)</option>
            <option value="plan">Gói dịch vụ (plan)</option>
            <option value="shopee_uid">UID Shopee (shopee_uid)</option>
            <option value="admin">Quản trị viên (admin)</option>
          </select>
          <input
            type="search"
            value={action}
            onChange={(e) => {
              setAction(e.target.value)
              setOffset(0)
            }}
            placeholder="Lọc action..."
            className="rounded-lg border border-line bg-surface px-3 py-1.5 text-[12.5px]"
          />
          <Button variant="secondary" size="sm" onClick={() => void logsQ.refetch()}>
            <RefreshCw className="h-3.5 w-3.5" />
            Làm mới
          </Button>
        </div>
      </div>

      <div className="overflow-x-auto rounded-xl border border-line bg-surface">
        <table className="w-full border-collapse text-left text-[12.5px]">
          <thead>
            <tr className="border-b border-line bg-surface-subtle text-[11.5px] font-semibold text-ink-muted">
              <th className="px-3.5 py-2.5">Thời gian</th>
              <th className="px-3.5 py-2.5">Quản trị viên</th>
              <th className="px-3.5 py-2.5">Hành động</th>
              <th className="px-3.5 py-2.5">Đối tượng</th>
              <th className="px-3.5 py-2.5">Lý do & IP</th>
            </tr>
          </thead>
          <tbody>
            {items.length === 0 ? (
              <tr>
                <td colSpan={5} className="px-4 py-8 text-center text-ink-muted">
                  Chưa có bản ghi nhật ký quản trị nào.
                </td>
              </tr>
            ) : (
              items.map((row) => (
                <tr key={row.id} className="border-b border-line last:border-b-0">
                  <td className="px-3.5 py-2.5 text-ink-muted">{fmtShortDateTime(row.created_at)}</td>
                  <td className="px-3.5 py-2.5 font-medium">{row.admin_email || 'Hệ thống'}</td>
                  <td className="px-3.5 py-2.5">
                    <StatusText tone="info">{row.action}</StatusText>
                  </td>
                  <td className="px-3.5 py-2.5 font-mono text-[11.5px]">
                    {row.target_type}:{row.target_id}
                  </td>
                  <td className="px-3.5 py-2.5">
                    <div>{row.reason || '—'}</div>
                    <div className="text-[11px] text-ink-muted">IP: {row.ip_address || '—'}</div>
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
