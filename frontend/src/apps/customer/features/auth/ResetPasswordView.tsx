import React from 'react'
import { Eye, EyeOff } from 'lucide-react'
import { Button, FormField, Input } from '@/shared/ui'

export interface ResetPasswordViewProps {
  email: string
  otpCode: string
  newPassword: string
  showNewPassword: boolean
  forgotCodeSent: boolean
  forgotCountdown: number
  forgotPending: boolean
  resetPending: boolean
  onEmailChange: (v: string) => void
  onOtpCodeChange: (v: string) => void
  onNewPasswordChange: (v: string) => void
  onToggleShowNewPassword: () => void
  onSendCode: () => void
  onSubmit: (e: React.FormEvent) => void
  onSwitchLogin: () => void
}

export function ResetPasswordView({
  email,
  otpCode,
  newPassword,
  showNewPassword,
  forgotCodeSent,
  forgotCountdown,
  forgotPending,
  resetPending,
  onEmailChange,
  onOtpCodeChange,
  onNewPasswordChange,
  onToggleShowNewPassword,
  onSendCode,
  onSubmit,
  onSwitchLogin,
}: ResetPasswordViewProps) {
  return (
    <form
      onSubmit={onSubmit}
      className="flex flex-1 flex-col"
      data-testid={forgotCodeSent ? 'reset-form' : 'forgot-form'}
    >
      <div className="my-auto flex flex-col gap-3.5 py-3">
        <FormField label="Email" required>
          <div className="flex items-center gap-2">
            <Input
              type="email"
              required
              disabled={forgotCodeSent || forgotPending}
              data-testid="forgot-email"
              placeholder="ban@email.com"
              value={email}
              onChange={(e) => onEmailChange(e.target.value)}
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
                loading={forgotPending}
                data-testid={forgotCodeSent ? 'forgot-resend' : 'forgot-submit'}
                onClick={onSendCode}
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
            onChange={(e) => onOtpCodeChange(e.target.value.replace(/\D/g, '').slice(0, 6))}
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
              onChange={(e) => onNewPasswordChange(e.target.value)}
            />
            <button
              type="button"
              disabled={!forgotCodeSent}
              aria-label={showNewPassword ? 'Ẩn mật khẩu' : 'Hiện mật khẩu'}
              onClick={onToggleShowNewPassword}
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
          loading={resetPending}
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
          onClick={onSwitchLogin}
          className="font-semibold text-brand hover:underline"
        >
          Đăng nhập
        </button>
      </div>
    </form>
  )
}
