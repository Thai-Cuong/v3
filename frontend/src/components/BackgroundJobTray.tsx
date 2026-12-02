import React, { useEffect, useMemo, useRef, useState } from 'react'
import {
  Activity,
  AlertCircle,
  ArrowRight,
  CheckCircle2,
  Loader2,
  Trash2,
} from 'lucide-react'
import { useEventsSummary } from '@/api/queries/system'
import { useAuth, type BackgroundJobItem } from '@/shared/authContext'
import { cn, fmtRelativeTime } from '@/shared/format'

export function BackgroundJobTray() {
  const { user, backgroundJobs, clearFinishedJobs, navigate } = useAuth()
  const [open, setOpen] = useState(false)
  const containerRef = useRef<HTMLDivElement>(null)

  const summaryQuery = useEventsSummary(Boolean(user))
  const activeSummary = summaryQuery.data?.active_tasks

  // Combine live WebSocket jobs with real server-side active counts from /api/v3/events/summary
  const mergedJobs = useMemo<BackgroundJobItem[]>(() => {
    const list = [...backgroundJobs]
    if (activeSummary) {
      const hasLiveDownload = list.some(
        (j) => (j.kind === 'download' || j.kind === 'pipeline') && j.status === 'running'
      )
      const hasLiveMix = list.some(
        (j) => (j.kind === 'mix' || j.kind === 'pipeline') && j.status === 'running'
      )
      const hasLivePublish = list.some((j) => j.kind === 'publish' && j.status === 'running')

      if (activeSummary.downloads_active > 0 && !hasLiveDownload) {
        list.unshift({
          id: 'summary_downloads',
          kind: 'download',
          label: `Đang tải ${activeSummary.downloads_active} video MP4`,
          detail: 'Đang tải về máy tính qua ứng dụng ShopeeVideo',
          status: 'running',
          progress: 50,
          updatedAt: new Date().toISOString(),
        })
      }
      if (activeSummary.mix_active > 0 && !hasLiveMix) {
        list.unshift({
          id: 'summary_mix',
          kind: 'mix',
          label: `Đang Mix ${activeSummary.mix_active} video`,
          detail: 'Đang xử lý video trên máy tính',
          status: 'running',
          progress: 60,
          updatedAt: new Date().toISOString(),
        })
      }
      if (activeSummary.publish_running > 0 && !hasLivePublish) {
        list.unshift({
          id: 'summary_publish',
          kind: 'publish',
          label: `Đang đăng ${activeSummary.publish_running} bài Shopee`,
          detail: 'Đang tải lên và xuất bản video',
          status: 'running',
          progress: 70,
          updatedAt: new Date().toISOString(),
        })
      }
    }
    return list
  }, [backgroundJobs, activeSummary])

  const runningJobs = useMemo(
    () => mergedJobs.filter((j) => j.status === 'running'),
    [mergedJobs]
  )
  const runningCount = runningJobs.length
  const errorCount = useMemo(
    () => mergedJobs.filter((j) => j.status === 'error').length,
    [mergedJobs]
  )

  const headerLabel = useMemo(() => {
    if (runningCount === 0) {
      return mergedJobs.length > 0 ? `Tác vụ (${mergedJobs.length})` : 'Tiến trình'
    }
    if (runningCount === 1) {
      return `Đang chạy · ${runningJobs[0].progress}%`
    }
    return `Đang chạy (${runningCount})`
  }, [runningCount, runningJobs, mergedJobs.length])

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

  return (
    <div ref={containerRef} className="relative" data-testid="background-job-tray">
      <button
        type="button"
        data-testid="background-job-tray-trigger"
        onClick={() => setOpen((v) => !v)}
        className={cn(
          'inline-flex h-8 shrink-0 items-center justify-center gap-2 whitespace-nowrap rounded-lg border px-2.5 text-[12.5px] font-medium transition-colors sm:min-w-[118px]',
          runningCount > 0
            ? 'border-brand/40 bg-brand-soft/60 text-brand'
            : errorCount > 0
              ? 'border-red-200 bg-red-50 text-red-700'
              : 'border-line bg-surface text-ink-secondary hover:bg-surface-subtle hover:text-ink'
        )}
      >
        {runningCount > 0 ? (
          <Loader2 className="h-3.5 w-3.5 animate-spin text-brand" />
        ) : (
          <Activity className="h-3.5 w-3.5 text-ink-muted" />
        )}
        <span className="hidden font-mono tabular-nums sm:inline">{headerLabel}</span>
        {runningCount > 0 && (
          <span
            data-testid="background-job-tray-badge"
            className="rounded-full bg-brand px-1.5 py-0.2 font-mono text-[10.5px] font-bold text-white"
          >
            {runningCount}
          </span>
        )}
      </button>

      {open && (
        <div
          data-testid="background-job-tray-popover"
          className="absolute right-0 top-10 z-50 w-[390px] max-w-[calc(100vw-2rem)] overflow-hidden rounded-xl border border-line bg-surface shadow-xl"
        >
          <div className="flex items-center justify-between border-b border-line px-4 py-2.5">
            <div>
              <div className="text-[13px] font-semibold text-ink">Tiến trình chạy nền</div>
              <div className="text-[11.5px] text-ink-muted">
                Cập nhật thời gian thực từ máy chủ &amp; ứng dụng máy tính
              </div>
            </div>
            {backgroundJobs.some((j) => j.status !== 'running') && (
              <button
                type="button"
                data-testid="background-job-tray-clear"
                onClick={clearFinishedJobs}
                className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11.5px] font-medium text-ink-muted hover:bg-surface-subtle hover:text-ink"
              >
                <Trash2 className="h-3 w-3" />
                Dọn xong
              </button>
            )}
          </div>

          <div className="max-h-[360px] divide-y divide-line-subtle overflow-y-auto">
            {mergedJobs.length === 0 ? (
              <div className="px-4 py-8 text-center text-[12.5px] text-ink-muted">
                Chưa có tác vụ chạy nền nào trong phiên làm việc này.
              </div>
            ) : (
              mergedJobs.map((job) => (
                <div key={job.id} className="space-y-1.5 px-4 py-3" data-testid={`tray-job-${job.id}`}>
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex min-w-0 items-center gap-2">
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
                    <span className="shrink-0 font-mono text-[11px] text-ink-faint tabular-nums">
                      {job.status === 'running'
                        ? `${job.progress}%`
                        : fmtRelativeTime(job.updatedAt)}
                    </span>
                  </div>

                  <div className="text-[12px] text-ink-secondary">{job.detail}</div>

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

          <div className="flex items-center justify-between border-t border-line bg-surface-subtle/40 px-4 py-2">
            <span className="text-[11.5px] text-ink-muted">
              Hẹn giờ đăng: {activeSummary?.publish_scheduled ?? 0}
            </span>
            <button
              type="button"
              onClick={() => {
                setOpen(false)
                navigate('logs')
              }}
              className="inline-flex items-center gap-1 text-[12px] font-semibold text-brand hover:underline"
            >
              Xem Nhật ký <ArrowRight className="h-3 w-3" />
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
