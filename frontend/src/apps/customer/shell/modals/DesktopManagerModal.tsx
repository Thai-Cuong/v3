import React, { useCallback, useEffect, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Check, Copy, Download, KeyRound, Laptop, Link2, RefreshCw, Trash2 } from 'lucide-react'
import {
  DESKTOP_QUERY_KEYS,
  useCreatePairCode,
  useDesktopDevices,
  useDesktopDownloadInfo,
  useRevokeDesktopDevice,
} from '@/api/queries/desktop'
import { fmtRelativeTime, safeExternalHttpUrl } from '@/shared/format'
import type { DesktopDeviceInfo } from '@/shared/types'
import { Button, ConfirmDialog, Dialog, StatusText } from '@/shared/ui'
import { useCustomerAuth } from '../CustomerAuthProvider'
import { useShellUI } from '../ShellUIProvider'

export function DesktopManagerModal() {
  const qc = useQueryClient()
  const { desktopOnline, desktopDevices, maxDesktopDevices } = useCustomerAuth()
  const { desktopModalOpen, closeDesktopModal, pushToast } = useShellUI()

  useDesktopDevices(desktopModalOpen)
  const downloadInfoQuery = useDesktopDownloadInfo(desktopModalOpen)
  const createPairCodeMutation = useCreatePairCode()
  const revokeDeviceMutation = useRevokeDesktopDevice()

  const [pairCode, setPairCode] = useState('')
  const [deepLink, setDeepLink] = useState('')
  const [secondsLeft, setSecondsLeft] = useState(0)
  const [copied, setCopied] = useState(false)
  const [showAddDevice, setShowAddDevice] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [revokeTarget, setRevokeTarget] = useState<DesktopDeviceInfo | null>(null)

  const handleGenerateCode = useCallback(async () => {
    try {
      const res = await createPairCodeMutation.mutateAsync()
      setPairCode(res.pair_code || res.code || '')
      setDeepLink(res.deep_link || '')
      setSecondsLeft(res.expires_in_sec || 300)
      setCopied(false)
    } catch (e: unknown) {
      pushToast('error', e instanceof Error ? e.message : 'Không lấy được mã kết nối')
    }
  }, [createPairCodeMutation, pushToast])

  useEffect(() => {
    if (!desktopModalOpen) {
      setShowAddDevice(false)
      return
    }
  }, [desktopModalOpen])

  const hasCountdown = secondsLeft > 0
  useEffect(() => {
    if (!desktopModalOpen || !pairCode || !hasCountdown) return
    const timer = window.setInterval(() => {
      setSecondsLeft((s) => (s > 0 ? s - 1 : 0))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [desktopModalOpen, pairCode, hasCountdown])

  const handleToggleAddDevice = () => {
    if (showAddDevice) {
      setShowAddDevice(false)
      return
    }
    setShowAddDevice(true)
    if (!pairCode || secondsLeft <= 0) {
      void handleGenerateCode()
    }
  }

  const handleCopy = async () => {
    if (!pairCode || secondsLeft <= 0) return
    try {
      await navigator.clipboard.writeText(pairCode)
      setCopied(true)
      pushToast('success', 'Đã sao chép mã kết nối')
    } catch {
      pushToast('warning', 'Không thể sao chép tự động, vui lòng bôi đen mã để sao chép.')
    }
  }

  const handleRefresh = async () => {
    setRefreshing(true)
    try {
      await qc.invalidateQueries({ queryKey: DESKTOP_QUERY_KEYS.devices })
    } finally {
      setRefreshing(false)
    }
  }

  const handleConfirmRevoke = async () => {
    if (!revokeTarget) return
    try {
      await revokeDeviceMutation.mutateAsync(revokeTarget.machine_id)
      pushToast('success', `Đã gỡ máy tính ${revokeTarget.hostname || revokeTarget.machine_id}`)
      setRevokeTarget(null)
    } catch (e: unknown) {
      pushToast('error', e instanceof Error ? e.message : 'Không thể gỡ máy tính')
    }
  }

  const fmtCountdown = (sec: number) => {
    const m = Math.floor(sec / 60)
    const s = sec % 60
    return `${m}:${String(s).padStart(2, '0')}`
  }

  const hasDevices = desktopDevices.length > 0
  const codeValid = Boolean(pairCode) && secondsLeft > 0
  const safeDeepLink = /^shopeevideo:\/\/pair\b/i.test(deepLink) ? deepLink : ''
  const rawDownloadUrl = downloadInfoQuery.data?.download_url || '/downloads/ShopeeVideo.exe'
  const downloadUrl =
    /^\/downloads\/[^\s"'<>]+$/.test(rawDownloadUrl)
      ? rawDownloadUrl
      : (safeExternalHttpUrl(rawDownloadUrl) ?? '/downloads/ShopeeVideo.exe')
  const downloadVersion = downloadInfoQuery.data?.version || ''
  const downloadFilename = downloadInfoQuery.data?.filename || 'ShopeeVideo.exe'
  const downloadLabel = `Tải ${downloadFilename}${downloadVersion ? ` (v${downloadVersion})` : ''}`

  const renderPairCodeBox = () => (
    <div
      className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-brand-border bg-brand-soft px-4 py-3"
      data-testid="desktop-pair-code-box"
    >
      <div>
        <div className="flex items-center gap-2 text-[12px] font-medium text-brand">
          <span>Mã kết nối (hiệu lực 5 phút)</span>
          {pairCode && (
            <span
              data-testid="desktop-pair-code-countdown"
              className="rounded bg-surface px-1.5 py-0.5 font-mono text-[11px] font-semibold text-ink tabular-nums"
            >
              {secondsLeft > 0 ? `Còn ${fmtCountdown(secondsLeft)}` : 'Đã hết hạn'}
            </span>
          )}
        </div>
        <div
          data-testid="desktop-pair-code-value"
          className="mt-0.5 font-mono text-[20px] font-bold tracking-wider text-ink tabular-nums"
        >
          {createPairCodeMutation.isPending ? 'Đang tạo...' : codeValid ? pairCode : '— — — —'}
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        {codeValid ? (
          <>
            {safeDeepLink && (
              <a
                href={safeDeepLink}
                data-testid="desktop-pair-deep-link"
                className="inline-flex h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg bg-brand px-3 text-[12.5px] font-medium text-white shadow-[0_1px_2px_rgba(224,67,34,0.22)] transition-colors hover:bg-brand-hover"
              >
                <Link2 className="h-3.5 w-3.5" />
                Mở app
              </a>
            )}
            <Button
              size="sm"
              variant="secondary"
              data-testid="desktop-pair-code-copy"
              onClick={() => void handleCopy()}
            >
              {copied ? <Check className="h-3.5 w-3.5 text-emerald-600" /> : <Copy className="h-3.5 w-3.5" />}
              {copied ? 'Đã sao chép' : 'Sao chép mã'}
            </Button>
          </>
        ) : (
          <Button
            size="sm"
            variant="primary"
            data-testid="desktop-generate-pair-code"
            loading={createPairCodeMutation.isPending}
            onClick={() => void handleGenerateCode()}
          >
            {pairCode ? 'Lấy mã mới' : 'Tạo mã'}
          </Button>
        )}
      </div>
    </div>
  )

  return (
    <>
      <Dialog
        open={desktopModalOpen}
        onOpenChange={(open) => {
          if (!open) closeDesktopModal()
        }}
        title="App máy tính (ShopeeVideo.exe)"
        description="Cài ShopeeVideo.exe trên máy tính để tải video, Mix video và đăng bài bằng mạng máy tính."
        size="lg"
        footer={
          <>
            <a
              href={downloadUrl}
              download
              data-testid="desktop-download-link"
              className="mr-auto inline-flex items-center gap-1.5 text-[12.5px] font-medium text-ink-secondary transition-colors hover:text-brand"
            >
              <Download className="h-3.5 w-3.5 text-brand" />
              {downloadLabel}
            </a>
            <Button
              variant="secondary"
              data-testid="desktop-refresh-btn"
              loading={refreshing}
              onClick={() => void handleRefresh()}
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Làm mới
            </Button>
            <Button variant="primary" onClick={closeDesktopModal}>
              Đóng
            </Button>
          </>
        }
      >
        <div data-testid="desktop-modal" className="flex flex-col gap-5">
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-line bg-surface-subtle/60 px-4 py-3.5">
            <div>
              <div className="text-[12.5px] text-ink-muted">Trạng thái</div>
              <div className="mt-1">
                <StatusText tone={desktopOnline ? 'success' : 'warning'}>
                  {desktopOnline
                    ? 'Đã kết nối'
                    : 'Mất kết nối — Hãy mở ShopeeVideo.exe trên máy tính'}
                </StatusText>
              </div>
            </div>
            <Button
              size="sm"
              variant="secondary"
              data-testid="desktop-toggle-add-device"
              loading={createPairCodeMutation.isPending}
              onClick={handleToggleAddDevice}
            >
              <KeyRound className="h-3.5 w-3.5" />
              {showAddDevice ? 'Ẩn mã kết nối' : 'Kết nối máy mới'}
            </Button>
          </div>

          {(showAddDevice || !hasDevices) && renderPairCodeBox()}

          <div>
            <h3 className="mb-2.5 text-[13px] font-semibold text-ink">
              Máy tính đã kết nối ({desktopDevices.length}/{maxDesktopDevices})
            </h3>
            {hasDevices ? (
              <div className="divide-y divide-line-subtle overflow-hidden rounded-xl border border-line">
                {desktopDevices.map((d) => (
                  <div
                    key={d.machine_id}
                    data-testid={`desktop-device-row-${d.machine_id}`}
                    className="flex flex-wrap items-center justify-between gap-3 bg-surface px-4 py-3"
                  >
                    <div className="flex min-w-0 items-center gap-3">
                      <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-line bg-surface-subtle text-ink-secondary">
                        <Laptop className="h-4 w-4" />
                      </div>
                      <div className="min-w-0">
                        <div className="truncate text-[13.5px] font-semibold text-ink">
                          {d.hostname || d.machine_id}
                        </div>
                        <div className="truncate text-[12px] text-ink-muted">
                          {d.os_label || 'Windows'}
                          {d.app_version ? ` · v${d.app_version}` : ''} · ID {d.machine_id}
                        </div>
                      </div>
                    </div>

                    <div className="flex items-center gap-4 text-right">
                      <StatusText tone={d.online ? 'success' : 'neutral'}>
                        <span data-testid={`desktop-device-status-${d.machine_id}`}>
                          {d.online ? 'Đã kết nối' : 'Mất kết nối'}
                        </span>
                      </StatusText>
                      {(d.last_seen_at || d.connected_at) && (
                        <span className="font-mono text-[11.5px] text-ink-muted">
                          {fmtRelativeTime(d.last_seen_at || d.connected_at)}
                        </span>
                      )}
                      <button
                        type="button"
                        data-testid={`desktop-device-revoke-${d.machine_id}`}
                        onClick={() => setRevokeTarget(d)}
                        title="Gỡ máy tính khỏi tài khoản"
                        className="inline-flex h-7 items-center gap-1 rounded-md border border-transparent px-2 text-[12px] font-medium text-ink-muted transition-colors hover:border-red-200 hover:bg-red-50 hover:text-red-600"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                        Gỡ
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <div className="rounded-xl border border-dashed border-line bg-surface-subtle/40 px-4 py-4 text-[12.5px] text-ink-muted">
                Chưa có máy tính nào kết nối. Tải <strong>ShopeeVideo.exe</strong> bên dưới, mở lên rồi bấm "Mở app" hoặc nhập mã trên.
              </div>
            )}
          </div>
        </div>
      </Dialog>

      <ConfirmDialog
        open={Boolean(revokeTarget)}
        onOpenChange={(open) => {
          if (!open) setRevokeTarget(null)
        }}
        title="Gỡ máy tính này?"
        description={`Máy "${revokeTarget?.hostname || revokeTarget?.machine_id || ''}" sẽ bị ngắt kết nối. Bạn cần kết nối lại nếu muốn dùng tiếp.`}
        confirmLabel="Gỡ máy tính"
        danger
        loading={revokeDeviceMutation.isPending}
        onConfirm={handleConfirmRevoke}
      />
    </>
  )
}
