import React, { useRef } from 'react'
import { AlertTriangle, CheckCircle2, Plus, RefreshCw, Upload } from 'lucide-react'
import type {
  PublishingAccountSummary,
  PublishingReadyVideo,
} from '@/api/queries/publishing'
import { SHOPEE_CAPTION_MAX_LEN } from '@/shared/caption'
import { cn, fmtBytes, fmtDuration } from '@/shared/format'
import type { LocalImportResult } from '@/shared/localPreview'
import {
  Button,
  CaptionVariableChips,
  Checkbox,
  Dialog,
  FormField,
  Input,
  MediaThumb,
  Select,
  Switch,
  Textarea,
} from '@/shared/ui'

export interface CreateJobModalProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  accounts: PublishingAccountSummary[]
  readyVideos: PublishingReadyVideo[]
  selectedReadyVideo: PublishingReadyVideo | null
  accountId: string
  onAccountChange: (accountId: string) => void
  videoId: string
  onVideoChange: (videoId: string) => void
  batchVideoIds: string[]
  onBatchVideoIdsChange: React.Dispatch<React.SetStateAction<string[]>>
  batchDate: string
  onBatchDateChange: (v: string) => void
  batchStart: string
  onBatchStartChange: (v: string) => void
  batchEnd: string
  onBatchEndChange: (v: string) => void
  batchJitter: string
  onBatchJitterChange: (v: string) => void
  batchPreviewDisplayTimes: string[]
  batchTooDense: boolean
  batchSummaryMessage: string
  onRegenerateBatchPreview: () => void
  localAssetId: string
  onLocalAssetIdChange: (v: string) => void
  uploadingLocalMp4: boolean
  localUploadInfo: (LocalImportResult & { file_name: string; machine_id?: string }) | null
  localUploadError: string
  onLocalMp4Pick: (e: React.ChangeEvent<HTMLInputElement>) => void
  noCartPolicy: 'block' | 'post_without_cart'
  onNoCartPolicyChange: (v: 'block' | 'post_without_cart') => void
  scheduleMode: 'schedule' | 'now'
  onScheduleModeChange: (v: 'schedule' | 'now') => void
  scheduledAt: string
  onScheduledAtChange: (v: string) => void
  caption: string
  onCaptionChange: (v: string) => void
  captionPlaceholder: string
  captionPreview: { text: string; length: number }
  attachCart: boolean
  onAttachCartChange: (v: boolean) => void
  formError: string
  submitting: boolean
  onSubmit: (e: React.FormEvent) => void
}

export function CreateJobModal({
  open,
  onOpenChange,
  accounts,
  readyVideos,
  selectedReadyVideo,
  accountId,
  onAccountChange,
  videoId,
  onVideoChange,
  batchVideoIds,
  onBatchVideoIdsChange,
  batchDate,
  onBatchDateChange,
  batchStart,
  onBatchStartChange,
  batchEnd,
  onBatchEndChange,
  batchJitter,
  onBatchJitterChange,
  batchPreviewDisplayTimes,
  batchTooDense,
  batchSummaryMessage,
  onRegenerateBatchPreview,
  localAssetId,
  onLocalAssetIdChange,
  uploadingLocalMp4,
  localUploadInfo,
  localUploadError,
  onLocalMp4Pick,
  noCartPolicy,
  onNoCartPolicyChange,
  scheduleMode,
  onScheduleModeChange,
  scheduledAt,
  onScheduledAtChange,
  caption,
  onCaptionChange,
  captionPlaceholder,
  captionPreview,
  attachCart,
  onAttachCartChange,
  formError,
  submitting,
  onSubmit,
}: CreateJobModalProps) {
  const jobCaptionRef = useRef<HTMLTextAreaElement | null>(null)
  const localMp4InputRef = useRef<HTMLInputElement | null>(null)

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title="Tạo bài đăng Shopee Video"
      description="Chọn tài khoản Shopee, một hoặc nhiều video sẵn sàng và thiết lập lịch đăng rải đều."
      size="lg"
      footer={
        <>
          <Button variant="secondary" onClick={() => onOpenChange(false)}>
            Hủy
          </Button>
          <Button variant="primary" loading={submitting} onClick={onSubmit}>
            <Plus className="h-3.5 w-3.5" />{' '}
            {batchVideoIds.length > 1
              ? `Tạo ${batchVideoIds.length} bài đăng`
              : 'Lưu bài đăng'}
          </Button>
        </>
      }
    >
      <form onSubmit={onSubmit} className="flex flex-col gap-4">
        {formError && (
          <div
            role="alert"
            className="flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-[12.5px] text-red-800"
          >
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red-600" />
            <span>{formError}</span>
          </div>
        )}

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <FormField label="Tài khoản đăng" required>
            <Select
              aria-label="Chọn tài khoản Shopee"
              value={accountId}
              onChange={(e) => onAccountChange(e.target.value)}
            >
              <option value="">-- Chọn tài khoản --</option>
              {accounts.map((acc) => (
                <option key={acc.id} value={acc.id}>
                  {acc.name} ({acc.published_today + acc.scheduled_pending}/{acc.daily_quota})
                </option>
              ))}
            </Select>
          </FormField>

          <FormField label="Chọn từ Thư viện">
            <Select
              aria-label="Chọn từ Thư viện"
              value={videoId}
              onChange={(e) => onVideoChange(e.target.value)}
            >
              <option value="">-- Hoặc tải file MP4 từ máy bên dưới --</option>
              {readyVideos.map((v) => (
                <option key={v.video_id} value={v.video_id}>
                  #{v.video_id} · {(v.description || v.channel_handle || 'Video').slice(0, 42)}
                </option>
              ))}
            </Select>
          </FormField>
        </div>

        {readyVideos.length > 1 && (
          <div className="rounded-xl border border-line bg-surface-subtle/40 p-3">
            <div className="mb-2 flex items-center justify-between text-[12px]">
              <span className="font-semibold text-ink">
                Chọn nhiều video đăng hàng loạt ({batchVideoIds.length} đã chọn)
              </span>
              {batchVideoIds.length > 0 && (
                <button
                  type="button"
                  onClick={() => onBatchVideoIdsChange([])}
                  className="font-medium text-brand hover:underline"
                >
                  Bỏ chọn tất cả
                </button>
              )}
            </div>
            <div className="flex max-h-44 flex-col divide-y divide-line-subtle overflow-y-auto rounded-lg border border-line bg-surface">
              {readyVideos.slice(0, 50).map((v) => {
                const checked = batchVideoIds.includes(v.video_id)
                return (
                  <label
                    key={v.video_id}
                    className="flex cursor-pointer items-center gap-3 px-3 py-2.5 hover:bg-surface-subtle/60"
                  >
                    <Checkbox
                      checked={checked}
                      onChange={(val) =>
                        onBatchVideoIdsChange((prev) =>
                          val ? [...prev, v.video_id] : prev.filter((id) => id !== v.video_id)
                        )
                      }
                    />
                    <MediaThumb
                      src={v.cover_url}
                      alt={v.video_id}
                      className="h-10 w-8 shrink-0 rounded"
                    />
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-[12.5px] font-semibold text-ink">
                        {v.description || `Video #${v.video_id}`}
                      </div>
                      <div className="text-[11.5px] text-ink-muted">@{v.channel_handle}</div>
                    </div>
                  </label>
                )
              })}
            </div>
          </div>
        )}

        {batchVideoIds.length > 1 ? (
          <div className="space-y-3 rounded-xl border border-line bg-surface-subtle/40 p-3.5">
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <FormField label="Ngày đăng">
                <Input
                  type="date"
                  value={batchDate}
                  onChange={(e) => onBatchDateChange(e.target.value)}
                />
              </FormField>
              <FormField label="Từ giờ">
                <Input
                  type="time"
                  value={batchStart}
                  onChange={(e) => onBatchStartChange(e.target.value)}
                />
              </FormField>
              <FormField label="Đến giờ">
                <Input
                  type="time"
                  value={batchEnd}
                  onChange={(e) => onBatchEndChange(e.target.value)}
                />
              </FormField>
              <FormField label="Lệch giờ (± phút)">
                <Input
                  type="number"
                  min={0}
                  max={60}
                  value={batchJitter}
                  onChange={(e) => onBatchJitterChange(e.target.value)}
                  className="font-mono tabular-nums"
                />
              </FormField>
            </div>

            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <span className="text-[12px] font-semibold text-ink">
                  Khung giờ dự kiến ({batchPreviewDisplayTimes.length} mốc)
                </span>
                <button
                  type="button"
                  onClick={onRegenerateBatchPreview}
                  className="inline-flex items-center gap-1 text-[11.5px] font-medium text-brand hover:underline"
                >
                  <RefreshCw className="h-3 w-3" /> Đổi giờ ngẫu nhiên
                </button>
              </div>
              <div className="flex max-h-[110px] flex-wrap gap-1.5 overflow-y-auto rounded-lg border border-line bg-surface p-2">
                {batchPreviewDisplayTimes.map((t, idx) => (
                  <span
                    key={`${t}_${idx}`}
                    className="rounded-md border border-line bg-surface-subtle px-2 py-0.5 font-mono text-[11.5px] font-semibold text-ink"
                  >
                    {t}
                  </span>
                ))}
              </div>
              <div
                role={batchTooDense ? 'alert' : undefined}
                className={cn(
                  'flex items-start gap-2 rounded-lg border px-3 py-2 text-[12px]',
                  batchTooDense
                    ? 'border-red-300 bg-red-50 font-medium text-red-800'
                    : 'border-line-subtle bg-surface text-ink-secondary'
                )}
              >
                {batchTooDense && (
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-red-600" />
                )}
                <span>{batchSummaryMessage}</span>
              </div>
            </div>
          </div>
        ) : (
          <>
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <FormField
                label="Hoặc tải file MP4 từ máy"
                hint="Chọn file MP4 từ máy qua ShopeeVideo.exe hoặc nhập mã file."
              >
                <div className="flex flex-col gap-2">
                  <div className="flex items-center gap-2">
                    <input
                      ref={localMp4InputRef}
                      type="file"
                      accept="video/mp4,video/*"
                      data-testid="publishing-local-mp4-input"
                      className="sr-only"
                      onChange={onLocalMp4Pick}
                    />
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      data-testid="publishing-local-mp4-btn"
                      loading={uploadingLocalMp4}
                      onClick={() => localMp4InputRef.current?.click()}
                    >
                      <Upload className="h-3.5 w-3.5" />
                      {uploadingLocalMp4 ? 'Đang tải MP4...' : 'Chọn file MP4'}
                    </Button>
                    <Input
                      value={localAssetId}
                      onChange={(e) => onLocalAssetIdChange(e.target.value)}
                      placeholder="Mã file video..."
                      className="flex-1 font-mono text-[12px]"
                    />
                  </div>
                  {localUploadInfo && (
                    <p
                      data-testid="publishing-local-mp4-info"
                      className="flex items-center gap-1.5 text-[11.5px] text-emerald-700"
                    >
                      <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
                      <span>
                        Đã tải <strong>{localUploadInfo.file_name}</strong> (
                        {localUploadInfo.asset_id}
                        {localUploadInfo.file_size
                          ? ` · ${fmtBytes(localUploadInfo.file_size)}`
                          : ''}
                        {localUploadInfo.duration_ms
                          ? ` · ${fmtDuration(localUploadInfo.duration_ms / 1000)}`
                          : ''}
                        )
                      </span>
                    </p>
                  )}
                  {localUploadError && (
                    <p
                      data-testid="publishing-local-mp4-error"
                      role="alert"
                      className="flex items-center gap-1.5 text-[11.5px] text-red-600"
                    >
                      <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                      <span>{localUploadError}</span>
                    </p>
                  )}
                </div>
              </FormField>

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
            </div>

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <FormField label="Chế độ đăng">
                <Select
                  aria-label="Chế độ hẹn giờ"
                  value={scheduleMode}
                  onChange={(e) => onScheduleModeChange(e.target.value as 'schedule' | 'now')}
                >
                  <option value="schedule">Hẹn giờ đăng</option>
                  <option value="now">Đăng ngay</option>
                </Select>
              </FormField>

              {scheduleMode === 'schedule' && (
                <FormField label="Thời gian đăng">
                  <Input
                    type="datetime-local"
                    value={scheduledAt}
                    onChange={(e) => onScheduledAtChange(e.target.value)}
                  />
                </FormField>
              )}
            </div>
          </>
        )}

        <FormField
          label={`Mô tả (tối đa ${SHOPEE_CAPTION_MAX_LEN} ký tự)`}
          hint={`Xem trước (${captionPreview.length}/${SHOPEE_CAPTION_MAX_LEN} ký tự): ${captionPreview.text}`}
        >
          <div className="flex flex-col gap-1.5">
            <CaptionVariableChips
              value={caption}
              textareaRef={jobCaptionRef}
              onChange={onCaptionChange}
            />
            <Textarea
              ref={jobCaptionRef}
              aria-label="Mô tả bài đăng"
              value={caption}
              onChange={(e) => onCaptionChange(e.target.value)}
              rows={3}
              placeholder={captionPlaceholder}
            />
          </div>
        </FormField>

        <div className="flex flex-col gap-2.5 rounded-xl border border-line bg-surface-subtle/50 px-4 py-3">
          <div className="flex items-center justify-between gap-3">
            <div>
              <div className="text-[13px] font-medium text-ink">
                Tự gắn sản phẩm đã ghép
              </div>
              <div className="text-[12px] text-ink-muted">
                {selectedReadyVideo?.matched_products?.length
                  ? `Đã tìm thấy ${selectedReadyVideo.matched_products.length} sản phẩm đã ghép cho video này.`
                  : 'Video chưa ghép sản phẩm hoặc đang dùng file từ máy.'}
              </div>
            </div>
            <Switch
              checked={attachCart}
              onChange={onAttachCartChange}
              label="Gắn sản phẩm giỏ hàng"
            />
          </div>

          {attachCart && (selectedReadyVideo?.matched_products?.length ?? 0) > 0 && (
            <ul className="divide-y divide-line-subtle rounded-lg border border-line bg-surface px-3 py-1">
              {(selectedReadyVideo?.matched_products ?? []).slice(0, 5).map((p) => (
                <li
                  key={`${p.shop_id}:${p.item_id}`}
                  className="flex items-center justify-between gap-2 py-1.5 text-[12px]"
                >
                  <span className="truncate font-medium text-ink">
                    {p.custom_name || p.title || `SP #${p.item_id}`}
                  </span>
                  <span className="shrink-0 font-mono text-[11px] text-ink-muted">
                    {p.item_id}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      </form>
    </Dialog>
  )
}
