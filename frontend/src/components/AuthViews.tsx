import React, { useEffect, useState } from 'react'
import {
  AlertCircle,
  ArrowLeft,
  CheckCircle2,
  Eye,
  EyeOff,
  MailCheck,
} from 'lucide-react'
import { ApiError } from '@/api/client'
import {
  useForgotPasswordMutation,
  useLoginMutation,
  useRegisterMutation,
  useResendVerificationMutation,
  useResetPasswordMutation,
  useVerifyEmailMutation,
} from '@/api/queries/auth'
import { useAuth } from '@/shared/authContext'
import { Button, FormField, Input } from '@/components/ui'

export type AuthMode = 'login' | 'register' | 'verify' | 'forgot'

export const AUTH_RESEND_COOLDOWN_SEC = 60

function formatAuthError(err: unknown): { code: string; message: string } {
  if (err instanceof ApiError) {
    if (err.code === 'EMAIL_NOT_VERIFIED') {
      return {
        code: err.code,
        message: err.message || 'Tài khoản chưa xác nhận email. Vui lòng nhập mã xác nhận để kích hoạt.',
      }
    }
    if (err.code === 'ACCOUNT_LOCKED') {
      return {
        code: err.code,
        message: err.message || 'Tài khoản bị tạm khóa 15 phút do nhập sai mật khẩu quá 5 lần.',
      }
    }
    if (err.code === 'ACCOUNT_SUSPENDED') {
      return {
        code: err.code,
        message: err.message || 'Tài khoản đang bị tạm khóa. Vui lòng liên hệ quản trị viên.',
      }
    }
    return {
      code: err.code,
      message: err.message || 'Có lỗi xảy ra, vui lòng thử lại.',
    }
  }
  return {
    code: 'UNKNOWN',
    message: err instanceof Error ? err.message : 'Có lỗi xảy ra, vui lòng thử lại.',
  }
}

export function AuthViews({
  initialMode = 'login',
  resendCooldownSec = AUTH_RESEND_COOLDOWN_SEC,
}: {
  initialMode?: AuthMode
  resendCooldownSec?: number
}) {
  const { setSession, pushToast } = useAuth()
  const [mode, setMode] = useState<AuthMode>(initialMode)
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [name, setName] = useState('')
  const [otpCode, setOtpCode] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [showNewPassword, setShowNewPassword] = useState(false)
  const [forgotCodeSent, setForgotCodeSent] = useState(false)
  const [verifyCountdown, setVerifyCountdown] = useState(0)
  const [forgotCountdown, setForgotCountdown] = useState(0)
  const [errorState, setErrorState] = useState<{ code: string; message: string } | null>(null)
  const [successMsg, setSuccessMsg] = useState('')

  const loginMutation = useLoginMutation()
  const registerMutation = useRegisterMutation()
  const verifyMutation = useVerifyEmailMutation()
  const resendMutation = useResendVerificationMutation()
  const forgotMutation = useForgotPasswordMutation()
  const resetMutation = useResetPasswordMutation()

  useEffect(() => {
    if (verifyCountdown <= 0) return
    const timer = window.setInterval(() => {
      setVerifyCountdown((prev) => (prev <= 1 ? 0 : prev - 1))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [verifyCountdown > 0])

  useEffect(() => {
    if (forgotCountdown <= 0) return
    const timer = window.setInterval(() => {
      setForgotCountdown((prev) => (prev <= 1 ? 0 : prev - 1))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [forgotCountdown > 0])

  const switchMode = (next: AuthMode, keepMessages = false) => {
    setMode(next)
    setShowPassword(false)
    setShowNewPassword(false)
    if (!keepMessages) {
      setErrorState(null)
      setSuccessMsg('')
    }
    if (next === 'forgot') {
      setForgotCodeSent(false)
      setForgotCountdown(0)
      setOtpCode('')
      setNewPassword('')
    }
  }

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault()
    setErrorState(null)
    setSuccessMsg('')
    try {
      const res = await loginMutation.mutateAsync({
        email: email.trim(),
        password,
      })
      setSession(res.user, res.quota, res.access_token)
      pushToast('success', `Đăng nhập thành công. Xin chào ${res.user.name || res.user.email}.`)
    } catch (err) {
      setErrorState(formatAuthError(err))
    }
  }

  const handleRegister = async (e: React.FormEvent) => {
    e.preventDefault()
    setErrorState(null)
    setSuccessMsg('')
    if (password.length < 8) {
      setErrorState({ code: 'VALIDATION_ERROR', message: 'Mật khẩu phải có ít nhất 8 ký tự.' })
      return
    }
    try {
      const res = await registerMutation.mutateAsync({
        email: email.trim(),
        password,
        name: name.trim(),
      })
      setEmail(res.email || email.trim())
      setOtpCode('')
      setVerifyCountdown(resendCooldownSec)
      setSuccessMsg(res.message || 'Đăng ký thành công. Mã xác nhận đã được gửi đến email của bạn.')
      switchMode('verify', true)
    } catch (err) {
      setErrorState(formatAuthError(err))
    }
  }

  const handleVerify = async (e: React.FormEvent) => {
    e.preventDefault()
    setErrorState(null)
    setSuccessMsg('')
    try {
      const res = await verifyMutation.mutateAsync({
        email: email.trim(),
        code: otpCode.trim(),
      })
      setSuccessMsg(res.message || 'Xác nhận email thành công. Bạn có thể đăng nhập ngay.')
      setOtpCode('')
      setVerifyCountdown(0)
      switchMode('login', true)
    } catch (err) {
      setErrorState(formatAuthError(err))
    }
  }

  const handleResend = async () => {
    setErrorState(null)
    setSuccessMsg('')
    if (!email.trim()) {
      setErrorState({ code: 'VALIDATION_ERROR', message: 'Vui lòng nhập email để nhận mã xác nhận.' })
      return
    }
    try {
      const res = await resendMutation.mutateAsync({ email: email.trim() })
      setSuccessMsg(res.message || 'Đã gửi mã xác nhận mới đến email của bạn.')
      setVerifyCountdown(resendCooldownSec)
    } catch (err) {
      setErrorState(formatAuthError(err))
    }
  }

  const handleForgotSendCode = async () => {
    setErrorState(null)
    setSuccessMsg('')
    const trimmedEmail = email.trim()
    if (!trimmedEmail || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmedEmail)) {
      setErrorState({ code: 'VALIDATION_ERROR', message: 'Email không hợp lệ. Vui lòng kiểm tra lại.' })
      return
    }
    try {
      const wasSent = forgotCodeSent
      const res = await forgotMutation.mutateAsync({ email: trimmedEmail })
      setSuccessMsg(
        res.message ||
          (wasSent
            ? 'Đã gửi mã xác nhận mới đến email của bạn.'
            : 'Mã xác nhận đã được gửi đến email của bạn.')
      )
      if (!wasSent) {
        setOtpCode('')
        setNewPassword('')
      }
      setForgotCodeSent(true)
      setForgotCountdown(resendCooldownSec)
    } catch (err) {
      setErrorState(formatAuthError(err))
    }
  }

  const handleResetPassword = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!forgotCodeSent) {
      await handleForgotSendCode()
      return
    }
    setErrorState(null)
    setSuccessMsg('')
    if (newPassword.length < 8) {
      setErrorState({ code: 'VALIDATION_ERROR', message: 'Mật khẩu mới phải có ít nhất 8 ký tự.' })
      return
    }
    try {
      const res = await resetMutation.mutateAsync({
        email: email.trim(),
        code: otpCode.trim(),
        new_password: newPassword,
      })
      setSuccessMsg(res.message || 'Đặt lại mật khẩu thành công. Vui lòng đăng nhập bằng mật khẩu mới.')
      setPassword('')
      setNewPassword('')
      setOtpCode('')
      setForgotCodeSent(false)
      setForgotCountdown(0)
      switchMode('login', true)
    } catch (err) {
      setErrorState(formatAuthError(err))
    }
  }

  const headingByMode: Record<AuthMode, { title: string; subtitle: string }> = {
    login: {
      title: 'Đăng nhập',
      subtitle: 'Nhập thông tin tài khoản để vào hệ thống.',
    },
    register: {
      title: 'Đăng ký tài khoản',
      subtitle: 'Tạo tài khoản mới để sử dụng phần mềm.',
    },
    verify: {
      title: 'Xác nhận email',
      subtitle: email.trim()
        ? `Nhập mã xác nhận 6 số đã gửi đến ${email.trim()}.`
        : 'Nhập email và mã xác nhận 6 số để kích hoạt tài khoản.',
    },
    forgot: {
      title: 'Quên mật khẩu',
      subtitle: 'Nhập email đã đăng ký để nhận mã và đặt mật khẩu mới.',
    },
  }

  const currentHeading = headingByMode[mode]

  return (
    <div className="flex min-h-screen items-center justify-center bg-[#F7F8FA] px-4 py-8 text-ink">
      <div
        data-testid="auth-card"
        className="flex min-h-[490px] w-full max-w-[440px] flex-col rounded-2xl border border-line bg-surface p-7 shadow-[0_8px_30px_rgba(15,23,42,0.06)]"
      >
        <div className="mb-4 flex h-8 items-center justify-between gap-2.5">
          <div className="flex items-center gap-2.5">
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-brand text-[14px] font-bold text-white shadow-[0_1px_3px_rgba(224,67,34,0.22)]">
              SV
            </span>
            <span className="text-[18px] font-bold tracking-[-0.02em] text-ink">
              Shopee Video Studio
            </span>
          </div>

          {(mode === 'verify' || mode === 'forgot') && (
            <button
              type="button"
              data-testid="auth-back-login"
              onClick={() => switchMode('login')}
              className="inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-[12.5px] font-medium text-ink-muted transition-colors hover:bg-surface-hover hover:text-ink"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              <span>Quay lại</span>
            </button>
          )}
        </div>

        <div className="text-center">
          <h1 className="text-[21px] font-semibold tracking-[-0.02em] text-ink">
            {currentHeading.title}
          </h1>
          <p className="mt-1 text-[13px] leading-relaxed text-ink-muted">
            {currentHeading.subtitle}
          </p>
        </div>

        {errorState && (
          <div
            role="alert"
            data-testid="auth-error-banner"
            className="mt-4 flex flex-col gap-2.5 rounded-xl border border-red-200 bg-red-50/80 px-3.5 py-2.5 text-[12.5px] text-red-800"
          >
            <div className="flex items-start gap-2">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-red-600" />
              <span className="leading-snug">{errorState.message}</span>
            </div>
            {errorState.code === 'EMAIL_NOT_VERIFIED' && mode !== 'verify' && (
              <div>
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  data-testid="goto-verify-from-error"
                  onClick={() => switchMode('verify')}
                >
                  <MailCheck className="h-3.5 w-3.5" />
                  <span>Xác nhận email ngay</span>
                </Button>
              </div>
            )}
          </div>
        )}

        {successMsg && (
          <div
            role="status"
            data-testid="auth-success-banner"
            className="mt-4 flex items-start gap-2 rounded-xl border border-emerald-200 bg-emerald-50/80 px-3.5 py-2.5 text-[12.5px] text-emerald-800"
          >
            <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
            <span className="leading-snug">{successMsg}</span>
          </div>
        )}

        {/* 1. Login Form (Default) */}
        {mode === 'login' && (
          <form onSubmit={handleLogin} className="flex flex-1 flex-col" data-testid="login-form">
            <div className="mt-[30px] mb-auto flex flex-col gap-4 pb-1.5 pt-2">
              <FormField label="Email" required>
                <Input
                  type="email"
                  required
                  autoComplete="email"
                  data-testid="login-email"
                  placeholder="ban@email.com"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
              </FormField>

              <div className="flex flex-col gap-1.5">
                <div className="flex items-center justify-between">
                  <label htmlFor="svs-login-password" className="text-[12.5px] font-medium text-ink-secondary">
                    Mật khẩu<span className="ml-0.5 text-red-600">*</span>
                  </label>
                  <button
                    type="button"
                    data-testid="auth-mode-forgot"
                    onClick={() => switchMode('forgot')}
                    className="text-[12px] font-medium text-ink-muted transition-colors hover:text-brand"
                  >
                    Quên mật khẩu?
                  </button>
                </div>
                <div className="relative">
                  <Input
                    id="svs-login-password"
                    type={showPassword ? 'text' : 'password'}
                    required
                    autoComplete="current-password"
                    data-testid="login-password"
                    placeholder="Nhập mật khẩu"
                    className="pr-9"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                  />
                  <button
                    type="button"
                    aria-label={showPassword ? 'Ẩn mật khẩu' : 'Hiện mật khẩu'}
                    data-testid="login-toggle-password"
                    onClick={() => setShowPassword((v) => !v)}
                    className="absolute right-2.5 top-1/2 inline-flex h-6 w-6 -translate-y-1/2 items-center justify-center rounded text-ink-muted hover:text-ink"
                  >
                    {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                  </button>
                </div>
              </div>

              <Button
                type="submit"
                variant="primary"
                size="lg"
                loading={loginMutation.isPending}
                data-testid="login-submit"
                className="mt-3 w-full justify-center"
              >
                Đăng nhập
              </Button>
            </div>

            <div className="border-t border-line-subtle pt-4 text-center text-[13px] text-ink-muted">
              Chưa có tài khoản?{' '}
              <button
                type="button"
                data-testid="auth-mode-register"
                onClick={() => switchMode('register')}
                className="font-semibold text-brand hover:underline"
              >
                Đăng ký
              </button>
            </div>
          </form>
        )}

        {/* 2. Register Form */}
        {mode === 'register' && (
          <form onSubmit={handleRegister} className="flex flex-1 flex-col" data-testid="register-form">
            <div className="my-auto flex flex-col gap-3.5 py-3">
              <FormField label="Họ và tên" required>
                <Input
                  type="text"
                  required
                  autoComplete="name"
                  data-testid="register-name"
                  placeholder="Nguyễn Văn A"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                />
              </FormField>

              <FormField label="Email" required>
                <Input
                  type="email"
                  required
                  autoComplete="email"
                  data-testid="register-email"
                  placeholder="ban@email.com"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
              </FormField>

              <FormField label="Mật khẩu" required hint="Ít nhất 8 ký tự">
                <div className="relative">
                  <Input
                    type={showPassword ? 'text' : 'password'}
                    required
                    minLength={8}
                    autoComplete="new-password"
                    data-testid="register-password"
                    placeholder="Nhập mật khẩu"
                    className="pr-9"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                  />
                  <button
                    type="button"
                    aria-label={showPassword ? 'Ẩn mật khẩu' : 'Hiện mật khẩu'}
                    onClick={() => setShowPassword((v) => !v)}
                    className="absolute right-2.5 top-1/2 inline-flex h-6 w-6 -translate-y-1/2 items-center justify-center rounded text-ink-muted hover:text-ink"
                  >
                    {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                  </button>
                </div>
              </FormField>

              <Button
                type="submit"
                variant="primary"
                size="lg"
                loading={registerMutation.isPending}
                data-testid="register-submit"
                className="mt-2 w-full justify-center"
              >
                Đăng ký
              </Button>
            </div>

            <div className="border-t border-line-subtle pt-4 text-center text-[13px] text-ink-muted">
              Đã có tài khoản?{' '}
              <button
                type="button"
                data-testid="auth-mode-login"
                onClick={() => switchMode('login')}
                className="font-semibold text-brand hover:underline"
              >
                Đăng nhập
              </button>
            </div>
          </form>
        )}

        {/* 3. Verify Email Form */}
        {mode === 'verify' && (
          <form onSubmit={handleVerify} className="flex flex-1 flex-col" data-testid="verify-form">
            <div className="mt-[30px] mb-auto flex flex-col gap-4 pb-1.5 pt-2">
              <FormField label="Email" required>
                <Input
                  type="email"
                  required
                  data-testid="verify-email"
                  placeholder="ban@email.com"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
              </FormField>

              <FormField
                label="Mã xác nhận"
                required
                hint="Gồm 6 chữ số, có hiệu lực trong 15 phút."
              >
                <Input
                  type="text"
                  required
                  inputMode="numeric"
                  maxLength={6}
                  data-testid="verify-code"
                  placeholder="000000"
                  className="h-11 text-center font-mono text-[18px] font-semibold tracking-[0.35em]"
                  value={otpCode}
                  onChange={(e) => setOtpCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
                />
              </FormField>

              <Button
                type="submit"
                variant="primary"
                size="lg"
                loading={verifyMutation.isPending}
                data-testid="verify-submit"
                className="mt-3 w-full justify-center"
              >
                Xác nhận
              </Button>
            </div>

            <div className="border-t border-line-subtle pt-4 text-center text-[13px]">
              {verifyCountdown > 0 ? (
                <span data-testid="verify-resend-countdown" className="text-ink-muted tabular-nums">
                  Gửi lại mã sau <strong className="font-semibold text-ink">{verifyCountdown}s</strong>
                </span>
              ) : (
                <div className="flex items-center justify-center gap-1.5">
                  <span className="text-ink-muted">Chưa nhận được mã?</span>
                  <button
                    type="button"
                    disabled={resendMutation.isPending}
                    data-testid="verify-resend"
                    onClick={() => void handleResend()}
                    className="font-semibold text-brand hover:underline disabled:opacity-50"
                  >
                    {resendMutation.isPending ? 'Đang gửi...' : 'Gửi lại mã'}
                  </button>
                </div>
              )}
            </div>
          </form>
        )}

        {/* 4. Forgot & Reset Password (unified 3-field Shopee-style form with inline Gửi mã + 60s countdown) */}
        {mode === 'forgot' && (
          <form
            onSubmit={handleResetPassword}
            className="flex flex-1 flex-col"
            data-testid={forgotCodeSent ? 'reset-form' : 'forgot-form'}
          >
            <div className="my-auto flex flex-col gap-3.5 py-3">
              <FormField label="Email" required>
                <div className="flex items-center gap-2">
                  <Input
                    type="email"
                    required
                    disabled={forgotCodeSent || forgotMutation.isPending}
                    data-testid="forgot-email"
                    placeholder="ban@email.com"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                  />
                  {forgotCountdown > 0 ? (
                    <span
                      data-testid="forgot-resend-countdown"
                      className="inline-flex h-9 min-w-[104px] shrink-0 items-center justify-center rounded-lg border border-line bg-surface-subtle px-2.5 text-[12.5px] font-medium text-ink-muted tabular-nums"
                    >
                      Gửi lại ({forgotCountdown}s)
                    </span>
                  ) : (
                    <Button
                      type="button"
                      variant="secondary"
                      size="md"
                      loading={forgotMutation.isPending}
                      data-testid={forgotCodeSent ? 'forgot-resend' : 'forgot-submit'}
                      onClick={() => void handleForgotSendCode()}
                      className="min-w-[104px] shrink-0 justify-center"
                    >
                      {forgotCodeSent ? 'Gửi lại' : 'Gửi mã'}
                    </Button>
                  )}
                </div>
              </FormField>

              <FormField
                label="Mã xác nhận"
                required
                hint={
                  forgotCodeSent
                    ? 'Gồm 6 chữ số, có hiệu lực trong 15 phút.'
                    : 'Bấm "Gửi mã" để nhận mã xác nhận gồm 6 chữ số.'
                }
              >
                <Input
                  type="text"
                  required
                  disabled={!forgotCodeSent}
                  inputMode="numeric"
                  maxLength={6}
                  data-testid="reset-code"
                  placeholder="000000"
                  className="text-center font-mono text-[15px] font-semibold tracking-[0.3em]"
                  value={otpCode}
                  onChange={(e) => setOtpCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
                />
              </FormField>

              <FormField
                label="Mật khẩu mới"
                required
                hint="Ít nhất 8 ký tự. Các thiết bị khác sẽ tự động đăng xuất."
              >
                <div className="relative">
                  <Input
                    type={showNewPassword ? 'text' : 'password'}
                    required
                    disabled={!forgotCodeSent}
                    minLength={8}
                    autoComplete="new-password"
                    data-testid="reset-new-password"
                    placeholder="Nhập mật khẩu mới"
                    className="pr-9"
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}
                  />
                  <button
                    type="button"
                    disabled={!forgotCodeSent}
                    aria-label={showNewPassword ? 'Ẩn mật khẩu' : 'Hiện mật khẩu'}
                    onClick={() => setShowNewPassword((v) => !v)}
                    className="absolute right-2.5 top-1/2 inline-flex h-6 w-6 -translate-y-1/2 items-center justify-center rounded text-ink-muted hover:text-ink disabled:pointer-events-none disabled:opacity-40"
                  >
                    {showNewPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                  </button>
                </div>
              </FormField>

              <Button
                type="submit"
                variant="primary"
                size="lg"
                disabled={!forgotCodeSent}
                loading={resetMutation.isPending}
                data-testid="reset-submit"
                className="mt-2 w-full justify-center"
              >
                Đặt lại mật khẩu
              </Button>
            </div>

            <div className="border-t border-line-subtle pt-4 text-center text-[13px] text-ink-muted">
              Nhớ mật khẩu rồi?{' '}
              <button
                type="button"
                onClick={() => switchMode('login')}
                className="font-semibold text-brand hover:underline"
              >
                Đăng nhập
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  )
}
