import React from 'react'
import type { ChannelItem } from '@/api/queries/channels'
import { Button, Dialog, FormField, Input, SegmentedControl, Switch, Textarea } from '@/shared/ui'

export interface ChannelFormModalProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  editing: ChannelItem | null
  addMode: 'single' | 'bulk'
  onAddModeChange: (mode: 'single' | 'bulk') => void
  handleInput: string
  onHandleInputChange: (v: string) => void
  bulkLines: string
  onBulkLinesChange: (v: string) => void
  displayName: string
  onDisplayNameChange: (v: string) => void
  maxVideos: string
  onMaxVideosChange: (v: string) => void
  minViews: string
  onMinViewsChange: (v: string) => void
  onlyWithProducts: boolean
  onOnlyWithProductsChange: (v: boolean) => void
  notes: string
  onNotesChange: (v: string) => void
  busy: boolean
  onSubmit: (e?: React.FormEvent) => void
}

export function ChannelFormModal({
  open,
  onOpenChange,
  editing,
  addMode,
  onAddModeChange,
  handleInput,
  onHandleInputChange,
  bulkLines,
  onBulkLinesChange,
  displayName,
  onDisplayNameChange,
  maxVideos,
  onMaxVideosChange,
  minViews,
  onMinViewsChange,
  onlyWithProducts,
  onOnlyWithProductsChange,
  notes,
  onNotesChange,
  busy,
  onSubmit,
}: ChannelFormModalProps) {
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={editing ? `Sửa kênh @${editing.handle}` : 'Thêm kênh TikTok'}
      description="Nhập @ID hoặc link kênh để quét video và sản phẩm gắn giỏ."
      size="md"
      footer={
        <>
          <Button variant="secondary" onClick={() => onOpenChange(false)}>
            Hủy
          </Button>
          <Button variant="primary" loading={busy} onClick={() => onSubmit()}>
            {editing
              ? 'Lưu'
              : addMode === 'bulk'
                ? 'Nhập danh sách'
                : 'Thêm & Quét video'}
          </Button>
        </>
      }
    >
      <form onSubmit={(e) => onSubmit(e)} className="flex flex-col gap-4">
        {!editing && (
          <div className="flex items-center justify-between">
            <SegmentedControl
              value={addMode}
              onChange={onAddModeChange}
              options={[
                { value: 'single', label: 'Thêm 1 kênh' },
                { value: 'bulk', label: 'Nhập nhiều kênh' },
              ]}
            />
          </div>
        )}

        {!editing && addMode === 'bulk' ? (
          <FormField
            label="Danh sách kênh TikTok (mỗi dòng 1 @ID hoặc link)"
            required
          >
            <Textarea
              rows={5}
              value={bulkLines}
              onChange={(e) => onBulkLinesChange(e.target.value)}
              placeholder={'@bepgon_lab\nhttps://www.tiktok.com/@review_giadung'}
              className="font-mono text-xs"
            />
          </FormField>
        ) : (
          <>
            <FormField label="Link hoặc @ID kênh TikTok" required>
              <Input
                value={handleInput}
                disabled={Boolean(editing)}
                onChange={(e) => onHandleInputChange(e.target.value)}
                placeholder="@bepgon_lab hoặc https://www.tiktok.com/@bepgon_lab"
              />
            </FormField>

            <FormField label="Tên gợi nhớ">
              <Input
                value={displayName}
                onChange={(e) => onDisplayNameChange(e.target.value)}
                placeholder="Ví dụ: Kênh Đồ Bếp Gọn"
              />
            </FormField>
          </>
        )}

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <FormField label="Số video tối đa / lần quét">
            <Input
              type="number"
              min={1}
              max={500}
              value={maxVideos}
              onChange={(e) => onMaxVideosChange(e.target.value)}
            />
          </FormField>
          <FormField label="Lượt xem tối thiểu" hint="0 = lấy tất cả video trên kênh">
            <Input
              type="number"
              min={0}
              max={2000000000}
              value={minViews}
              onChange={(e) => onMinViewsChange(e.target.value)}
              placeholder="0"
            />
          </FormField>
        </div>

        <div className="flex items-center justify-between gap-4 rounded-xl border border-line bg-surface-subtle/50 px-3.5 py-3">
          <div className="min-w-0">
            <div className="text-[13px] font-medium text-ink">
              Chỉ quét video có giỏ hàng
            </div>
            <p className="mt-0.5 text-[12px] text-ink-muted">
              Bỏ qua video không gắn sản phẩm TikTok Shop khi quét kênh này.
            </p>
          </div>
          <Switch
            checked={onlyWithProducts}
            label="Chỉ quét video có giỏ hàng"
            onChange={onOnlyWithProductsChange}
          />
        </div>

        {addMode === 'single' && (
          <FormField label="Ghi chú">
            <Textarea
              rows={2}
              value={notes}
              onChange={(e) => onNotesChange(e.target.value)}
              placeholder="Ghi chú nguồn video, tỷ lệ gắn giỏ, lưu ý cho đội vận hành..."
            />
          </FormField>
        )}
      </form>
    </Dialog>
  )
}
