import React from 'react'
import { AlertTriangle, CheckCircle2, Zap } from 'lucide-react'
import type { ShopeeAccountRow } from '@/api/queries/accounts'
import type { LibraryVideoItem } from '@/api/queries/library'
import type { MixPresetItem } from '@/api/queries/studio'
import { cn } from '@/shared/format'
import { computeAutoScheduleSummary } from '@/shared/schedule'
import { Button, Dialog, FormField, Input, Select } from '@/shared/ui'

export interface QuickRunModalProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  eligible: LibraryVideoItem[]
  blockedUnmapped: LibraryVideoItem[]
  accounts: ShopeeAccountRow[]
  presets: MixPresetItem[]
  accountId: string
  onAccountIdChange: (v: string) => void
  presetId: string
  onPresetIdChange: (v: string) => void
  mode: 'schedule' | 'now'
  onModeChange: (v: 'schedule' | 'now') => void
  date: string
  onDateChange: (v: string) => void
  startTime: string
  onStartTimeChange: (v: string) => void
  endTime: string
  onEndTimeChange: (v: string) => void
  jitterMin: string
  onJitterMinChange: (v: string) => void
  running: boolean
  onNavigateMatching: () => void
  onSubmit: () => void
}

export function QuickRunModal({
  open,
  onOpenChange,
  eligible,
  blockedUnmapped,
  accounts,
  presets,
  accountId,
  onAccountIdChange,
  presetId,
  onPresetIdChange,
  mode,
  onModeChange,
  date,
  onDateChange,
  startTime,
  onStartTimeChange,
  endTime,
  onEndTimeChange,
  jitterMin,
  onJitterMinChange,
  running,
  onNavigateMatching,
  onSubmit,
}: QuickRunModalProps) {
  const qpSummary =
    mode === 'schedule'
      ? computeAutoScheduleSummary(eligible.length, startTime, endTime, Number(jitterMin) || 0)
      : null

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title="Đăng nhanh"
      description="Áp dụng cho video đã ghép sản phẩm Shopee (hoặc video không có giỏ)."
      size="lg"
      footer={
        <>
          <Button variant="secondary" onClick={() => onOpenChange(false)}>
            Đóng
          </Button>
          <Button
            variant="primary"
            loading={running}
            disabled={eligible.length === 0 || !accountId}
            onClick={onSubmit}
          >
            <Zap className="h-3.5 w-3.5" /> Đăng nhanh {eligible.length} video
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="rounded-xl border border-emerald-200 bg-emerald-50/70 p-3.5">
            <div className="flex items-center gap-2 text-[13px] font-semibold text-emerald-800">
              <CheckCircle2 className="h-4 w-4" />
              Sẵn sàng chạy: {eligible.length} video
            </div>
            <p className="mt-1 text-[12px] text-emerald-900/80">
              Tự động tải MP4 (nếu chưa có), Mix video và lên lịch đăng.
            </p>
          </div>

          <div
            className={cn(
              'rounded-xl border p-3.5',
              blockedUnmapped.length > 0
                ? 'border-amber-200 bg-amber-50/80'
                : 'border-line bg-surface-subtle/50'
            )}
          >
            <div
              className={cn(
                'flex items-center gap-2 text-[13px] font-semibold',
                blockedUnmapped.length > 0 ? 'text-amber-900' : 'text-ink-secondary'
              )}
            >
              <AlertTriangle className="h-4 w-4" />
              Chưa ghép sản phẩm: {blockedUnmapped.length} video
            </div>
            {blockedUnmapped.length > 0 ? (
              <div className="mt-1 flex flex-col gap-2">
                <p className="text-[12px] text-amber-900/85">
                  Cần ghép đúng sản phẩm Shopee trước để không gắn nhầm giỏ hàng.
                </p>
                <button
                  type="button"
                  onClick={onNavigateMatching}
                  className="self-start text-[12px] font-semibold text-brand hover:underline"
                >
                  Mở trang Ghép sản phẩm →
                </button>
              </div>
            ) : (
              <p className="mt-1 text-[12px] text-ink-muted">
                Tất cả video đã chọn đều sẵn sàng.
              </p>
            )}
          </div>
        </div>

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <FormField label="Tài khoản đăng" required className="sm:col-span-2">
            <Select value={accountId} onChange={(e) => onAccountIdChange(e.target.value)}>
              {accounts.length === 0 && <option value="">-- Chọn tài khoản Shopee --</option>}
              {accounts.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name} ({a.cookie_status === 'LIVE' ? 'Hoạt động' : 'Hết hạn'})
                </option>
              ))}
            </Select>
          </FormField>

          <FormField label="Mẫu Mix" required>
            <Select value={presetId} onChange={(e) => onPresetIdChange(e.target.value)}>
              {presets.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </Select>
          </FormField>

          <FormField label="Thời gian đăng">
            <Select
              value={mode}
              onChange={(e) => onModeChange(e.target.value as 'schedule' | 'now')}
            >
              <option value="schedule">Lên lịch rải đều</option>
              <option value="now">Đăng ngay sau khi Mix</option>
            </Select>
          </FormField>
        </div>

        {mode === 'schedule' && qpSummary && (
          <div className="flex flex-col gap-3">
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <FormField label="Ngày đăng">
                <Input type="date" value={date} onChange={(e) => onDateChange(e.target.value)} />
              </FormField>
              <FormField label="Từ giờ">
                <Input
                  type="time"
                  value={startTime}
                  onChange={(e) => onStartTimeChange(e.target.value)}
                />
              </FormField>
              <FormField label="Đến giờ">
                <Input
                  type="time"
                  value={endTime}
                  onChange={(e) => onEndTimeChange(e.target.value)}
                />
              </FormField>
              <FormField label="Lệch giờ (± phút)">
                <Input
                  type="number"
                  min={0}
                  max={60}
                  value={jitterMin}
                  onChange={(e) => onJitterMinChange(e.target.value)}
                  className="font-mono tabular-nums"
                />
              </FormField>
            </div>
            <div
              className={cn(
                'rounded-lg border px-3 py-2 text-[12px]',
                qpSummary.wasCapped
                  ? 'border-amber-200 bg-amber-50/75 text-amber-900'
                  : 'border-line-subtle bg-surface-subtle/60 text-ink-secondary'
              )}
            >
              {qpSummary.summaryText}
            </div>
          </div>
        )}
      </div>
    </Dialog>
  )
}
