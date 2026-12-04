import React, { useState } from 'react'
import { Search } from 'lucide-react'
import { fmtInt, fmtShortDateTime } from '@/shared/format'
import { Button, Dialog, StatusText } from '@/shared/ui'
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
          <h1 className="text-[18px] font-bold text-ink">Quản lý UID Shopee</h1>
          <p className="text-[12.5px] text-ink-muted">
            {fmtInt(total)} UID đã liên kết thiết bị · Bấm vào hàng để mở khóa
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
              placeholder="Tìm UID, hồ sơ thiết bị, email..."
              className="rounded-lg border border-line bg-surface py-1.5 pr-3 pl-8 text-[13px] outline-none focus:border-brand"
            />
          </div>
        </div>
      </div>

      <div className="overflow-x-auto rounded-xl border border-line bg-surface">
        <table className="w-full border-collapse text-left text-[12.5px]">
          <thead>
            <tr className="border-b border-line bg-surface-subtle text-[11.5px] font-semibold text-ink-muted">
              <th className="px-3.5 py-2.5">UID Shopee</th>
              <th className="px-3.5 py-2.5">Hồ sơ thiết bị</th>
              <th className="px-3.5 py-2.5">Chủ sở hữu hiện tại</th>
              <th className="px-3.5 py-2.5">Thời gian chờ</th>
            </tr>
          </thead>
          <tbody>
            {items.length === 0 ? (
              <tr>
                <td colSpan={4} className="px-4 py-8 text-center text-ink-muted">
                  Chưa có bản ghi UID Shopee nào.
                </td>
              </tr>
            ) : (
              items.map((row) => (
                <tr
                  key={row.spc_u}
                  data-testid={`admin-release-uid-${row.spc_u}`}
                  onClick={() => {
                    setReleaseTarget(row.spc_u)
                    setReleaseReason('')
                  }}
                  className="cursor-pointer border-b border-line transition-colors last:border-b-0 hover:bg-surface-subtle/70"
                >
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
                      ? `Chờ đến ${fmtShortDateTime(row.cooldown_until)}`
                      : 'Sẵn sàng'}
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
        description="Tài khoản cũ sẽ được lưu trữ, các bài chờ đăng sẽ bị hủy và bỏ thời gian chờ. Hồ sơ thiết bị vẫn được giữ cố định."
        size="sm"
      >
        <form onSubmit={handleRelease} className="flex flex-col gap-3 text-[13px]">
          <label className="flex flex-col gap-1">
            <span>Lý do mở khóa</span>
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
