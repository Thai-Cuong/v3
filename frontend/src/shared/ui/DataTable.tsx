import React, { useMemo, useRef, useState } from 'react'
import { ArrowDown, ArrowUp, ArrowUpDown } from 'lucide-react'
import { cn } from '@/shared/format'
import { EmptyState } from './layout'
import { Checkbox } from './primitives'

export interface ColumnSpec<T> {
  id: string
  header: React.ReactNode
  align?: 'left' | 'center' | 'right'
  width?: string
  sortValue?: (row: T) => string | number
  cell: (row: T) => React.ReactNode
}

export function DataTable<T>({
  columns,
  data,
  getRowId,
  loading = false,
  selectable = false,
  selectedIds,
  onSelectedChange,
  allFilteredIds,
  focusedRowId,
  onRowClick,
  emptyTitle = 'Chưa có dữ liệu',
  emptyDetail,
  emptyIcon,
  emptyAction,
  minWidth,
}: {
  columns: ColumnSpec<T>[]
  data: T[]
  getRowId: (row: T) => string
  loading?: boolean
  selectable?: boolean
  selectedIds?: string[]
  onSelectedChange?: (ids: string[]) => void
  allFilteredIds?: string[]
  focusedRowId?: string | null
  onRowClick?: (row: T) => void
  emptyTitle?: string
  emptyDetail?: string
  emptyIcon?: React.ReactNode
  emptyAction?: React.ReactNode
  minWidth?: string
}) {
  const [sortCol, setSortCol] = useState<string | null>(null)
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('asc')
  const lastClickedIndexRef = useRef<number | null>(null)

  const sortedData = useMemo(() => {
    if (!sortCol) return data
    const col = columns.find((c) => c.id === sortCol)
    if (!col?.sortValue) return data
    const getter = col.sortValue
    return [...data].sort((a, b) => {
      const av = getter(a)
      const bv = getter(b)
      if (typeof av === 'number' && typeof bv === 'number') {
        return sortDir === 'asc' ? av - bv : bv - av
      }
      return sortDir === 'asc'
        ? String(av).localeCompare(String(bv), 'vi')
        : String(bv).localeCompare(String(av), 'vi')
    })
  }, [data, columns, sortCol, sortDir])

  const handleSort = (colId: string) => {
    if (sortCol !== colId) {
      setSortCol(colId)
      setSortDir('desc')
    } else if (sortDir === 'desc') {
      setSortDir('asc')
    } else {
      setSortCol(null)
    }
  }

  const allRowIds = useMemo(() => sortedData.map(getRowId), [sortedData, getRowId])
  const selectedSet = useMemo(() => new Set(selectedIds || []), [selectedIds])
  const allSelected = allRowIds.length > 0 && allRowIds.every((id) => selectedSet.has(id))
  const someSelected = !allSelected && allRowIds.some((id) => selectedSet.has(id))

  const hasMoreFiltered =
    Boolean(allFilteredIds && allFilteredIds.length > allRowIds.length) && allSelected
  const allFilteredSelected =
    Boolean(allFilteredIds && allFilteredIds.length > 0) &&
    allFilteredIds!.every((id) => selectedSet.has(id))

  const toggleAll = (checked: boolean) => {
    if (!onSelectedChange) return
    onSelectedChange(checked ? allRowIds : [])
  }

  const toggleRowAtIndex = (idx: number, id: string, checked: boolean, shiftKey: boolean) => {
    if (!onSelectedChange) return
    const next = new Set(selectedSet)

    if (shiftKey && lastClickedIndexRef.current !== null && lastClickedIndexRef.current !== idx) {
      const start = Math.min(lastClickedIndexRef.current, idx)
      const end = Math.max(lastClickedIndexRef.current, idx)
      for (let i = start; i <= end; i++) {
        const rangeId = allRowIds[i]
        if (!rangeId) continue
        if (checked) next.add(rangeId)
        else next.delete(rangeId)
      }
    } else {
      if (checked) next.add(id)
      else next.delete(id)
    }

    lastClickedIndexRef.current = idx
    onSelectedChange(Array.from(next))
  }

  const isEmpty = !loading && sortedData.length === 0

  return (
    <div className="w-full">
      {selectable && hasMoreFiltered && allFilteredIds && onSelectedChange && (
        <div className="flex flex-wrap items-center justify-center gap-2 border-b border-line bg-brand-soft/45 px-4 py-2 text-[12.5px] text-ink">
          {allFilteredSelected ? (
            <>
              <span>
                Đã chọn tất cả <strong className="font-mono tabular-nums">{allFilteredIds.length}</strong> mục.
              </span>
              <button
                type="button"
                onClick={() => onSelectedChange([])}
                className="font-semibold text-brand hover:underline"
              >
                Bỏ chọn tất cả
              </button>
            </>
          ) : (
            <>
              <span>
                Đã chọn <strong className="font-mono tabular-nums">{allRowIds.length}</strong> mục trên trang này.
              </span>
              <button
                type="button"
                onClick={() => onSelectedChange([...allFilteredIds])}
                className="font-semibold text-brand hover:underline"
              >
                Chọn tất cả {allFilteredIds.length} mục
              </button>
            </>
          )}
        </div>
      )}

      <div className="w-full overflow-x-auto">
        <table
          className="w-full table-fixed border-collapse text-left"
          style={minWidth && !isEmpty ? { minWidth } : undefined}
        >
          <colgroup>
            {selectable && <col style={{ width: '44px' }} />}
            {columns.map((col) => (
              <col key={col.id} style={col.width ? { width: col.width } : undefined} />
            ))}
          </colgroup>
          <thead>
            <tr className="border-b border-line bg-surface-subtle/75">
              {selectable && (
                <th className="w-11 px-3.5 py-2.5 text-center align-middle">
                  <Checkbox
                    checked={allSelected}
                    indeterminate={someSelected}
                    onChange={toggleAll}
                    ariaLabel="Chọn tất cả"
                  />
                </th>
              )}
              {columns.map((col) => {
                const isSorted = sortCol === col.id
                const isStickyRight = col.id === 'actions'
                return (
                  <th
                    key={col.id}
                    className={cn(
                      'px-4 py-2.5 text-[12px] font-semibold text-ink-muted whitespace-nowrap select-none align-middle',
                      col.align === 'center' && 'text-center',
                      col.align === 'right' && 'text-right',
                      isStickyRight &&
                        'sticky right-0 z-10 bg-surface-subtle shadow-[-6px_0_10px_-8px_rgba(15,23,42,0.18)]'
                    )}
                  >
                    {col.sortValue ? (
                      <button
                        type="button"
                        onClick={() => handleSort(col.id)}
                        className={cn(
                          'inline-flex items-center gap-1 font-semibold text-ink-muted transition-colors hover:text-ink',
                          col.align === 'center' && 'justify-center',
                          col.align === 'right' && 'justify-end'
                        )}
                      >
                        <span>{col.header}</span>
                        {isSorted ? (
                          sortDir === 'asc' ? (
                            <ArrowUp className="h-3.5 w-3.5 text-brand" />
                          ) : (
                            <ArrowDown className="h-3.5 w-3.5 text-brand" />
                          )
                        ) : (
                          <ArrowUpDown className="h-3 w-3 opacity-35" />
                        )}
                      </button>
                    ) : (
                      col.header
                    )}
                  </th>
                )
              })}
            </tr>
          </thead>

          {!isEmpty && (
            <tbody className="divide-y divide-line-subtle bg-surface">
              {loading
                ? Array.from({ length: 5 }).map((_, idx) => (
                    <tr key={`sk-${idx}`}>
                      {selectable && (
                        <td className="px-3.5 py-3 text-center">
                          <div className="mx-auto h-4 w-4 rounded svs-skeleton" />
                        </td>
                      )}
                      {columns.map((col, cIdx) => (
                        <td key={col.id} className="px-4 py-3">
                          <div className={cn('h-4 rounded svs-skeleton', cIdx === 0 ? 'w-44' : 'w-24')} />
                        </td>
                      ))}
                    </tr>
                  ))
                : sortedData.map((row, idx) => {
                    const id = getRowId(row)
                    const checked = selectedSet.has(id)
                    const focused = focusedRowId === id
                    return (
                      <tr
                        key={id}
                        onClick={onRowClick ? () => onRowClick(row) : undefined}
                        className={cn(
                          'group/row transition-colors hover:bg-surface-subtle/65',
                          checked && 'bg-brand-soft/35 hover:bg-brand-soft/50',
                          focused && 'bg-brand-soft/55 ring-1 ring-inset ring-brand/45',
                          onRowClick && 'cursor-pointer'
                        )}
                      >
                        {selectable && (
                          <td
                            className="px-3.5 py-3 text-center align-middle"
                            onClick={(e) => {
                              e.stopPropagation()
                              if (e.shiftKey) {
                                e.preventDefault()
                                toggleRowAtIndex(idx, id, !checked, true)
                              }
                            }}
                          >
                            <Checkbox
                              checked={checked}
                              onChange={(val) => toggleRowAtIndex(idx, id, val, false)}
                              ariaLabel={`Chọn dòng ${id}`}
                            />
                          </td>
                        )}
                        {columns.map((col) => {
                          const isStickyRight = col.id === 'actions'
                          return (
                            <td
                              key={col.id}
                              className={cn(
                                'px-4 py-3 text-[13px] text-ink align-middle',
                                col.align === 'center' && 'text-center',
                                col.align === 'right' && 'text-right',
                                isStickyRight &&
                                  cn(
                                    'sticky right-0 z-10 shadow-[-6px_0_10px_-8px_rgba(15,23,42,0.18)]',
                                    checked || focused
                                      ? 'bg-brand-soft'
                                      : 'bg-surface group-hover/row:bg-surface-subtle'
                                  )
                              )}
                            >
                              {col.cell(row)}
                            </td>
                          )
                        })}
                      </tr>
                    )
                  })}
            </tbody>
          )}
        </table>
      </div>

      {isEmpty && (
        <div className="bg-surface">
          <EmptyState icon={emptyIcon} title={emptyTitle} detail={emptyDetail} action={emptyAction} />
        </div>
      )}
    </div>
  )
}
