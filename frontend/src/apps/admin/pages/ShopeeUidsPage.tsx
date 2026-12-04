import React, { useState } from 'react'
import { RefreshCw, Search, Unlock } from 'lucide-react'
import { fmtInt, fmtShortDateTime } from '@/shared/format'
import { Button, Dialog, StatusText } from '@/components/ui'
import { useAdminAuth } from '../AdminAuthProvider'
import { useAdminShopeeUidsQuery, useReleaseShopeeUidMutation } from '../api/adminQueries'
import { AdminPagination } from '../components/AdminPagination'

export function ShopeeUidsPage() {
  const { toast } = useAdminAuth()
  const [search, setSearch] = useState('')
  const [offset, setOffset] = useState(0)
  const limit = 50
  const [releaseTarget, setReleaseTarget] = useState<string | null>(null)
  const [releaseReason, setReleaseReason] = useState('')

  const uidsQ = useAdminShopeeUidsQuery({ search, limit, offset })
  const releaseMut = useReleaseShopeeUidMutation()

  const handleRelease = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!releaseTarget) return
    try {
      const res = await releaseMut.mutateAsync({
        spcU: releaseTarget,
        reason: releaseReason.trim() || undefined,
      })
      toast(
        'success',
        `Đã mở khóa UID ${res.spc_u} (lưu trữ ${res.accounts_archived} shop, hủy ${res.jobs_cancelled} bài chờ).`
      )
      setReleaseTarget(null)
      setReleaseReason('')
    } catch (err) {
      toast('error', err instanceof Error ? err.message : 'Mở khóa UID thất bại.')
    }
  }

  const items = uidsQ.data?.items ?? []
  const total = uidsQ.data?.total ?? 0

  return (
    <div data-testid="admin-uids-page" className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-[18px] font-bold text-ink">Kho khóa UID Shopee (SPC_U)</h1>
          <p className="text-[12.5px] text-ink-muted">
            Tổng {fmtInt(total)} định danh SPC_U gắn thiết bị ký 76B bất biến
          </p>
        </div>
        <div className="flex items-center gap-2">
          <div className="relative">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 h-4 w-4 -translate-y-1/2 text-ink-muted" />
            <input
              type="search"
              data-testid="admin-uids-search"
              value={search}
              onChange={(e) => {
                setSearch(e.target.value)
                setOffset(0)
              }}
              placeholder="Tìm SPC_U, profile, email..."
              className="rounded-lg border border-line bg-surface py-1.5 pr-3 pl-8 text-[13px] outline-none focus:border-brand"
            />
          </div>
          <Button variant="secondary" size="sm" onClick={() => void uidsQ.refetch()}>
            <RefreshCw className="h-3.5 w-3.5" />
            Làm mới
          </Button>
        </div>
      </div>

      <div className="overflow-x-auto rounded-xl border border-line bg-surface">
        <table className="w-full border-collapse text-left text-[12.5px]">
          <thead>
            <tr className="border-b border-line bg-surface-subtle text-[11.5px] font-semibold text-ink-muted">
              <th className="px-3.5 py-2.5">SPC_U</th>
              <th className="px-3.5 py-2.5">Device Profile (76B)</th>
              <th className="px-3.5 py-2.5">Chủ sở hữu hiện tại</th>
              <th className="px-3.5 py-2.5">Cooldown / Gỡ gắn</th>
              <th className="px-3.5 py-2.5 text-right">Thao tác</th>
            </tr>
          </thead>
          <tbody>
            {items.length === 0 ? (
              <tr>
                <td colSpan={5} className="px-4 py-8 text-center text-ink-muted">
                  Chưa có bản ghi UID Shopee nào.
                </td>
              </tr>
            ) : (
              items.map((row) => (
                <tr key={row.spc_u} className="border-b border-line last:border-b-0">
                  <td className="px-3.5 py-2.5 font-mono font-semibold">{row.spc_u}</td>
                  <td className="px-3.5 py-2.5">
                    <div className="font-medium">{row.device_profile_name}</div>
                    <div className="text-[11.5px] text-ink-muted">{row.hw_model}</div>
                  </td>
                  <td className="px-3.5 py-2.5">
                    {row.owner_email ? (
                      <StatusText tone="success">{row.owner_email}</StatusText>
                    ) : (
                      <StatusText tone="neutral">
                        Đã gỡ liên kết ({row.last_owner_email || '—'})
                      </StatusText>
                    )}
                  </td>
                  <td className="px-3.5 py-2.5 text-ink-muted">
                    {row.cooldown_until
                      ? `Cooldown đến ${fmtShortDateTime(row.cooldown_until)}`
                      : 'Không cooldown'}
                  </td>
                  <td className="px-3.5 py-2.5 text-right">
                    <Button
                      variant="secondary"
                      size="sm"
                      data-testid={`admin-release-uid-${row.spc_u}`}
                      onClick={() => {
                        setReleaseTarget(row.spc_u)
                        setReleaseReason('')
                      }}
                    >
                      <Unlock className="h-3.5 w-3.5" />
                      Mở khóa UID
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
        testIdPrefix="admin-uids"
      />

      <Dialog
        open={Boolean(releaseTarget)}
        onOpenChange={(o) => !o && setReleaseTarget(null)}
        title={`Mở khóa UID Shopee ${releaseTarget || ''}?`}
        description="Thao tác sẽ lưu trữ tài khoản Shopee cũ, hủy toàn bộ bài đăng đang chờ và xóa cooldown nhưng vẫn giữ nguyên Device Profile 76B cố định."
        size="sm"
      >
        <form onSubmit={handleRelease} className="flex flex-col gap-3 text-[13px]">
          <label className="flex flex-col gap-1">
            <span>Lý do mở khóa (ghi vào Nhật ký quản trị)</span>
            <input
              type="text"
              data-testid="admin-release-uid-reason"
              value={releaseReason}
              onChange={(e) => setReleaseReason(e.target.value)}
              placeholder="Ví dụ: Chuyển shop sang tài khoản mới theo yêu cầu khách"
              className="rounded-lg border border-line px-3 py-1.5"
            />
          </label>
          <div className="flex justify-end gap-2 pt-1">
            <Button variant="secondary" type="button" onClick={() => setReleaseTarget(null)}>
              Hủy
            </Button>
            <Button variant="danger" type="submit" loading={releaseMut.isPending}>
              Mở khóa UID
            </Button>
          </div>
        </form>
      </Dialog>
    </div>
  )
}
