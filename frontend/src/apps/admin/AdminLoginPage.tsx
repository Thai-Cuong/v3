import React, { useState } from 'react'
import { LoaderCircle, Lock, Mail, ShieldCheck } from 'lucide-react'
import { fmtShortDateTime } from '@/shared/format'
import { AdminApiError } from './api/adminHttpClient'
import { useAdminAuth } from './AdminAuthProvider'

export function AdminLoginPage() {
  const { login, loginNotice, clearLoginNotice } = useAdminAuth()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError('')
    clearLoginNotice()
    setSubmitting(true)
    try {
      await login(email.trim(), password)
    } catch (err) {
      if (err instanceof AdminApiError && err.code === 'ACCOUNT_LOCKED') {
        const until = typeof err.details?.locked_until === 'string' ? err.details.locked_until : ''
        setError(until ? `${err.message} (Mở khóa lúc ${fmtShortDateTime(until)})` : err.message)
      } else {
        setError(err instanceof Error ? err.message : 'Đăng nhập quản trị thất bại.')
      }
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div
      data-testid="admin-login-page"
      className="flex min-h-screen items-center justify-center bg-surface-subtle px-4 py-10"
    >
      <div className="w-full max-w-[400px] rounded-2xl border border-line bg-surface p-7 shadow-sm">
        <div className="mb-6 flex flex-col items-center text-center">
          <div className="mb-3 flex h-11 w-11 items-center justify-center rounded-xl bg-brand text-white shadow-xs">
            <ShieldCheck className="h-6 w-6" />
          </div>
          <h1 className="text-[18px] font-bold text-ink">Cổng Quản Trị Hệ Thống</h1>
          <p className="mt-1 text-[12.5px] text-ink-muted">
            Shopee Video Studio V3 — Phiên quản trị tách biệt
          </p>
        </div>

        {loginNotice && (
          <div
            data-testid="admin-login-notice"
            className="mb-4 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-[12.5px] text-emerald-800"
          >
            {loginNotice}
          </div>
        )}

        {error && (
          <div
            role="alert"
            data-testid="admin-login-error"
            className="mb-4 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12.5px] text-red-700"
          >
            {error}
          </div>
        )}

        <form onSubmit={handleSubmit} className="flex flex-col gap-3.5">
          <label className="flex flex-col gap-1.5">
            <span className="text-[12px] font-semibold text-ink-secondary">Email quản trị</span>
            <div className="relative">
              <Mail className="pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2 text-ink-muted" />
              <input
                type="email"
                required
                autoComplete="username"
                data-testid="admin-login-email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="admin@domain.com"
                className="w-full rounded-lg border border-line bg-surface py-2 pr-3 pl-9 text-[13px] text-ink outline-none focus:border-brand"
              />
            </div>
          </label>

          <label className="flex flex-col gap-1.5">
            <span className="text-[12px] font-semibold text-ink-secondary">Mật khẩu</span>
            <div className="relative">
              <Lock className="pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2 text-ink-muted" />
              <input
                type="password"
                required
                autoComplete="current-password"
                data-testid="admin-login-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Nhập mật khẩu quản trị"
                className="w-full rounded-lg border border-line bg-surface py-2 pr-3 pl-9 text-[13px] text-ink outline-none focus:border-brand"
              />
            </div>
          </label>

          <button
            type="submit"
            disabled={submitting}
            data-testid="admin-login-submit"
            className="mt-1 flex items-center justify-center gap-2 rounded-lg bg-brand px-4 py-2.5 text-[13px] font-semibold text-white transition-colors hover:bg-brand-hover disabled:opacity-60"
          >
            {submitting && <LoaderCircle className="h-4 w-4 animate-spin" />}
            <span>Đăng nhập Quản trị</span>
          </button>
        </form>
      </div>
    </div>
  )
}
