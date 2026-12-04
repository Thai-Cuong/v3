import React from 'react'
import { GripVertical } from 'lucide-react'
import type {
  PublishJobResponse,
  PublishingAccountSummary,
} from '@/api/queries/publishing'
import { cn, fmtShortDateTime } from '@/shared/format'
import { SectionPanel, Select } from '@/shared/ui'

export interface CalendarDayBucket {
  ymd: string
  label: string
  sub: string
  isToday: boolean
  jobs: PublishJobResponse[]
}

export interface CalendarTabProps {
  accounts: PublishingAccountSummary[]
  calendarAccountJobCounts: Record<string, number>
  effectiveCalendarAccount: string
  onCalendarAccountChange: (accountId: string) => void
  calendarDays: CalendarDayBucket[]
  draggingJobId: string | null
  dragOverYmd: string | null
  onSetDraggingJobId: (id: string | null) => void
  onSetDragOverYmd: (ymd: string | null) => void
  onDropJob: (targetYmd: string, jobId: string) => void
  onOpenReschedule: (job: PublishJobResponse) => void
  onOpenDetail: (jobId: string) => void
}

export function CalendarTab({
  accounts,
  calendarAccountJobCounts,
  effectiveCalendarAccount,
  onCalendarAccountChange,
  calendarDays,
  draggingJobId,
  dragOverYmd,
  onSetDraggingJobId,
  onSetDragOverYmd,
  onDropJob,
  onOpenReschedule,
  onOpenDetail,
}: CalendarTabProps) {
  return (
    <SectionPanel
      title="Lịch đăng 7 ngày"
      subtitle="Kéo thả thẻ giữa các ngày để đổi lịch nhanh, hoặc bấm vào thẻ để chỉnh giờ và mô tả."
      actions={
        <Select
          aria-label="Lọc lịch 7 ngày theo tài khoản Shopee"
          data-testid="calendar-account-filter"
          value={effectiveCalendarAccount}
          onChange={(e) => onCalendarAccountChange(e.target.value)}
          className="min-w-[240px] w-auto"
        >
          <option value="ALL">
            Tất cả tài khoản (
            {Object.values(calendarAccountJobCounts).reduce((a, b) => a + b, 0)} bài)
          </option>
          {accounts.map((acc) => (
            <option key={acc.id} value={acc.id}>
              {acc.name} ({calendarAccountJobCounts[acc.id] || 0} bài)
            </option>
          ))}
        </Select>
      }
    >
      <div
        data-testid="publishing-calendar-tab"
        className="grid grid-cols-1 divide-y divide-line-subtle md:grid-cols-7 md:divide-x md:divide-y-0"
      >
        {calendarDays.map((day) => {
          const isDropTarget = dragOverYmd === day.ymd
          return (
            <div
              key={day.ymd}
              data-testid={`calendar-day-${day.ymd}`}
              onDragOver={(e) => {
                e.preventDefault()
                if (dragOverYmd !== day.ymd) onSetDragOverYmd(day.ymd)
              }}
              onDragLeave={() => {
                if (dragOverYmd === day.ymd) onSetDragOverYmd(null)
              }}
              onDrop={(e) => {
                e.preventDefault()
                const droppedJobId = e.dataTransfer.getData('text/plain') || draggingJobId
                if (droppedJobId) {
                  onDropJob(day.ymd, droppedJobId)
                }
              }}
              className={cn(
                'flex min-h-[340px] flex-col transition-colors',
                isDropTarget && 'bg-brand-soft/45'
              )}
            >
              <div className="flex items-baseline justify-between border-b border-line-subtle bg-surface-subtle/60 px-3 py-2.5">
                <span
                  className={cn(
                    'text-[12.5px] font-semibold',
                    day.isToday ? 'text-brand' : 'text-ink'
                  )}
                >
                  {day.label}
                </span>
                <span className="font-mono text-[11.5px] text-ink-muted">{day.sub}</span>
              </div>
              <div className="flex flex-1 flex-col gap-2 p-2.5">
                {day.jobs.length === 0 ? (
                  <div
                    className={cn(
                      'my-auto rounded-lg border border-dashed px-2 py-5 text-center text-[11.5px] transition-colors',
                      isDropTarget
                        ? 'border-brand bg-brand-soft/30 font-medium text-brand'
                        : 'border-transparent text-ink-faint'
                    )}
                  >
                    {isDropTarget ? 'Thả để chuyển sang ngày này' : 'Chưa có lịch'}
                  </div>
                ) : (
                  day.jobs.map((job) => {
                    const hhmm = job.scheduled_at
                      ? fmtShortDateTime(job.scheduled_at).split(' ')[1] || '—'
                      : 'Ngay'
                    const draggable = [
                      'QUEUED',
                      'SCHEDULED',
                      'READY',
                      'RETRY_WAIT',
                      'FAILED',
                    ].includes(job.status)
                    return (
                      <div
                        key={job.id}
                        draggable={draggable}
                        data-testid={`calendar-job-${job.id}`}
                        onDragStart={(e) => {
                          if (!draggable) return
                          onSetDraggingJobId(job.id)
                          e.dataTransfer.setData('text/plain', job.id)
                          e.dataTransfer.effectAllowed = 'move'
                        }}
                        onDragEnd={() => {
                          onSetDraggingJobId(null)
                          onSetDragOverYmd(null)
                        }}
                        onClick={() => {
                          if (draggable) {
                            onOpenReschedule(job)
                          } else {
                            onOpenDetail(job.id)
                          }
                        }}
                        className={cn(
                          'group flex cursor-pointer flex-col gap-1 rounded-lg border border-line bg-surface p-2 text-left transition-all hover:border-brand/60 hover:bg-brand-soft/20',
                          draggingJobId === job.id && 'opacity-50'
                        )}
                      >
                        <div className="flex items-center justify-between gap-1 font-mono text-[11px]">
                          <div className="flex items-center gap-1">
                            {draggable && (
                              <GripVertical className="h-3 w-3 shrink-0 cursor-grab text-ink-faint group-hover:text-ink-muted" />
                            )}
                            <span className="font-semibold text-ink">{hhmm}</span>
                          </div>
                          <span
                            className={cn(
                              'font-sans text-[10.5px] font-semibold',
                              job.status === 'PUBLISHED'
                                ? 'text-emerald-700'
                                : job.status === 'FAILED'
                                  ? 'text-red-600'
                                  : job.status === 'OUTCOME_UNKNOWN'
                                    ? 'text-amber-700'
                                    : 'text-amber-700'
                            )}
                          >
                            {job.status === 'PUBLISHED'
                              ? 'Đã đăng'
                              : job.status === 'FAILED'
                                ? 'Lỗi'
                                : job.status === 'OUTCOME_UNKNOWN'
                                  ? 'Chưa rõ'
                                  : 'Chờ đăng'}
                          </span>
                        </div>
                        <div className="truncate text-[11.5px] font-semibold text-ink">
                          {job.account_name}
                        </div>
                        <div className="line-clamp-2 text-[11px] leading-snug text-ink-muted">
                          {job.caption || `#${job.video_id || job.id.slice(0, 6)}`}
                        </div>
                      </div>
                    )
                  })
                )}
              </div>
            </div>
          )
        })}
      </div>
    </SectionPanel>
  )
}
