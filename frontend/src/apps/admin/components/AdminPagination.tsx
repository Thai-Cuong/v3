import React from 'react'
import { fmtInt } from '@/shared/format'
import { Button } from '@/components/ui'

interface Props {
  offset: number
  limit: number
  total: number
  onChangeOffset: (next: number) => void
  testIdPrefix: string
}

export function AdminPagination({ offset, limit, total, onChangeOffset, testIdPrefix }: Props) {
  if (total <= limit) return null
  const start = offset + 1
  const end = Math.min(offset + limit, total)
  return (
    <div
      data-testid={`${testIdPrefix}-pagination`}
      className="flex items-center justify-between text-[12.5px] text-ink-muted"
    >
      <span>
        Hiển thị {fmtInt(start)}–{fmtInt(end)} / {fmtInt(total)}
      </span>
      <div className="flex gap-2">
        <Button
          variant="secondary"
          size="sm"
          data-testid={`${testIdPrefix}-prev-page`}
          disabled={offset === 0}
          onClick={() => onChangeOffset(Math.max(0, offset - limit))}
        >
          Trang trước
        </Button>
        <Button
          variant="secondary"
          size="sm"
          data-testid={`${testIdPrefix}-next-page`}
          disabled={offset + limit >= total}
          onClick={() => onChangeOffset(offset + limit)}
        >
          Trang sau
        </Button>
      </div>
    </div>
  )
}
