import React from 'react'
import { AlertCircle, AlertTriangle, CheckCircle2, Info, X } from 'lucide-react'
import { cn } from '@/shared/format'
import { useShellUI } from './ShellUIProvider'

export function ToastViewport() {
  const { toasts, dismissToast } = useShellUI()
  if (toasts.length === 0) return null

  return (
    <div className="fixed bottom-5 right-5 z-[60] flex max-w-sm flex-col gap-2">
      {toasts.map((t) => {
        const Icon =
          t.kind === 'success'
            ? CheckCircle2
            : t.kind === 'error'
              ? AlertCircle
              : t.kind === 'warning'
                ? AlertTriangle
                : Info
        const tone =
          t.kind === 'success'
            ? 'border-emerald-200 bg-surface text-ink'
            : t.kind === 'error'
              ? 'border-red-200 bg-surface text-ink'
              : t.kind === 'warning'
                ? 'border-amber-200 bg-surface text-ink'
                : 'border-line bg-surface text-ink'
        const iconColor =
          t.kind === 'success'
            ? 'text-emerald-600'
            : t.kind === 'error'
              ? 'text-red-600'
              : t.kind === 'warning'
                ? 'text-amber-600'
                : 'text-blue-600'

        return (
          <div
            key={t.id}
            className={cn('flex items-start gap-2.5 rounded-xl border px-3.5 py-3 shadow-lg', tone)}
          >
            <Icon className={cn('mt-0.5 h-4 w-4 shrink-0', iconColor)} />
            <div className="min-w-0 flex-1 text-[13px] leading-snug text-ink">{t.message}</div>
            <button
              type="button"
              aria-label="Đóng thông báo"
              onClick={() => dismissToast(t.id)}
              className="shrink-0 rounded p-0.5 text-ink-faint hover:text-ink"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        )
      })}
    </div>
  )
}
