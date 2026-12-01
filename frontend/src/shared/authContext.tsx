import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { apiRequest, refreshSession, setAccessToken, setOnSessionExpired } from '@/api/client'
import { queryClient } from '@/api/queryClient'
import { buildLocalMediaUrl, DEFAULT_LOCAL_PREVIEW_BASE } from '@/shared/localPreview'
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
  const [booting, setBooting] = useState(!skipBootstrap && !initialUser)
  const [user, setUser] = useState<AuthUser | null>(initialUser)
  const [quota, setQuota] = useState<QuotaStatus | null>(initialQuota)
  const [route, setRoute] = useState<NavRoute>(() =>
    initialRoute ?? routeFromLocation(window.location.pathname, window.location.hash)
  )
  const [backendOnline, setBackendOnline] = useState(true)
  const [desktopDevices, setDesktopDevices] = useState<DesktopDeviceInfo[]>([])
  const [toasts, setToasts] = useState<ToastItem[]>([])
  const [videoPreview, setVideoPreview] = useState<VideoPreviewRequest | null>(null)
  const [commandOpen, setCommandOpen] = useState(false)
  const [desktopModalOpen, setDesktopModalOpen] = useState(false)
  const [quotaModalOpen, setQuotaModalOpen] = useState(false)
  const [changePasswordModalOpen, setChangePasswordModalOpen] = useState(false)

  const dismissToast = useCallback((id: string) => {
    setToasts((prev) => prev.filter((t) => t.id !== id))
  }, [])

  const pushToast = useCallback(
    (kind: ToastItem['kind'], message: string) => {
      const id = `toast_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`
      setToasts((prev) => [...prev.slice(-4), { id, kind, message }])
      window.setTimeout(() => {
        setToasts((prev) => prev.filter((t) => t.id !== id))
      }, 4500)
    },
    []
  )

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
      setUser(null)
      setQuota(null)
      setDesktopDevices([])
      queryClient.clear()
    })
    return () => setOnSessionExpired(null)
  }, [])

  useEffect(() => {
    if (skipBootstrap || initialUser) return
    let active = true
    const bootstrap = async () => {
      try {
        const token = await refreshSession()
        if (!active) return
        if (!token) {
          setBooting(false)
          return
        }
        const me = await apiRequest<{ user: AuthUser; quota?: QuotaStatus }>('/auth/me')
        if (!active) return
        setUser(me.user)
        setQuota(me.quota ?? null)
        setBackendOnline(true)
      } catch {
        if (!active) return
        setUser(null)
        setQuota(null)
      } finally {
        if (active) setBooting(false)
      }
    }
    void bootstrap()
    return () => {
      active = false
    }
  }, [skipBootstrap, initialUser])

  const setSession = useCallback((nextUser: AuthUser | null, nextQuota?: QuotaStatus | null, token?: string) => {
    if (token !== undefined) {
      setAccessToken(token)
    }
    setUser(nextUser)
    if (nextQuota !== undefined) {
      setQuota(nextQuota)
    }
    setBooting(false)
  }, [])

  const logout = useCallback(async () => {
    try {
      await apiRequest('/auth/logout', { method: 'POST', skipAuthRefresh: true })
    } catch {
      // Clear local session even if server logout fails
    } finally {
      setAccessToken('')
      setUser(null)
      setQuota(null)
      setDesktopDevices([])
      queryClient.clear()
    }
  }, [])

  const activeDevice = useMemo(() => desktopDevices.find((d) => d.online) ?? null, [desktopDevices])
  const desktopOnline = activeDevice !== null
  const previewToken = activeDevice?.preview_token ?? ''
  const previewAddr = activeDevice?.preview_addr || DEFAULT_LOCAL_PREVIEW_BASE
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
