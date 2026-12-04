import React, { useEffect, useState } from 'react'
import { Search, User, X } from 'lucide-react'
import { fmtInt, fmtShortDateTime, fmtVnd } from '@/shared/format'
import { StatusText } from '@/shared/ui'
import { useAdminShopeeAccountsQuery } from '../api/adminQueries'
import { AdminPagination } from '../components/AdminPagination'

function cookieStatusVi(status: string): string {
  if (status === 'LIVE') return 'Đang hoạt động'
  if (status === 'EXPIRED') return 'Hết hạn'
  if (status === 'ERROR') return 'Lỗi cookie'
  if (status === 'NO_SPC_ST') return 'Thiếu SPC_ST'
  return 'Chưa kiểm tra'
}

interface Props {
  filterUser?: { id: string; email: string } | null
  onClearFilterUser?: () => void
  onInspectAccount: (userId: string, accountId: string) => void
}

export function GlobalShopeeAccountsPage({
  filterUser = null,
  onClearFilterUser,
  onInspectAccount,
}: Props) {
  const [search, setSearch] = useState('')
  const [status, setStatus] = useState('')
  const [offset, setOffset] = useState(0)
  const limit = 25

  useEffect(() => {
    setOffset(0)
  }, [filterUser?.id])

  const accountsQ = useAdminShopeeAccountsQuery({
    search,
    status,
    user_id: filterUser?.id,
    limit,
    offset,
  })
  const rows = accountsQ.data?.items ?? []
  const total = accountsQ.data?.total ?? 0

  return (
    <div data-testid="admin-shopee-accounts-page" className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-[18px] font-bold text-ink">Tài khoản Shopee</h1>
          <p className="text-[12.5px] text-ink-muted">
            {filterUser
              ? `Đang lọc của ${filterUser.email} · ${fmtInt(total)} tài khoản`
              : `${fmtInt(total)} tài khoản · Chọn một hàng để xem chi tiết`}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 h-4 w-4 -translate-y-1/2 text-ink-muted" />
            <input
              type="search"
              data-testid="admin-shopee-accounts-search"
              value={search}
              onChange={(e) => {
                setSearch(e.target.value)
                setOffset(0)
              }}
              placeholder="Tìm tên shop, UID, email..."
              className="rounded-lg border border-line bg-surface py-1.5 pr-3 pl-8 text-[13px] outline-none focus:border-brand"
            />
          </div>
          <select
            value={status}
            onChange={(e) => {
              setStatus(e.target.value)
              setOffset(0)
            }}
            className="rounded-lg border border-line bg-surface px-2.5 py-1.5 text-[13px]"
          >
            <option value="">Tất cả trạng thái</option>
            <option value="LIVE">Đang hoạt động</option>
            <option value="EXPIRED">Hết hạn</option>
            <option value="UNKNOWN">Chưa kiểm tra</option>
          </select>
        </div>
      </div>

      {filterUser && (
        <div
          data-testid="admin-shopee-accounts-user-filter-chip"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-brand-border bg-brand-soft/60 px-3.5 py-2 text-[12.5px]"
        >
          <div className="flex items-center gap-2 text-ink">
            <User className="h-4 w-4 text-brand" />
            <span>
              Đang lọc theo khách hàng: <strong className="font-semibold text-brand">{filterUser.email}</strong>
            </span>
          </div>
          {onClearFilterUser && (
            <button
              type="button"
              data-testid="admin-shopee-accounts-clear-user-filter"
              onClick={onClearFilterUser}
              className="inline-flex items-center gap-1 rounded-md border border-brand-border bg-surface px-2 py-0.5 text-[11.5px] font-medium text-ink-secondary hover:text-ink"
            >
              <X className="h-3.5 w-3.5" />
              Xem tất cả khách hàng
            </button>
          )}
        </div>
      )}

      <div className="overflow-x-auto rounded-xl border border-line bg-surface">
        <table className="w-full border-collapse text-left text-[12.5px]">
          <thead>
            <tr className="border-b border-line bg-surface-subtle text-[11.5px] font-semibold text-ink-muted">
              <th className="px-3.5 py-2.5">Shop / SPC_U</th>
              <th className="px-3.5 py-2.5">Chủ sở hữu</th>
              <th className="px-3.5 py-2.5">Cookie &amp; Quyền</th>
              <th className="px-3.5 py-2.5">Hiệu suất 30 ngày</th>
              <th className="px-3.5 py-2.5">Cập nhật</th>
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td colSpan={5} className="px-4 py-8 text-center text-ink-muted">
                  {accountsQ.isLoading ? 'Đang tải...' : 'Không có tài khoản Shopee nào.'}
                </td>
              </tr>
            ) : (
              rows.map((r) => (
                <tr
                  key={r.id}
                  data-testid={`admin-shopee-account-row-${r.id}`}
                  onClick={() => onInspectAccount(r.owner_user_id, r.id)}
                  className="cursor-pointer border-b border-line transition-colors last:border-b-0 hover:bg-surface-subtle/70"
                >
                  <td className="px-3.5 py-2.5">
                    <div className="font-semibold text-ink">{r.name}</div>
                    <div className="text-[11.5px] text-ink-muted">
                      SPC_U: {r.spc_u} · {r.device_model || '—'}
                    </div>
                  </td>
                  <td className="px-3.5 py-2.5">
                    <div className="font-medium">{r.owner_email}</div>
                    <div className="text-[11.5px] text-ink-muted">Gói {r.owner_plan_code}</div>
                  </td>
                  <td className="px-3.5 py-2.5">
                    <div className="flex flex-col gap-1">
                      <StatusText
                        tone={
                          r.cookie_status === 'LIVE'
                            ? 'success'
                            : r.cookie_status === 'EXPIRED'
                              ? 'danger'
                              : 'warning'
                        }
                      >
                        {cookieStatusVi(r.cookie_status)}
                      </StatusText>
                      <span className="text-[11px] text-ink-muted">
                        {r.can_post_video === false ? 'Khóa đăng' : 'Được đăng'} ·{' '}
                        {r.can_attach_cart === false ? 'Không giỏ' : 'Có giỏ'}
                      </span>
                    </div>
                  </td>
                  <td className="px-3.5 py-2.5">
                    <div>
                      {fmtInt(r.orders_30d)} đơn · {fmtInt(r.clicks_30d)} click
                    </div>
                    <div className="text-[11.5px] text-ink-muted">
                      GMV {fmtVnd(r.gmv_30d)} · HH {fmtVnd(r.est_commission_30d)} · Video{' '}
                      {fmtInt(r.channel_video_count)}
                    </div>
                  </td>
                  <td className="px-3.5 py-2.5 text-ink-muted">{fmtShortDateTime(r.updated_at)}</td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      <AdminPagination
        offset={offset}
        limit={limit}
        total={total}
        onChangeOffset={setOffset}
        testIdPrefix="admin-shopee-accounts"
      />
    </div>
  )
}
