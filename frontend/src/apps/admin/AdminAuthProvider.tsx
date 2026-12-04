import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import {
  adminApiRequest,
  bootstrapAdminRefreshSession,
  setAdminAccessToken,
  setOnAdminSessionExpired,
} from './api/adminHttpClient'
import type { AdminMeResponse, AdminProfile, AdminTokenResponse } from './api/adminQueries'

export type AdminRoute =
  | 'users'
  | 'shopee-accounts'
  | 'usage'
  | 'plans'
  | 'uids'
  | 'audit-logs'

export const ADMIN_ROUTE_PATHS: Record<AdminRoute, string> = {
  users: '/admin/users',
  'shopee-accounts': '/admin/shopee-accounts',
  usage: '/admin/usage',
  plans: '/admin/plans',
  uids: '/admin/uids',
  'audit-logs': '/admin/audit-logs',
}

export function adminRouteFromPath(pathname: string): AdminRoute {
  const clean = pathname.replace(/^\/+|\/+$/g, '')
  if (clean === 'admin/shopee-accounts') return 'shopee-accounts'
  if (clean === 'admin/usage') return 'usage'
  if (clean === 'admin/plans') return 'plans'
  if (clean === 'admin/uids') return 'uids'
  if (clean === 'admin/audit-logs') return 'audit-logs'
  return 'users'
}

export interface AdminToast {
  id: string
  kind: 'success' | 'error' | 'info'
  message: string
}

interface AdminAuthContextValue {
  admin: AdminProfile | null
  booting: boolean
  isSuperAdmin: boolean
  route: AdminRoute
  loginNotice: string
  clearLoginNotice: () => void
  navigate: (next: AdminRoute) => void
  login: (email: string, password: string) => Promise<void>
  logout: () => Promise<void>
  changePassword: (currentPassword: string, newPassword: string) => Promise<void>
  toasts: AdminToast[]
  toast: (kind: AdminToast['kind'], message: string) => void
  dismissToast: (id: string) => void
}

const AdminAuthContext = createContext<AdminAuthContextValue | null>(null)

export interface AdminAuthProviderProps {
  children: React.ReactNode
  initialAdmin?: AdminProfile | null
  initialRoute?: AdminRoute
  skipBootstrap?: boolean
}

export function AdminAuthProvider({
  children,
  initialAdmin = null,
  initialRoute,
  skipBootstrap = false,
}: AdminAuthProviderProps) {
  const qc = useQueryClient()
  const [admin, setAdmin] = useState<AdminProfile | null>(initialAdmin)
  const [booting, setBooting] = useState(!skipBootstrap)
  const [route, setRoute] = useState<AdminRoute>(
    () => initialRoute ?? adminRouteFromPath(window.location.pathname)
  )
  const [loginNotice, setLoginNotice] = useState('')
  const [toasts, setToasts] = useState<AdminToast[]>([])

  const clearLoginNotice = useCallback(() => setLoginNotice(''), [])

  const toast = useCallback((kind: AdminToast['kind'], message: string) => {
    const id = `adm_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`
    setToasts((prev) => [...prev, { id, kind, message }])
    window.setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id))
    }, 4000)
  }, [])

  const dismissToast = useCallback((id: string) => {
    setToasts((prev) => prev.filter((t) => t.id !== id))
  }, [])

  const navigate = useCallback((next: AdminRoute) => {
    const nextPath = ADMIN_ROUTE_PATHS[next] || '/admin/users'
    setRoute(next)
    if (window.location.pathname !== nextPath) {
      window.history.pushState({ adminRoute: next }, '', nextPath)
    }
  }, [])

  useEffect(() => {
    const onPop = () => {
      if (window.location.pathname.startsWith('/admin')) {
        setRoute(adminRouteFromPath(window.location.pathname))
      }
    }
    window.addEventListener('popstate', onPop)
    return () => window.removeEventListener('popstate', onPop)
  }, [])

  useEffect(() => {
    setOnAdminSessionExpired(() => {
      setAdmin(null)
      qc.clear()
      if (window.location.pathname !== '/admin/login') {
        window.history.replaceState(null, '', '/admin/login')
      }
    })
    return () => setOnAdminSessionExpired(null)
  }, [qc])

  useEffect(() => {
    if (skipBootstrap) return
    let active = true
    ;(async () => {
      try {
        const token = await bootstrapAdminRefreshSession()
        if (!active) return
        if (!token) {
          setAdmin(null)
          if (window.location.pathname !== '/admin/login') {
            window.history.replaceState(null, '', '/admin/login')
          }
          return
        }
        const me = await adminApiRequest<AdminMeResponse>('/auth/me')
        if (!active) return
        setAdmin(me.admin)
        const cleanPath = window.location.pathname.replace(/\/+$/, '').toLowerCase()
        if (cleanPath === '/admin' || cleanPath === '/admin/login') {
          window.history.replaceState(null, '', '/admin/users')
          setRoute('users')
        } else {
          setRoute(adminRouteFromPath(window.location.pathname))
        }
      } catch {
        if (!active) return
        setAdmin(null)
        if (window.location.pathname !== '/admin/login') {
          window.history.replaceState(null, '', '/admin/login')
        }
      } finally {
        if (active) setBooting(false)
      }
    })()
    return () => {
      active = false
    }
  }, [skipBootstrap])

  const login = useCallback(
    async (email: string, password: string) => {
      const res = await adminApiRequest<AdminTokenResponse>('/auth/login', {
        method: 'POST',
        body: { email, password },
        skipAuthRefresh: true,
      })
      setAdminAccessToken(res.access_token)
      setAdmin(res.admin)
      setLoginNotice('')
      const cleanPath = window.location.pathname.replace(/\/+$/, '').toLowerCase()
      if (cleanPath === '/admin' || cleanPath === '/admin/login') {
        window.history.replaceState(null, '', '/admin/users')
        setRoute('users')
      }
    },
    []
  )

  const logout = useCallback(async () => {
    try {
      await adminApiRequest('/auth/logout', { method: 'POST', skipAuthRefresh: true })
    } catch {
      // ignore logout transport failures
    }
    setAdminAccessToken('')
    setAdmin(null)
    qc.clear()
    window.history.replaceState(null, '', '/admin/login')
  }, [qc])

  const changePassword = useCallback(
    async (currentPassword: string, newPassword: string) => {
      await adminApiRequest('/auth/change-password', {
        method: 'POST',
        body: { current_password: currentPassword, new_password: newPassword },
        skipAuthRefresh: true,
      })
      setAdminAccessToken('')
      setAdmin(null)
      setLoginNotice('Đổi mật khẩu quản trị thành công. Vui lòng đăng nhập lại bằng mật khẩu mới.')
      qc.clear()
      window.history.replaceState(null, '', '/admin/login')
    },
    [qc]
  )

  const value = useMemo<AdminAuthContextValue>(
    () => ({
      admin,
      booting,
      isSuperAdmin: admin?.role === 'super_admin',
      route,
      loginNotice,
      clearLoginNotice,
      navigate,
      login,
      logout,
      changePassword,
      toasts,
      toast,
      dismissToast,
    }),
    [
      admin,
      booting,
      route,
      loginNotice,
      clearLoginNotice,
      navigate,
      login,
      logout,
      changePassword,
      toasts,
      toast,
      dismissToast,
    ]
  )

  return <AdminAuthContext.Provider value={value}>{children}</AdminAuthContext.Provider>
}

export function useAdminAuth(): AdminAuthContextValue {
  const ctx = useContext(AdminAuthContext)
  if (!ctx) throw new Error('useAdminAuth must be used inside AdminAuthProvider')
  return ctx
}
