import React from 'react'
import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Info,
  LoaderCircle,
  MinusCircle,
} from 'lucide-react'
import { cn } from '@/shared/format'
import type { SemanticTone } from '@/shared/types'

export type ButtonVariant = 'primary' | 'secondary' | 'ghost' | 'danger' | 'destructive'
export type ButtonSize = 'sm' | 'md' | 'lg' | 'icon' | 'icon-sm'

export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant
  size?: ButtonSize
  loading?: boolean
}

const variantClasses: Record<ButtonVariant, string> = {
  primary:
    'bg-brand text-white hover:bg-brand-hover border border-transparent shadow-[0_1px_2px_rgba(224,67,34,0.22)] active:scale-[0.99]',
  secondary:
    'bg-surface text-ink border border-line hover:bg-surface-subtle hover:border-line-strong',
  ghost: 'bg-transparent text-ink-secondary border border-transparent hover:bg-surface-hover hover:text-ink',
  danger: 'bg-red-50/80 text-red-700 border border-red-200 hover:bg-red-100 hover:border-red-300',
  destructive: 'bg-red-600 text-white border border-transparent hover:bg-red-700',
}

const sizeClasses: Record<ButtonSize, string> = {
  sm: 'h-8 px-2.5 text-[12.5px]',
  md: 'h-9 px-3.5 text-[13px]',
  lg: 'h-10 px-4 text-[13.5px]',
  icon: 'h-9 w-9 p-0 justify-center',
  'icon-sm': 'h-8 w-8 p-0 justify-center',
}

const gapClasses: Record<ButtonSize, string> = {
  sm: 'gap-1.5',
  md: 'gap-1.5',
  lg: 'gap-2',
  icon: '',
  'icon-sm': '',
}

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant = 'secondary', size = 'md', loading = false, disabled, children, type = 'button', ...props }, ref) => {
    return (
      <button
        ref={ref}
        type={type}
        disabled={disabled || loading}
        className={cn(
          'relative inline-flex shrink-0 items-center justify-center whitespace-nowrap rounded-lg font-medium transition-all duration-150 select-none disabled:pointer-events-none disabled:opacity-45',
          variantClasses[variant],
          sizeClasses[size],
          className
        )}
        {...props}
      >
        <span
          className={cn(
            'inline-flex items-center justify-center',
            gapClasses[size],
            loading && 'invisible'
          )}
        >
          {children}
        </span>
        {loading && (
          <span className="pointer-events-none absolute inset-0 flex items-center justify-center">
            <LoaderCircle className="h-3.5 w-3.5 shrink-0 animate-spin" />
          </span>
        )}
      </button>
    )
  }
)
Button.displayName = 'Button'

const fieldBase =
  'rounded-lg border border-line bg-surface px-3 text-ink placeholder:text-ink-faint transition-colors hover:border-line-strong focus:border-brand focus:outline-none focus:ring-2 focus:ring-brand/15 disabled:cursor-not-allowed disabled:bg-surface-subtle disabled:opacity-60'

const hasExplicitWidth = (className?: string) =>
  Boolean(className && /(?:^|\s)(?:[a-z0-9-]+:)?w-/.test(className))

const hasExplicitTextSize = (className?: string) =>
  Boolean(className && /(?:^|\s)(?:[a-z0-9-]+:)?text-(?:xs|sm|base|lg|xl|2xl|\[[0-9])/.test(className))

export const Input = React.forwardRef<HTMLInputElement, React.InputHTMLAttributes<HTMLInputElement>>(
  ({ className, ...props }, ref) => (
    <input
      ref={ref}
      className={cn(
        !hasExplicitWidth(className) && 'w-full',
        !hasExplicitTextSize(className) && 'text-[13px]',
        fieldBase,
        'h-9',
        className
      )}
      {...props}
    />
  )
)
Input.displayName = 'Input'

export const Textarea = React.forwardRef<HTMLTextAreaElement, React.TextareaHTMLAttributes<HTMLTextAreaElement>>(
  ({ className, ...props }, ref) => (
    <textarea
      ref={ref}
      className={cn(
        !hasExplicitWidth(className) && 'w-full',
        !hasExplicitTextSize(className) && 'text-[13px]',
        fieldBase,
        'min-h-[84px] py-2 leading-relaxed resize-y',
        className
      )}
      {...props}
    />
  )
)
Textarea.displayName = 'Textarea'

export const Select = React.forwardRef<HTMLSelectElement, React.SelectHTMLAttributes<HTMLSelectElement>>(
  ({ className, children, ...props }, ref) => (
    <select
      ref={ref}
      className={cn(
        !hasExplicitWidth(className) && 'w-full',
        !hasExplicitTextSize(className) && 'text-[13px]',
        fieldBase,
        'h-9 pr-8 cursor-pointer whitespace-nowrap',
        className
      )}
      {...props}
    >
      {children}
    </select>
  )
)
Select.displayName = 'Select'

export function Switch({
  checked,
  onChange,
  disabled,
  label,
}: {
  checked: boolean
  onChange: (next: boolean) => void
  disabled?: boolean
  label?: string
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={cn(
        'relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors duration-150 disabled:opacity-50',
        checked ? 'bg-brand' : 'bg-slate-300'
      )}
    >
      <span
        className={cn(
          'inline-block h-3.5 w-3.5 rounded-full bg-white shadow-xs transition-transform duration-150',
          checked ? 'translate-x-[18px]' : 'translate-x-[3px]'
        )}
      />
    </button>
  )
}

export function Checkbox({
  checked,
  indeterminate,
  onChange,
  ariaLabel,
  onClick,
}: {
  checked: boolean
  indeterminate?: boolean
  onChange: (checked: boolean) => void
  ariaLabel?: string
  onClick?: React.MouseEventHandler<HTMLInputElement>
}) {
  const ref = React.useRef<HTMLInputElement>(null)
  React.useEffect(() => {
    if (ref.current) ref.current.indeterminate = Boolean(indeterminate && !checked)
  }, [indeterminate, checked])

  return (
    <input
      ref={ref}
      type="checkbox"
      checked={checked}
      aria-label={ariaLabel}
      onClick={onClick}
      onChange={(e) => onChange(e.target.checked)}
      className="h-4 w-4 cursor-pointer rounded border-line-strong accent-brand"
    />
  )
}

export function FormField({
  label,
  required,
  hint,
  error,
  children,
  className,
}: {
  label: React.ReactNode
  required?: boolean
  hint?: React.ReactNode
  error?: React.ReactNode
  children: React.ReactNode
  className?: string
}) {
  return (
    <label className={cn('flex flex-col gap-1.5', className)}>
      <span className="text-[12.5px] font-medium text-ink-secondary">
        {label}
        {required && <span className="ml-0.5 text-red-600">*</span>}
      </span>
      {children}
      {error ? (
        <span className="text-[12px] font-medium text-red-600">{error}</span>
      ) : hint ? (
        <span className="text-[12px] leading-snug text-ink-muted">{hint}</span>
      ) : null}
    </label>
  )
}

const statusToneStyle: Record<SemanticTone, string> = {
  success: 'text-emerald-700',
  info: 'text-blue-700',
  warning: 'text-amber-700',
  danger: 'text-red-700',
  neutral: 'text-ink-muted',
}

export function StatusText({
  tone = 'neutral',
  children,
  showIcon = true,
  className,
}: {
  tone?: SemanticTone
  children: React.ReactNode
  showIcon?: boolean
  className?: string
}) {
  const Icon =
    tone === 'success'
      ? CheckCircle2
      : tone === 'warning'
        ? AlertTriangle
        : tone === 'danger'
          ? AlertCircle
          : tone === 'info'
            ? Info
            : MinusCircle

  return (
    <span
      className={cn(
        'inline-flex items-center gap-1.5 whitespace-nowrap text-[12.5px] font-medium leading-tight',
        statusToneStyle[tone],
        className
      )}
    >
      {showIcon && <Icon className="h-3.5 w-3.5 shrink-0" />}
      <span>{children}</span>
    </span>
  )
}

export function SegmentedControl<T extends string>({
  options,
  value,
  onChange,
  className,
}: {
  options: { value: T; label: string; count?: number }[]
  value: T
  onChange: (next: T) => void
  className?: string
}) {
  return (
    <div
      role="tablist"
      className={cn(
        'inline-flex flex-wrap items-center gap-1 rounded-lg border border-line bg-surface-subtle p-1',
        className
      )}
    >
      {options.map((opt) => {
        const active = value === opt.value
        return (
          <button
            key={opt.value}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(opt.value)}
            className={cn(
              'inline-flex h-7 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-md px-2.5 text-[12.5px] font-medium transition-colors',
              active
                ? 'bg-surface text-ink font-semibold shadow-[0_1px_2px_rgba(15,23,42,0.08)]'
                : 'text-ink-muted hover:text-ink'
            )}
          >
            <span>{opt.label}</span>
            {opt.count !== undefined && (
              <span
                className={cn(
                  'font-mono text-[11px] tabular-nums',
                  active ? 'text-brand font-semibold' : 'text-ink-faint'
                )}
              >
                {opt.count}
              </span>
            )}
          </button>
        )
      })}
    </div>
  )
}

export function Pagination({
  page,
  totalPages,
  totalItems,
  itemLabel = 'mục',
  onPageChange,
}: {
  page: number
  totalPages: number
  totalItems: number
  itemLabel?: string
  onPageChange: (next: number) => void
}) {
  const safeTotal = Math.max(1, totalPages)
  return (
    <div className="flex w-full flex-wrap items-center justify-between gap-2 text-[12.5px] text-ink-muted">
      <span>
        Trang <strong className="font-mono text-ink tabular-nums">{page}</strong> /{' '}
        <span className="font-mono tabular-nums">{safeTotal}</span> · Tổng{' '}
        <strong className="font-mono text-ink tabular-nums">{totalItems.toLocaleString('vi-VN')}</strong> {itemLabel}
      </span>
      <div className="flex items-center gap-1.5">
        <Button size="sm" variant="secondary" disabled={page <= 1} onClick={() => onPageChange(page - 1)}>
          <ChevronLeft className="h-3.5 w-3.5" /> Trước
        </Button>
        <Button size="sm" variant="secondary" disabled={page >= safeTotal} onClick={() => onPageChange(page + 1)}>
          Sau <ChevronRight className="h-3.5 w-3.5" />
        </Button>
      </div>
    </div>
  )
}
