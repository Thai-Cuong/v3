import React from 'react'
import { Button, FormField, Input } from '@/shared/ui'

export interface VerifyEmailViewProps {
  email: string
  otpCode: string
  verifyCountdown: number
  verifyPending: boolean
  resendPending: boolean
  onEmailChange: (v: string) => void
  onOtpCodeChange: (v: string) => void
  onSubmit: (e: React.FormEvent) => void
  onResend: () => void
}

export function VerifyEmailView({
  email,
  otpCode,
  verifyCountdown,
  verifyPending,
  resendPending,
  onEmailChange,
  onOtpCodeChange,
  onSubmit,
  onResend,
}: VerifyEmailViewProps) {
  return (
    <form onSubmit={onSubmit} className="flex flex-1 flex-col" data-testid="verify-form">
      <div className="mt-[30px] mb-auto flex flex-col gap-4 pb-1.5 pt-2">
        <FormField label="Email" required>
          <Input
            type="email"
            required
            data-testid="verify-email"
            placeholder="ban@email.com"
            value={email}
            onChange={(e) => onEmailChange(e.target.value)}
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
            onChange={(e) => onOtpCodeChange(e.target.value.replace(/\D/g, '').slice(0, 6))}
          />
        </FormField>

        <Button
          type="submit"
          variant="primary"
          size="lg"
          loading={verifyPending}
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
              disabled={resendPending}
              data-testid="verify-resend"
              onClick={onResend}
              className="font-semibold text-brand hover:underline disabled:opacity-50"
            >
              {resendPending ? 'Đang gửi...' : 'Gửi lại mã'}
            </button>
          </div>
        )}
      </div>
    </form>
  )
}
