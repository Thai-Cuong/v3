import React from 'react'
import { Bookmark, Plus, X } from 'lucide-react'
import { cn } from '@/shared/format'
import { Button, Dialog, FormField, Input } from '@/shared/ui'
import type { SavedView } from './libraryHelpers'

export function SavedViewsBar({
  views,
  activeViewId,
  savingOpen,
  newViewName,
  onSelectView,
  onDeleteCustomView,
  onOpenSaveDialog,
  onSavingOpenChange,
  onNewViewNameChange,
  onSaveCustomView,
}: {
  views: SavedView[]
  activeViewId: string
  savingOpen: boolean
  newViewName: string
  onSelectView: (view: SavedView) => void
  onDeleteCustomView: (id: string) => void
  onOpenSaveDialog: () => void
  onSavingOpenChange: (open: boolean) => void
  onNewViewNameChange: (name: string) => void
  onSaveCustomView: () => void
}) {
  return (
    <>
      <div
        className="flex flex-wrap items-center gap-2"
        data-testid="library-saved-views"
        role="group"
        aria-label="Bộ lọc nhanh"
      >
        <span className="inline-flex items-center gap-1.5 text-[12px] font-medium text-ink-muted">
          <Bookmark className="h-3.5 w-3.5" /> Bộ lọc nhanh:
        </span>
        {views.map((v) => {
          const active = activeViewId === v.id
          return (
            <div
              key={v.id}
              className={cn(
                'inline-flex items-center rounded-lg border text-[12.5px] transition-colors',
                active
                  ? 'border-brand bg-brand-soft/60 font-semibold text-brand'
                  : 'border-line bg-surface text-ink-secondary hover:bg-surface-subtle hover:text-ink'
              )}
            >
              <button
                type="button"
                data-testid={`saved-view-${v.id}`}
                onClick={() => onSelectView(v)}
                className="px-2.5 py-1.5"
              >
                {v.name}
              </button>
              {!v.builtin && (
                <button
                  type="button"
                  title="Xóa bộ lọc đã lưu"
                  aria-label={`Xóa bộ lọc ${v.name}`}
                  onClick={() => onDeleteCustomView(v.id)}
                  className="pr-2 text-ink-muted hover:text-red-600"
                >
                  <X className="h-3 w-3" />
                </button>
              )}
            </div>
          )
        })}

        <button
          type="button"
          onClick={onOpenSaveDialog}
          className="inline-flex items-center gap-1 rounded-lg border border-dashed border-line-strong px-2.5 py-1.5 text-[12px] font-medium text-ink-muted transition-colors hover:border-brand hover:text-brand"
        >
          <Plus className="h-3 w-3" /> Lưu bộ lọc
        </button>
      </div>

      <Dialog
        open={savingOpen}
        onOpenChange={onSavingOpenChange}
        title="Lưu bộ lọc hiện tại"
        description="Đặt tên ngắn gọn để gọi nhanh tổ hợp bộ lọc này trên thanh Bộ lọc nhanh."
        size="sm"
        footer={
          <>
            <Button variant="secondary" onClick={() => onSavingOpenChange(false)}>
              Hủy
            </Button>
            <Button
              variant="primary"
              disabled={newViewName.trim() === ''}
              onClick={onSaveCustomView}
            >
              Lưu bộ lọc
            </Button>
          </>
        }
      >
        <form
          onSubmit={(e) => {
            e.preventDefault()
            if (newViewName.trim() !== '') onSaveCustomView()
          }}
        >
          <FormField label="Tên bộ lọc" required>
            <Input
              value={newViewName}
              onChange={(e) => onNewViewNameChange(e.target.value)}
              placeholder="Ví dụ: Video > 50K đã tải chưa ghép SP"
              autoFocus
            />
          </FormField>
        </form>
      </Dialog>
    </>
  )
}
