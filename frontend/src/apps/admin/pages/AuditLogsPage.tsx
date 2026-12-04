import React, { useState } from 'react'
import { FileDiff } from 'lucide-react'
import { cn, fmtInt, fmtShortDateTime } from '@/shared/format'
import { StatusText } from '@/shared/ui'
import { useAdminAuditLogsQuery, type AdminAuditLogRow } from '../api/adminQueries'
import { AdminPagination } from '../components/AdminPagination'
import { AuditDiffModal } from '../components/AuditDiffModal'

export function AuditLogsPage() {
  const [targetType, setTargetType] = useState('')
  const [action, setAction] = useState('')
  const [offset, setOffset] = useState(0)
  const [diffRow, setDiffRow] = useState<AdminAuditLogRow | null>(null)
  const limit = 30

  const logsQ = useAdminAuditLogsQuery({ target_type: targetType, action, limit, offset })
  const items = logsQ.data?.items ?? []
  const total = logsQ.data?.total ?? 0

  return (
    <div data-testid="admin-audit-logs-page" className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-[18px] font-bold text-ink">Nhật ký quản trị</h1>
          <p className="text-[12.5px] text-ink-muted">
            {fmtInt(total)} bản ghi · Bấm vào hàng có thay đổi để xem chi tiết
          </p>
        </div>
        <div className="flex items-center gap-2">
          <select
            data-testid="admin-audit-target-filter"
            value={targetType}
            onChange={(e) => {
              setTargetType(e.target.value)
              setOffset(0)
            }}
            className="rounded-lg border border-line bg-surface px-2.5 py-1.5 text-[12.5px]"
          >
            <option value="">Tất cả đối tượng</option>
            <option value="user">Khách hàng</option>
            <option value="plan">Gói dịch vụ</option>
            <option value="shopee_uid">UID Shopee</option>
            <option value="admin">Quản trị viên</option>
          </select>
          <input
            type="search"
            data-testid="admin-audit-action-search"
            value={action}
            onChange={(e) => {
              setAction(e.target.value)
              setOffset(0)
            }}
            placeholder="Tìm theo hành động..."
            className="rounded-lg border border-line bg-surface px-3 py-1.5 text-[12.5px]"
          />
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
              <th className="px-3.5 py-2.5">Lý do &amp; IP</th>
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
              items.map((row) => {
                const hasDiff = Boolean(row.before_json || row.after_json)
                return (
                  <tr
                    key={row.id}
                    data-testid={hasDiff ? `admin-audit-diff-${row.id}` : undefined}
                    onClick={hasDiff ? () => setDiffRow(row) : undefined}
                    className={cn(
                      'border-b border-line transition-colors last:border-b-0',
                      hasDiff && 'cursor-pointer hover:bg-surface-subtle/70'
                    )}
                  >
                    <td className="px-3.5 py-2.5 text-ink-muted">{fmtShortDateTime(row.created_at)}</td>
                    <td className="px-3.5 py-2.5 font-medium">{row.admin_email || 'Hệ thống'}</td>
                    <td className="px-3.5 py-2.5">
                      <div className="flex items-center gap-1.5">
                        <StatusText tone="info">{row.action}</StatusText>
                        {hasDiff && (
                          <span
                            title="Bấm vào hàng để xem chi tiết thay đổi"
                            className="inline-flex items-center gap-0.5 rounded bg-surface-subtle px-1.5 py-0.5 text-[10.5px] text-ink-muted"
                          >
                            <FileDiff className="h-3 w-3" />
                            Chi tiết
                          </span>
                        )}
                      </div>
                    </td>
                    <td className="px-3.5 py-2.5 font-mono text-[11.5px]">
                      {row.target_type}:{row.target_id}
                    </td>
                    <td className="px-3.5 py-2.5">
                      <div>{row.reason || '—'}</div>
                      <div className="text-[11px] text-ink-muted">IP: {row.ip_address || '—'}</div>
                    </td>
                  </tr>
                )
              })
            )}
          </tbody>
        </table>
      </div>

      <AdminPagination
        offset={offset}
        limit={limit}
        total={total}
        onChangeOffset={setOffset}
        testIdPrefix="admin-audit-logs"
      />

      <AuditDiffModal row={diffRow} onClose={() => setDiffRow(null)} />
    </div>
  )
}
