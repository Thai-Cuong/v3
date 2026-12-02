import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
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

export type BackgroundJobStatus = 'running' | 'done' | 'error'

export interface BackgroundJobItem {
  id: string
  kind: 'pipeline' | 'download' | 'mix' | 'publish' | 'crawl' | 'matching'
  label: string
  detail: string
  status: BackgroundJobStatus
  progress: number
  updatedAt: string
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

  if (ev.type === 'pipeline.progress') {
    const videoId = String(p.video_id ?? '').trim()
    const rawStage = String(p.stage ?? p.status ?? 'queued').toLowerCase()
    const stage: AutoPrepareState['stage'] =
      rawStage === 'downloading' ||
      rawStage === 'mixing' ||
      rawStage === 'done' ||
      rawStage === 'error' ||
      rawStage === 'skipped_offline'
        ? rawStage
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
              : 10
    const defaultMsg =
      stage === 'downloading'
        ? 'Đang tải video MP4...'
        : stage === 'mixing'
          ? 'Đang Mix video...'
          : stage === 'done'
            ? 'Đã chuẩn bị xong (Đã Mix)'
            : stage === 'skipped_offline'
              ? 'Mở ứng dụng máy tính để tự tải & Mix video'
              : stage === 'error'
                ? 'Tự chuẩn bị video thất bại'
                : 'Đang chờ tự chuẩn bị...'
    const message = typeof p.message === 'string' && p.message.trim() ? p.message.trim() : defaultMsg
    const status: BackgroundJobStatus =
      stage === 'done' ? 'done' : stage === 'error' ? 'error' : stage === 'skipped_offline' ? 'done' : 'running'

    return {
      job: {
        id: `pipeline_${videoId || nowIso}`,
        kind: 'pipeline',
        label: videoId ? `Tự chuẩn bị video #${videoId.slice(-6)}` : 'Tự chuẩn bị video',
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
          : 'running'
    const progress =
      typeof p.progress === 'number'
        ? Math.max(0, Math.min(100, Math.round(p.progress)))
        : status === 'done'
          ? 100
          : 40
    return {
      job: {
        id: `download_${videoId || nowIso}`,
        kind: 'download',
        label: videoId ? `Tải MP4 #${videoId.slice(-6)}` : 'Tải video MP4',
        detail:
          typeof p.message === 'string' && p.message
            ? p.message
            : status === 'done'
              ? 'Đã tải xong video MP4'
              : status === 'error'
                ? 'Tải video MP4 thất bại'
                : 'Đang tải video MP4 về máy tính...',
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
          : 'running'
    const progress =
      typeof p.progress === 'number'
        ? Math.max(0, Math.min(100, Math.round(p.progress)))
        : status === 'done'
          ? 100
          : 55
    return {
      job: {
        id: `mix_${videoId || nowIso}`,
        kind: 'mix',
        label: videoId ? `Mix video #${videoId.slice(-6)}` : 'Mix video',
        detail:
          typeof p.message === 'string' && p.message
            ? p.message
            : status === 'done'
              ? 'Đã Mix hoàn tất'
              : status === 'error'
                ? 'Mix video thất bại'
                : 'Đang xử lý Mix trên máy tính...',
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
      st === 'PUBLISHED' || st === 'DRYRUN_OK' || st === 'DONE'
        ? 'done'
        : st === 'FAILED' || st === 'ERROR'
          ? 'error'
          : 'running'
    const progress =
      typeof p.progress === 'number'
        ? Math.max(0, Math.min(100, Math.round(p.progress)))
        : status === 'done'
          ? 100
          : 50
    return {
      job: {
        id: `publish_${jobId || nowIso}`,
        kind: 'publish',
        label: jobId ? `Đăng bài #${jobId.slice(0, 8)}` : 'Đăng video Shopee',
        detail:
          typeof p.message === 'string' && p.message
            ? p.message
            : status === 'done'
              ? 'Đăng video hoàn tất'
              : status === 'error'
                ? 'Đăng bài gặp lỗi'
                : 'Đang tải lên & đăng Shopee Video...',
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
          : 'running'
    const progress =
      typeof p.progress === 'number'
        ? Math.max(0, Math.min(100, Math.round(p.progress)))
        : status === 'done'
          ? 100
          : 45
    return {
      job: {
        id: `crawl_${handle || nowIso}`,
        kind: 'crawl',
        label: handle ? `Quét kênh @${handle}` : 'Quét kênh TikTok',
        detail:
          typeof p.message === 'string' && p.message
            ? p.message
            : status === 'done'
              ? 'Quét kênh hoàn tất'
              : status === 'error'
                ? 'Quét kênh gặp lỗi'
                : 'Đang quét danh sách video TikTok...',
        status,
        progress,
        updatedAt: nowIso,
      },
    }
  }

  if (ev.type === 'matching.updated') {
    return {
      job: {
        id: `matching_${String(p.product_id ?? 'batch')}`,
        kind: 'matching',
        label: 'Ghép sản phẩm Shopee',
        detail:
          typeof p.message === 'string' && p.message
            ? p.message
            : 'Đã cập nhật kết quả ghép sản phẩm',
        status: 'done',
        progress: 100,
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

  const meQuery = useMeQuery(meEnabled)

  const user: AuthUser | null = meQuery.data?.user ?? manualUser
  const quota: QuotaStatus | null = meQuery.data?.quota ?? manualQuota
  const booting = !refreshChecked || (meEnabled && meQuery.isPending && !user)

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

  const ingestRealtimeEvent = useCallback((ev: RealtimeEvent) => {
    const { job, autoPrep } = normalizeJobFromEvent(ev)
    if (job) {
      setBackgroundJobs((prev) => {
        const idx = prev.findIndex((item) => item.id === job.id)
        if (idx >= 0) {
          const next = [...prev]
          next[idx] = job
          return next
        }
        return [job, ...prev].slice(0, 30)
      })
    }
    if (autoPrep) {
      setAutoPrepareByVideo((prev) => ({
        ...prev,
        [autoPrep.videoId]: autoPrep,
      }))
    }
  }, [])

  const clearFinishedJobs = useCallback(() => {
    setBackgroundJobs((prev) => prev.filter((item) => item.status === 'running'))
  }, [])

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

  useEffect(() => {
    setOnSessionExpired(() => {
      setManualUser(null)
      setManualQuota(null)
      setMeEnabled(false)
      clearLocalPreviewSession()
      qc.clear()
    })
    return () => setOnSessionExpired(null)
  }, [qc])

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
      setManualUser(null)
      setManualQuota(null)
      setMeEnabled(false)
      clearLocalPreviewSession()
      qc.clear()
    }
  }, [qc])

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
