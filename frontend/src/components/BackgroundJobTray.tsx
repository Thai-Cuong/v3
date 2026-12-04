import React, { useEffect, useMemo, useRef, useState } from 'react'
import {
  Activity,
  AlertCircle,
  ArrowRight,
  CheckCircle2,
  Clock,
  Loader2,
  Trash2,
} from 'lucide-react'
import { useTasksList } from '@/api/queries/system'
import { useAuth, type BackgroundJobItem } from '@/shared/authContext'
import { cn, fmtRelativeTime } from '@/shared/format'

type TrayTab = 'queued' | 'running' | 'done'

export function BackgroundJobTray() {
  const { user, backgroundJobs, syncServerTasks, clearFinishedJobs, navigate } = useAuth()
  const [open, setOpen] = useState(false)
  const [activeTab, setActiveTab] = useState<TrayTab>('running')
  const containerRef = useRef<HTMLDivElement>(null)
  const prevOpenRef = useRef(false)

  // Single Source of Truth: hydrate all 3 tabs (queued / running / done / error) from GET /api/v3/tasks
  const tasksQuery = useTasksList(Boolean(user))
  useEffect(() => {
    const serverItems = tasksQuery.data?.items
    if (!Array.isArray(serverItems)) return
    const normalized: BackgroundJobItem[] = serverItems.map((t) => ({
      id: t.id,
      kind: t.kind,
      label: t.label,
      detail: t.detail,
      status: t.status,
      progress: typeof t.progress === 'number' ? Math.max(0, Math.min(100, Math.round(t.progress))) : 0,
      updatedAt: t.updated_at || new Date().toISOString(),
      updatedMs:
        typeof t.updated_ms === 'number' && t.updated_ms > 0
          ? t.updated_ms
          : Date.parse(t.updated_at || '') || Date.now(),
    }))
    syncServerTasks(normalized, tasksQuery.dataUpdatedAt || Date.now())
  }, [tasksQuery.data, tasksQuery.dataUpdatedAt, syncServerTasks])

  const queuedJobs = useMemo(
    () => backgroundJobs.filter((j) => j.status === 'queued'),
    [backgroundJobs]
  )
  const runningJobs = useMemo(
    () => backgroundJobs.filter((j) => j.status === 'running'),
    [backgroundJobs]
  )
  const finishedJobs = useMemo(
    () => backgroundJobs.filter((j) => j.status === 'done' || j.status === 'error'),
    [backgroundJobs]
  )

  const queuedCount = queuedJobs.length
  const runningCount = runningJobs.length
  const finishedCount = finishedJobs.length
  const errorCount = useMemo(
    () => finishedJobs.filter((j) => j.status === 'error').length,
    [finishedJobs]
  )

  // Smart auto-tab selection whenever the popover opens (never overrides manual clicks while open)
  useEffect(() => {
    if (open && !prevOpenRef.current) {
      if (runningCount > 0) {
        setActiveTab('running')
      } else if (queuedCount > 0) {
        setActiveTab('queued')
      } else if (finishedCount > 0) {
        setActiveTab('done')
      } else {
        setActiveTab('running')
      }
    }
    prevOpenRef.current = open
  }, [open, runningCount, queuedCount, finishedCount])

  const headerLabel = useMemo(() => {
    if (runningCount === 1 && queuedCount === 0) {
      return `Đang chạy · ${runningJobs[0].progress}%`
    }
    if (runningCount > 0 && queuedCount > 0) {
      return `Đang chạy (${runningCount}) · ${queuedCount} chờ`
    }
    if (runningCount > 1) {
      return `Đang chạy (${runningCount})`
    }
    if (queuedCount > 0) {
      return `Chờ xử lý (${queuedCount})`
    }
    if (errorCount > 0) {
      return `Tiến trình · ${errorCount} lỗi`
    }
    return 'Tiến trình'
  }, [runningCount, queuedCount, errorCount, runningJobs])

  const summaryStatusText = useMemo(() => {
    if (runningCount > 0 || queuedCount > 0) {
      const parts: string[] = []
      if (runningCount > 0) parts.push(`${runningCount} đang xử lý`)
      if (queuedCount > 0) parts.push(`${queuedCount} chờ`)
      return parts.join(' · ')
    }
    if (errorCount > 0) {
      return `${errorCount} tác vụ lỗi`
    }
    if (finishedCount > 0) {
      return `${finishedCount} đã xong`
    }
    return 'Nhàn rỗi'
  }, [runningCount, queuedCount, errorCount, finishedCount])

  const visibleJobs =
    activeTab === 'queued' ? queuedJobs : activeTab === 'running' ? runningJobs : finishedJobs

  const emptyMessage =
    activeTab === 'queued'
      ? 'Không có tác vụ nào đang xếp hàng chờ xử lý.'
      : activeTab === 'running'
        ? 'Hiện không có tác vụ nào đang chạy.'
        : 'Chưa có tác vụ nào hoàn thành.'

  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false)
      }
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    window.addEventListener('mousedown', onDown)
    window.addEventListener('keydown', onKey)
    return () => {
      window.removeEventListener('mousedown', onDown)
      window.removeEventListener('keydown', onKey)
    }
  }, [open])

  const tabs: { key: TrayTab; label: string; count: number; hasError?: boolean }[] = [
    { key: 'queued', label: 'Chờ xử lý', count: queuedCount },
    { key: 'running', label: 'Đang xử lý', count: runningCount },
    { key: 'done', label: 'Hoàn thành', count: finishedCount, hasError: errorCount > 0 },
  ]

  return (
    <div ref={containerRef} className="relative" data-testid="background-job-tray">
      <button
        type="button"
        data-testid="background-job-tray-trigger"
        onClick={() => setOpen((v) => !v)}
        className={cn(
          'inline-flex h-8 shrink-0 items-center justify-center gap-2 whitespace-nowrap rounded-lg border px-2.5 text-[12.5px] font-medium transition-colors sm:min-w-[126px]',
          runningCount > 0
            ? 'border-brand/40 bg-brand-soft/60 text-brand'
            : queuedCount > 0
              ? 'border-amber-200 bg-amber-50 text-amber-800'
              : errorCount > 0
                ? 'border-red-200 bg-red-50 text-red-700'
                : 'border-line bg-surface text-ink-secondary hover:bg-surface-subtle hover:text-ink'
        )}
      >
        {runningCount > 0 ? (
          <Loader2 className="h-3.5 w-3.5 animate-spin text-brand" />
        ) : queuedCount > 0 ? (
          <Clock className="h-3.5 w-3.5 text-amber-600" />
        ) : errorCount > 0 ? (
          <AlertCircle className="h-3.5 w-3.5 text-red-600" />
        ) : (
          <Activity className="h-3.5 w-3.5 text-ink-muted" />
        )}
        <span className="hidden font-mono tabular-nums sm:inline">{headerLabel}</span>
      </button>

      {open && (
        <div
          data-testid="background-job-tray-popover"
          className="absolute right-0 top-10 z-50 w-[420px] max-w-[calc(100vw-2rem)] overflow-hidden rounded-xl border border-line bg-surface shadow-xl"
        >
          {/* Row 1: Title + concise live summary */}
          <div className="flex items-center justify-between gap-2 border-b border-line px-4 py-2.5">
            <div className="text-[13px] font-semibold text-ink">Tiến trình</div>
            <span
              data-testid="background-job-tray-summary"
              className={cn(
                'text-[11.5px] font-medium tabular-nums',
                runningCount > 0
                  ? 'text-brand'
                  : queuedCount > 0
                    ? 'text-amber-700'
                    : errorCount > 0
                      ? 'text-red-600'
                      : 'text-ink-muted'
              )}
            >
              {summaryStatusText}
            </span>
          </div>

          {/* Row 2: 3 equal-width tabs (Option B) */}
          <div
            role="tablist"
            aria-label="Phân loại tiến trình"
            className="grid grid-cols-3 gap-1 border-b border-line bg-surface-subtle/50 p-1.5"
          >
            {tabs.map((tab) => {
              const selected = activeTab === tab.key
              return (
                <button
                  key={tab.key}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  data-testid={`tray-tab-${tab.key}`}
                  onClick={() => setActiveTab(tab.key)}
                  className={cn(
                    'flex items-center justify-center gap-1.5 rounded-lg px-2 py-1.5 text-[12px] transition-colors',
                    selected
                      ? 'border border-line/80 bg-surface font-semibold text-ink shadow-xs'
                      : 'border border-transparent font-medium text-ink-secondary hover:bg-surface/60 hover:text-ink'
                  )}
                >
                  <span className="truncate">{tab.label}</span>
                  <span
                    className={cn(
                      'inline-flex min-w-[18px] items-center justify-center rounded-full px-1.5 py-0.5 font-mono text-[10.5px] leading-none tabular-nums',
                      tab.key === 'running' && tab.count > 0
                        ? 'bg-brand-soft text-brand'
                        : tab.key === 'queued' && tab.count > 0
                          ? 'bg-amber-100 text-amber-800'
                          : tab.hasError
                            ? 'bg-red-100 text-red-700'
                            : 'bg-surface-muted text-ink-muted'
                    )}
                  >
                    {tab.count}
                  </span>
                  {tab.hasError && (
                    <span
                      aria-label={`${errorCount} lỗi`}
                      title={`${errorCount} tác vụ gặp lỗi`}
                      className="h-1.5 w-1.5 shrink-0 rounded-full bg-red-500"
                    />
                  )}
                </button>
              )
            })}
          </div>

          {/* Row 3: Scrollable list for active tab */}
          <div className="max-h-[340px] divide-y divide-line-subtle overflow-y-auto">
            {visibleJobs.length === 0 ? (
              <div className="px-4 py-8 text-center text-[12.5px] text-ink-muted">
                {emptyMessage}
              </div>
            ) : (
              visibleJobs.map((job) => (
                <div key={job.id} className="space-y-1.5 px-4 py-3" data-testid={`tray-job-${job.id}`}>
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex min-w-0 items-center gap-2">
                      {job.status === 'queued' && (
                        <Clock className="h-3.5 w-3.5 shrink-0 text-amber-600" />
                      )}
                      {job.status === 'running' && (
                        <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-brand" />
                      )}
                      {job.status === 'done' && (
                        <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-600" />
                      )}
                      {job.status === 'error' && (
                        <AlertCircle className="h-3.5 w-3.5 shrink-0 text-red-600" />
                      )}
                      <span className="truncate text-[13px] font-semibold text-ink">{job.label}</span>
                    </div>
                    <span
                      className={cn(
                        'shrink-0 font-mono text-[11px] tabular-nums',
                        job.status === 'queued'
                          ? 'text-amber-700'
                          : job.status === 'error'
                            ? 'text-red-600'
                            : 'text-ink-faint'
                      )}
                    >
                      {job.status === 'running'
                        ? `${job.progress}%`
                        : job.status === 'queued'
                          ? 'Đang chờ'
                          : fmtRelativeTime(job.updatedAt)}
                    </span>
                  </div>

                  <div
                    className={cn(
                      'text-[12px] leading-snug',
                      job.status === 'error' ? 'text-red-700' : 'text-ink-secondary'
                    )}
                  >
                    {job.detail}
                  </div>

                  {job.status === 'running' && (
                    <div className="h-1.5 w-full overflow-hidden rounded-full bg-surface-muted">
                      <div
                        className="h-full rounded-full bg-brand transition-all duration-200"
                        style={{ width: `${job.progress}%` }}
                      />
                    </div>
                  )}
                </div>
              ))
            )}
          </div>

          {/* Row 4: Footer — left: Clear finished (Hoàn thành only), right: View Logs */}
          <div className="flex items-center justify-between border-t border-line bg-surface-subtle/40 px-4 py-2">
            <button
              type="button"
              data-testid="background-job-tray-clear"
              disabled={finishedCount === 0}
              onClick={clearFinishedJobs}
              className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11.5px] font-medium text-ink-muted transition-colors hover:bg-surface-subtle hover:text-ink disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent disabled:hover:text-ink-muted"
            >
              <Trash2 className="h-3 w-3" />
              Xóa đã xong
            </button>

            <button
              type="button"
              onClick={() => {
                setOpen(false)
                navigate('logs')
              }}
              className="inline-flex items-center gap-1 text-[12px] font-semibold text-brand hover:underline"
            >
              Xem nhật ký <ArrowRight className="h-3 w-3" />
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
