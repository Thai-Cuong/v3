import React, { useRef } from 'react'
import { AlertTriangle, RefreshCw } from 'lucide-react'
import type {
  PublishCampaignResponse,
  PublishingAccountSummary,
  PublishingChannelSummary,
} from '@/api/queries/publishing'
import { SHOPEE_CAPTION_MAX_LEN } from '@/shared/caption'
import { cn } from '@/shared/format'
import {
  Button,
  CaptionVariableChips,
  Dialog,
  FormField,
  Input,
  Select,
  Switch,
  Textarea,
} from '@/shared/ui'

export interface CampaignModalProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  editingCamp: PublishCampaignResponse | null
  accounts: PublishingAccountSummary[]
  channels: PublishingChannelSummary[]
  name: string
  onNameChange: (v: string) => void
  accountId: string
  onAccountChange: (accountId: string) => void
  selectedChannels: string[]
  onToggleChannel: (handle: string) => void
  dailyQuota: string
  onDailyQuotaChange: (v: string) => void
  startTime: string
  onStartTimeChange: (v: string) => void
  endTime: string
  onEndTimeChange: (v: string) => void
  jitter: string
  onJitterChange: (v: string) => void
  previewDisplayTimes: string[]
  tooDense: boolean
  summaryMessage: string
  onRegeneratePreview: () => void
  caption: string
  onCaptionChange: (v: string) => void
  captionPreview: { text: string; length: number }
  noCartPolicy: 'block' | 'post_without_cart'
  onNoCartPolicyChange: (v: 'block' | 'post_without_cart') => void
  autoAttach: boolean
  onAutoAttachChange: (v: boolean) => void
  enabled: boolean
  onEnabledChange: (v: boolean) => void
  error: string
  loading: boolean
  onSubmit: (e: React.FormEvent) => void
}

export function CampaignModal({
  open,
  onOpenChange,
  editingCamp,
  accounts,
  channels,
  name,
  onNameChange,
  accountId,
  onAccountChange,
  selectedChannels,
  onToggleChannel,
  dailyQuota,
  onDailyQuotaChange,
  startTime,
  onStartTimeChange,
  endTime,
  onEndTimeChange,
  jitter,
  onJitterChange,
  previewDisplayTimes,
  tooDense,
  summaryMessage,
  onRegeneratePreview,
  caption,
  onCaptionChange,
  captionPreview,
  noCartPolicy,
  onNoCartPolicyChange,
  autoAttach,
  onAutoAttachChange,
  enabled,
  onEnabledChange,
  error,
  loading,
  onSubmit,
}: CampaignModalProps) {
  const campCaptionRef = useRef<HTMLTextAreaElement | null>(null)

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={editingCamp ? `Chỉnh sửa lịch tự động — ${editingCamp.name}` : 'Tạo lịch tự động'}
      description="Hệ thống tự chọn video đã Mix từ các kênh nguồn và rải đều trong khung giờ đăng mỗi ngày."
      size="md"
      footer={
        <>
          <Button variant="secondary" onClick={() => onOpenChange(false)}>
            Hủy
          </Button>
          <Button variant="primary" loading={loading} onClick={onSubmit}>
            {editingCamp ? 'Lưu thay đổi' : 'Tạo lịch tự động'}
          </Button>
        </>
      }
    >
      <form onSubmit={onSubmit} className="flex flex-col gap-4">
        {error && (
          <div
            role="alert"
            className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12.5px] text-red-800"
          >
            {error}
          </div>
        )}

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <FormField label="Tên lịch tự động" required>
            <Input
              value={name}
              onChange={(e) => onNameChange(e.target.value)}
              placeholder="VD: Gia dụng hằng ngày 08:00–22:00"
            />
          </FormField>
          <FormField label="Tài khoản đăng" required>
            <Select
              aria-label="Tài khoản lịch tự động"
              value={accountId}
              onChange={(e) => onAccountChange(e.target.value)}
            >
              <option value="">-- Chọn tài khoản --</option>
              {accounts.map((acc) => (
                <option key={acc.id} value={acc.id}>
                  {acc.name}
                </option>
              ))}
            </Select>
          </FormField>
        </div>

        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <FormField label="Số bài / ngày">
            <Input
              type="number"
              aria-label="Số bài / ngày"
              data-testid="auto-schedule-daily-quota"
              min={1}
              max={100}
              value={dailyQuota}
              onChange={(e) => onDailyQuotaChange(e.target.value)}
              className="font-mono tabular-nums"
            />
          </FormField>
          <FormField label="Từ giờ">
            <Input
              type="time"
              aria-label="Từ giờ"
              data-testid="auto-schedule-start-time"
              value={startTime}
              onChange={(e) => onStartTimeChange(e.target.value)}
            />
          </FormField>
          <FormField label="Đến giờ">
            <Input
              type="time"
              aria-label="Đến giờ"
              data-testid="auto-schedule-end-time"
              value={endTime}
              onChange={(e) => onEndTimeChange(e.target.value)}
            />
          </FormField>
          <FormField label="Lệch giờ (± phút)">
            <Input
              type="number"
              aria-label="Lệch giờ (± phút)"
              data-testid="auto-schedule-jitter"
              min={0}
              max={60}
              value={jitter}
              onChange={(e) => onJitterChange(e.target.value)}
              className="font-mono tabular-nums"
            />
          </FormField>
        </div>

        {/* Preview Time-Slot Pills + Red < 5 min/video Warning */}
        <div className="space-y-2 rounded-xl border border-line bg-surface-subtle/40 p-3">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[12px] font-semibold text-ink">
              Khung giờ dự kiến ({previewDisplayTimes.length} mốc)
            </span>
            <button
              type="button"
              data-testid="regenerate-preview-slots"
              onClick={onRegeneratePreview}
              className="inline-flex items-center gap-1 text-[11.5px] font-medium text-brand hover:underline"
            >
              <RefreshCw className="h-3 w-3" /> Đổi giờ ngẫu nhiên
            </button>
          </div>
          <div
            data-testid="preview-slots-container"
            className="flex max-h-[110px] flex-wrap gap-1.5 overflow-y-auto rounded-lg border border-line bg-surface p-2"
          >
            {previewDisplayTimes.map((t, idx) => (
              <span
                key={`${t}_${idx}`}
                data-testid="preview-slot-pill"
                className="rounded-md border border-line bg-surface-subtle px-2 py-0.5 font-mono text-[11.5px] font-semibold text-ink"
              >
                {t}
              </span>
            ))}
          </div>
          <div
            role={tooDense ? 'alert' : undefined}
            data-testid={tooDense ? 'too-dense-warning' : 'schedule-density-summary'}
            className={cn(
              'flex items-start gap-2 rounded-lg border px-3 py-2 text-[12px]',
              tooDense
                ? 'border-red-300 bg-red-50 font-medium text-red-800'
                : 'border-line-subtle bg-surface text-ink-secondary'
            )}
          >
            {tooDense && (
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-red-600" />
            )}
            <span>{summaryMessage}</span>
          </div>
        </div>

        {channels.length > 0 && (
          <FormField label="Kênh TikTok (bỏ trống = lấy tất cả)">
            <div className="flex flex-wrap gap-2">
              {channels.map((ch) => {
                const selected = selectedChannels.includes(ch.handle)
                return (
                  <button
                    key={ch.id}
                    type="button"
                    onClick={() => onToggleChannel(ch.handle)}
                    className={cn(
                      'rounded-lg border px-2.5 py-1 text-[12px] font-medium transition-colors',
                      selected
                        ? 'border-brand bg-brand-soft text-brand'
                        : 'border-line bg-surface text-ink-secondary hover:border-line-strong'
                    )}
                  >
                    @{ch.handle}
                  </button>
                )
              })}
            </div>
          </FormField>
        )}

        <FormField
          label="Mẫu mô tả"
          hint={`Xem trước (${captionPreview.length}/${SHOPEE_CAPTION_MAX_LEN} ký tự): ${captionPreview.text}`}
        >
          <div className="flex flex-col gap-1.5">
            <CaptionVariableChips
              value={caption}
              textareaRef={campCaptionRef}
              onChange={onCaptionChange}
            />
            <Textarea
              ref={campCaptionRef}
              aria-label="Mẫu mô tả lịch tự động"
              value={caption}
              onChange={(e) => onCaptionChange(e.target.value)}
              rows={2}
            />
          </div>
        </FormField>

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <FormField label="Khi không có giỏ">
            <Select
              aria-label="Khi không có giỏ"
              value={noCartPolicy}
              onChange={(e) =>
                onNoCartPolicyChange(e.target.value as 'block' | 'post_without_cart')
              }
            >
              <option value="block">Không đăng</option>
              <option value="post_without_cart">Vẫn đăng (không giỏ)</option>
            </Select>
          </FormField>

          <div className="flex flex-col justify-center gap-2 pt-2">
            <label className="flex items-center justify-between text-[13px] text-ink">
              <span>Tự gắn sản phẩm giỏ hàng</span>
              <Switch
                checked={autoAttach}
                onChange={onAutoAttachChange}
                label="Tự gắn sản phẩm giỏ hàng"
              />
            </label>
            <label className="flex items-center justify-between text-[13px] text-ink">
              <span>Bật lịch tự động</span>
              <Switch checked={enabled} onChange={onEnabledChange} label="Bật lịch tự động" />
            </label>
          </div>
        </div>
      </form>
    </Dialog>
  )
}
