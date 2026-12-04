import React from 'react'
import { Eye, EyeOff } from 'lucide-react'
import { Button, FormField, Input } from '@/shared/ui'

export interface LoginViewProps {
  email: string
  password: string
  showPassword: boolean
  loading: boolean
  onEmailChange: (v: string) => void
  onPasswordChange: (v: string) => void
  onToggleShowPassword: () => void
  onSubmit: (e: React.FormEvent) => void
  onSwitchForgot: () => void
  onSwitchRegister: () => void
}

export function LoginView({
  email,
  password,
  showPassword,
  loading,
  onEmailChange,
  onPasswordChange,
  onToggleShowPassword,
  onSubmit,
  onSwitchForgot,
  onSwitchRegister,
}: LoginViewProps) {
  return (
    <form onSubmit={onSubmit} className="flex flex-1 flex-col" data-testid="login-form">
      <div className="mt-[30px] mb-auto flex flex-col gap-4 pb-1.5 pt-2">
        <FormField label="Email" required>
          <Input
            type="email"
            required
            autoComplete="email"
            data-testid="login-email"
            placeholder="ban@email.com"
            value={email}
            onChange={(e) => onEmailChange(e.target.value)}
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
              onClick={onSwitchForgot}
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
              onChange={(e) => onPasswordChange(e.target.value)}
            />
            <button
              type="button"
              aria-label={showPassword ? 'Ẩn mật khẩu' : 'Hiện mật khẩu'}
              data-testid="login-toggle-password"
              onClick={onToggleShowPassword}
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
          loading={loading}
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
          onClick={onSwitchRegister}
          className="font-semibold text-brand hover:underline"
        >
          Đăng ký
        </button>
      </div>
    </form>
  )
}
