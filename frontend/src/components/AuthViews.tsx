import React, { useState } from 'react'
import { AlertCircle, CheckCircle2, KeyRound, MailCheck, UserPlus } from 'lucide-react'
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
import { cn } from '@/shared/format'
import { Button, FormField, Input } from '@/components/ui'

export type AuthMode = 'login' | 'register' | 'verify' | 'forgot'

function formatAuthError(err: unknown): { code: string; message: string } {
  if (err instanceof ApiError) {
    if (err.code === 'EMAIL_NOT_VERIFIED') {
      return {
        code: err.code,
        message: err.message || 'Tài khoản chưa xác nhận Email. Vui lòng nhập mã OTP 6 số để kích hoạt.',
      }
    }
    if (err.code === 'ACCOUNT_LOCKED') {
      return {
        code: err.code,
        message: err.message || 'Tài khoản tạm bị khóa 15 phút do nhập sai mật khẩu quá 5 lần.',
      }
    }
    if (err.code === 'ACCOUNT_SUSPENDED') {
      return {
        code: err.code,
        message: err.message || 'Tài khoản đã bị tạm khóa bởi quản trị viên.',
      }
    }
    return {
      code: err.code,
      message: err.message || 'Yêu cầu thất bại. Vui lòng thử lại.',
    }
  }
  return {
    code: 'UNKNOWN',
    message: err instanceof Error ? err.message : 'Đã xảy ra lỗi không xác định.',
  }
}

export function AuthViews({ initialMode = 'login' }: { initialMode?: AuthMode }) {
  const { setSession, pushToast } = useAuth()
  const [mode, setMode] = useState<AuthMode>(initialMode)
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [name, setName] = useState('')
  const [otpCode, setOtpCode] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [forgotStep, setForgotStep] = useState<'request' | 'reset'>('request')
  const [errorState, setErrorState] = useState<{ code: string; message: string } | null>(null)
  const [successMsg, setSuccessMsg] = useState('')

  const loginMutation = useLoginMutation()
  const registerMutation = useRegisterMutation()
  const verifyMutation = useVerifyEmailMutation()
  const resendMutation = useResendVerificationMutation()
  const forgotMutation = useForgotPasswordMutation()
  const resetMutation = useResetPasswordMutation()

  const switchMode = (next: AuthMode, keepMessages = false) => {
    setMode(next)
    if (!keepMessages) {
      setErrorState(null)
      setSuccessMsg('')
    }
    if (next === 'forgot') {
      setForgotStep('request')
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
      pushToast('success', `Chào mừng ${res.user.name || res.user.email}`)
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
      setSuccessMsg(res.message || 'Đăng ký thành công. Vui lòng nhập mã OTP 6 số đã gửi về Email.')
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
      setSuccessMsg(res.message || 'Xác nhận Email thành công. Bạn có thể đăng nhập ngay.')
      setOtpCode('')
      switchMode('login', true)
    } catch (err) {
      setErrorState(formatAuthError(err))
    }
  }

  const handleResend = async () => {
    setErrorState(null)
    setSuccessMsg('')
    if (!email.trim()) {
      setErrorState({ code: 'VALIDATION_ERROR', message: 'Vui lòng nhập Email để gửi lại mã xác nhận.' })
      return
    }
    try {
      const res = await resendMutation.mutateAsync({ email: email.trim() })
      setSuccessMsg(res.message || 'Đã gửi lại mã xác nhận mới về Email.')
    } catch (err) {
      setErrorState(formatAuthError(err))
    }
  }

  const handleForgotRequest = async (e: React.FormEvent) => {
    e.preventDefault()
    setErrorState(null)
    setSuccessMsg('')
    try {
      const res = await forgotMutation.mutateAsync({ email: email.trim() })
      setSuccessMsg(
        res.message || 'Nếu Email tồn tại trong hệ thống, mã đặt lại mật khẩu đã được gửi.'
      )
      setOtpCode('')
      setNewPassword('')
      setForgotStep('reset')
    } catch (err) {
      setErrorState(formatAuthError(err))
    }
  }

  const handleResetPassword = async (e: React.FormEvent) => {
    e.preventDefault()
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
      setSuccessMsg(res.message || 'Đặt lại mật khẩu thành công. Vui lòng đăng nhập lại.')
      setPassword('')
      setNewPassword('')
      setOtpCode('')
      switchMode('login', true)
    } catch (err) {
      setErrorState(formatAuthError(err))
    }
  }

  const tabs: { id: AuthMode; label: string }[] = [
    { id: 'login', label: 'Đăng nhập' },
    { id: 'register', label: 'Đăng ký' },
    { id: 'verify', label: 'Xác nhận Email' },
    { id: 'forgot', label: 'Quên mật khẩu' },
  ]

  return (
    <div className="flex min-h-screen items-center justify-center bg-canvas px-4 py-8 text-ink">
      <div
        data-testid="auth-card"
        className="w-full max-w-md rounded-2xl border border-line bg-surface p-6 shadow-sm"
      >
        <div className="flex items-center gap-3">
          <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-brand text-[15px] font-bold text-white shadow-[0_2px_6px_rgba(224,67,34,0.28)]">
            SV
          </span>
          <div className="min-w-0">
            <h1 className="text-[18px] font-bold tracking-[-0.02em] text-ink">Shopee Video Studio</h1>
            <p className="text-[12.5px] text-ink-muted">Yêu cầu đăng nhập tài khoản</p>
          </div>
        </div>

        {/* Mode Switcher */}
        <div className="mt-5 grid grid-cols-4 gap-1 rounded-xl border border-line bg-surface-subtle p-1">
          {tabs.map((tab) => (
            <button
              key={tab.id}
              type="button"
              data-testid={`auth-mode-${tab.id}`}
              onClick={() => switchMode(tab.id)}
              className={cn(
                'rounded-lg px-2 py-1.5 text-[12px] font-medium transition-colors',
                mode === tab.id
                  ? 'bg-surface font-semibold text-brand shadow-xs'
                  : 'text-ink-muted hover:text-ink'
              )}
            >
              {tab.label}
            </button>
          ))}
        </div>

        {errorState && (
          <div
            role="alert"
            data-testid="auth-error-banner"
            className="mt-4 flex flex-col gap-2 rounded-xl border border-red-200 bg-red-50/80 px-3.5 py-3 text-[12.5px] text-red-800"
          >
            <div className="flex items-start gap-2">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-red-600" />
              <span className="leading-snug">{errorState.message}</span>
            </div>
            {errorState.code === 'EMAIL_NOT_VERIFIED' && (
              <div>
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  data-testid="goto-verify-from-error"
                  onClick={() => switchMode('verify')}
                >
                  <MailCheck className="h-3.5 w-3.5" />
                  <span>Xác nhận Email ngay</span>
                </Button>
              </div>
            )}
          </div>
        )}

        {successMsg && (
          <div
            role="status"
            data-testid="auth-success-banner"
            className="mt-4 flex items-start gap-2 rounded-xl border border-emerald-200 bg-emerald-50/80 px-3.5 py-3 text-[12.5px] text-emerald-800"
          >
            <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
            <span className="leading-snug">{successMsg}</span>
          </div>
        )}

        {/* Mode 1: Login */}
        {mode === 'login' && (
          <form onSubmit={handleLogin} className="mt-5 flex flex-col gap-3.5" data-testid="login-form">
            <FormField label="Email" required>
              <Input
                type="email"
                required
                autoComplete="email"
                data-testid="login-email"
                placeholder="ban@example.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </FormField>

            <FormField label="Mật khẩu" required>
              <Input
                type="password"
                required
                autoComplete="current-password"
                data-testid="login-password"
                placeholder="Nhập mật khẩu"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </FormField>

            <Button
              type="submit"
              variant="primary"
              size="lg"
              loading={loginMutation.isPending}
              data-testid="login-submit"
              className="mt-1 w-full justify-center"
            >
              Đăng nhập
            </Button>

            <div className="flex items-center justify-between text-[12px] text-ink-muted">
              <button
                type="button"
                onClick={() => switchMode('forgot')}
                className="font-medium text-ink-secondary hover:text-brand"
              >
                Quên mật khẩu?
              </button>
              <button
                type="button"
                onClick={() => switchMode('register')}
                className="font-medium text-brand hover:underline"
              >
                Chưa có tài khoản? Đăng ký
              </button>
            </div>
          </form>
        )}

        {/* Mode 2: Register */}
        {mode === 'register' && (
          <form onSubmit={handleRegister} className="mt-5 flex flex-col gap-3.5" data-testid="register-form">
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
                placeholder="ban@example.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </FormField>

            <FormField label="Mật khẩu" required hint="Tối thiểu 8 ký tự">
              <Input
                type="password"
                required
                minLength={8}
                autoComplete="new-password"
                data-testid="register-password"
                placeholder="Nhập mật khẩu (≥ 8 ký tự)"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </FormField>

            <Button
              type="submit"
              variant="primary"
              size="lg"
              loading={registerMutation.isPending}
              data-testid="register-submit"
              className="mt-1 w-full justify-center"
            >
              <UserPlus className="h-4 w-4" />
              <span>Tạo tài khoản Dùng thử</span>
            </Button>
          </form>
        )}

        {/* Mode 3: Verify Email OTP */}
        {mode === 'verify' && (
          <form onSubmit={handleVerify} className="mt-5 flex flex-col gap-3.5" data-testid="verify-form">
            <FormField label="Email đăng ký" required>
              <Input
                type="email"
                required
                data-testid="verify-email"
                placeholder="ban@example.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </FormField>

            <FormField
              label="Mã OTP 6 số"
              required
              hint="Mã có hiệu lực 15 phút và tự hủy nếu nhập sai quá 5 lần."
            >
              <Input
                type="text"
                required
                inputMode="numeric"
                maxLength={12}
                data-testid="verify-code"
                placeholder="123456"
                className="font-mono tracking-widest"
                value={otpCode}
                onChange={(e) => setOtpCode(e.target.value)}
              />
            </FormField>

            <div className="flex flex-col gap-2">
              <Button
                type="submit"
                variant="primary"
                size="lg"
                loading={verifyMutation.isPending}
                data-testid="verify-submit"
                className="w-full justify-center"
              >
                <MailCheck className="h-4 w-4" />
                <span>Xác nhận Email</span>
              </Button>

              <Button
                type="button"
                variant="secondary"
                size="md"
                loading={resendMutation.isPending}
                data-testid="verify-resend"
                onClick={() => void handleResend()}
                className="w-full justify-center"
              >
                Gửi lại mã xác nhận
              </Button>
            </div>
          </form>
        )}

        {/* Mode 4: Forgot & Reset Password */}
        {mode === 'forgot' && (
          <div className="mt-5 flex flex-col gap-3.5">
            {forgotStep === 'request' ? (
              <form onSubmit={handleForgotRequest} className="flex flex-col gap-3.5" data-testid="forgot-form">
                <FormField
                  label="Email tài khoản"
                  required
                  hint="Chúng tôi sẽ gửi mã đặt lại mật khẩu có hiệu lực 15 phút về Email của bạn."
                >
                  <Input
                    type="email"
                    required
                    data-testid="forgot-email"
                    placeholder="ban@example.com"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                  />
                </FormField>

                <Button
                  type="submit"
                  variant="primary"
                  size="lg"
                  loading={forgotMutation.isPending}
                  data-testid="forgot-submit"
                  className="w-full justify-center"
                >
                  <KeyRound className="h-4 w-4" />
                  <span>Gửi mã đặt lại mật khẩu</span>
                </Button>

                <button
                  type="button"
                  data-testid="forgot-have-code"
                  onClick={() => setForgotStep('reset')}
                  className="text-center text-[12px] font-medium text-ink-secondary hover:text-brand"
                >
                  Đã có mã đặt lại? Nhập mã ngay
                </button>
              </form>
            ) : (
              <form onSubmit={handleResetPassword} className="flex flex-col gap-3.5" data-testid="reset-form">
                <FormField label="Email tài khoản" required>
                  <Input
                    type="email"
                    required
                    data-testid="reset-email"
                    placeholder="ban@example.com"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                  />
                </FormField>

                <FormField label="Mã OTP 6 số" required>
                  <Input
                    type="text"
                    required
                    inputMode="numeric"
                    maxLength={12}
                    data-testid="reset-code"
                    placeholder="123456"
                    className="font-mono tracking-widest"
                    value={otpCode}
                    onChange={(e) => setOtpCode(e.target.value)}
                  />
                </FormField>

                <FormField label="Mật khẩu mới" required hint="Tối thiểu 8 ký tự. Mọi phiên cũ sẽ bị đăng xuất.">
                  <Input
                    type="password"
                    required
                    minLength={8}
                    autoComplete="new-password"
                    data-testid="reset-new-password"
                    placeholder="Nhập mật khẩu mới"
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}
                  />
                </FormField>

                <Button
                  type="submit"
                  variant="primary"
                  size="lg"
                  loading={resetMutation.isPending}
                  data-testid="reset-submit"
                  className="w-full justify-center"
                >
                  Đặt lại mật khẩu
                </Button>

                <button
                  type="button"
                  onClick={() => setForgotStep('request')}
                  className="text-center text-[12px] font-medium text-ink-secondary hover:text-brand"
                >
                  Gửi lại mã đặt lại mật khẩu
                </button>
              </form>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
