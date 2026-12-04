import React, { useEffect, useMemo, useRef, useState } from 'react'
import { Calendar, ChevronLeft, ChevronRight, ChevronsLeft, ChevronsRight } from 'lucide-react'
import { cn } from '@/shared/format'

const WEEKDAYS_VI = ['T2', 'T3', 'T4', 'T5', 'T6', 'T7', 'CN']

export function getLocalTodayIso(): string {
  const now = new Date()
  const y = now.getFullYear()
  const m = String(now.getMonth() + 1).padStart(2, '0')
  const d = String(now.getDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}

function parseIsoDate(iso: string): { year: number; month: number; day: number } | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso.trim())
  if (!m) return null
  const year = Number(m[1])
  const month = Number(m[2]) - 1
  const day = Number(m[3])
  if (month < 0 || month > 11 || day < 1 || day > 31) return null
  return { year, month, day }
}

function toIsoDate(year: number, month: number, day: number): string {
  const dt = new Date(year, month, day)
  const y = dt.getFullYear()
  const m = String(dt.getMonth() + 1).padStart(2, '0')
  const d = String(dt.getDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}

export function formatDisplayDate(iso: string): string {
  const p = parseIsoDate(iso)
  if (!p) return iso
  return `${String(p.day).padStart(2, '0')}-${String(p.month + 1).padStart(2, '0')}-${p.year}`
}

function shiftDays(iso: string, delta: number): string {
  const p = parseIsoDate(iso)
  if (!p) return iso
  return toIsoDate(p.year, p.month, p.day + delta)
}

function addMonths(year: number, month: number, delta: number): { year: number; month: number } {
  const dt = new Date(year, month + delta, 1)
  return { year: dt.getFullYear(), month: dt.getMonth() }
}

function monthKey(year: number, month: number): number {
  return year * 12 + month
}

interface CalendarCell {
  iso: string
  day: number
  inMonth: boolean
}

function buildMonthGrid(year: number, month: number): CalendarCell[] {
  const firstDayOfWeek = new Date(year, month, 1).getDay()
  const mondayOffset = (firstDayOfWeek + 6) % 7 // Mon=0 .. Sun=6
  const daysInMonth = new Date(year, month + 1, 0).getDate()
  const cells: CalendarCell[] = []

  for (let i = mondayOffset - 1; i >= 0; i--) {
    const dt = new Date(year, month, -i)
    cells.push({
      iso: toIsoDate(dt.getFullYear(), dt.getMonth(), dt.getDate()),
      day: dt.getDate(),
      inMonth: false,
    })
  }
  for (let d = 1; d <= daysInMonth; d++) {
    cells.push({
      iso: toIsoDate(year, month, d),
      day: d,
      inMonth: true,
    })
  }
  let nextDay = 1
  while (cells.length < 42) {
    const dt = new Date(year, month + 1, nextDay++)
    cells.push({
      iso: toIsoDate(dt.getFullYear(), dt.getMonth(), dt.getDate()),
      day: dt.getDate(),
      inMonth: false,
    })
  }
  return cells
}

export interface DateRangePickerProps {
  startDate: string
  endDate: string
  maxDate?: string
  onChange: (nextStart: string, nextEnd: string) => void
  testId?: string
}

export function DateRangePicker({
  startDate,
  endDate,
  maxDate,
  onChange,
  testId = 'date-range-picker',
}: DateRangePickerProps) {
  const todayIso = maxDate || getLocalTodayIso()
  const todayParsed = useMemo(() => parseIsoDate(todayIso)!, [todayIso])

  const effectiveStart = startDate && startDate <= todayIso ? startDate : todayIso
  const effectiveEnd =
    endDate && endDate <= todayIso && endDate >= effectiveStart ? endDate : effectiveStart

  const [open, setOpen] = useState(false)
  const [draftStart, setDraftStart] = useState<string | null>(null)
  const [hoverIso, setHoverIso] = useState<string | null>(null)
  const [leftView, setLeftView] = useState<{ year: number; month: number }>(() =>
    addMonths(todayParsed.year, todayParsed.month, -1)
  )

  const containerRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (!open) return
    const onPointerDown = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false)
        setDraftStart(null)
        setHoverIso(null)
      }
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setOpen(false)
        setDraftStart(null)
        setHoverIso(null)
      }
    }
    document.addEventListener('mousedown', onPointerDown)
    window.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onPointerDown)
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [open])

  const openPopover = () => {
    const anchor = parseIsoDate(effectiveEnd) ?? todayParsed
    // Show previous month on the left and anchor month on the right so both months have selectable dates
    const candidateRight =
      monthKey(anchor.year, anchor.month) > monthKey(todayParsed.year, todayParsed.month)
        ? { year: todayParsed.year, month: todayParsed.month }
        : { year: anchor.year, month: anchor.month }
    setLeftView(addMonths(candidateRight.year, candidateRight.month, -1))
    setDraftStart(null)
    setHoverIso(null)
    setOpen((prev) => !prev)
  }

  const rightView = useMemo(() => addMonths(leftView.year, leftView.month, 1), [leftView])
  const canGoNextMonth = monthKey(rightView.year, rightView.month) < monthKey(todayParsed.year, todayParsed.month)
  const canGoNextYear = monthKey(rightView.year + 1, rightView.month) <= monthKey(todayParsed.year, todayParsed.month)

  const shiftLeftView = (monthsDelta: number) => {
    setLeftView((prev) => {
      const next = addMonths(prev.year, prev.month, monthsDelta)
      const maxLeft = addMonths(todayParsed.year, todayParsed.month, -1)
      if (monthKey(next.year, next.month) > monthKey(maxLeft.year, maxLeft.month)) {
        return maxLeft
      }
      return next
    })
  }

  const previewRange = useMemo((): [string, string] => {
    if (draftStart) {
      const target = hoverIso && hoverIso <= todayIso ? hoverIso : draftStart
      return draftStart <= target ? [draftStart, target] : [target, draftStart]
    }
    return [effectiveStart, effectiveEnd]
  }, [draftStart, hoverIso, todayIso, effectiveStart, effectiveEnd])

  const handleSelectDay = (iso: string) => {
    if (iso > todayIso) return
    if (!draftStart) {
      setDraftStart(iso)
      setHoverIso(iso)
      return
    }
    const [nextStart, nextEnd] = draftStart <= iso ? [draftStart, iso] : [iso, draftStart]
    onChange(nextStart, nextEnd)
    setDraftStart(null)
    setHoverIso(null)
    setOpen(false)
  }

  const applyPreset = (from: string, to: string) => {
    const safeTo = to > todayIso ? todayIso : to
    const safeFrom = from > safeTo ? safeTo : from
    onChange(safeFrom, safeTo)
    setDraftStart(null)
    setHoverIso(null)
    setOpen(false)
  }

  const isSingleDay = effectiveStart === effectiveEnd
  const [rangeStart, rangeEnd] = previewRange

  const renderMonth = (view: { year: number; month: number }, side: 'left' | 'right') => {
    const cells = buildMonthGrid(view.year, view.month)
    const monthLabel = `Thg ${String(view.month + 1).padStart(2, '0')} ${view.year}`
    return (
      <div className="w-[244px] select-none">
        <div className="mb-2.5 flex items-center justify-between px-1">
          <div className="flex items-center gap-0.5">
            {side === 'left' ? (
              <>
                <button
                  type="button"
                  aria-label="Năm trước"
                  onClick={() => shiftLeftView(-12)}
                  className="inline-flex h-7 w-7 items-center justify-center rounded-md text-ink-muted hover:bg-surface-subtle hover:text-ink"
                >
                  <ChevronsLeft className="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  aria-label="Tháng trước"
                  onClick={() => shiftLeftView(-1)}
                  className="inline-flex h-7 w-7 items-center justify-center rounded-md text-ink-muted hover:bg-surface-subtle hover:text-ink"
                >
                  <ChevronLeft className="h-3.5 w-3.5" />
                </button>
              </>
            ) : (
              <span className="w-14" />
            )}
          </div>

          <span className="text-[13px] font-semibold text-ink">{monthLabel}</span>

          <div className="flex items-center gap-0.5">
            {side === 'right' ? (
              <>
                <button
                  type="button"
                  aria-label="Tháng sau"
                  disabled={!canGoNextMonth}
                  onClick={() => shiftLeftView(1)}
                  className="inline-flex h-7 w-7 items-center justify-center rounded-md text-ink-muted hover:bg-surface-subtle hover:text-ink disabled:cursor-not-allowed disabled:opacity-35"
                >
                  <ChevronRight className="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  aria-label="Năm sau"
                  disabled={!canGoNextYear}
                  onClick={() => shiftLeftView(12)}
                  className="inline-flex h-7 w-7 items-center justify-center rounded-md text-ink-muted hover:bg-surface-subtle hover:text-ink disabled:cursor-not-allowed disabled:opacity-35"
                >
                  <ChevronsRight className="h-3.5 w-3.5" />
                </button>
              </>
            ) : (
              <span className="w-14" />
            )}
          </div>
        </div>

        <div className="mb-1 grid grid-cols-7 text-center text-[11.5px] font-medium text-ink-muted">
          {WEEKDAYS_VI.map((w) => (
            <div key={w} className="py-1">
              {w}
            </div>
          ))}
        </div>

        <div className="grid grid-cols-7 gap-y-1 text-center text-[12.5px]">
          {cells.map((cell) => {
            const isFuture = cell.iso > todayIso
            const isToday = cell.iso === todayIso
            const isStart = cell.inMonth && cell.iso === rangeStart
            const isEnd = cell.inMonth && cell.iso === rangeEnd
            const isEdge = isStart || isEnd
            const isBetween =
              cell.inMonth && !isFuture && cell.iso > rangeStart && cell.iso < rangeEnd

            return (
              <button
                key={`${side}-${cell.iso}`}
                type="button"
                disabled={isFuture || !cell.inMonth}
                data-testid={cell.inMonth ? `date-cell-${cell.iso}` : undefined}
                onClick={() => cell.inMonth && !isFuture && handleSelectDay(cell.iso)}
                onMouseEnter={() => {
                  if (draftStart && cell.inMonth && !isFuture) {
                    setHoverIso(cell.iso)
                  }
                }}
                className={cn(
                  'relative mx-auto flex h-8 w-8 items-center justify-center rounded-md font-mono text-[12.5px] tabular-nums transition-colors',
                  !cell.inMonth && 'pointer-events-none text-ink-faint/45',
                  cell.inMonth && isFuture && 'cursor-not-allowed bg-surface-subtle/75 text-ink-faint',
                  cell.inMonth &&
                    !isFuture &&
                    !isEdge &&
                    !isBetween &&
                    'cursor-pointer text-ink hover:bg-surface-subtle',
                  isBetween && 'rounded-none bg-brand-soft font-medium text-brand',
                  isEdge && 'bg-brand font-semibold text-white shadow-xs',
                  isToday && !isEdge && cell.inMonth && 'border border-ink-muted/70 font-semibold text-ink'
                )}
              >
                {cell.day}
              </button>
            )
          })}
        </div>
      </div>
    )
  }

  return (
    <div ref={containerRef} className="relative inline-block">
      <button
        type="button"
        data-testid={testId}
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={openPopover}
        className={cn(
          'inline-flex h-9 min-w-[180px] items-center justify-between gap-3 rounded-lg border bg-surface px-3 text-[13px] font-mono text-ink tabular-nums transition-colors',
          open
            ? 'border-brand ring-2 ring-brand/15'
            : 'border-line hover:border-line-strong'
        )}
      >
        <span className="flex items-center gap-2 whitespace-nowrap">
          {isSingleDay ? (
            <span>{formatDisplayDate(effectiveStart)}</span>
          ) : (
            <>
              <span>{formatDisplayDate(effectiveStart)}</span>
              <span className="text-ink-muted">~</span>
              <span>{formatDisplayDate(effectiveEnd)}</span>
            </>
          )}
        </span>
        <Calendar className="h-4 w-4 shrink-0 text-ink-muted" />
      </button>

      {open && (
        <div
          role="dialog"
          aria-label="Chọn khoảng ngày thống kê"
          data-testid="date-range-popover"
          className="absolute top-full right-0 z-40 mt-1.5 rounded-xl border border-line bg-surface shadow-xl"
        >
          <div className="flex items-center justify-between gap-3 border-b border-line px-4 py-2.5 text-[12.5px]">
            <div className="flex items-center gap-3 font-mono font-medium text-ink tabular-nums">
              <span>{formatDisplayDate(rangeStart)}</span>
              <span className="text-ink-muted">~</span>
              <span>{formatDisplayDate(rangeEnd)}</span>
            </div>
            <span className="text-[11.5px] text-ink-muted">
              {draftStart ? 'Chọn ngày kết thúc' : 'Chọn ngày bắt đầu'}
            </span>
          </div>

          <div className="flex flex-col gap-4 p-3.5 sm:flex-row sm:gap-5">
            {renderMonth(leftView, 'left')}
            <div className="hidden w-px bg-line-subtle sm:block" />
            {renderMonth(rightView, 'right')}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line bg-surface-subtle/50 px-3.5 py-2 text-[11.5px]">
            <div className="flex flex-wrap items-center gap-1.5">
              {[
                { label: 'Hôm nay', from: todayIso, to: todayIso },
                { label: '7 ngày qua', from: shiftDays(todayIso, -6), to: todayIso },
                { label: '30 ngày qua', from: shiftDays(todayIso, -29), to: todayIso },
                {
                  label: 'Tháng này',
                  from: toIsoDate(todayParsed.year, todayParsed.month, 1),
                  to: todayIso,
                },
              ].map((preset) => (
                <button
                  key={preset.label}
                  type="button"
                  onClick={() => applyPreset(preset.from, preset.to)}
                  className="rounded-md border border-line bg-surface px-2 py-1 font-medium text-ink-secondary transition-colors hover:border-brand-border hover:text-brand"
                >
                  {preset.label}
                </button>
              ))}
            </div>
            <span className="text-ink-muted">Tối đa đến {formatDisplayDate(todayIso)}</span>
          </div>
        </div>
      )}
    </div>
  )
}
