import React from 'react'
import { Dialog } from '@/components/ui'
import type { AdminAuditLogRow } from '../api/adminQueries'

interface Props {
  row: AdminAuditLogRow | null
  onClose: () => void
}

export function AuditDiffModal({ row, onClose }: Props) {
  return (
    <Dialog
      open={Boolean(row)}
      onOpenChange={(open) => !open && onClose()}
      title={row ? `Chi tiết Audit #${row.id}: ${row.action}` : 'Chi tiết Audit'}
      description={row ? `${row.target_type}:${row.target_id} · IP ${row.ip_address || '—'}` : ''}
      size="lg"
    >
      {row && (
        <div data-testid="admin-audit-diff-modal" className="grid grid-cols-1 gap-3 sm:grid-cols-2 text-[12px]">
          <div className="flex flex-col gap-1">
            <div className="font-semibold text-ink-muted">Trước thay đổi (before_json)</div>
            <pre className="max-h-72 overflow-auto rounded-lg border border-line bg-surface-subtle p-3 font-mono text-[11.5px]">
              {row.before_json ? JSON.stringify(row.before_json, null, 2) : '—'}
            </pre>
          </div>
          <div className="flex flex-col gap-1">
            <div className="font-semibold text-ink-muted">Sau thay đổi (after_json)</div>
            <pre className="max-h-72 overflow-auto rounded-lg border border-line bg-surface-subtle p-3 font-mono text-[11.5px]">
              {row.after_json ? JSON.stringify(row.after_json, null, 2) : '—'}
            </pre>
          </div>
        </div>
      )}
    </Dialog>
  )
}
