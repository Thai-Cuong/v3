import React from 'react'
import { Plus } from 'lucide-react'

export interface CaptionVariableChip {
  token: string
  label: string
}

export const CAPTION_VARIABLE_CHIPS: CaptionVariableChip[] = [
  { token: '{product_name}', label: 'Tên sản phẩm' },
  { token: '{hashtags}', label: 'Hashtag mặc định' },
  { token: '{video_desc}', label: 'Mô tả gốc' },
]

export interface CaptionVariableChipsProps {
  value: string
  onChange: (nextValue: string) => void
  textareaRef?: React.RefObject<HTMLTextAreaElement | null>
  disabled?: boolean
}

export function CaptionVariableChips({
  value,
  onChange,
  textareaRef,
  disabled = false,
}: CaptionVariableChipsProps) {
  const insertToken = (token: string) => {
    if (disabled) return
    const el = textareaRef?.current
    if (el && typeof el.selectionStart === 'number' && typeof el.selectionEnd === 'number') {
      const start = el.selectionStart
      const end = el.selectionEnd
      const before = value.slice(0, start)
      const after = value.slice(end)
      const needsLeadingSpace = before.length > 0 && !/\s$/.test(before)
      const needsTrailingSpace = after.length > 0 && !/^\s/.test(after)
      const inserted = `${needsLeadingSpace ? ' ' : ''}${token}${needsTrailingSpace ? ' ' : ''}`
      const next = `${before}${inserted}${after}`
      onChange(next)
      const caret = start + inserted.length
      window.requestAnimationFrame(() => {
        el.focus()
        el.setSelectionRange(caret, caret)
      })
      return
    }
    const trimmed = value.trimEnd()
    const next = trimmed ? `${trimmed} ${token}` : token
    onChange(next)
  }

  return (
    <div
      className="flex flex-wrap items-center gap-1.5"
      role="group"
      aria-label="Chèn nhanh biến mô tả"
      data-testid="caption-variable-chips"
    >
      <span className="text-[11.5px] font-medium text-ink-muted">Chèn nhanh:</span>
      {CAPTION_VARIABLE_CHIPS.map((chip) => (
        <button
          key={chip.token}
          type="button"
          disabled={disabled}
          data-testid={`caption-chip-${chip.token.replace(/[{}]/g, '')}`}
          onClick={() => insertToken(chip.token)}
          className="inline-flex items-center gap-1 rounded-md border border-line bg-surface px-2 py-0.5 text-[11.5px] font-medium text-ink-secondary transition-colors hover:border-brand/50 hover:bg-brand-soft/40 hover:text-brand disabled:opacity-50"
        >
          <Plus className="h-3 w-3" />
          <span>{chip.label}</span>
        </button>
      ))}
    </div>
  )
}
