import React, { useMemo } from 'react'
import type { AuthUser, NavRoute, QuotaStatus } from '@/shared/types'
import {
  CustomerAuthProvider,
  useCustomerAuth,
  type CustomerAuthContextValue,
} from './CustomerAuthProvider'
import {
  JobTrayProvider,
  useJobTray,
  type AutoPrepareState,
  type BackgroundJobItem,
  type BackgroundJobKind,
  type BackgroundJobStatus,
  type JobTrayContextValue,
} from './JobTrayProvider'
import {
  PRIVACY_MODE_STORAGE_KEY,
  ShellUIProvider,
  useShellUI,
  type ShellUIContextValue,
} from './ShellUIProvider'

export {
  CustomerAuthProvider,
  JobTrayProvider,
  PRIVACY_MODE_STORAGE_KEY,
  ShellUIProvider,
  useCustomerAuth,
  useJobTray,
  useShellUI,
}
export type {
  AutoPrepareState,
  BackgroundJobItem,
  BackgroundJobKind,
  BackgroundJobStatus,
  CustomerAuthContextValue,
  JobTrayContextValue,
  ShellUIContextValue,
}

export interface CustomerProvidersProps {
  children: React.ReactNode
  initialUser?: AuthUser | null
  initialQuota?: QuotaStatus | null
  initialRoute?: NavRoute
  skipBootstrap?: boolean
}

export type AuthProviderProps = CustomerProvidersProps

export function CustomerProviders({
  children,
  initialUser = null,
  initialQuota = null,
  initialRoute,
  skipBootstrap = false,
}: CustomerProvidersProps) {
  return (
    <CustomerAuthProvider
      initialUser={initialUser}
      initialQuota={initialQuota}
      skipBootstrap={skipBootstrap}
    >
      <ShellUIProvider initialRoute={initialRoute}>
        <JobTrayProvider>{children}</JobTrayProvider>
      </ShellUIProvider>
    </CustomerAuthProvider>
  )
}

export const AuthProvider = CustomerProviders

export type AuthContextValue = Omit<CustomerAuthContextValue, 'registerSessionResetListener'> &
  ShellUIContextValue &
  JobTrayContextValue

export function useAuth(): AuthContextValue {
  const auth = useCustomerAuth()
  const ui = useShellUI()
  const tray = useJobTray()
  return useMemo(
    () => ({
      booting: auth.booting,
      user: auth.user,
      quota: auth.quota,
      backendOnline: auth.backendOnline,
      desktopOnline: auth.desktopOnline,
      desktopOnlineCount: auth.desktopOnlineCount,
      maxDesktopDevices: auth.maxDesktopDevices,
      desktopDevices: auth.desktopDevices,
      previewToken: auth.previewToken,
      previewAddr: auth.previewAddr,
      localMediaUrl: auth.localMediaUrl,
      setSession: auth.setSession,
      logout: auth.logout,
      ...ui,
      ...tray,
    }),
    [auth, ui, tray]
  )
}

export const useStudio = useAuth
