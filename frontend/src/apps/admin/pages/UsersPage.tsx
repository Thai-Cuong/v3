import React, { useState } from 'react'
import { AlertTriangle, Eye, Pencil, RefreshCw, Search } from 'lucide-react'
import { fmtInt, fmtShortDateTime } from '@/shared/format'
import { Button, StatusText } from '@/components/ui'
import { useAdminAuth } from '../AdminAuthProvider'
import {
  useAdminPlansQuery,
  useAdminUsersQuery,
  useUpdateUserPlanMutation,
  type AdminUpdateUserPlanRequest,
  type AdminUserOverviewRow,
} from '../api/adminQueries'
import { AdminPagination } from '../components/AdminPagination'
import { UserEditModal } from '../components/UserEditModal'

interface Props {
  onInspectWorkspace: (userId: string) => void
}

function formatExpirySummary(expiresAt: string | null | undefined): string {
  if (!expiresAt) return 'Vĩnh viễn'
  const diffDays = Math.ceil((new Date(expiresAt).getTime() - Date.now()) / 86_400_000)
  const dateTxt = fmtShortDateTime(expiresAt)
  if (diffDays < 0) return `Hết hạn (${dateTxt})`
  if (diffDays === 0) return `Hết hạn hôm nay (${dateTxt})`
  return `Còn ${diffDays} ngày (${dateTxt})`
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

  const handleSave = async (userId: string, body: AdminUpdateUserPlanRequest) => {
    try {
      const res = await updateMut.mutateAsync({ userId, body })
      toast(
        'success',
        `Đã cập nhật ${res.user.email} (gói ${res.user.plan_code}${res.sessions_revoked ? `, thu hồi ${res.sessions_revoked} phiên` : ''}).`
      )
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
            Tổng {fmtInt(total)} tài khoản · Ngày thống kê {usersQ.data?.usage_date || 'hôm nay'}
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
              placeholder="Tìm theo email hoặc tên..."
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
              rows.map((u) => {
                const customKeys = Object.keys(u.custom_limits ?? {})
                const flags = u.abuse_flags ?? []
                const hasSevereFlag = flags.some((f) => /replay|rate-limit|chạm trần/i.test(f))
                return (
                  <tr key={u.id} className="border-b border-line last:border-b-0 hover:bg-surface-subtle/50">
                    <td className="px-3.5 py-2.5">
                      <div className="font-semibold text-ink">{u.email}</div>
                      <div className="text-[11.5px] text-ink-muted">
                        {u.name || '—'} · Tạo {fmtShortDateTime(u.created_at)}
                      </div>
                    </td>
                    <td className="px-3.5 py-2.5">
                      <div className="flex flex-wrap items-center gap-1.5 font-medium text-ink">
                        <span>{u.plan_display_name}</span>
                        {customKeys.length > 0 && (
                          <span
                            data-testid={`admin-user-custom-badge-${u.id}`}
                            className="rounded-md border border-indigo-200 bg-indigo-50 px-1.5 py-0.5 text-[10.5px] font-semibold text-indigo-700"
                          >
                            Giới hạn riêng
                          </span>
                        )}
                      </div>
                      <div className="text-[11.5px] text-ink-muted">
                        {formatExpirySummary(u.plan_expires_at)}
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
                        {u.is_suspended ? (
                          <StatusText tone="danger">Đã tạm khóa</StatusText>
                        ) : !u.email_verified ? (
                          <StatusText tone="warning">Chưa xác nhận</StatusText>
                        ) : (
                          <StatusText tone="success">Hoạt động</StatusText>
                        )}
                        {u.suspended_reason && (
                          <span className="text-[11px] text-red-700">Lý do: {u.suspended_reason}</span>
                        )}
                        {flags.length > 0 && (
                          <div className="flex flex-col gap-0.5">
                            <span
                              data-testid={`admin-user-abuse-badge-${u.id}`}
                              title={flags.join(' | ')}
                              className={`inline-flex w-fit items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium ${
                                hasSevereFlag
                                  ? 'bg-red-50 text-red-700'
                                  : 'bg-amber-50 text-amber-800'
                              }`}
                            >
                              <AlertTriangle className="h-3 w-3 shrink-0" />
                              Bất thường ({flags.length})
                            </span>
                            {flags.map((flag, idx) => (
                              <span key={idx} className="text-[11px] text-ink-muted">
                                • {flag}
                              </span>
                            ))}
                          </div>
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
                          onClick={() => setEditing(u)}
                        >
                          <Pencil className="h-3.5 w-3.5" />
                          Sửa
                        </Button>
                      </div>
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
        testIdPrefix="admin-users"
      />

      <UserEditModal
        user={editing}
        plans={plansQ.data?.items ?? []}
        saving={updateMut.isPending}
        onClose={() => setEditing(null)}
        onSubmit={handleSave}
      />
    </div>
  )
}
