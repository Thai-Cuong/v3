import React from 'react'
import { KeyRound, RefreshCw } from 'lucide-react'
import type { ChannelItem } from '@/api/queries/channels'
import { fmtRelativeTime } from '@/shared/format'
import { Button, Dialog, FormField, Textarea } from '@/shared/ui'

export function ChannelCookieModal({
  open,
  onOpenChange,
  preview,
  cookie,
  onCookieChange,
  loading,
  onSave,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  preview?: string | null
  cookie: string
  onCookieChange: (v: string) => void
  loading: boolean
  onSave: () => void
}) {
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title="Cookie TikTok (tùy chọn)"
      description="Chỉ cần nhập khi TikTok chặn quét sâu. Kênh công khai thường không cần."
      size="md"
      footer={
        <>
          <Button variant="secondary" onClick={() => onOpenChange(false)}>
            Đóng
          </Button>
          <Button variant="primary" loading={loading} onClick={onSave}>
            Lưu cấu hình
          </Button>
        </>
      }
    >
      <FormField
        label="Chuỗi Cookie TikTok (để trống và lưu để tắt)"
        hint={
          preview
            ? `Đang lưu: ${preview}`
            : 'Chỉ trích xuất sessionid / sid_tt để dự phòng an toàn.'
        }
      >
        <Textarea
          rows={4}
          value={cookie}
          onChange={(e) => onCookieChange(e.target.value)}
          placeholder="sessionid=...; ttwid=..."
          className="font-mono text-xs"
        />
      </FormField>
    </Dialog>
  )
}

export function ChannelVideosDrawer({
  errorChannel,
  onClose,
  crawling,
  onOpenCookieModal,
  onRetryCrawl,
}: {
  errorChannel: ChannelItem | null
  onClose: () => void
  crawling: boolean
  onOpenCookieModal: () => void
  onRetryCrawl: (channelId: string) => void
}) {
  return (
    <Dialog
      open={Boolean(errorChannel)}
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      title="Chi tiết lỗi quét kênh"
      description={
        errorChannel
          ? `${errorChannel.display_name || errorChannel.handle} (@${errorChannel.handle})`
          : undefined
      }
      size="sm"
      footer={
        errorChannel && (
          <>
            <Button
              variant="secondary"
              onClick={() => {
                onClose()
                onOpenCookieModal()
              }}
            >
              <KeyRound className="h-3.5 w-3.5" /> Cookie TikTok
            </Button>
            <Button
              variant="primary"
              loading={crawling}
              onClick={() => {
                const id = errorChannel.id
                onClose()
                onRetryCrawl(id)
              }}
            >
              <RefreshCw className="h-3.5 w-3.5" /> Quét lại ngay
            </Button>
          </>
        )
      }
    >
      {errorChannel && (
        <div className="space-y-3">
          <div className="rounded-xl border border-red-200 bg-red-50/70 p-3.5 text-[13px] leading-relaxed text-red-900">
            {errorChannel.crawl_error}
          </div>
          <div className="text-[12px] text-ink-muted">
            Lần quét gần nhất:{' '}
            <span className="font-medium text-ink-secondary">
              {errorChannel.last_crawled_at ? fmtRelativeTime(errorChannel.last_crawled_at) : 'Chưa có'}
            </span>
          </div>
        </div>
      )}
    </Dialog>
  )
}
