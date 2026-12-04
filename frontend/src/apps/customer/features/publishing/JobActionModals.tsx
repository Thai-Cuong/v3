import React, { useRef } from 'react'
import type { PublishJobResponse } from '@/api/queries/publishing'
import { SHOPEE_CAPTION_MAX_LEN } from '@/shared/caption'
import {
  Button,
  CaptionVariableChips,
  Dialog,
  FormField,
  Input,
  Select,
  Textarea,
} from '@/shared/ui'

export interface RescheduleModalProps {
  target: PublishJobResponse | null
  scheduledValue: string
  onScheduledValueChange: (v: string) => void
  caption: string
  onCaptionChange: (v: string) => void
  error: string
  loading: boolean
  onClose: () => void
  onSubmit: (e: React.FormEvent) => void
}

export function RescheduleModal({
  target,
  scheduledValue,
  onScheduledValueChange,
  caption,
  onCaptionChange,
  error,
  loading,
  onClose,
  onSubmit,
}: RescheduleModalProps) {
  const rescheduleCaptionRef = useRef<HTMLTextAreaElement | null>(null)
  return (
    <Dialog
      open={Boolean(target)}
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      title="Sửa lịch & mô tả"
      size="sm"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            Hủy
          </Button>
          <Button variant="primary" loading={loading} onClick={onSubmit}>
            Lưu thay đổi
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
        <FormField label="Thời gian đăng" required>
          <Input
            type="datetime-local"
            value={scheduledValue}
            onChange={(e) => onScheduledValueChange(e.target.value)}
          />
        </FormField>
        <FormField
          label={`Mô tả bài đăng (${caption.length}/${SHOPEE_CAPTION_MAX_LEN} ký tự)`}
          hint={`Tối đa ${SHOPEE_CAPTION_MAX_LEN} ký tự theo quy định Shopee Video.`}
        >
          <div className="flex flex-col gap-1.5">
            <CaptionVariableChips
              value={caption}
              textareaRef={rescheduleCaptionRef}
              onChange={(next) => onCaptionChange(next.slice(0, SHOPEE_CAPTION_MAX_LEN))}
            />
            <Textarea
              ref={rescheduleCaptionRef}
              aria-label="Mô tả bài đăng"
              data-testid="reschedule-caption-input"
              maxLength={SHOPEE_CAPTION_MAX_LEN}
              rows={3}
              value={caption}
              onChange={(e) => onCaptionChange(e.target.value)}
              placeholder="Nhập mô tả hiển thị trên Shopee Video..."
            />
          </div>
        </FormField>
      </form>
    </Dialog>
  )
}

export interface OutcomeReviewModalProps {
  target: PublishJobResponse | null
  decision: 'PUBLISHED' | 'FAILED'
  onDecisionChange: (v: 'PUBLISHED' | 'FAILED') => void
  postId: string
  onPostIdChange: (v: string) => void
  postUrl: string
  onPostUrlChange: (v: string) => void
  note: string
  onNoteChange: (v: string) => void
  error: string
  loading: boolean
  onClose: () => void
  onSubmit: (e: React.FormEvent) => void
}

export function OutcomeReviewModal({
  target,
  decision,
  onDecisionChange,
  postId,
  onPostIdChange,
  postUrl,
  onPostUrlChange,
  note,
  onNoteChange,
  error,
  loading,
  onClose,
  onSubmit,
}: OutcomeReviewModalProps) {
  return (
    <Dialog
      open={Boolean(target)}
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      title="Xác nhận kết quả đăng"
      description="Kiểm tra trên ứng dụng Shopee Video rồi xác nhận bài đã lên kênh hoặc chưa lên để thử lại."
      size="md"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            Hủy
          </Button>
          <Button variant="primary" loading={loading} onClick={onSubmit}>
            Xác nhận kết quả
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
        <FormField label="Kết quả kiểm tra" required>
          <Select
            aria-label="Kết quả xác minh"
            value={decision}
            onChange={(e) => onDecisionChange(e.target.value as 'PUBLISHED' | 'FAILED')}
          >
            <option value="PUBLISHED">Đã lên kênh Shopee</option>
            <option value="FAILED">Chưa lên — thử lại</option>
          </Select>
        </FormField>

        {decision === 'PUBLISHED' && (
          <>
            <FormField label="Mã bài đăng Shopee" required>
              <Input
                value={postId}
                onChange={(e) => onPostIdChange(e.target.value)}
                placeholder="Nhập mã bài đăng thực tế từ Shopee Video..."
              />
            </FormField>
            <FormField label="Link bài đăng (tùy chọn)">
              <Input
                value={postUrl}
                onChange={(e) => onPostUrlChange(e.target.value)}
                placeholder="https://sv.shopee.vn/share-video?pid=..."
              />
            </FormField>
          </>
        )}

        <FormField label="Ghi chú kiểm tra">
          <Textarea
            value={note}
            onChange={(e) => onNoteChange(e.target.value)}
            rows={2}
            placeholder="Ghi chú kiểm tra thủ công..."
          />
        </FormField>
      </form>
    </Dialog>
  )
}
