import React, { useState } from 'react'
import { Pencil, Plus, RefreshCw, Trash2 } from 'lucide-react'
import { fmtInt } from '@/shared/format'
import { Button, Dialog, StatusText } from '@/components/ui'
import { useAdminAuth } from '../AdminAuthProvider'
import {
  useAdminPlansQuery,
  useCreatePlanMutation,
  useDeletePlanMutation,
  useUpdatePlanMutation,
  type AdminCreatePlanRequest,
  type AdminUpdatePlanRequest,
  type PlanResponse,
} from '../api/adminQueries'
import { PlanFormModal } from '../components/PlanFormModal'

export function PlansPage() {
  const { isSuperAdmin, toast } = useAdminAuth()
  const plansQ = useAdminPlansQuery()
  const createMut = useCreatePlanMutation()
  const updateMut = useUpdatePlanMutation()
  const deleteMut = useDeletePlanMutation()

  const [modalMode, setModalMode] = useState<'create' | 'edit' | null>(null)
  const [editingPlan, setEditingPlan] = useState<PlanResponse | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<string | null>(null)
  const [deleteReason, setDeleteReason] = useState('')

  const handleCreate = async (payload: AdminCreatePlanRequest) => {
    try {
      await createMut.mutateAsync(payload)
      toast('success', `Đã tạo gói '${payload.code}'.`)
      setModalMode(null)
    } catch (err) {
      toast('error', err instanceof Error ? err.message : 'Tạo gói thất bại.')
    }
  }

  const handleUpdate = async (code: string, payload: AdminUpdatePlanRequest) => {
    try {
      await updateMut.mutateAsync({ code, body: payload })
      toast('success', `Đã cập nhật gói '${code}'.`)
      setModalMode(null)
      setEditingPlan(null)
    } catch (err) {
      toast('error', err instanceof Error ? err.message : 'Cập nhật gói thất bại.')
    }
  }

  const handleDelete = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!deleteTarget) return
    try {
      const res = await deleteMut.mutateAsync({ code: deleteTarget, reason: deleteReason.trim() })
      toast(
        'success',
        `Đã xóa gói '${res.deleted_code}' (chuyển ${res.reassigned_users_count} khách về gói free).`
      )
      setDeleteTarget(null)
      setDeleteReason('')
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
              onClick={() => {
                setEditingPlan(null)
                setModalMode('create')
              }}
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
              <th className="px-3.5 py-2.5">Fair-Use TikTok</th>
              <th className="px-3.5 py-2.5">Thời hạn & Trạng thái</th>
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
                <td className="px-3.5 py-2.5 text-[11.5px] text-ink-muted">
                  <div>+{fmtInt(p.max_new_channels_per_day ?? 3)} kênh/ngày</div>
                  <div>
                    Cooldown {fmtInt(p.tiktok_crawl_cooldown_sec ?? 180)}s ·{' '}
                    {fmtInt(p.tiktok_crawls_per_hour ?? 10)} quét/h
                  </div>
                </td>
                <td className="px-3.5 py-2.5">
                  <div className="flex flex-col gap-1">
                    <span>{p.duration_days ? `${p.duration_days} ngày` : 'Vĩnh viễn'}</span>
                    <StatusText tone={p.is_active ? 'success' : 'neutral'}>
                      {p.is_active ? 'Đang mở' : 'Tạm ẩn'}
                    </StatusText>
                  </div>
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
                        onClick={() => {
                          setEditingPlan(p)
                          setModalMode('edit')
                        }}
                      >
                        <Pencil className="h-3.5 w-3.5" />
                        Sửa
                      </Button>
                      {p.code !== 'free' && (
                        <Button
                          variant="danger"
                          size="sm"
                          data-testid={`admin-delete-plan-${p.code}`}
                          onClick={() => {
                            setDeleteTarget(p.code)
                            setDeleteReason('')
                          }}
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

      <PlanFormModal
        mode={modalMode}
        plan={editingPlan}
        saving={createMut.isPending || updateMut.isPending}
        onClose={() => {
          setModalMode(null)
          setEditingPlan(null)
        }}
        onCreate={handleCreate}
        onUpdate={handleUpdate}
      />

      <Dialog
        open={Boolean(deleteTarget)}
        onOpenChange={(o) => !o && setDeleteTarget(null)}
        title={`Xóa gói '${deleteTarget || ''}'?`}
        description="Toàn bộ khách đang dùng gói này sẽ được chuyển về gói Free mặc định."
        size="sm"
      >
        <form onSubmit={handleDelete} className="flex flex-col gap-3 text-[13px]">
          <label className="flex flex-col gap-1">
            <span>Lý do xóa (ghi vào Nhật ký quản trị)</span>
            <input
              type="text"
              data-testid="admin-delete-plan-reason"
              value={deleteReason}
              onChange={(e) => setDeleteReason(e.target.value)}
              placeholder="Ví dụ: Ngừng cung cấp gói cũ"
              className="rounded-lg border border-line px-3 py-1.5"
            />
          </label>
          <div className="flex justify-end gap-2 pt-1">
            <Button variant="secondary" type="button" onClick={() => setDeleteTarget(null)}>
              Hủy
            </Button>
            <Button variant="danger" type="submit" loading={deleteMut.isPending}>
              Xóa gói
            </Button>
          </div>
        </form>
      </Dialog>
    </div>
  )
}
