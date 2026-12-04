import React, { useEffect, useState } from 'react'
import { ShieldAlert, ShieldCheck } from 'lucide-react'
import { Button, Dialog } from '@/components/ui'
import type {
  AdminCustomLimitsPayload,
  AdminUpdateUserPlanRequest,
  AdminUserOverviewRow,
  PlanResponse,
} from '../api/adminQueries'

type CustomLimitKey = keyof AdminCustomLimitsPayload

const CUSTOM_LIMIT_FIELDS: Array<{
  key: CustomLimitKey
  label: string
  min: number
  testId: string
}> = [
  { key: 'max_shopee_accounts', label: 'Tối đa Shop Shopee', min: 1, testId: 'admin-user-custom-max-accounts' },
  { key: 'daily_publish_per_account', label: 'Bài đăng/Shop/ngày', min: 1, testId: 'admin-user-custom-daily-publish' },
  { key: 'daily_api_units_limit', label: 'API Shopee/ngày', min: 1, testId: 'admin-user-custom-daily-api' },
  { key: 'max_tiktok_channels', label: 'Tối đa Kênh TikTok', min: 1, testId: 'admin-user-custom-max-channels' },
  { key: 'max_desktop_devices', label: 'Tối đa Máy tính', min: 1, testId: 'admin-user-custom-max-devices' },
  { key: 'max_new_channels_per_day', label: 'Kênh TikTok mới/ngày', min: 1, testId: 'admin-user-custom-new-channels' },
  {
    key: 'tiktok_crawl_cooldown_sec',
    label: 'Cooldown quét TikTok (giây, 0 = tắt)',
    min: 0,
    testId: 'admin-user-custom-cooldown',
  },
  { key: 'tiktok_crawls_per_hour', label: 'Lượt quét TikTok/giờ', min: 1, testId: 'admin-user-custom-crawls-hour' },
]

interface Props {
  user: AdminUserOverviewRow | null
  plans: PlanResponse[]
  saving: boolean
  onClose: () => void
  onSubmit: (userId: string, body: AdminUpdateUserPlanRequest) => Promise<void>
}

export function UserEditModal({ user, plans, saving, onClose, onSubmit }: Props) {
  const [planCode, setPlanCode] = useState('free')
  const [durationDays, setDurationDays] = useState('')
  const [expiresAtDate, setExpiresAtDate] = useState('')
  const [applyDefaultDuration, setApplyDefaultDuration] = useState(false)
  const [clearExpiry, setClearExpiry] = useState(false)
  const [isSuspended, setIsSuspended] = useState(false)
  const [suspendedReason, setSuspendedReason] = useState('')
  const [auditReason, setAuditReason] = useState('')
  const [clearCustom, setClearCustom] = useState(false)
  const [customDraft, setCustomDraft] = useState<Record<CustomLimitKey, string>>({
    max_shopee_accounts: '',
    daily_publish_per_account: '',
    daily_api_units_limit: '',
    max_tiktok_channels: '',
    max_desktop_devices: '',
    max_new_channels_per_day: '',
    tiktok_crawl_cooldown_sec: '',
    tiktok_crawls_per_hour: '',
  })

  useEffect(() => {
    if (!user) return
    setPlanCode(user.plan_code)
    setDurationDays('')
    setExpiresAtDate(user.plan_expires_at ? user.plan_expires_at.slice(0, 10) : '')
    setApplyDefaultDuration(false)
    setClearExpiry(false)
    setIsSuspended(Boolean(user.is_suspended))
    setSuspendedReason(user.suspended_reason || '')
    setAuditReason('')
    setClearCustom(false)
    const raw = (user.custom_limits ?? {}) as Record<string, number | null | undefined>
    setCustomDraft({
      max_shopee_accounts: raw.max_shopee_accounts != null ? String(raw.max_shopee_accounts) : '',
      daily_publish_per_account:
        raw.daily_publish_per_account != null ? String(raw.daily_publish_per_account) : '',
      daily_api_units_limit: raw.daily_api_units_limit != null ? String(raw.daily_api_units_limit) : '',
      max_tiktok_channels: raw.max_tiktok_channels != null ? String(raw.max_tiktok_channels) : '',
      max_desktop_devices: raw.max_desktop_devices != null ? String(raw.max_desktop_devices) : '',
      max_new_channels_per_day:
        raw.max_new_channels_per_day != null ? String(raw.max_new_channels_per_day) : '',
      tiktok_crawl_cooldown_sec:
        raw.tiktok_crawl_cooldown_sec != null ? String(raw.tiktok_crawl_cooldown_sec) : '',
      tiktok_crawls_per_hour: raw.tiktok_crawls_per_hour != null ? String(raw.tiktok_crawls_per_hour) : '',
    })
  }, [user])

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!user) return

    const existing = (user.custom_limits ?? {}) as Record<string, number | null | undefined>
    const customLimits: Record<string, number | null> = {}
    if (!clearCustom) {
      for (const f of CUSTOM_LIMIT_FIELDS) {
        const strVal = customDraft[f.key].trim()
        if (strVal !== '') {
          const parsed = Number(strVal)
          if (!Number.isNaN(parsed) && parsed >= f.min) {
            customLimits[f.key] = parsed
          }
        } else if (existing[f.key] != null) {
          // Explicitly send null so backend deletes ONLY this single cleared override
          customLimits[f.key] = null
        }
      }
    }

    const body: AdminUpdateUserPlanRequest = {
      plan_code: planCode,
      is_suspended: isSuspended,
      suspended_reason: isSuspended ? suspendedReason.trim() : '',
      clear_plan_expiry: clearExpiry,
      apply_plan_default_duration: !clearExpiry && applyDefaultDuration,
      clear_custom_limits: clearCustom,
      reason: auditReason.trim(),
    }
    if (!clearExpiry && !applyDefaultDuration) {
      if (durationDays.trim()) {
        body.duration_days = Number(durationDays)
      } else if (expiresAtDate.trim() && expiresAtDate !== (user.plan_expires_at?.slice(0, 10) || '')) {
        body.plan_expires_at = `${expiresAtDate}T23:59:59+07:00`
      }
    }
    if (!clearCustom && Object.keys(customLimits).length > 0) {
      body.custom_limits = customLimits as AdminCustomLimitsPayload
    }

    await onSubmit(user.id, body)
  }

  return (
    <Dialog
      open={Boolean(user)}
      onOpenChange={(open) => !open && onClose()}
      title={`Cập nhật khách hàng: ${user?.email || ''}`}
      description="Mọi thay đổi đều tự động ghi nhận vào Nhật ký quản trị bất biến."
      size="lg"
    >
      <form data-testid="admin-user-modal" onSubmit={handleSave} className="flex flex-col gap-3.5 text-[13px]">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <label className="flex flex-col gap-1">
            <span className="font-medium">Gói dịch vụ</span>
            <select
              data-testid="admin-user-plan-select"
              value={planCode}
              onChange={(e) => setPlanCode(e.target.value)}
              className="rounded-lg border border-line bg-surface px-3 py-2"
            >
              {plans.map((p) => (
                <option key={p.code} value={p.code}>
                  {p.display_name} ({p.code})
                </option>
              ))}
            </select>
          </label>
          <label className="flex flex-col gap-1">
            <span className="font-medium">Ngày hết hạn cụ thể</span>
            <input
              type="date"
              data-testid="admin-user-expires-date"
              disabled={clearExpiry || applyDefaultDuration || Boolean(durationDays.trim())}
              value={expiresAtDate}
              onChange={(e) => setExpiresAtDate(e.target.value)}
              className="rounded-lg border border-line bg-surface px-3 py-1.5"
            />
          </label>
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <label className="flex flex-col gap-1">
            <span className="font-medium">Hoặc gia hạn thêm (ngày)</span>
            <input
              type="number"
              min={1}
              max={3650}
              disabled={clearExpiry || applyDefaultDuration}
              value={durationDays}
              onChange={(e) => setDurationDays(e.target.value)}
              placeholder="Ví dụ: 30"
              className="rounded-lg border border-line px-3 py-1.5"
            />
          </label>
          <label className="mt-5 flex items-center gap-2 text-[12.5px]">
            <input
              type="checkbox"
              data-testid="admin-user-apply-default-duration"
              disabled={clearExpiry}
              checked={applyDefaultDuration}
              onChange={(e) => setApplyDefaultDuration(e.target.checked)}
            />
            <span>Áp dụng thời hạn mặc định gói</span>
          </label>
          <label className="mt-5 flex items-center gap-2 text-[12.5px]">
            <input
              type="checkbox"
              data-testid="admin-user-clear-expiry"
              checked={clearExpiry}
              onChange={(e) => setClearExpiry(e.target.checked)}
            />
            <span>Gỡ hạn dùng (Vĩnh viễn)</span>
          </label>
        </div>

        <div
          data-testid="admin-user-custom-limits-panel"
          className="flex flex-col gap-2.5 rounded-lg border border-line bg-surface-subtle/60 p-3"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-[12.5px] font-semibold text-ink">
              Giới hạn riêng cho khách hàng (để trống = dùng chuẩn gói)
            </span>
            <label className="flex items-center gap-1.5 text-[12px]">
              <input
                type="checkbox"
                data-testid="admin-user-clear-custom"
                checked={clearCustom}
                onChange={(e) => setClearCustom(e.target.checked)}
              />
              <span>Xóa toàn bộ hạn mức riêng</span>
            </label>
          </div>
          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
            {CUSTOM_LIMIT_FIELDS.map((f) => (
              <label key={f.key} className="flex flex-col gap-1 text-[12px]">
                <span className="text-ink-secondary">{f.label}</span>
                <input
                  type="number"
                  min={f.min}
                  disabled={clearCustom}
                  data-testid={f.testId}
                  value={customDraft[f.key]}
                  onChange={(e) =>
                    setCustomDraft((prev) => ({ ...prev, [f.key]: e.target.value }))
                  }
                  placeholder="Mặc định"
                  className="rounded-lg border border-line bg-surface px-2.5 py-1.5 text-[12.5px]"
                />
              </label>
            ))}
          </div>
        </div>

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
          <Button variant="secondary" type="button" onClick={onClose}>
            Hủy
          </Button>
          <Button
            variant="primary"
            type="submit"
            data-testid="admin-edit-user-save"
            loading={saving}
          >
            Lưu thay đổi
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
