import React from 'react'
import { Laptop } from 'lucide-react'
import { Button } from '@/shared/ui'
import { useCustomerAuth } from './CustomerAuthProvider'
import { useShellUI } from './ShellUIProvider'

export function DesktopNoticeBanner({ contextText }: { contextText: string }) {
  const { desktopOnline } = useCustomerAuth()
  const { openDesktopModal } = useShellUI()
  if (desktopOnline) return null

  return (
    <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50/75 px-4 py-3 text-[13px] text-amber-950">
      <div className="flex items-center gap-2.5 min-w-0">
        <Laptop className="h-4 w-4 shrink-0 text-amber-700" />
        <span className="min-w-0">
          <strong>App máy tính chưa kết nối.</strong> {contextText}
        </span>
      </div>
      <Button size="sm" variant="secondary" onClick={openDesktopModal}>
        Kết nối máy tính
      </Button>
    </div>
  )
}
