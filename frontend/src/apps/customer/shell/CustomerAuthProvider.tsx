import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import {
  apiRequest,
  bootstrapRefreshSession,
  clearBootstrapRefreshCooldown,
  getAccessToken,
  setAccessToken,
  setOnSessionExpired,
} from '@/shared/api/httpClient'
import { AUTH_ME_QUERY_KEY, useMeQuery, type MeResponse } from '@/api/queries/auth'
import { useDesktopDevices } from '@/api/queries/desktop'
import {
  buildLocalMediaUrl,
  clearLocalPreviewSession,
  DEFAULT_LOCAL_PREVIEW_BASE,
  syncLocalPreviewSession,
} from '@/shared/localPreview'
import type { AuthUser, DesktopDeviceInfo, QuotaStatus } from '@/shared/types'

export interface CustomerAuthContextValue {
  booting: boolean
  user: AuthUser | null
  quota: QuotaStatus | null
  backendOnline: boolean
  desktopOnline: boolean
  desktopOnlineCount: number
  maxDesktopDevices: number
  desktopDevices: DesktopDeviceInfo[]
  previewToken: string
  previewAddr: string
  localMediaUrl: (assetId: string) => string
  setSession: (user: AuthUser | null, quota?: QuotaStatus | null, token?: string) => void
  logout: () => Promise<void>
  registerSessionResetListener: (listener: () => void) => () => void
}

const CustomerAuthContext = createContext<CustomerAuthContextValue | null>(null)

export interface CustomerAuthProviderProps {
  children: React.ReactNode
  initialUser?: AuthUser | null
  initialQuota?: QuotaStatus | null
  skipBootstrap?: boolean
}

export function CustomerAuthProvider({
  children,
  initialUser = null,
  initialQuota = null,
  skipBootstrap = false,
}: CustomerAuthProviderProps) {
  const qc = useQueryClient()
  const [refreshChecked, setRefreshChecked] = useState(skipBootstrap || Boolean(initialUser))
  const [meEnabled, setMeEnabled] = useState(false)
  const [manualUser, setManualUser] = useState<AuthUser | null>(initialUser)
  const [manualQuota, setManualQuota] = useState<QuotaStatus | null>(initialQuota)
  const [backendOnline, setBackendOnline] = useState(true)
  const resetListenersRef = useRef<Set<() => void>>(new Set())

  const registerSessionResetListener = useCallback((listener: () => void) => {
    resetListenersRef.current.add(listener)
    return () => {
      resetListenersRef.current.delete(listener)
    }
  }, [])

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

  const resetAuthSessionState = useCallback(() => {
    setManualUser(null)
    setManualQuota(null)
    setMeEnabled(false)
    clearLocalPreviewSession()
    qc.clear()
    for (const listener of resetListenersRef.current) {
      try {
        listener()
      } catch {
        // ignore listener errors during session reset
      }
    }
  }, [qc])

  useEffect(() => {
    setOnSessionExpired(() => {
      resetAuthSessionState()
    })
    return () => setOnSessionExpired(null)
  }, [resetAuthSessionState])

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
      resetAuthSessionState()
    }
  }, [resetAuthSessionState])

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
      syncLocalPreviewSession(
        activeDevice.preview_addr || DEFAULT_LOCAL_PREVIEW_BASE,
        activeDevice.preview_token || ''
      )
    } else {
      clearLocalPreviewSession()
    }
  }, [activeDevice])

  const localMediaUrl = useCallback(
    (assetId: string) => buildLocalMediaUrl(assetId, previewToken, previewAddr),
    [previewToken, previewAddr]
  )

  const value = useMemo<CustomerAuthContextValue>(
    () => ({
      booting,
      user,
      quota,
      backendOnline,
      desktopOnline,
      desktopOnlineCount,
      maxDesktopDevices,
      desktopDevices,
      previewToken,
      previewAddr,
      localMediaUrl,
      setSession,
      logout,
      registerSessionResetListener,
    }),
    [
      booting,
      user,
      quota,
      backendOnline,
      desktopOnline,
      desktopOnlineCount,
      maxDesktopDevices,
      desktopDevices,
      previewToken,
      previewAddr,
      localMediaUrl,
      setSession,
      logout,
      registerSessionResetListener,
    ]
  )

  return <CustomerAuthContext.Provider value={value}>{children}</CustomerAuthContext.Provider>
}

export function useCustomerAuth(): CustomerAuthContextValue {
  const ctx = useContext(CustomerAuthContext)
  if (!ctx) {
    throw new Error('useCustomerAuth phải được sử dụng bên trong CustomerAuthProvider')
  }
  return ctx
}

export function useOptionalCustomerAuth(): CustomerAuthContextValue | null {
  return useContext(CustomerAuthContext)
}
