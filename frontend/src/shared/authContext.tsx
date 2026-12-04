import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import {
  apiRequest,
  bootstrapRefreshSession,
  clearBootstrapRefreshCooldown,
  getAccessToken,
  setAccessToken,
  setOnSessionExpired,
} from '@/api/client'
import { AUTH_ME_QUERY_KEY, useMeQuery, type MeResponse } from '@/api/queries/auth'
import { useDesktopDevices } from '@/api/queries/desktop'
import {
  buildLocalMediaUrl,
  clearLocalPreviewSession,
  DEFAULT_LOCAL_PREVIEW_BASE,
  syncLocalPreviewSession,
} from '@/shared/localPreview'
import { useRealtime, type RealtimeEvent } from '@/shared/realtime'
import { pathForRoute, routeFromLocation, type RouteQueryParams } from '@/shared/router'
import type {
  AuthUser,
  DesktopDeviceInfo,
  NavRoute,
  QuotaStatus,
  ToastItem,
  VideoPreviewRequest,
} from '@/shared/types'

export const PRIVACY_MODE_STORAGE_KEY = 'svs_privacy_mode'
const MAX_FINISHED_JOBS = 50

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

function resolveItemMs(item: { updatedMs?: number; updatedAt?: string }): number {
  if (typeof item.updatedMs === 'number' && Number.isFinite(item.updatedMs) && item.updatedMs > 0) {
    return item.updatedMs
  }
  if (item.updatedAt) {
    const parsed = Date.parse(item.updatedAt)
    if (Number.isFinite(parsed) && parsed > 0) return parsed
  }
  return Date.now()
}

function capAndOrderJobs(items: BackgroundJobItem[]): BackgroundJobItem[] {
  const active = items.filter((item) => item.status === 'queued' || item.status === 'running')
  const finished = items
    .filter((item) => item.status === 'done' || item.status === 'error')
    .sort((a, b) => resolveItemMs(b) - resolveItemMs(a))
    .slice(0, MAX_FINISHED_JOBS)
  return [...active, ...finished]
}

function mergeBackgroundJob(prev: BackgroundJobItem[], job: BackgroundJobItem): BackgroundJobItem[] {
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

export interface AutoPrepareState {
  videoId: string
  stage: 'queued' | 'downloading' | 'mixing' | 'done' | 'error' | 'skipped_offline'
  progress: number
  message: string
  updatedAt: string
}

function readInitialPrivacyMode(): boolean {
  if (typeof window === 'undefined') return false
  try {
    return window.localStorage.getItem(PRIVACY_MODE_STORAGE_KEY) === '1'
  } catch {
    return false
  }
}

function normalizeJobFromEvent(ev: RealtimeEvent): {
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
    const customLabel = typeof p.label === 'string' && p.label.trim() ? p.label.trim() : 'Ghép sản phẩm tự động'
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

export interface AuthContextValue {
  booting: boolean
  user: AuthUser | null
  quota: QuotaStatus | null
  route: NavRoute
  navigate: (next: NavRoute, query?: RouteQueryParams) => void
  backendOnline: boolean
  desktopOnline: boolean
  desktopOnlineCount: number
  maxDesktopDevices: number
  desktopDevices: DesktopDeviceInfo[]
  previewToken: string
  previewAddr: string
  localMediaUrl: (assetId: string) => string
  toasts: ToastItem[]
  pushToast: (kind: ToastItem['kind'], message: string) => void
  dismissToast: (id: string) => void
  videoPreview: VideoPreviewRequest | null
  openVideoPreview: (req: VideoPreviewRequest) => void
  closeVideoPreview: () => void
  commandOpen: boolean
  setCommandOpen: React.Dispatch<React.SetStateAction<boolean>>
  desktopModalOpen: boolean
  openDesktopModal: () => void
  closeDesktopModal: () => void
  quotaModalOpen: boolean
  openQuotaModal: () => void
  closeQuotaModal: () => void
  changePasswordModalOpen: boolean
  openChangePasswordModal: () => void
  closeChangePasswordModal: () => void
  privacyMode: boolean
  setPrivacyMode: (next: boolean) => void
  togglePrivacyMode: () => void
  backgroundJobs: BackgroundJobItem[]
  autoPrepareByVideo: Record<string, AutoPrepareState>
  syncServerTasks: (items: BackgroundJobItem[], fetchedAtMs: number) => void
  clearFinishedJobs: () => void
  ingestRealtimeEvent: (ev: RealtimeEvent) => void
  setSession: (user: AuthUser | null, quota?: QuotaStatus | null, token?: string) => void
  logout: () => Promise<void>
}

const AuthContext = createContext<AuthContextValue | null>(null)

export interface AuthProviderProps {
  children: React.ReactNode
  initialUser?: AuthUser | null
  initialQuota?: QuotaStatus | null
  initialRoute?: NavRoute
  skipBootstrap?: boolean
}

export function AuthProvider({
  children,
  initialUser = null,
  initialQuota = null,
  initialRoute,
  skipBootstrap = false,
}: AuthProviderProps) {
  const qc = useQueryClient()
  const [refreshChecked, setRefreshChecked] = useState(skipBootstrap || Boolean(initialUser))
  const [meEnabled, setMeEnabled] = useState(false)
  const [manualUser, setManualUser] = useState<AuthUser | null>(initialUser)
  const [manualQuota, setManualQuota] = useState<QuotaStatus | null>(initialQuota)
  const [route, setRoute] = useState<NavRoute>(() =>
    initialRoute ?? routeFromLocation(window.location.pathname, window.location.hash)
  )
  const [backendOnline, setBackendOnline] = useState(true)
  const [toasts, setToasts] = useState<ToastItem[]>([])
  const [videoPreview, setVideoPreview] = useState<VideoPreviewRequest | null>(null)
  const [commandOpen, setCommandOpen] = useState(false)
  const [desktopModalOpen, setDesktopModalOpen] = useState(false)
  const [quotaModalOpen, setQuotaModalOpen] = useState(false)
  const [changePasswordModalOpen, setChangePasswordModalOpen] = useState(false)
  const [privacyMode, setPrivacyModeState] = useState<boolean>(readInitialPrivacyMode)
  const [backgroundJobs, setBackgroundJobs] = useState<BackgroundJobItem[]>([])
  const [autoPrepareByVideo, setAutoPrepareByVideo] = useState<Record<string, AutoPrepareState>>({})
  const clearedAtMsRef = useRef<number>(0)

  const meQuery = useMeQuery(meEnabled)

  const user: AuthUser | null = meQuery.data?.user ?? manualUser
  const quota: QuotaStatus | null = meQuery.data?.quota ?? manualQuota
  const booting = !refreshChecked || (meEnabled && meQuery.isPending && !user)

  const prevUserIdRef = useRef<string | null>(user?.id ?? null)
  useEffect(() => {
    const uid = user?.id ?? null
    if (prevUserIdRef.current !== uid) {
      prevUserIdRef.current = uid
      clearedAtMsRef.current = 0
      setBackgroundJobs([])
      setAutoPrepareByVideo({})
    }
  }, [user?.id])

  const desktopDevicesQuery = useDesktopDevices(false)
  const desktopDevices: DesktopDeviceInfo[] = useMemo(
    () => (user ? desktopDevicesQuery.data?.items ?? [] : []),
    [user, desktopDevicesQuery.data?.items]
  )
  const maxDesktopDevices = desktopDevicesQuery.data?.max_desktop_devices ?? 1

  const setPrivacyMode = useCallback((next: boolean) => {
    setPrivacyModeState(next)
    try {
      window.localStorage.setItem(PRIVACY_MODE_STORAGE_KEY, next ? '1' : '0')
    } catch {
      // ignore storage quota errors
    }
  }, [])

  const togglePrivacyMode = useCallback(() => {
    setPrivacyModeState((prev) => {
      const next = !prev
      try {
        window.localStorage.setItem(PRIVACY_MODE_STORAGE_KEY, next ? '1' : '0')
      } catch {
        // ignore storage quota errors
      }
      return next
    })
  }, [])

  const syncServerTasks = useCallback((serverItems: BackgroundJobItem[], fetchedAtMs: number) => {
    setBackgroundJobs((prev) => {
      const localById = new Map(prev.map((item) => [item.id, item]))
      const merged = new Map<string, BackgroundJobItem>()
      const clearedAt = clearedAtMsRef.current

      for (const srv of serverItems) {
        const srvMs = resolveItemMs(srv)
        const isFinished = srv.status === 'done' || srv.status === 'error'
        // Never resurrect finished items cleared after this HTTP request started
        if (isFinished && clearedAt > 0 && srvMs <= clearedAt) {
          continue
        }
        const local = localById.get(srv.id)
        if (local && resolveItemMs(local) > srvMs) {
          merged.set(srv.id, local)
        } else {
          merged.set(srv.id, { ...srv, updatedMs: srvMs })
        }
      }

      // Preserve live WS updates emitted during/after this fetch (or synthetic events not yet in /tasks)
      for (const local of prev) {
        if (merged.has(local.id)) continue
        const localMs = resolveItemMs(local)
        const isFinished = local.status === 'done' || local.status === 'error'
        if (isFinished && clearedAt > 0 && localMs <= clearedAt) continue
        if (localMs >= fetchedAtMs - 1500) {
          merged.set(local.id, local)
        }
      }

      return capAndOrderJobs(Array.from(merged.values()))
    })
  }, [])

  const ingestRealtimeEvent = useCallback((ev: RealtimeEvent) => {
    if (ev.type === 'task.cleared') {
      const p = (ev.payload || {}) as Record<string, unknown>
      const clearedMs =
        typeof p.cleared_at_ms === 'number' && Number.isFinite(p.cleared_at_ms)
          ? p.cleared_at_ms
          : Date.now()
      clearedAtMsRef.current = Math.max(clearedAtMsRef.current, clearedMs)
      setBackgroundJobs((prev) =>
        prev.filter(
          (item) =>
            item.status === 'queued' ||
            item.status === 'running' ||
            resolveItemMs(item) > clearedMs
        )
      )
      return
    }
    const { job, autoPrep } = normalizeJobFromEvent(ev)
    if (job) {
      setBackgroundJobs((prev) => mergeBackgroundJob(prev, job))
    }
    if (autoPrep) {
      setAutoPrepareByVideo((prev) => ({
        ...prev,
        [autoPrep.videoId]: autoPrep,
      }))
    }
  }, [])

  const clearFinishedJobs = useCallback(() => {
    const nowMs = Date.now()
    clearedAtMsRef.current = Math.max(clearedAtMsRef.current, nowMs)
    setBackgroundJobs((prev) => prev.filter((item) => item.status === 'queued' || item.status === 'running'))
    qc.setQueryData(['tasks'], (prev: unknown) => {
      if (!prev || typeof prev !== 'object') return prev
      const obj = prev as { items?: BackgroundJobItem[] }
      if (!Array.isArray(obj.items)) return prev
      const kept = obj.items.filter((i) => i.status === 'queued' || i.status === 'running')
      return {
        ...obj,
        items: kept,
        queued_count: kept.filter((i) => i.status === 'queued').length,
        running_count: kept.filter((i) => i.status === 'running').length,
        finished_count: 0,
        error_count: 0,
      }
    })
    void apiRequest('/tasks/finished', { method: 'DELETE' }).catch(() => undefined)
  }, [qc])

  useRealtime(Boolean(user) && Boolean(getAccessToken()), ingestRealtimeEvent)

  useEffect(() => {
    const onGlobalKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === 'h') {
        e.preventDefault()
        togglePrivacyMode()
      }
    }
    const onCustomRealtime = (e: Event) => {
      const custom = e as CustomEvent<RealtimeEvent>
      if (custom.detail && typeof custom.detail.type === 'string') {
        ingestRealtimeEvent(custom.detail)
      }
    }
    window.addEventListener('keydown', onGlobalKey)
    window.addEventListener('svs:realtime-event', onCustomRealtime)
    return () => {
      window.removeEventListener('keydown', onGlobalKey)
      window.removeEventListener('svs:realtime-event', onCustomRealtime)
    }
  }, [togglePrivacyMode, ingestRealtimeEvent])

  const dismissToast = useCallback((id: string) => {
    setToasts((prev) => prev.filter((t) => t.id !== id))
  }, [])

  const pushToast = useCallback((kind: ToastItem['kind'], message: string) => {
    const id = `toast_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`
    setToasts((prev) => [...prev.slice(-4), { id, kind, message }])
    window.setTimeout(() => {
      if (typeof window === 'undefined') return
      setToasts((prev) => prev.filter((t) => t.id !== id))
    }, 4500)
  }, [])

  const navigate = useCallback((next: NavRoute, query?: RouteQueryParams) => {
    setRoute(next)
    const nextPath = pathForRoute(next, query)
    if (window.location.pathname + window.location.search !== nextPath) {
      window.history.pushState({ route: next }, '', nextPath)
    }
  }, [])

  useEffect(() => {
    const onPopState = () => {
      setRoute(routeFromLocation(window.location.pathname, window.location.hash))
    }
    window.addEventListener('popstate', onPopState)
    return () => window.removeEventListener('popstate', onPopState)
  }, [])

  const resetClientSessionState = useCallback(() => {
    clearedAtMsRef.current = 0
    setManualUser(null)
    setManualQuota(null)
    setMeEnabled(false)
    setBackgroundJobs([])
    setAutoPrepareByVideo({})
    setVideoPreview(null)
    setToasts([])
    setCommandOpen(false)
    setDesktopModalOpen(false)
    setQuotaModalOpen(false)
    setChangePasswordModalOpen(false)
    clearLocalPreviewSession()
    qc.clear()
  }, [qc])

  useEffect(() => {
    setOnSessionExpired(() => {
      resetClientSessionState()
    })
    return () => setOnSessionExpired(null)
  }, [resetClientSessionState])

  useEffect(() => {
    if (skipBootstrap || initialUser) return
    let active = true
    const bootstrap = async () => {
      try {
        const existing = getAccessToken()
        const token = existing || (await bootstrapRefreshSession())
        if (!active) return
        if (token) {
          setMeEnabled(true)
          setBackendOnline(true)
        }
      } catch {
        if (!active) return
        setManualUser(null)
        setManualQuota(null)
      } finally {
        if (active) setRefreshChecked(true)
      }
    }
    void bootstrap()
    return () => {
      active = false
    }
  }, [skipBootstrap, initialUser])

  const setSession = useCallback(
    (nextUser: AuthUser | null, nextQuota?: QuotaStatus | null, token?: string) => {
      clearBootstrapRefreshCooldown()
      if (token !== undefined) {
        setAccessToken(token)
      }
      setManualUser(nextUser)
      if (nextQuota !== undefined) {
        setManualQuota(nextQuota)
      }
      if (nextUser && nextQuota) {
        qc.setQueryData<MeResponse>(AUTH_ME_QUERY_KEY, {
          user: nextUser as MeResponse['user'],
          quota: nextQuota as MeResponse['quota'],
        })
        setMeEnabled(true)
      } else if (!nextUser) {
        setMeEnabled(false)
        qc.removeQueries({ queryKey: AUTH_ME_QUERY_KEY })
      }
      setRefreshChecked(true)
    },
    [qc]
  )

  const logout = useCallback(async () => {
    try {
      await apiRequest('/auth/logout', { method: 'POST', skipAuthRefresh: true })
    } catch {
      // Clear local session even if server logout fails
    } finally {
      setAccessToken('')
      clearBootstrapRefreshCooldown()
      resetClientSessionState()
    }
  }, [resetClientSessionState])

  const activeDevice = useMemo(() => desktopDevices.find((d) => d.online) ?? null, [desktopDevices])
  const desktopOnlineCount = useMemo(
    () => desktopDevices.filter((d) => d.online).length,
    [desktopDevices]
  )
  const desktopOnline = activeDevice !== null
  const previewToken = activeDevice?.preview_token ?? ''
  const previewAddr = activeDevice?.preview_addr || DEFAULT_LOCAL_PREVIEW_BASE

  useEffect(() => {
    if (activeDevice) {
      syncLocalPreviewSession(activeDevice.preview_addr || DEFAULT_LOCAL_PREVIEW_BASE, activeDevice.preview_token || '')
    } else {
      clearLocalPreviewSession()
    }
  }, [activeDevice])

  const localMediaUrl = useCallback(
    (assetId: string) => buildLocalMediaUrl(assetId, previewToken, previewAddr),
    [previewToken, previewAddr]
  )

  const value = useMemo<AuthContextValue>(
    () => ({
      booting,
      user,
      quota,
      route,
      navigate,
      backendOnline,
      desktopOnline,
      desktopOnlineCount,
      maxDesktopDevices,
      desktopDevices,
      previewToken,
      previewAddr,
      localMediaUrl,
      toasts,
      pushToast,
      dismissToast,
      videoPreview,
      openVideoPreview: (req) => setVideoPreview(req),
      closeVideoPreview: () => setVideoPreview(null),
      commandOpen,
      setCommandOpen,
      desktopModalOpen,
      openDesktopModal: () => setDesktopModalOpen(true),
      closeDesktopModal: () => setDesktopModalOpen(false),
      quotaModalOpen,
      openQuotaModal: () => setQuotaModalOpen(true),
      closeQuotaModal: () => setQuotaModalOpen(false),
      changePasswordModalOpen,
      openChangePasswordModal: () => setChangePasswordModalOpen(true),
      closeChangePasswordModal: () => setChangePasswordModalOpen(false),
      privacyMode,
      setPrivacyMode,
      togglePrivacyMode,
      backgroundJobs,
      autoPrepareByVideo,
      syncServerTasks,
      clearFinishedJobs,
      ingestRealtimeEvent,
      setSession,
      logout,
    }),
    [
      booting,
      user,
      quota,
      route,
      navigate,
      backendOnline,
      desktopOnline,
      desktopOnlineCount,
      maxDesktopDevices,
      desktopDevices,
      previewToken,
      previewAddr,
      localMediaUrl,
      toasts,
      pushToast,
      dismissToast,
      videoPreview,
      commandOpen,
      desktopModalOpen,
      quotaModalOpen,
      changePasswordModalOpen,
      privacyMode,
      setPrivacyMode,
      togglePrivacyMode,
      backgroundJobs,
      autoPrepareByVideo,
      syncServerTasks,
      clearFinishedJobs,
      ingestRealtimeEvent,
      setSession,
      logout,
    ]
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext)
  if (!ctx) {
    throw new Error('useAuth phải được sử dụng bên trong AuthProvider')
  }
  return ctx
}

export const useStudio = useAuth
