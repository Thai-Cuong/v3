import React, { Suspense, lazy, useEffect, useState } from 'react'
import { LoaderCircle } from 'lucide-react'

const CustomerApp = lazy(() => import('@/apps/customer/CustomerApp'))
const AdminApp = lazy(() => import('@/apps/admin/AdminApp'))

function resolveIsAdminLocation(): boolean {
  const hash = window.location.hash || ''
  if (/^#\/?admin(?:\/|\?|$)/i.test(hash)) {
    const subPath = hash.replace(/^#\/?/, '/')
    window.history.replaceState(null, '', subPath)
    return true
  }
  const path = window.location.pathname || '/'
  return path === '/admin' || path.startsWith('/admin/')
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
  const [isAdmin, setIsAdmin] = useState<boolean>(() => resolveIsAdminLocation())

  useEffect(() => {
    const sync = () => setIsAdmin(resolveIsAdminLocation())
    window.addEventListener('popstate', sync)
    window.addEventListener('hashchange', sync)
    return () => {
      window.removeEventListener('popstate', sync)
      window.removeEventListener('hashchange', sync)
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
