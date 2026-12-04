import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { pathForRoute, routeFromLocation, type RouteQueryParams } from '@/shared/router'
import type { NavRoute, ToastItem, VideoPreviewRequest } from '@/shared/types'
import { useOptionalCustomerAuth } from './CustomerAuthProvider'

export const PRIVACY_MODE_STORAGE_KEY = 'svs_privacy_mode'

function readInitialPrivacyMode(): boolean {
  if (typeof window === 'undefined') return false
  try {
    return window.localStorage.getItem(PRIVACY_MODE_STORAGE_KEY) === '1'
  } catch {
    return false
  }
}

export interface ShellUIContextValue {
  route: NavRoute
  navigate: (next: NavRoute, query?: RouteQueryParams) => void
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
}

const ShellUIContext = createContext<ShellUIContextValue | null>(null)

export interface ShellUIProviderProps {
  children: React.ReactNode
  initialRoute?: NavRoute
}

export function ShellUIProvider({ children, initialRoute }: ShellUIProviderProps) {
  const auth = useOptionalCustomerAuth()
  const registerSessionResetListener = auth?.registerSessionResetListener

  const [route, setRoute] = useState<NavRoute>(() =>
    initialRoute ?? routeFromLocation(window.location.pathname, window.location.hash)
  )
  const [toasts, setToasts] = useState<ToastItem[]>([])
  const [videoPreview, setVideoPreview] = useState<VideoPreviewRequest | null>(null)
  const [commandOpen, setCommandOpen] = useState(false)
  const [desktopModalOpen, setDesktopModalOpen] = useState(false)
  const [quotaModalOpen, setQuotaModalOpen] = useState(false)
  const [changePasswordModalOpen, setChangePasswordModalOpen] = useState(false)
  const [privacyMode, setPrivacyModeState] = useState<boolean>(readInitialPrivacyMode)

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

  useEffect(() => {
    const onGlobalKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === 'h') {
        e.preventDefault()
        togglePrivacyMode()
      }
    }
    window.addEventListener('keydown', onGlobalKey)
    return () => window.removeEventListener('keydown', onGlobalKey)
  }, [togglePrivacyMode])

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

  const openVideoPreview = useCallback((req: VideoPreviewRequest) => setVideoPreview(req), [])
  const closeVideoPreview = useCallback(() => setVideoPreview(null), [])
  const openDesktopModal = useCallback(() => setDesktopModalOpen(true), [])
  const closeDesktopModal = useCallback(() => setDesktopModalOpen(false), [])
  const openQuotaModal = useCallback(() => setQuotaModalOpen(true), [])
  const closeQuotaModal = useCallback(() => setQuotaModalOpen(false), [])
  const openChangePasswordModal = useCallback(() => setChangePasswordModalOpen(true), [])
  const closeChangePasswordModal = useCallback(() => setChangePasswordModalOpen(false), [])

  useEffect(() => {
    if (!registerSessionResetListener) return
    return registerSessionResetListener(() => {
      setVideoPreview(null)
      setToasts([])
      setCommandOpen(false)
      setDesktopModalOpen(false)
      setQuotaModalOpen(false)
      setChangePasswordModalOpen(false)
    })
  }, [registerSessionResetListener])

  const value = useMemo<ShellUIContextValue>(
    () => ({
      route,
      navigate,
      toasts,
      pushToast,
      dismissToast,
      videoPreview,
      openVideoPreview,
      closeVideoPreview,
      commandOpen,
      setCommandOpen,
      desktopModalOpen,
      openDesktopModal,
      closeDesktopModal,
      quotaModalOpen,
      openQuotaModal,
      closeQuotaModal,
      changePasswordModalOpen,
      openChangePasswordModal,
      closeChangePasswordModal,
      privacyMode,
      setPrivacyMode,
      togglePrivacyMode,
    }),
    [
      route,
      navigate,
      toasts,
      pushToast,
      dismissToast,
      videoPreview,
      openVideoPreview,
      closeVideoPreview,
      commandOpen,
      desktopModalOpen,
      openDesktopModal,
      closeDesktopModal,
      quotaModalOpen,
      openQuotaModal,
      closeQuotaModal,
      changePasswordModalOpen,
      openChangePasswordModal,
      closeChangePasswordModal,
      privacyMode,
      setPrivacyMode,
      togglePrivacyMode,
    ]
  )

  return <ShellUIContext.Provider value={value}>{children}</ShellUIContext.Provider>
}

export function useShellUI(): ShellUIContextValue {
  const ctx = useContext(ShellUIContext)
  if (!ctx) {
    throw new Error('useShellUI phải được sử dụng bên trong ShellUIProvider')
  }
  return ctx
}
