import React from 'react'
import { Eye, EyeOff } from 'lucide-react'
import { Button, FormField, Input } from '@/shared/ui'

export interface RegisterViewProps {
  name: string
  email: string
  password: string
  showPassword: boolean
  loading: boolean
  onNameChange: (v: string) => void
  onEmailChange: (v: string) => void
  onPasswordChange: (v: string) => void
  onToggleShowPassword: () => void
  onSubmit: (e: React.FormEvent) => void
  onSwitchLogin: () => void
}

export function RegisterView({
  name,
  email,
  password,
  showPassword,
  loading,
  onNameChange,
  onEmailChange,
  onPasswordChange,
  onToggleShowPassword,
  onSubmit,
  onSwitchLogin,
}: RegisterViewProps) {
  return (
    <form onSubmit={onSubmit} className="flex flex-1 flex-col" data-testid="register-form">
      <div className="my-auto flex flex-col gap-3.5 py-3">
        <FormField label="Họ và tên" required>
          <Input
            type="text"
            required
            autoComplete="name"
            data-testid="register-name"
            placeholder="Nguyễn Văn A"
            value={name}
            onChange={(e) => onNameChange(e.target.value)}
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
            onChange={(e) => onEmailChange(e.target.value)}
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
              onChange={(e) => onPasswordChange(e.target.value)}
            />
            <button
              type="button"
              aria-label={showPassword ? 'Ẩn mật khẩu' : 'Hiện mật khẩu'}
              onClick={onToggleShowPassword}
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
          loading={loading}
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
          onClick={onSwitchLogin}
          className="font-semibold text-brand hover:underline"
        >
          Đăng nhập
        </button>
      </div>
    </form>
  )
}
