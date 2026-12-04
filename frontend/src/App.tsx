import React, { Suspense, lazy, useEffect, useState } from 'react'
import { LoaderCircle } from 'lucide-react'

const CustomerApp = lazy(() => import('@/apps/customer/CustomerApp'))
const AdminApp = lazy(() => import('@/apps/admin/AdminApp'))

function isAdminHash(hash: string): boolean {
  return /^#\/?admin(?:\/|\?|$)/i.test(hash)
}

function isAdminPath(pathname: string): boolean {
  return /^\/admin(?:\/|$)/i.test(pathname)
}

function checkIsAdminLocation(): boolean {
  return isAdminHash(window.location.hash || '') || isAdminPath(window.location.pathname || '/')
}

class RootErrorBoundary extends React.Component<
  { children: React.ReactNode },
  { error: Error | null }
> {
  state: { error: Error | null } = { error: null }

  static getDerivedStateFromError(error: Error) {
    return { error }
  }

  render() {
    if (this.state.error) {
      return (
        <div className="flex min-h-screen flex-col items-center justify-center gap-3 bg-surface px-6 text-center">
          <div className="text-[16px] font-semibold text-ink">Ứng dụng gặp sự cố hiển thị</div>
          <p className="max-w-md text-[13px] text-ink-muted">
            {this.state.error.message || 'Lỗi không xác định'}
          </p>
          <button
            type="button"
            onClick={() => window.location.reload()}
            className="rounded-lg bg-brand px-4 py-2 text-[13px] font-semibold text-white hover:bg-brand-hover"
          >
            Tải lại ứng dụng
          </button>
        </div>
      )
    }
    return this.props.children
  }
}

export default function App() {
  const [isAdmin, setIsAdmin] = useState<boolean>(() => checkIsAdminLocation())

  useEffect(() => {
    const normalizeAndSync = () => {
      const hash = window.location.hash || ''
      if (isAdminHash(hash)) {
        const normalized = hash.replace(/^#\/?admin/i, '/admin')
        window.history.replaceState(null, '', normalized)
        setIsAdmin(true)
        return
      }
      const path = window.location.pathname || '/'
      if (isAdminPath(path)) {
        const lowerAdmin = path.replace(/^\/admin/i, '/admin')
        if (lowerAdmin !== path) {
          window.history.replaceState(null, '', lowerAdmin + window.location.search)
        }
        setIsAdmin(true)
        return
      }
      setIsAdmin(false)
    }

    normalizeAndSync()
    window.addEventListener('popstate', normalizeAndSync)
    window.addEventListener('hashchange', normalizeAndSync)
    return () => {
      window.removeEventListener('popstate', normalizeAndSync)
      window.removeEventListener('hashchange', normalizeAndSync)
    }
  }, [])

  return (
    <RootErrorBoundary>
      <Suspense
        fallback={
          <div className="flex min-h-screen items-center justify-center gap-2 bg-surface text-[13.5px] text-ink-muted">
            <LoaderCircle className="h-4 w-4 animate-spin text-brand" />
            <span>Đang tải ứng dụng...</span>
          </div>
        }
      >
        {isAdmin ? <AdminApp /> : <CustomerApp />}
      </Suspense>
    </RootErrorBoundary>
  )
}
