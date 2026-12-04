import React, { useEffect, useState } from 'react'
import { Boxes, Film, X } from 'lucide-react'
import { cn } from '@/shared/format'
import type { SemanticTone } from '@/shared/types'

export function PageHeader({
  title,
  subtitle,
  count,
  actions,
}: {
  title: React.ReactNode
  subtitle?: React.ReactNode
  count?: number | string
  actions?: React.ReactNode
}) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div className="min-w-0">
        <div className="flex items-baseline gap-2.5">
          <h1 className="text-[21px] font-semibold tracking-[-0.02em] text-ink leading-tight">
            {title}
          </h1>
          {count !== undefined && (
            <span className="font-mono text-[13px] font-semibold text-ink-muted tabular-nums">
              ({count})
            </span>
          )}
        </div>
        {subtitle && <p className="mt-1 text-[13px] text-ink-muted leading-snug">{subtitle}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2 shrink-0">{actions}</div>}
    </div>
  )
}

export function SectionPanel({
  title,
  subtitle,
  actions,
  toolbar,
  selectionBar,
  footer,
  children,
  className,
}: {
  title?: React.ReactNode
  subtitle?: React.ReactNode
  actions?: React.ReactNode
  toolbar?: React.ReactNode
  selectionBar?: React.ReactNode
  footer?: React.ReactNode
  children: React.ReactNode
  className?: string
}) {
  return (
    <section
      className={cn(
        'overflow-hidden rounded-xl border border-line bg-surface',
        className
      )}
    >
      {(title || actions) && (
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-5 py-3.5">
          <div className="min-w-0">
            {title && <h2 className="text-[14.5px] font-semibold text-ink">{title}</h2>}
            {subtitle && <p className="mt-0.5 text-[12.5px] text-ink-muted">{subtitle}</p>}
          </div>
          {actions && <div className="flex flex-wrap items-center gap-2 shrink-0">{actions}</div>}
        </div>
      )}

      {selectionBar ? (
        <div className="flex min-h-[60px] flex-wrap items-center justify-between gap-2.5 border-b border-brand-border bg-brand-soft px-5 py-2.5">
          {selectionBar}
        </div>
      ) : toolbar ? (
        <div className="flex min-h-[60px] flex-wrap items-center justify-between gap-2.5 border-b border-line bg-surface-subtle/50 px-5 py-2.5">
          {toolbar}
        </div>
      ) : null}

      {children}

      {footer && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line bg-surface-subtle/40 px-5 py-3">
          {footer}
        </div>
      )}
    </section>
  )
}

export function SelectionToolbar({
  count,
  label = 'mục',
  onClear,
  children,
}: {
  count: number
  label?: string
  onClear: () => void
  children: React.ReactNode
}) {
  if (count <= 0) return null
  return (
    <div className="flex w-full flex-wrap items-center justify-between gap-3">
      <div className="flex flex-wrap items-center gap-2.5">
        <span className="whitespace-nowrap text-[13px] font-semibold text-brand">
          Đã chọn <span className="font-mono tabular-nums">{count}</span> {label}
        </span>
        <span className="h-4 w-px bg-brand-border" aria-hidden="true" />
        <div className="flex flex-wrap items-center gap-2">{children}</div>
      </div>
      <button
        type="button"
        onClick={onClear}
        className="inline-flex h-8 items-center gap-1 rounded-lg px-2.5 text-[12.5px] font-medium text-ink-secondary transition-colors hover:bg-surface hover:text-ink"
      >
        <X className="h-3.5 w-3.5" /> Bỏ chọn
      </button>
    </div>
  )
}

const kpiToneAccent: Record<SemanticTone, string> = {
  neutral: 'text-ink-secondary',
  success: 'text-emerald-700',
  info: 'text-blue-700',
  warning: 'text-amber-700',
  danger: 'text-red-700',
}

export function KpiStrip({
  items,
  cols = 4,
}: {
  items: {
    label: string
    value: React.ReactNode
    sub?: React.ReactNode
    tone?: SemanticTone
    active?: boolean
    onClick?: () => void
  }[]
  cols?: 3 | 4 | 5
}) {
  return (
    <div
      className={cn(
        'grid gap-3',
        cols === 3
          ? 'grid-cols-1 sm:grid-cols-3'
          : cols === 5
            ? 'grid-cols-2 sm:grid-cols-3 xl:grid-cols-5'
            : 'grid-cols-2 lg:grid-cols-4'
      )}
    >
      {items.map((item, idx) => {
        const Interactive = item.onClick ? 'button' : 'div'
        return (
          <Interactive
            key={idx}
            type={item.onClick ? 'button' : undefined}
            onClick={item.onClick}
            className={cn(
              'flex flex-col justify-between gap-2 rounded-xl border bg-surface px-4 py-3.5 text-left transition-colors',
              item.active ? 'border-brand bg-brand-soft/25' : 'border-line',
              item.onClick && 'hover:border-line-strong'
            )}
          >
            <div className="text-[12.5px] font-medium text-ink-muted">{item.label}</div>
            <div>
              <div
                className={cn(
                  'font-mono text-[23px] font-bold leading-none tracking-tight tabular-nums',
                  item.tone ? kpiToneAccent[item.tone] : 'text-ink'
                )}
              >
                {item.value}
              </div>
              {item.sub && (
                <div className="mt-1.5 truncate text-[12px] text-ink-muted">{item.sub}</div>
              )}
            </div>
          </Interactive>
        )
      })}
    </div>
  )
}

export function EmptyState({
  icon,
  title,
  detail,
  action,
}: {
  icon?: React.ReactNode
  title: string
  detail?: string
  action?: React.ReactNode
}) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 px-6 py-14 text-center">
      <div className="mb-1 flex h-11 w-11 items-center justify-center rounded-xl border border-line bg-surface-subtle text-ink-muted">
        {icon || <Boxes className="h-5 w-5" />}
      </div>
      <div className="text-[14.5px] font-semibold text-ink">{title}</div>
      {detail && <p className="max-w-md text-[13px] leading-relaxed text-ink-muted">{detail}</p>}
      {action && <div className="mt-2 flex flex-wrap items-center justify-center gap-2">{action}</div>}
    </div>
  )
}

export function KeyValueGrid({
  items,
  cols = 2,
}: {
  items: { label: string; value: React.ReactNode; mono?: boolean; span?: 1 | 2 }[]
  cols?: 2 | 3
}) {
  return (
    <div className={cn('grid gap-2.5', cols === 3 ? 'grid-cols-1 sm:grid-cols-3' : 'grid-cols-1 sm:grid-cols-2')}>
      {items.map((item, idx) => (
        <div
          key={idx}
          className={cn(
            'rounded-lg border border-line-subtle bg-surface-subtle/60 px-3.5 py-2.5',
            item.span === 2 && 'sm:col-span-2'
          )}
        >
          <div className="text-[12px] text-ink-muted">{item.label}</div>
          <div
            className={cn(
              'mt-1 text-[13.5px] font-semibold text-ink break-words',
              item.mono && 'font-mono text-[12.5px] tabular-nums'
            )}
          >
            {item.value ?? '—'}
          </div>
        </div>
      ))}
    </div>
  )
}

export function MediaThumb({
  src,
  alt,
  className,
  fallbackIcon,
}: {
  src?: string | null
  alt: string
  className?: string
  fallbackIcon?: React.ReactNode
}) {
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    setFailed(false)
  }, [src])

  if (!src || failed) {
    return (
      <div
        className={cn(
          'flex items-center justify-center bg-surface-subtle text-ink-faint',
          className
        )}
      >
        {fallbackIcon || <Film className="h-4 w-4" />}
      </div>
    )
  }
  return (
    <img
      src={src}
      alt={alt}
      loading="lazy"
      decoding="async"
      referrerPolicy="no-referrer"
      onError={() => setFailed(true)}
      className={cn('object-cover bg-slate-900', className)}
    />
  )
}
