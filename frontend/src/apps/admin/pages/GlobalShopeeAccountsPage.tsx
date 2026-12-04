import React, { useState } from 'react'
import { Eye, RefreshCw, Search } from 'lucide-react'
import { fmtInt, fmtShortDateTime, fmtVnd } from '@/shared/format'
import { Button, StatusText } from '@/components/ui'
import { useAdminShopeeAccountsQuery } from '../api/adminQueries'
import { AdminPagination } from '../components/AdminPagination'

interface Props {
  onInspectWorkspace: (userId: string) => void
}

export function GlobalShopeeAccountsPage({ onInspectWorkspace }: Props) {
  const [search, setSearch] = useState('')
  const [status, setStatus] = useState('')
  const [offset, setOffset] = useState(0)
  const limit = 25

  const accountsQ = useAdminShopeeAccountsQuery({ search, status, limit, offset })
  const rows = accountsQ.data?.items ?? []
  const total = accountsQ.data?.total ?? 0

  return (
    <div data-testid="admin-shopee-accounts-page" className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-[18px] font-bold text-ink">Tài khoản Shopee toàn hệ thống</h1>
          <p className="text-[12.5px] text-ink-muted">
            Phân trang & lọc trực tiếp trên SQL · Tổng {fmtInt(total)} tài khoản đang hoạt động
          </p>
        </div>
        <div className="flex items-center gap-2">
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
              placeholder="Tìm shop, SPC_U, email chủ..."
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
            <option value="">Mọi trạng thái</option>
            <option value="LIVE">LIVE</option>
            <option value="EXPIRED">EXPIRED</option>
            <option value="UNKNOWN">UNKNOWN</option>
          </select>
          <Button variant="secondary" size="sm" onClick={() => void accountsQ.refetch()}>
            <RefreshCw className="h-3.5 w-3.5" />
            Làm mới
          </Button>
        </div>
      </div>

      <div className="overflow-x-auto rounded-xl border border-line bg-surface">
        <table className="w-full border-collapse text-left text-[12.5px]">
          <thead>
            <tr className="border-b border-line bg-surface-subtle text-[11.5px] font-semibold text-ink-muted">
              <th className="px-3.5 py-2.5">Shop / SPC_U</th>
              <th className="px-3.5 py-2.5">Chủ sở hữu</th>
              <th className="px-3.5 py-2.5">Cookie & Quyền</th>
              <th className="px-3.5 py-2.5">Hiệu suất 30 ngày</th>
              <th className="px-3.5 py-2.5">Cập nhật</th>
              <th className="px-3.5 py-2.5 text-right">Thao tác</th>
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td colSpan={6} className="px-4 py-8 text-center text-ink-muted">
                  {accountsQ.isLoading ? 'Đang tải...' : 'Không có tài khoản Shopee nào.'}
                </td>
              </tr>
            ) : (
              rows.map((r) => (
                <tr key={r.id} className="border-b border-line last:border-b-0 hover:bg-surface-subtle/50">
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
                        {r.cookie_status}
                      </StatusText>
                      <span className="text-[11px] text-ink-muted">
                        {r.can_post_video === false ? 'Khóa đăng' : 'Đăng OK'} ·{' '}
                        {r.can_attach_cart === false ? 'Không giỏ' : 'Giỏ OK'}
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
                  <td className="px-3.5 py-2.5 text-right">
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => onInspectWorkspace(r.owner_user_id)}
                    >
                      <Eye className="h-3.5 w-3.5" />
                      Chủ shop
                    </Button>
                  </td>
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
