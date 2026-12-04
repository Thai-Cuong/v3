import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiRequest } from '@/shared/api/httpClient'
import type { components } from '@/api/schema'
import { AUTH_ME_QUERY_KEY } from './auth'
import { MATCHING_QUERY_KEYS } from './matching'

export type LibraryVideoItem = components['schemas']['LibraryVideoItem']
export type LibraryVideoListResponse = components['schemas']['LibraryVideoListResponse']
export type LibraryVideoProductItem = components['schemas']['LibraryVideoProductItem']
export type RefreshVideoUrlRequest = components['schemas']['RefreshVideoUrlRequest']
export type RefreshVideoUrlResponse = components['schemas']['RefreshVideoUrlResponse']
export type DownloadJobItem = components['schemas']['DownloadJobItem']
export type DownloadJobListResponse = components['schemas']['DownloadJobListResponse']
export type CreateDownloadsRequest = components['schemas']['CreateDownloadsRequest']
export type CreateDownloadsResponse = components['schemas']['CreateDownloadsResponse']
export type QuickRunRequest = components['schemas']['QuickRunRequest']
export type QuickRunResponse = components['schemas']['QuickRunResponse']

export interface LibraryVideosParams {
  page?: number
  page_size?: number
  channel?: string
  downloaded?: string
  mapping?: string
  search?: string
}

export interface DownloadsListParams {
  page?: number
  page_size?: number
  status?: string
}

export const LIBRARY_QUERY_KEYS = {
  root: ['library'] as const,
  videos: (params: LibraryVideosParams) =>
    [
      'library',
      'videos',
      params.page ?? 1,
      params.page_size ?? 20,
      params.channel ?? '',
      params.downloaded ?? '',
      params.mapping ?? '',
      (params.search ?? '').trim(),
    ] as const,
}

export const DOWNLOADS_QUERY_KEYS = {
  root: ['downloads'] as const,
  list: (params: DownloadsListParams = {}) =>
    ['downloads', 'list', params.page ?? 1, params.page_size ?? 20, params.status ?? ''] as const,
}

export function useLibraryVideos(params: LibraryVideosParams = {}, enabled = true) {
  const page = params.page ?? 1
  const pageSize = params.page_size ?? 20
  const channel = (params.channel ?? '').trim()
  const downloaded = (params.downloaded ?? '').trim()
  const mapping = (params.mapping ?? '').trim()
  const search = (params.search ?? '').trim()

  return useQuery<LibraryVideoListResponse>({
    queryKey: LIBRARY_QUERY_KEYS.videos({
      page,
      page_size: pageSize,
      channel,
      downloaded,
      mapping,
      search,
    }),
    queryFn: async () => {
      const qs = new URLSearchParams()
      qs.set('page', String(page))
      qs.set('page_size', String(pageSize))
      if (channel) qs.set('channel', channel)
      if (downloaded && downloaded !== 'all') qs.set('downloaded', downloaded)
      if (mapping && mapping !== 'all') qs.set('mapping', mapping)
      if (search) qs.set('search', search)
      const res = await apiRequest<Partial<LibraryVideoListResponse>>(
        `/library/videos?${qs.toString()}`
      )
      const items = Array.isArray(res?.items) ? res.items : []
      const total = typeof res?.total === 'number' ? res.total : items.length
      const resolvedPageSize = typeof res?.page_size === 'number' && res.page_size > 0 ? res.page_size : pageSize
      return {
        items,
        total,
        page: typeof res?.page === 'number' ? res.page : page,
        page_size: resolvedPageSize,
        total_pages:
          typeof res?.total_pages === 'number'
            ? res.total_pages
            : Math.max(1, Math.ceil(total / resolvedPageSize)),
      }
    },
    enabled,
  })
}

export function useRefreshLibraryVideoUrl() {
  const qc = useQueryClient()
  return useMutation<
    RefreshVideoUrlResponse,
    Error,
    { videoId: string; body?: Partial<RefreshVideoUrlRequest> }
  >({
    mutationFn: ({ videoId, body }) =>
      apiRequest<RefreshVideoUrlResponse>(
        `/library/videos/${encodeURIComponent(videoId)}/refresh`,
        {
          method: 'POST',
          body: body ?? {},
        }
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: LIBRARY_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: MATCHING_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}

export function useDownloads(params: DownloadsListParams = {}, enabled = true) {
  const page = params.page ?? 1
  const pageSize = params.page_size ?? 20
  const status = (params.status ?? '').trim()

  return useQuery<DownloadJobListResponse>({
    queryKey: DOWNLOADS_QUERY_KEYS.list({ page, page_size: pageSize, status }),
    queryFn: async () => {
      const qs = new URLSearchParams()
      qs.set('page', String(page))
      qs.set('page_size', String(pageSize))
      if (status) qs.set('status', status)
      const res = await apiRequest<Partial<DownloadJobListResponse>>(`/downloads?${qs.toString()}`)
      const items = Array.isArray(res?.items) ? res.items : []
      return {
        items,
        total: typeof res?.total === 'number' ? res.total : items.length,
        page: typeof res?.page === 'number' ? res.page : page,
        page_size: typeof res?.page_size === 'number' ? res.page_size : pageSize,
      }
    },
    enabled,
  })
}

export function useCreateDownloads() {
  const qc = useQueryClient()
  return useMutation<CreateDownloadsResponse, Error, Partial<CreateDownloadsRequest>>({
    mutationFn: (body) =>
      apiRequest<CreateDownloadsResponse>('/downloads', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: DOWNLOADS_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: LIBRARY_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: ['studio', 'videos'] })
    },
  })
}

export function useRetryDownload() {
  const qc = useQueryClient()
  return useMutation<DownloadJobItem, Error, string>({
    mutationFn: (downloadId) =>
      apiRequest<DownloadJobItem>(`/downloads/${encodeURIComponent(downloadId)}/retry`, {
        method: 'POST',
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: DOWNLOADS_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: LIBRARY_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: ['studio', 'videos'] })
    },
  })
}

export function useQuickRunPipeline() {
  const qc = useQueryClient()
  return useMutation<QuickRunResponse, Error, Partial<QuickRunRequest> & { video_id: string }>({
    mutationFn: (body) =>
      apiRequest<QuickRunResponse>('/pipeline/quick-run', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: LIBRARY_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: DOWNLOADS_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: ['studio', 'videos'] })
      void qc.invalidateQueries({ queryKey: ['publishing'] })
    },
  })
}
