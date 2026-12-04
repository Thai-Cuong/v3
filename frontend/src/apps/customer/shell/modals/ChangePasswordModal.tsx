import React, { useState } from 'react'
import { AlertCircle, KeyRound } from 'lucide-react'
import { useChangePasswordMutation } from '@/api/queries/auth'
import { ApiError } from '@/shared/api/httpClient'
import { Button, Dialog, FormField, Input } from '@/shared/ui'
import { useShellUI } from '../ShellUIProvider'

export function ChangePasswordModal() {
  const { changePasswordModalOpen, closeChangePasswordModal, pushToast } = useShellUI()
  const changeMutation = useChangePasswordMutation()
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [errorMsg, setErrorMsg] = useState('')

  const handleClose = () => {
    setCurrentPassword('')
    setNewPassword('')
    setConfirmPassword('')
    setErrorMsg('')
    closeChangePasswordModal()
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setErrorMsg('')
    if (newPassword.length < 8) {
      setErrorMsg('Mật khẩu mới phải có ít nhất 8 ký tự.')
      return
    }
    if (newPassword !== confirmPassword) {
      setErrorMsg('Mật khẩu nhập lại không khớp.')
      return
    }
    try {
      const res = await changeMutation.mutateAsync({
        current_password: currentPassword,
        new_password: newPassword,
      })
      pushToast('success', res.message || 'Đổi mật khẩu thành công.')
      handleClose()
    } catch (err) {
      if (err instanceof ApiError) {
        setErrorMsg(err.message)
      } else {
        setErrorMsg(err instanceof Error ? err.message : 'Không thể đổi mật khẩu.')
      }
    }
  }

  return (
    <Dialog
      open={changePasswordModalOpen}
      onOpenChange={(open) => {
        if (!open) handleClose()
      }}
      title="Đổi mật khẩu"
      description="Sau khi đổi mật khẩu, các thiết bị khác sẽ tự động đăng xuất."
      size="sm"
    >
      <form
        onSubmit={handleSubmit}
        data-testid="change-password-modal"
        className="flex flex-col gap-3.5"
      >
        {errorMsg && (
          <div
            role="alert"
            data-testid="change-password-error"
            className="flex items-start gap-2 rounded-xl border border-red-200 bg-red-50/80 px-3 py-2.5 text-[12.5px] text-red-800"
          >
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-red-600" />
            <span>{errorMsg}</span>
          </div>
        )}

        <FormField label="Mật khẩu hiện tại" required>
          <Input
            type="password"
            required
            autoComplete="current-password"
            data-testid="change-password-current"
            placeholder="Nhập mật khẩu hiện tại"
            value={currentPassword}
            onChange={(e) => setCurrentPassword(e.target.value)}
          />
        </FormField>

        <FormField label="Mật khẩu mới" required hint="Ít nhất 8 ký tự">
          <Input
            type="password"
            required
            minLength={8}
            autoComplete="new-password"
            data-testid="change-password-new"
            placeholder="Nhập mật khẩu mới"
            value={newPassword}
            onChange={(e) => setNewPassword(e.target.value)}
          />
        </FormField>

        <FormField label="Nhập lại mật khẩu mới" required>
          <Input
            type="password"
            required
            minLength={8}
            autoComplete="new-password"
            data-testid="change-password-confirm"
            placeholder="Nhập lại mật khẩu mới"
            value={confirmPassword}
            onChange={(e) => setConfirmPassword(e.target.value)}
          />
        </FormField>

        <div className="mt-2 flex items-center justify-end gap-2">
          <Button type="button" variant="secondary" onClick={handleClose}>
            Hủy
          </Button>
          <Button
            type="submit"
            variant="primary"
            loading={changeMutation.isPending}
            data-testid="change-password-submit"
          >
            <KeyRound className="h-3.5 w-3.5" />
            <span>Đổi mật khẩu</span>
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
