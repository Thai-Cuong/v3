import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiRequest } from '@/shared/api/httpClient'
import type { components } from '@/api/schema'
import { AUTH_ME_QUERY_KEY } from './auth'

export type DesktopDeviceItem = components['schemas']['DesktopDeviceItem']
export type DesktopDevicesListResponse = components['schemas']['DesktopDevicesListResponse']
export type DesktopDownloadInfoResponse = components['schemas']['DesktopDownloadInfoResponse']
export type PairCodeResponse = components['schemas']['PairCodeResponse']
export type DesktopDeviceDeleteResponse = components['schemas']['DesktopDeviceDeleteResponse']

export const DESKTOP_QUERY_KEYS = {
  root: ['desktop'] as const,
  devices: ['desktop', 'devices'] as const,
  downloadInfo: ['desktop', 'download-info'] as const,
}

export function useDesktopDevices(enabled = true) {
  return useQuery<DesktopDevicesListResponse>({
    queryKey: DESKTOP_QUERY_KEYS.devices,
    queryFn: async () => {
      const data = await apiRequest<Partial<DesktopDevicesListResponse> & { devices?: DesktopDeviceItem[] }>(
        '/desktop/devices'
      )
      const items = Array.isArray(data?.items)
        ? data.items
        : Array.isArray(data?.devices)
          ? data.devices
          : []
      return {
        items,
        max_desktop_devices: typeof data?.max_desktop_devices === 'number' ? data.max_desktop_devices : 1,
      }
    },
    enabled,
  })
}

export function useDesktopDownloadInfo(enabled = true) {
  return useQuery<DesktopDownloadInfoResponse>({
    queryKey: DESKTOP_QUERY_KEYS.downloadInfo,
    queryFn: () => apiRequest<DesktopDownloadInfoResponse>('/desktop/download-info'),
    enabled,
    staleTime: 5 * 60_000,
  })
}

export function useCreatePairCode() {
  return useMutation<PairCodeResponse, Error, void>({
    mutationFn: () =>
      apiRequest<PairCodeResponse>('/desktop/pair-code', {
        method: 'POST',
      }),
  })
}

export function useRevokeDesktopDevice() {
  const qc = useQueryClient()
  return useMutation<DesktopDeviceDeleteResponse, Error, string>({
    mutationFn: (machineId) =>
      apiRequest<DesktopDeviceDeleteResponse>(`/desktop/devices/${encodeURIComponent(machineId)}`, {
        method: 'DELETE',
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: DESKTOP_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}
