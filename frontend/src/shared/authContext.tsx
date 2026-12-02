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
import { useRealtime } from '@/shared/realtime'
import { pathForRoute, routeFromLocation, type RouteQueryParams } from '@/shared/router'
import type {
  AuthUser,
  DesktopDeviceInfo,
  NavRoute,
  QuotaStatus,
  ToastItem,
  VideoPreviewRequest,
} from '@/shared/types'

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

  useRealtime(Boolean(user) && Boolean(getAccessToken()))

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
