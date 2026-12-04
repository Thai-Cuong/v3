import type { RealtimeEvent } from '@/shared/realtime'

export const MAX_FINISHED_JOBS = 50

export type BackgroundJobStatus = 'queued' | 'running' | 'done' | 'error'
export type BackgroundJobKind =
  | 'pipeline'
  | 'download'
  | 'mix'
  | 'publish'
  | 'crawl'
  | 'matching'
  | 'account'
  | 'system'

export interface BackgroundJobItem {
  id: string
  kind: BackgroundJobKind
  label: string
  detail: string
  status: BackgroundJobStatus
  progress: number
  updatedAt: string
  updatedMs?: number
}

export interface AutoPrepareState {
  videoId: string
  stage: 'queued' | 'downloading' | 'mixing' | 'done' | 'error' | 'skipped_offline'
  progress: number
  message: string
  updatedAt: string
}

const VALID_JOB_KINDS: ReadonlySet<string> = new Set<BackgroundJobKind>([
  'pipeline',
  'download',
  'mix',
  'publish',
  'crawl',
  'matching',
  'account',
  'system',
])

export function resolveItemMs(item: { updatedMs?: number; updatedAt?: string }): number {
  if (typeof item.updatedMs === 'number' && Number.isFinite(item.updatedMs) && item.updatedMs > 0) {
    return item.updatedMs
  }
  if (item.updatedAt) {
    const parsed = Date.parse(item.updatedAt)
    if (Number.isFinite(parsed) && parsed > 0) return parsed
  }
  return Date.now()
}

export function capAndOrderJobs(items: BackgroundJobItem[]): BackgroundJobItem[] {
  const active = items.filter((item) => item.status === 'queued' || item.status === 'running')
  const finished = items
    .filter((item) => item.status === 'done' || item.status === 'error')
    .sort((a, b) => resolveItemMs(b) - resolveItemMs(a))
    .slice(0, MAX_FINISHED_JOBS)
  return [...active, ...finished]
}

export function mergeBackgroundJob(prev: BackgroundJobItem[], job: BackgroundJobItem): BackgroundJobItem[] {
  const incomingMs = resolveItemMs(job)
  const existing = prev.find((item) => item.id === job.id)
  if (existing && resolveItemMs(existing) > incomingMs) {
    return prev
  }
  const normalized: BackgroundJobItem = { ...job, updatedMs: incomingMs }
  const withoutOld = prev.filter((item) => item.id !== job.id)
  return capAndOrderJobs([normalized, ...withoutOld])
}

function extractEventMessage(p: Record<string, unknown>): string {
  if (typeof p.message === 'string' && p.message.trim()) return p.message.trim()
  if (typeof p.detail === 'string' && p.detail.trim()) return p.detail.trim()
  if (typeof p.error === 'string' && p.error.trim()) return p.error.trim()
  return ''
}

export function normalizeJobFromEvent(ev: RealtimeEvent): {
  job: BackgroundJobItem | null
  autoPrep?: AutoPrepareState
} {
  const p = (ev.payload || {}) as Record<string, unknown>
  const nowIso =
    typeof p.updated_at === 'string' && p.updated_at
      ? p.updated_at
      : ev.timestamp || new Date().toISOString()
  const updatedMs =
    typeof p.updated_ms === 'number' && Number.isFinite(p.updated_ms) && p.updated_ms > 0
      ? p.updated_ms
      : Date.parse(nowIso) || Date.now()
  const eventMsg = extractEventMessage(p)

  if (ev.type === 'task.updated') {
    const id = String(p.id ?? p.task_id ?? '').trim()
    if (!id) return { job: null }
    const rawKind = String(p.kind ?? 'system').toLowerCase()
    const kind: BackgroundJobKind = VALID_JOB_KINDS.has(rawKind)
      ? (rawKind as BackgroundJobKind)
      : 'system'
    const rawSt = String(p.status ?? 'running').toLowerCase()
    const status: BackgroundJobStatus =
      rawSt === 'queued' || rawSt === 'running' || rawSt === 'done' || rawSt === 'error'
        ? rawSt
        : 'running'
    const progress =
      typeof p.progress === 'number'
        ? Math.max(0, Math.min(100, Math.round(p.progress)))
        : status === 'done' || status === 'error'
          ? 100
          : status === 'queued'
            ? 0
            : 35
    return {
      job: {
        id,
        kind,
        label: typeof p.label === 'string' && p.label.trim() ? p.label.trim() : 'Tác vụ nền',
        detail: eventMsg,
        status,
        progress,
        updatedAt: nowIso,
        updatedMs,
      },
    }
  }

  if (ev.type === 'pipeline.progress') {
    const videoId = String(p.video_id ?? '').trim()
    const rawStage = String(p.stage ?? p.status ?? 'queued').toLowerCase()
    const rawStep = String(p.step ?? '').toUpperCase()
    const stage: AutoPrepareState['stage'] =
      rawStage === 'downloading'
        ? 'downloading'
        : rawStage === 'mixing'
          ? 'mixing'
          : rawStage === 'done' || rawStage === 'completed' || rawStep === 'DONE'
            ? 'done'
            : rawStage === 'error' || rawStage === 'failed' || rawStep === 'ERROR' || rawStep === 'FAILED'
              ? 'error'
              : rawStage === 'skipped_offline'
                ? 'skipped_offline'
                : 'queued'
    const progress =
      typeof p.progress === 'number'
        ? Math.max(0, Math.min(100, Math.round(p.progress)))
        : stage === 'done'
          ? 100
          : stage === 'mixing'
            ? 65
            : stage === 'downloading'
              ? 30
              : 0
    const defaultMsg =
      stage === 'downloading'
        ? 'Đang tải video MP4...'
        : stage === 'mixing'
          ? 'Đang Mix video...'
          : stage === 'done'
            ? 'Đã Mix xong'
            : stage === 'skipped_offline'
              ? 'Mở App máy tính để tự tải & Mix'
              : stage === 'error'
                ? 'Tải & Mix lỗi'
                : 'Đang chờ tới lượt tải & Mix...'
    const message = eventMsg || defaultMsg
    const status: BackgroundJobStatus =
      stage === 'done' || stage === 'skipped_offline'
        ? 'done'
        : stage === 'error'
          ? 'error'
          : stage === 'queued'
            ? 'queued'
            : 'running'

    return {
      job: {
        id: `pipeline_${videoId || nowIso}`,
        kind: 'pipeline',
        label: videoId ? `Tự tải & Mix #${videoId.slice(-6)}` : 'Tự tải & Mix',
        detail: message,
        status,
        progress,
        updatedAt: nowIso,
      },
      autoPrep: videoId
        ? { videoId, stage, progress, message, updatedAt: nowIso }
        : undefined,
    }
  }

  if (ev.type === 'download.progress') {
    const videoId = String(p.video_id ?? p.job_id ?? '').trim()
    const st = String(p.status ?? '').toUpperCase()
    const status: BackgroundJobStatus =
      st === 'COMPLETED' || st === 'DONE' || st === 'DOWNLOADED'
        ? 'done'
        : st === 'FAILED' || st === 'ERROR'
          ? 'error'
          : st === 'QUEUED' || st === 'PENDING'
            ? 'queued'
            : 'running'
    const progress =
      typeof p.progress === 'number'
        ? Math.max(0, Math.min(100, Math.round(p.progress)))
        : status === 'done'
          ? 100
          : status === 'queued'
            ? 0
            : 40
    return {
      job: {
        id: `download_${videoId || nowIso}`,
        kind: 'download',
        label: videoId ? `Tải MP4 #${videoId.slice(-6)}` : 'Tải video MP4',
        detail:
          eventMsg ||
          (status === 'done'
            ? 'Đã tải xong video MP4'
            : status === 'error'
              ? 'Tải video MP4 thất bại'
              : status === 'queued'
                ? 'Đang xếp hàng chờ luồng tải MP4...'
                : 'Đang tải video MP4 về máy tính...'),
        status,
        progress,
        updatedAt: nowIso,
      },
    }
  }

  if (ev.type === 'mix.progress') {
    const videoId = String(p.video_id ?? p.job_id ?? '').trim()
    const st = String(p.status ?? '').toUpperCase()
    const status: BackgroundJobStatus =
      st === 'DONE' || st === 'COMPLETED' || st === 'MIXED'
        ? 'done'
        : st === 'FAILED' || st === 'ERROR'
          ? 'error'
          : st === 'QUEUED' || st === 'PENDING'
            ? 'queued'
            : 'running'
    const progress =
      typeof p.progress === 'number'
        ? Math.max(0, Math.min(100, Math.round(p.progress)))
        : status === 'done'
          ? 100
          : status === 'queued'
            ? 0
            : 55
    return {
      job: {
        id: `mix_${videoId || nowIso}`,
        kind: 'mix',
        label: videoId ? `Mix video #${videoId.slice(-6)}` : 'Mix video',
        detail:
          eventMsg ||
          (status === 'done'
            ? 'Đã Mix hoàn tất'
            : status === 'error'
              ? 'Mix video thất bại'
              : status === 'queued'
                ? 'Đang xếp hàng chờ luồng Mix...'
                : 'Đang xử lý Mix trên máy tính...'),
        status,
        progress,
        updatedAt: nowIso,
      },
    }
  }

  if (ev.type === 'publish.progress') {
    const jobId = String(p.job_id ?? p.video_id ?? '').trim()
    const st = String(p.status ?? '').toUpperCase()
    const status: BackgroundJobStatus =
      st === 'PUBLISHED' || st === 'DRYRUN_OK' || st === 'DONE' || st === 'CANCELLED'
        ? 'done'
        : st === 'FAILED' || st === 'ERROR' || st === 'OUTCOME_UNKNOWN'
          ? 'error'
          : st === 'QUEUED' || st === 'PENDING' || st === 'RETRY_WAIT'
            ? 'queued'
            : 'running'
    const progress =
      typeof p.progress === 'number'
        ? Math.max(0, Math.min(100, Math.round(p.progress)))
        : status === 'done'
          ? 100
          : status === 'queued'
            ? 0
            : 50
    return {
      job: {
        id: `publish_${jobId || nowIso}`,
        kind: 'publish',
        label: jobId ? `Đăng bài #${jobId.slice(0, 8)}` : 'Đăng video Shopee',
        detail:
          eventMsg ||
          (st === 'CANCELLED'
            ? 'Bài đăng đã hủy'
            : st === 'OUTCOME_UNKNOWN'
              ? 'Chưa xác nhận được kết quả đăng — vui lòng kiểm tra'
              : st === 'RETRY_WAIT'
                ? 'Tạm lỗi, đang chờ thử lại tự động'
                : status === 'queued'
                  ? 'Đang chờ tới lượt đăng Shopee...'
                  : status === 'done'
                    ? 'Đăng video hoàn tất'
                    : status === 'error'
                      ? 'Đăng bài gặp lỗi'
                      : 'Đang tải lên & đăng Shopee Video...'),
        status,
        progress,
        updatedAt: nowIso,
      },
    }
  }

  if (ev.type === 'crawl.progress') {
    const handle = String(p.handle ?? p.channel_id ?? '').trim()
    const st = String(p.status ?? '').toUpperCase()
    const status: BackgroundJobStatus =
      st === 'DONE' || st === 'COMPLETED'
        ? 'done'
        : st === 'FAILED' || st === 'ERROR'
          ? 'error'
          : st === 'QUEUED' || st === 'PENDING'
            ? 'queued'
            : 'running'
    const progress =
      typeof p.progress === 'number'
        ? Math.max(0, Math.min(100, Math.round(p.progress)))
        : status === 'done'
          ? 100
          : status === 'queued'
            ? 0
            : 45
    return {
      job: {
        id: `crawl_${handle || nowIso}`,
        kind: 'crawl',
        label: handle ? `Quét kênh @${handle}` : 'Quét kênh TikTok',
        detail:
          eventMsg ||
          (status === 'done'
            ? 'Quét kênh hoàn tất'
            : status === 'error'
              ? 'Quét kênh gặp lỗi'
              : status === 'queued'
                ? 'Đang chờ quét kênh TikTok...'
                : 'Đang quét danh sách video TikTok...'),
        status,
        progress,
        updatedAt: nowIso,
      },
    }
  }

  if (ev.type === 'matching.updated') {
    if (p.silent_tray === true) {
      return { job: null }
    }
    const st = String(p.status ?? '').toUpperCase()
    const isQueued = st === 'QUEUED' || st === 'PENDING'
    const isRunning = p.running === true || st === 'RUNNING' || st === 'STARTED'
    const isError = st === 'FAILED' || st === 'ERROR'
    const status: BackgroundJobStatus = isQueued
      ? 'queued'
      : isRunning
        ? 'running'
        : isError
          ? 'error'
          : 'done'
    const progress =
      typeof p.progress === 'number'
        ? Math.max(0, Math.min(100, Math.round(p.progress)))
        : status === 'done'
          ? 100
          : status === 'queued'
            ? 0
            : 40
    const customLabel =
      typeof p.label === 'string' && p.label.trim() ? p.label.trim() : 'Ghép sản phẩm tự động'
    return {
      job: {
        id: `matching_${String(p.task_id ?? p.product_id ?? 'batch')}`,
        kind: 'matching',
        label: customLabel,
        detail:
          eventMsg ||
          (status === 'running'
            ? 'Đang tìm & ghép sản phẩm Shopee...'
            : status === 'error'
              ? 'Ghép sản phẩm gặp lỗi'
              : status === 'queued'
                ? 'Đang chờ ghép sản phẩm...'
                : 'Đã cập nhật kết quả ghép sản phẩm'),
        status,
        progress,
        updatedAt: nowIso,
      },
    }
  }

  if (ev.type === 'task.progress') {
    const taskId = String(p.task_id ?? nowIso).trim()
    const rawKind = String(p.kind ?? 'system').toLowerCase()
    const kind: BackgroundJobKind = VALID_JOB_KINDS.has(rawKind)
      ? (rawKind as BackgroundJobKind)
      : 'system'
    const st = String(p.status ?? '').toUpperCase()
    const status: BackgroundJobStatus =
      st === 'DONE' || st === 'COMPLETED' || st === 'SUCCESS'
        ? 'done'
        : st === 'FAILED' || st === 'ERROR'
          ? 'error'
          : st === 'QUEUED' || st === 'PENDING'
            ? 'queued'
            : 'running'
    const progress =
      typeof p.progress === 'number'
        ? Math.max(0, Math.min(100, Math.round(p.progress)))
        : status === 'done'
          ? 100
          : status === 'queued'
            ? 0
            : 30
    const customLabel = typeof p.label === 'string' && p.label.trim() ? p.label.trim() : 'Tác vụ nền'
    return {
      job: {
        id: `task_${taskId}`,
        kind,
        label: customLabel,
        detail:
          eventMsg ||
          (status === 'done'
            ? 'Đã hoàn tất'
            : status === 'error'
              ? 'Gặp lỗi khi xử lý'
              : status === 'queued'
                ? 'Đang chờ xử lý...'
                : 'Đang xử lý...'),
        status,
        progress,
        updatedAt: nowIso,
      },
    }
  }

  return { job: null }
}
