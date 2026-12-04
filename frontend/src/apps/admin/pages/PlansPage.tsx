import React, { useState } from 'react'
import { Pencil, Plus, RefreshCw, Trash2 } from 'lucide-react'
import { fmtInt } from '@/shared/format'
import { Button, ConfirmDialog, Dialog, StatusText } from '@/components/ui'
import { useAdminAuth } from '../AdminAuthProvider'
import {
  useAdminPlansQuery,
  useCreatePlanMutation,
  useDeletePlanMutation,
  useUpdatePlanMutation,
  type PlanResponse,
} from '../api/adminQueries'

export function PlansPage() {
  const { isSuperAdmin, toast } = useAdminAuth()
  const plansQ = useAdminPlansQuery()
  const createMut = useCreatePlanMutation()
  const updateMut = useUpdatePlanMutation()
  const deleteMut = useDeletePlanMutation()

  const [modalMode, setModalMode] = useState<'create' | 'edit' | null>(null)
  const [editingCode, setEditingCode] = useState('')
  const [code, setCode] = useState('')
  const [displayName, setDisplayName] = useState('')
  const [maxShopee, setMaxShopee] = useState('5')
  const [dailyPub, setDailyPub] = useState('30')
  const [dailyApi, setDailyApi] = useState('2000')
  const [maxChannels, setMaxChannels] = useState('30')
  const [maxDevices, setMaxDevices] = useState('3')
  const [durationDays, setDurationDays] = useState('30')
  const [priceVnd, setPriceVnd] = useState('0')
  const [deleteTarget, setDeleteTarget] = useState<string | null>(null)

  const openCreate = () => {
    setModalMode('create')
    setEditingCode('')
    setCode('')
    setDisplayName('')
    setMaxShopee('5')
    setDailyPub('30')
    setDailyApi('2000')
    setMaxChannels('30')
    setMaxDevices('3')
    setDurationDays('30')
    setPriceVnd('0')
  }

  const openEdit = (p: PlanResponse) => {
    setModalMode('edit')
    setEditingCode(p.code)
    setCode(p.code)
    setDisplayName(p.display_name)
    setMaxShopee(String(p.max_shopee_accounts))
    setDailyPub(String(p.daily_publish_per_account))
    setDailyApi(String(p.daily_api_units_limit))
    setMaxChannels(String(p.max_tiktok_channels))
    setMaxDevices(String(p.max_desktop_devices))
    setDurationDays(p.duration_days ? String(p.duration_days) : '')
    setPriceVnd(String(p.price_vnd_monthly))
  }

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault()
    try {
      const parsedDuration = durationDays.trim() === '' ? null : Number(durationDays)
      if (modalMode === 'create') {
        await createMut.mutateAsync({
          code: code.trim().toLowerCase(),
          display_name: displayName.trim(),
          max_shopee_accounts: Number(maxShopee),
          daily_publish_per_account: Number(dailyPub),
          daily_api_units_limit: Number(dailyApi),
          max_tiktok_channels: Number(maxChannels),
          max_desktop_devices: Number(maxDevices),
          duration_days: parsedDuration,
          price_vnd_monthly: Number(priceVnd) || 0,
          is_active: true,
          max_new_channels_per_day: 3,
          tiktok_crawl_cooldown_sec: 180,
          tiktok_crawls_per_hour: 10,
          reason: '',
        })
        toast('success', `Đã tạo gói dịch vụ ${code.trim()}.`)
      } else if (modalMode === 'edit') {
        await updateMut.mutateAsync({
          code: editingCode,
          body: {
            display_name: displayName.trim(),
            max_shopee_accounts: Number(maxShopee),
            daily_publish_per_account: Number(dailyPub),
            daily_api_units_limit: Number(dailyApi),
            max_tiktok_channels: Number(maxChannels),
            max_desktop_devices: Number(maxDevices),
            duration_days: parsedDuration ?? undefined,
            clear_duration: parsedDuration === null,
            price_vnd_monthly: Number(priceVnd) || 0,
            reason: '',
          },
        })
        toast('success', `Đã cập nhật gói dịch vụ ${editingCode}.`)
      }
      setModalMode(null)
    } catch (err) {
      toast('error', err instanceof Error ? err.message : 'Lưu gói thất bại.')
    }
  }

  const handleDelete = async () => {
    if (!deleteTarget) return
    try {
      await deleteMut.mutateAsync(deleteTarget)
      toast('success', `Đã xóa gói ${deleteTarget}.`)
      setDeleteTarget(null)
    } catch (err) {
      toast('error', err instanceof Error ? err.message : 'Xóa gói thất bại.')
    }
  }

  const items = plansQ.data?.items ?? []

  return (
    <div data-testid="admin-plans-page" className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-[18px] font-bold text-ink">Gói dịch vụ</h1>
          <p className="text-[12.5px] text-ink-muted">
            {isSuperAdmin
              ? 'Super Admin có quyền tạo, chỉnh sửa và xóa gói (trừ gói free)'
              : 'Chế độ Operator chỉ xem (tạo/sửa/xóa gói yêu cầu Super Admin)'}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="secondary" size="sm" onClick={() => void plansQ.refetch()}>
            <RefreshCw className="h-3.5 w-3.5" />
            Làm mới
          </Button>
          {isSuperAdmin && (
            <Button
              variant="primary"
              size="sm"
              data-testid="admin-create-plan-btn"
              onClick={openCreate}
            >
              <Plus className="h-3.5 w-3.5" />
              Tạo gói mới
            </Button>
          )}
        </div>
      </div>

      <div className="overflow-x-auto rounded-xl border border-line bg-surface">
        <table className="w-full border-collapse text-left text-[12.5px]">
          <thead>
            <tr className="border-b border-line bg-surface-subtle text-[11.5px] font-semibold text-ink-muted">
              <th className="px-3.5 py-2.5">Mã / Tên gói</th>
              <th className="px-3.5 py-2.5">Shop / Kênh / PC</th>
              <th className="px-3.5 py-2.5">Bài/ngày · API/ngày</th>
              <th className="px-3.5 py-2.5">Thời hạn</th>
              <th className="px-3.5 py-2.5">Khách đang dùng</th>
              <th className="px-3.5 py-2.5 text-right">Thao tác</th>
            </tr>
          </thead>
          <tbody>
            {items.map((p) => (
              <tr key={p.code} className="border-b border-line last:border-b-0">
                <td className="px-3.5 py-2.5">
                  <div className="font-semibold text-ink">{p.display_name}</div>
                  <div className="text-[11.5px] text-ink-muted">
                    {p.code} · {fmtInt(p.price_vnd_monthly)} đ/tháng
                  </div>
                </td>
                <td className="px-3.5 py-2.5">
                  {fmtInt(p.max_shopee_accounts)} shop · {fmtInt(p.max_tiktok_channels)} kênh ·{' '}
                  {fmtInt(p.max_desktop_devices)} PC
                </td>
                <td className="px-3.5 py-2.5">
                  {fmtInt(p.daily_publish_per_account)} bài · {fmtInt(p.daily_api_units_limit)} API
                </td>
                <td className="px-3.5 py-2.5">
                  {p.duration_days ? `${p.duration_days} ngày` : 'Vĩnh viễn'}
                </td>
                <td className="px-3.5 py-2.5">
                  <StatusText tone="info">{fmtInt(p.users_count)} khách</StatusText>
                </td>
                <td className="px-3.5 py-2.5 text-right">
                  {isSuperAdmin ? (
                    <div className="inline-flex items-center gap-1.5">
                      <Button
                        variant="secondary"
                        size="sm"
                        data-testid={`admin-edit-plan-${p.code}`}
                        onClick={() => openEdit(p)}
                      >
                        <Pencil className="h-3.5 w-3.5" />
                        Sửa
                      </Button>
                      {p.code !== 'free' && (
                        <Button
                          variant="danger"
                          size="sm"
                          data-testid={`admin-delete-plan-${p.code}`}
                          onClick={() => setDeleteTarget(p.code)}
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                          Xóa
                        </Button>
                      )}
                    </div>
                  ) : (
                    <span className="text-[11.5px] text-ink-muted">Chỉ xem</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <Dialog
        open={modalMode !== null}
        onOpenChange={(o) => !o && setModalMode(null)}
        title={modalMode === 'create' ? 'Tạo gói dịch vụ mới' : `Chỉnh sửa gói: ${editingCode}`}
        size="md"
      >
        <form onSubmit={handleSave} className="grid grid-cols-2 gap-3 text-[13px]">
          <label className="flex flex-col gap-1">
            <span>Mã gói</span>
            <input
              type="text"
              required
              disabled={modalMode === 'edit'}
              value={code}
              onChange={(e) => setCode(e.target.value)}
              placeholder="pro_monthly"
              className="rounded-lg border border-line px-3 py-1.5"
            />
          </label>
          <label className="flex flex-col gap-1">
            <span>Tên hiển thị</span>
            <input
              type="text"
              required
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              placeholder="Pro 30 ngày"
              className="rounded-lg border border-line px-3 py-1.5"
            />
          </label>
          <label className="flex flex-col gap-1">
            <span>Tối đa Shop Shopee</span>
            <input type="number" min={1} required value={maxShopee} onChange={(e) => setMaxShopee(e.target.value)} className="rounded-lg border border-line px-3 py-1.5" />
          </label>
          <label className="flex flex-col gap-1">
            <span>Bài đăng/Shop/ngày</span>
            <input type="number" min={1} required value={dailyPub} onChange={(e) => setDailyPub(e.target.value)} className="rounded-lg border border-line px-3 py-1.5" />
          </label>
          <label className="flex flex-col gap-1">
            <span>API Shopee/ngày</span>
            <input type="number" min={1} required value={dailyApi} onChange={(e) => setDailyApi(e.target.value)} className="rounded-lg border border-line px-3 py-1.5" />
          </label>
          <label className="flex flex-col gap-1">
            <span>Tối đa Kênh TikTok</span>
            <input type="number" min={1} required value={maxChannels} onChange={(e) => setMaxChannels(e.target.value)} className="rounded-lg border border-line px-3 py-1.5" />
          </label>
          <label className="flex flex-col gap-1">
            <span>Tối đa Máy tính</span>
            <input type="number" min={1} required value={maxDevices} onChange={(e) => setMaxDevices(e.target.value)} className="rounded-lg border border-line px-3 py-1.5" />
          </label>
          <label className="flex flex-col gap-1">
            <span>Thời hạn (ngày, trống = vĩnh viễn)</span>
            <input type="number" min={0} value={durationDays} onChange={(e) => setDurationDays(e.target.value)} className="rounded-lg border border-line px-3 py-1.5" />
          </label>
          <label className="col-span-2 flex flex-col gap-1">
            <span>Giá tháng (VND)</span>
            <input type="number" min={0} value={priceVnd} onChange={(e) => setPriceVnd(e.target.value)} className="rounded-lg border border-line px-3 py-1.5" />
          </label>
          <div className="col-span-2 flex justify-end gap-2 pt-2">
            <Button variant="secondary" type="button" onClick={() => setModalMode(null)}>
              Hủy
            </Button>
            <Button variant="primary" type="submit" loading={createMut.isPending || updateMut.isPending}>
              Lưu gói
            </Button>
          </div>
        </form>
      </Dialog>

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        onOpenChange={(o) => !o && setDeleteTarget(null)}
        title={`Xóa gói '${deleteTarget || ''}'?`}
        description="Toàn bộ khách đang dùng gói này sẽ được chuyển về gói Free mặc định."
        confirmLabel="Xóa gói"
        danger
        loading={deleteMut.isPending}
        onConfirm={handleDelete}
      />
    </div>
  )
}
