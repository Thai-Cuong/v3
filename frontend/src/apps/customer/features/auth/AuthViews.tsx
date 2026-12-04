import React, { useEffect, useState } from 'react'
import { AlertCircle, ArrowLeft, CheckCircle2, MailCheck } from 'lucide-react'
import {
  useForgotPasswordMutation,
  useLoginMutation,
  useRegisterMutation,
  useResendVerificationMutation,
  useResetPasswordMutation,
  useVerifyEmailMutation,
} from '@/api/queries/auth'
import { useCustomerAuth } from '@/apps/customer/shell/CustomerAuthProvider'
import { useShellUI } from '@/apps/customer/shell/ShellUIProvider'
import { ApiError } from '@/shared/api/httpClient'
import { Button } from '@/shared/ui'
import { LoginView } from './LoginView'
import { RegisterView } from './RegisterView'
import { ResetPasswordView } from './ResetPasswordView'
import { VerifyEmailView } from './VerifyEmailView'

export { LoginView, RegisterView, ResetPasswordView, VerifyEmailView }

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
  const { setSession } = useCustomerAuth()
  const { pushToast } = useShellUI()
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

        {mode === 'login' && (
          <LoginView
            email={email}
            password={password}
            showPassword={showPassword}
            loading={loginMutation.isPending}
            onEmailChange={setEmail}
            onPasswordChange={setPassword}
            onToggleShowPassword={() => setShowPassword((v) => !v)}
            onSubmit={handleLogin}
            onSwitchForgot={() => switchMode('forgot')}
            onSwitchRegister={() => switchMode('register')}
          />
        )}

        {mode === 'register' && (
          <RegisterView
            name={name}
            email={email}
            password={password}
            showPassword={showPassword}
            loading={registerMutation.isPending}
            onNameChange={setName}
            onEmailChange={setEmail}
            onPasswordChange={setPassword}
            onToggleShowPassword={() => setShowPassword((v) => !v)}
            onSubmit={handleRegister}
            onSwitchLogin={() => switchMode('login')}
          />
        )}

        {mode === 'verify' && (
          <VerifyEmailView
            email={email}
            otpCode={otpCode}
            verifyCountdown={verifyCountdown}
            verifyPending={verifyMutation.isPending}
            resendPending={resendMutation.isPending}
            onEmailChange={setEmail}
            onOtpCodeChange={setOtpCode}
            onSubmit={handleVerify}
            onResend={() => void handleResend()}
          />
        )}

        {mode === 'forgot' && (
          <ResetPasswordView
            email={email}
            otpCode={otpCode}
            newPassword={newPassword}
            showNewPassword={showNewPassword}
            forgotCodeSent={forgotCodeSent}
            forgotCountdown={forgotCountdown}
            forgotPending={forgotMutation.isPending}
            resetPending={resetMutation.isPending}
            onEmailChange={setEmail}
            onOtpCodeChange={setOtpCode}
            onNewPasswordChange={setNewPassword}
            onToggleShowNewPassword={() => setShowNewPassword((v) => !v)}
            onSendCode={() => void handleForgotSendCode()}
            onSubmit={handleResetPassword}
            onSwitchLogin={() => switchMode('login')}
          />
        )}
      </div>
    </div>
  )
}
