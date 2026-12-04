import React, { useEffect, useState } from 'react'
import { Button, Dialog } from '@/components/ui'
import type {
  AdminCreatePlanRequest,
  AdminUpdatePlanRequest,
  PlanResponse,
} from '../api/adminQueries'

const PLAN_CODE_RE = /^[a-z0-9][a-z0-9_-]{1,31}$/

interface Props {
  mode: 'create' | 'edit' | null
  plan: PlanResponse | null
  saving: boolean
  onClose: () => void
  onCreate: (payload: AdminCreatePlanRequest) => Promise<void>
  onUpdate: (code: string, payload: AdminUpdatePlanRequest) => Promise<void>
}

export function PlanFormModal({ mode, plan, saving, onClose, onCreate, onUpdate }: Props) {
  const [code, setCode] = useState('')
  const [displayName, setDisplayName] = useState('')
  const [maxShopee, setMaxShopee] = useState('1')
  const [dailyPub, setDailyPub] = useState('5')
  const [dailyApi, setDailyApi] = useState('200')
  const [maxChannels, setMaxChannels] = useState('10')
  const [maxDevices, setMaxDevices] = useState('1')
  const [priceVnd, setPriceVnd] = useState('0')
  const [durationDays, setDurationDays] = useState('')
  const [maxNewChannels, setMaxNewChannels] = useState('10')
  const [crawlCooldown, setCrawlCooldown] = useState('120')
  const [crawlsPerHour, setCrawlsPerHour] = useState('20')
  const [isActive, setIsActive] = useState(true)
  const [reason, setReason] = useState('')
  const [formError, setFormError] = useState('')

  useEffect(() => {
    setFormError('')
    if (mode === 'create') {
      setCode('')
      setDisplayName('')
      setMaxShopee('1')
      setDailyPub('5')
      setDailyApi('200')
      setMaxChannels('10')
      setMaxDevices('1')
      setPriceVnd('0')
      setDurationDays('30')
      setMaxNewChannels('10')
      setCrawlCooldown('120')
      setCrawlsPerHour('20')
      setIsActive(true)
      setReason('')
    } else if (mode === 'edit' && plan) {
      setCode(plan.code)
      setDisplayName(plan.display_name)
      setMaxShopee(String(plan.max_shopee_accounts))
      setDailyPub(String(plan.daily_publish_per_account))
      setDailyApi(String(plan.daily_api_units_limit))
      setMaxChannels(String(plan.max_tiktok_channels))
      setMaxDevices(String(plan.max_desktop_devices))
      setPriceVnd(String(plan.price_vnd_monthly))
      setDurationDays(plan.duration_days != null ? String(plan.duration_days) : '')
      setMaxNewChannels(String(plan.max_new_channels_per_day ?? 3))
      setCrawlCooldown(String(plan.tiktok_crawl_cooldown_sec ?? 180))
      setCrawlsPerHour(String(plan.tiktok_crawls_per_hour ?? 10))
      setIsActive(Boolean(plan.is_active))
      setReason('')
    }
  }, [mode, plan])

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault()
    setFormError('')
    const cleanCode = code.trim().toLowerCase()
    if (mode === 'create' && !PLAN_CODE_RE.test(cleanCode)) {
      setFormError('Mã gói chỉ gồm chữ thường a-z, số 0-9, gạch dưới/gạch ngang (2–32 ký tự).')
      return
    }
    if (!displayName.trim()) {
      setFormError('Tên hiển thị gói không được để trống.')
      return
    }

    const durNum = durationDays.trim() === '' ? null : Number(durationDays)
    if (mode === 'create') {
      await onCreate({
        code: cleanCode,
        display_name: displayName.trim(),
        max_shopee_accounts: Number(maxShopee),
        daily_publish_per_account: Number(dailyPub),
        daily_api_units_limit: Number(dailyApi),
        max_tiktok_channels: Number(maxChannels),
        max_desktop_devices: Number(maxDevices),
        price_vnd_monthly: Number(priceVnd) || 0,
        duration_days: durNum,
        is_active: isActive,
        max_new_channels_per_day: Number(maxNewChannels),
        tiktok_crawl_cooldown_sec: Number(crawlCooldown),
        tiktok_crawls_per_hour: Number(crawlsPerHour),
        reason: reason.trim(),
      })
    } else if (mode === 'edit' && plan) {
      await onUpdate(plan.code, {
        display_name: displayName.trim(),
        max_shopee_accounts: Number(maxShopee),
        daily_publish_per_account: Number(dailyPub),
        daily_api_units_limit: Number(dailyApi),
        max_tiktok_channels: Number(maxChannels),
        max_desktop_devices: Number(maxDevices),
        price_vnd_monthly: Number(priceVnd) || 0,
        duration_days: durNum ?? undefined,
        clear_duration: durNum === null || durNum === 0,
        is_active: isActive,
        max_new_channels_per_day: Number(maxNewChannels),
        tiktok_crawl_cooldown_sec: Number(crawlCooldown),
        tiktok_crawls_per_hour: Number(crawlsPerHour),
        reason: reason.trim(),
      })
    }
  }

  return (
    <Dialog
      open={mode !== null}
      onOpenChange={(o) => !o && onClose()}
      title={mode === 'create' ? 'Tạo gói dịch vụ mới' : `Chỉnh sửa gói: ${plan?.code || ''}`}
      size="lg"
    >
      <form data-testid="admin-plan-modal" onSubmit={handleSave} className="flex flex-col gap-4 text-[13px]">
        {formError && (
          <div
            role="alert"
            className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12.5px] text-red-700"
          >
            {formError}
          </div>
        )}

        <div className="flex flex-col gap-2.5">
          <h3 className="text-[12.5px] font-semibold text-ink">Thông số gói</h3>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
            <label className="flex flex-col gap-1">
              <span>Mã gói</span>
              <input
                type="text"
                required
                disabled={mode === 'edit'}
                data-testid="admin-plan-code"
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
                data-testid="admin-plan-display-name"
                value={displayName}
                onChange={(e) => setDisplayName(e.target.value)}
                placeholder="Pro 30 ngày"
                className="rounded-lg border border-line px-3 py-1.5"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span>Giá tháng (VND)</span>
              <input
                type="number"
                min={0}
                data-testid="admin-plan-price"
                value={priceVnd}
                onChange={(e) => setPriceVnd(e.target.value)}
                className="rounded-lg border border-line px-3 py-1.5"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span>Tối đa Shop Shopee</span>
              <input
                type="number"
                min={1}
                required
                value={maxShopee}
                onChange={(e) => setMaxShopee(e.target.value)}
                className="rounded-lg border border-line px-3 py-1.5"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span>Bài đăng/Shop/ngày</span>
              <input
                type="number"
                min={1}
                required
                data-testid="admin-plan-daily-publish"
                value={dailyPub}
                onChange={(e) => setDailyPub(e.target.value)}
                className="rounded-lg border border-line px-3 py-1.5"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span>API Shopee/ngày</span>
              <input
                type="number"
                min={1}
                required
                data-testid="admin-plan-daily-api"
                value={dailyApi}
                onChange={(e) => setDailyApi(e.target.value)}
                className="rounded-lg border border-line px-3 py-1.5"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span>Tối đa Kênh TikTok</span>
              <input
                type="number"
                min={1}
                required
                value={maxChannels}
                onChange={(e) => setMaxChannels(e.target.value)}
                className="rounded-lg border border-line px-3 py-1.5"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span>Tối đa Máy tính</span>
              <input
                type="number"
                min={1}
                required
                value={maxDevices}
                onChange={(e) => setMaxDevices(e.target.value)}
                className="rounded-lg border border-line px-3 py-1.5"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span>Thời hạn (ngày, trống = vĩnh viễn)</span>
              <input
                type="number"
                min={0}
                value={durationDays}
                onChange={(e) => setDurationDays(e.target.value)}
                className="rounded-lg border border-line px-3 py-1.5"
              />
            </label>
          </div>
        </div>

        <div className="flex flex-col gap-2.5 rounded-lg border border-line bg-surface-subtle/60 p-3">
          <h3 className="text-[12.5px] font-semibold text-ink">Giới hạn quét TikTok</h3>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <label className="flex flex-col gap-1 text-[12.5px]">
              <span>Kênh mới tối đa / ngày</span>
              <input
                type="number"
                min={1}
                required
                data-testid="admin-plan-max-new-channels"
                value={maxNewChannels}
                onChange={(e) => setMaxNewChannels(e.target.value)}
                className="rounded-lg border border-line bg-surface px-3 py-1.5"
              />
            </label>
            <label className="flex flex-col gap-1 text-[12.5px]">
              <span>Cooldown quét kênh (giây)</span>
              <input
                type="number"
                min={0}
                required
                data-testid="admin-plan-crawl-cooldown"
                value={crawlCooldown}
                onChange={(e) => setCrawlCooldown(e.target.value)}
                className="rounded-lg border border-line bg-surface px-3 py-1.5"
              />
            </label>
            <label className="flex flex-col gap-1 text-[12.5px]">
              <span>Lượt quét tối đa / giờ</span>
              <input
                type="number"
                min={1}
                required
                data-testid="admin-plan-crawls-per-hour"
                value={crawlsPerHour}
                onChange={(e) => setCrawlsPerHour(e.target.value)}
                className="rounded-lg border border-line bg-surface px-3 py-1.5"
              />
            </label>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <label className="flex items-center gap-2 text-[12.5px] font-medium">
            <input
              type="checkbox"
              data-testid="admin-plan-active-toggle"
              checked={isActive}
              onChange={(e) => setIsActive(e.target.checked)}
            />
            <span>Kích hoạt gói dịch vụ (is_active)</span>
          </label>
          <label className="flex flex-col gap-1">
            <span>Ghi chú Audit (tùy chọn)</span>
            <input
              type="text"
              data-testid="admin-plan-reason"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              placeholder="Lý do tạo/cập nhật gói..."
              className="rounded-lg border border-line px-3 py-1.5"
            />
          </label>
        </div>

        <div className="flex justify-end gap-2 pt-1">
          <Button variant="secondary" type="button" onClick={onClose}>
            Hủy
          </Button>
          <Button variant="primary" type="submit" data-testid="admin-plan-save" loading={saving}>
            Lưu gói
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
