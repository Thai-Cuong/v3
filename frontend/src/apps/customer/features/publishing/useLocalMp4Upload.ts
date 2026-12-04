import type React from 'react'
import { useMemo, useState } from 'react'
import { useDesktopDevices } from '@/api/queries/desktop'
import {
  DEFAULT_LOCAL_PREVIEW_BASE,
  normalizeBase,
  probeLocalDesktopHealth,
  uploadLocalVideo,
  type LocalImportResult,
} from '@/shared/localPreview'

export type LocalUploadInfo = LocalImportResult & { file_name: string; machine_id?: string }

export function useLocalMp4Upload({
  enabled,
  ctxDesktopOnline,
  ctxPreviewToken,
  ctxPreviewAddr,
  pushToast,
  onUploaded,
}: {
  enabled: boolean
  ctxDesktopOnline: boolean
  ctxPreviewToken: string
  ctxPreviewAddr: string
  pushToast: (tone: 'success' | 'warning' | 'error' | 'info', msg: string) => void
  onUploaded: (info: LocalUploadInfo) => void
}) {
  const [uploadingLocalMp4, setUploadingLocalMp4] = useState(false)
  const [localUploadInfo, setLocalUploadInfo] = useState<LocalUploadInfo | null>(null)
  const [localUploadError, setLocalUploadError] = useState('')

  const desktopDevicesQuery = useDesktopDevices(enabled)
  const activeOnlineDevice = useMemo(
    () => (desktopDevicesQuery.data?.items ?? []).find((d) => d.online) ?? null,
    [desktopDevicesQuery.data?.items]
  )
  const localDesktopOnline = activeOnlineDevice !== null || ctxDesktopOnline
  const localPreviewToken = activeOnlineDevice?.preview_token || ctxPreviewToken
  const localPreviewAddr =
    activeOnlineDevice?.preview_addr || ctxPreviewAddr || DEFAULT_LOCAL_PREVIEW_BASE

  const resetLocalUpload = () => {
    setLocalUploadInfo(null)
    setLocalUploadError('')
    setUploadingLocalMp4(false)
  }

  const handleLocalMp4Pick = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    setLocalUploadError('')
    if (!localDesktopOnline || !localPreviewToken) {
      const msg = 'Vui lòng mở App máy tính (ShopeeVideo.exe) trước khi tải file MP4 từ máy.'
      setLocalUploadError(msg)
      pushToast('warning', msg)
      return
    }
    setUploadingLocalMp4(true)
    try {
      const onlineDevices = (desktopDevicesQuery.data?.items ?? []).filter((d) => d.online)
      let uploadToken = localPreviewToken
      let uploadAddr = localPreviewAddr
      let uploadMachineId = activeOnlineDevice?.machine_id || ''

      // Trap #1 guard: auto-detect which PC's ShopeeVideo.exe is running locally on THIS browser machine
      if (onlineDevices.length > 0) {
        const candidateBases = Array.from(
          new Set([
            ...onlineDevices.map((d) =>
              normalizeBase(d.preview_addr || DEFAULT_LOCAL_PREVIEW_BASE)
            ),
            DEFAULT_LOCAL_PREVIEW_BASE,
          ])
        )
        let probedMachineId = ''
        let probedBase = ''
        for (const candidate of candidateBases) {
          const probe = await probeLocalDesktopHealth(candidate)
          if (probe.ok) {
            probedBase = probe.base
            probedMachineId = probe.machine_id
            break
          }
        }
        if (probedMachineId) {
          const matched = onlineDevices.find((d) => d.machine_id === probedMachineId)
          if (!matched || !matched.preview_token) {
            throw new Error(
              'App ShopeeVideo.exe trên máy tính này chưa kết nối với tài khoản hiện tại. Vui lòng ghép nối máy này trước khi tải MP4.'
            )
          }
          uploadToken = matched.preview_token
          uploadAddr = probedBase || matched.preview_addr || DEFAULT_LOCAL_PREVIEW_BASE
          uploadMachineId = matched.machine_id
        } else if (onlineDevices.length > 1) {
          throw new Error(
            'Bạn đang kết nối nhiều máy tính nhưng không nhận diện được ShopeeVideo.exe cục bộ trên máy này. Hãy cập nhật và mở ShopeeVideo.exe v3.0.0 trên máy này.'
          )
        }
      }

      const res = await uploadLocalVideo(file, uploadToken, uploadAddr)
      const info: LocalUploadInfo = {
        ...res,
        file_name: file.name,
        machine_id: uploadMachineId || undefined,
      }
      setLocalUploadInfo(info)
      onUploaded(info)
      pushToast('success', `Đã tải "${file.name}" vào máy tính (${res.asset_id})`)
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err)
      setLocalUploadError(msg)
      pushToast('error', msg)
    } finally {
      setUploadingLocalMp4(false)
    }
  }

  return {
    uploadingLocalMp4,
    localUploadInfo,
    setLocalUploadInfo,
    localUploadError,
    setLocalUploadError,
    resetLocalUpload,
    handleLocalMp4Pick,
  }
}
