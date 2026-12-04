import React, { useState } from 'react'
import { AlertTriangle, Eye, Pencil, RefreshCw, Search, ShieldAlert, ShieldCheck } from 'lucide-react'
import { fmtShortDateTime, fmtInt } from '@/shared/format'
import { Button, Dialog, StatusText } from '@/components/ui'
import { useAdminAuth } from '../AdminAuthProvider'
import {
  useAdminPlansQuery,
  useAdminUsersQuery,
  useUpdateUserPlanMutation,
  type AdminCustomLimitsPayload,
  type AdminUserOverviewRow,
} from '../api/adminQueries'

interface Props {
  onInspectWorkspace: (userId: string) => void
}

export function UsersPage({ onInspectWorkspace }: Props) {
  const { toast } = useAdminAuth()
  const [search, setSearch] = useState('')
  const [offset, setOffset] = useState(0)
  const limit = 25

  const usersQ = useAdminUsersQuery({ search, limit, offset })
  const plansQ = useAdminPlansQuery()
  const updateMut = useUpdateUserPlanMutation()

  const [editing, setEditing] = useState<AdminUserOverviewRow | null>(null)
  const [planCode, setPlanCode] = useState('free')
  const [durationDays, setDurationDays] = useState('')
  const [clearExpiry, setClearExpiry] = useState(false)
  const [isSuspended, setIsSuspended] = useState(false)
  const [suspendedReason, setSuspendedReason] = useState('')
  const [cooldownOverride, setCooldownOverride] = useState('')
  const [apiLimitOverride, setApiLimitOverride] = useState('')
  const [clearCustom, setClearCustom] = useState(false)
  const [auditReason, setAuditReason] = useState('')

  const openEdit = (row: AdminUserOverviewRow) => {
    setEditing(row)
    setPlanCode(row.plan_code)
    setDurationDays('')
    setClearExpiry(false)
    setIsSuspended(row.is_suspended)
    setSuspendedReason(row.suspended_reason || '')
    const custom = row.custom_limits || {}
    setCooldownOverride(
      custom.tiktok_crawl_cooldown_sec !== undefined ? String(custom.tiktok_crawl_cooldown_sec) : ''
    )
    setApiLimitOverride(
      custom.daily_api_units_limit !== undefined ? String(custom.daily_api_units_limit) : ''
    )
    setClearCustom(false)
    setAuditReason('')
  }

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!editing) return
    const customLimits: AdminCustomLimitsPayload = {}
    if (!clearCustom) {
      if (cooldownOverride.trim() !== '') {
        customLimits.tiktok_crawl_cooldown_sec = Math.max(0, Number(cooldownOverride))
      }
      if (apiLimitOverride.trim() !== '') {
        const parsed = Number(apiLimitOverride)
        if (parsed > 0) customLimits.daily_api_units_limit = parsed
      }
    }
    try {
      await updateMut.mutateAsync({
        userId: editing.id,
        body: {
          plan_code: planCode,
          clear_plan_expiry: clearExpiry,
          duration_days: !clearExpiry && durationDays.trim() ? Number(durationDays) : undefined,
          is_suspended: isSuspended,
          suspended_reason: isSuspended ? suspendedReason.trim() : '',
          reason: auditReason.trim() || suspendedReason.trim(),
          clear_custom_limits: clearCustom,
          custom_limits: !clearCustom && Object.keys(customLimits).length > 0 ? customLimits : undefined,
        },
      })
      toast('success', `Đã cập nhật khách hàng ${editing.email}.`)
      setEditing(null)
    } catch (err) {
      toast('error', err instanceof Error ? err.message : 'Cập nhật thất bại.')
    }
  }

  const rows = usersQ.data?.items ?? []
  const total = usersQ.data?.total ?? 0

  return (
    <div data-testid="admin-users-page" className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-[18px] font-bold text-ink">Quản lý khách hàng</h1>
          <p className="text-[12.5px] text-ink-muted">
            Tổng {fmtInt(total)} tài khoản khách hàng · 100% tách biệt khỏi bảng quản trị
          </p>
        </div>
        <div className="flex items-center gap-2">
          <div className="relative">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 h-4 w-4 -translate-y-1/2 text-ink-muted" />
            <input
              type="search"
              data-testid="admin-users-search"
              value={search}
              onChange={(e) => {
                setSearch(e.target.value)
                setOffset(0)
              }}
              placeholder="Tìm email hoặc tên..."
              className="rounded-lg border border-line bg-surface py-1.5 pr-3 pl-8 text-[13px] outline-none focus:border-brand"
            />
          </div>
          <Button variant="secondary" size="sm" onClick={() => void usersQ.refetch()}>
            <RefreshCw className="h-3.5 w-3.5" />
            Làm mới
          </Button>
        </div>
      </div>

      <div className="overflow-x-auto rounded-xl border border-line bg-surface">
        <table className="w-full border-collapse text-left text-[12.5px]">
          <thead>
            <tr className="border-b border-line bg-surface-subtle text-[11.5px] font-semibold text-ink-muted">
              <th className="px-3.5 py-2.5">Khách hàng</th>
              <th className="px-3.5 py-2.5">Gói dịch vụ</th>
              <th className="px-3.5 py-2.5">Shopee / Bài đăng</th>
              <th className="px-3.5 py-2.5">API Shopee hôm nay</th>
              <th className="px-3.5 py-2.5">Trạng thái & Cảnh báo</th>
              <th className="px-3.5 py-2.5 text-right">Thao tác</th>
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td colSpan={6} className="px-4 py-8 text-center text-ink-muted">
                  {usersQ.isLoading ? 'Đang tải danh sách khách hàng...' : 'Không có khách hàng phù hợp.'}
                </td>
              </tr>
            ) : (
              rows.map((u) => (
                <tr key={u.id} className="border-b border-line last:border-b-0 hover:bg-surface-subtle/50">
                  <td className="px-3.5 py-2.5">
                    <div className="font-semibold text-ink">{u.email}</div>
                    <div className="text-[11.5px] text-ink-muted">
                      {u.name || '—'} · Tạo {fmtShortDateTime(u.created_at)}
                    </div>
                  </td>
                  <td className="px-3.5 py-2.5">
                    <div className="font-medium text-ink">{u.plan_display_name}</div>
                    <div className="text-[11.5px] text-ink-muted">
                      {u.plan_expires_at ? `Hạn ${fmtShortDateTime(u.plan_expires_at)}` : 'Vĩnh viễn'}
                    </div>
                  </td>
                  <td className="px-3.5 py-2.5">
                    <div>{fmtInt(u.shopee_accounts_count)} shop</div>
                    <div className="text-[11.5px] text-ink-muted">{fmtInt(u.publish_total_used)} bài hôm nay</div>
                  </td>
                  <td className="px-3.5 py-2.5">
                    <span className="font-medium">
                      {fmtInt(u.shopee_requests_used)} / {fmtInt(u.daily_api_units_limit)}
                    </span>
                    <div className="text-[11.5px] text-ink-muted">
                      TikTok: {fmtInt(u.tiktok_requests_used)} · Ký: {fmtInt(u.shopee_signs_used)}
                    </div>
                  </td>
                  <td className="px-3.5 py-2.5">
                    <div className="flex flex-col gap-1">
                      <StatusText tone={u.is_suspended ? 'danger' : 'success'}>
                        {u.is_suspended ? 'Đã tạm khóa' : 'Hoạt động'}
                      </StatusText>
                      {u.suspended_reason && (
                        <span className="text-[11px] text-red-700">Lý do: {u.suspended_reason}</span>
                      )}
                      {u.abuse_flags && u.abuse_flags.length > 0 && (
                        <span className="inline-flex items-center gap-1 text-[11px] text-amber-700">
                          <AlertTriangle className="h-3 w-3 shrink-0" />
                          {u.abuse_flags[0]}
                        </span>
                      )}
                    </div>
                  </td>
                  <td className="px-3.5 py-2.5 text-right">
                    <div className="inline-flex items-center gap-1.5">
                      <Button
                        variant="secondary"
                        size="sm"
                        data-testid={`admin-inspect-workspace-${u.id}`}
                        onClick={() => onInspectWorkspace(u.id)}
                      >
                        <Eye className="h-3.5 w-3.5" />
                        Workspace
                      </Button>
                      <Button
                        variant="secondary"
                        size="sm"
                        data-testid={`admin-edit-user-${u.id}`}
                        onClick={() => openEdit(u)}
                      >
                        <Pencil className="h-3.5 w-3.5" />
                        Sửa
                      </Button>
                    </div>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {total > limit && (
        <div className="flex items-center justify-between text-[12.5px] text-ink-muted">
          <span>
            Hiển thị {offset + 1}–{Math.min(offset + limit, total)} / {total}
          </span>
          <div className="flex gap-2">
            <Button
              variant="secondary"
              size="sm"
              disabled={offset === 0}
              onClick={() => setOffset(Math.max(0, offset - limit))}
            >
              Trang trước
            </Button>
            <Button
              variant="secondary"
              size="sm"
              disabled={offset + limit >= total}
              onClick={() => setOffset(offset + limit)}
            >
              Trang sau
            </Button>
          </div>
        </div>
      )}

      <Dialog
        open={Boolean(editing)}
        onOpenChange={(o) => !o && setEditing(null)}
        title={`Cập nhật khách hàng: ${editing?.email || ''}`}
        description="Mọi thay đổi đều tự động ghi nhận vào Nhật ký quản trị bất biến."
        size="md"
      >
        <form onSubmit={handleSave} className="flex flex-col gap-3 text-[13px]">
          <label className="flex flex-col gap-1">
            <span className="font-medium">Gói dịch vụ</span>
            <select
              value={planCode}
              onChange={(e) => setPlanCode(e.target.value)}
              className="rounded-lg border border-line bg-surface px-3 py-2"
            >
              {(plansQ.data?.items ?? []).map((p) => (
                <option key={p.code} value={p.code}>
                  {p.display_name} ({p.code})
                </option>
              ))}
            </select>
          </label>

          <div className="grid grid-cols-2 gap-3">
            <label className="flex flex-col gap-1">
              <span className="font-medium">Gia hạn thêm (ngày)</span>
              <input
                type="number"
                min={1}
                max={3650}
                disabled={clearExpiry}
                value={durationDays}
                onChange={(e) => setDurationDays(e.target.value)}
                placeholder="Để trống nếu giữ nguyên"
                className="rounded-lg border border-line px-3 py-1.5"
              />
            </label>
            <label className="mt-6 flex items-center gap-2">
              <input
                type="checkbox"
                checked={clearExpiry}
                onChange={(e) => setClearExpiry(e.target.checked)}
              />
              <span>Gỡ hạn dùng (Vĩnh viễn)</span>
            </label>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <label className="flex flex-col gap-1">
              <span className="font-medium">Override API Shopee/ngày</span>
              <input
                type="number"
                min={1}
                disabled={clearCustom}
                value={apiLimitOverride}
                onChange={(e) => setApiLimitOverride(e.target.value)}
                placeholder="Mặc định gói"
                className="rounded-lg border border-line px-3 py-1.5"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span className="font-medium">Override Cooldown TikTok (giây, 0 = tắt)</span>
              <input
                type="number"
                min={0}
                disabled={clearCustom}
                value={cooldownOverride}
                onChange={(e) => setCooldownOverride(e.target.value)}
                placeholder="Mặc định gói"
                className="rounded-lg border border-line px-3 py-1.5"
              />
            </label>
          </div>

          <label className="flex items-center gap-2 text-[12.5px]">
            <input
              type="checkbox"
              checked={clearCustom}
              onChange={(e) => setClearCustom(e.target.checked)}
            />
            <span>Xóa toàn bộ hạn mức riêng (quay về chuẩn gói)</span>
          </label>

          <div className="rounded-lg border border-line bg-surface-subtle p-3">
            <label className="flex items-center gap-2 font-medium">
              <input
                type="checkbox"
                data-testid="admin-edit-user-suspend-toggle"
                checked={isSuspended}
                onChange={(e) => setIsSuspended(e.target.checked)}
              />
              {isSuspended ? (
                <ShieldAlert className="h-4 w-4 text-red-600" />
              ) : (
                <ShieldCheck className="h-4 w-4 text-emerald-600" />
              )}
              <span>Tạm khóa tài khoản khách hàng (thu hồi ngay toàn bộ phiên & WebSocket)</span>
            </label>
            {isSuspended && (
              <input
                type="text"
                data-testid="admin-edit-user-suspend-reason"
                value={suspendedReason}
                onChange={(e) => setSuspendedReason(e.target.value)}
                placeholder="Lý do tạm khóa..."
                className="mt-2 w-full rounded-lg border border-line bg-surface px-3 py-1.5 text-[12.5px]"
              />
            )}
          </div>

          <label className="flex flex-col gap-1">
            <span className="font-medium">Ghi chú Audit (tùy chọn)</span>
            <input
              type="text"
              value={auditReason}
              onChange={(e) => setAuditReason(e.target.value)}
              placeholder="Ví dụ: Gia hạn VIP 30 ngày theo đơn #1234"
              className="rounded-lg border border-line px-3 py-1.5"
            />
          </label>

          <div className="flex justify-end gap-2 pt-2">
            <Button variant="secondary" type="button" onClick={() => setEditing(null)}>
              Hủy
            </Button>
            <Button
              variant="primary"
              type="submit"
              data-testid="admin-edit-user-save"
              loading={updateMut.isPending}
            >
              Lưu thay đổi
            </Button>
          </div>
        </form>
      </Dialog>
    </div>
  )
}
