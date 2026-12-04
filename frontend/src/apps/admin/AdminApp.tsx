import React, { useMemo } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { LoaderCircle } from 'lucide-react'
import { AdminAuthProvider, useAdminAuth } from './AdminAuthProvider'
import { AdminLoginPage } from './AdminLoginPage'
import { AdminShell } from './AdminShell'

function AdminAppGate() {
  const { admin, booting } = useAdminAuth()

  if (booting) {
    return (
      <div className="flex min-h-screen items-center justify-center gap-2 bg-surface-subtle text-[13.5px] text-ink-muted">
        <LoaderCircle className="h-4 w-4 animate-spin text-brand" />
        <span>Đang xác thực phiên quản trị...</span>
      </div>
    )
  }

  if (!admin) {
    return <AdminLoginPage />
  }

  return <AdminShell />
}

export default function AdminApp() {
  const adminQueryClient = useMemo(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            retry: false,
            refetchOnWindowFocus: false,
            staleTime: 15_000,
          },
          mutations: { retry: false },
        },
      }),
    []
  )

  return (
    <QueryClientProvider client={adminQueryClient}>
      <AdminAuthProvider>
        <AdminAppGate />
      </AdminAuthProvider>
    </QueryClientProvider>
  )
}
