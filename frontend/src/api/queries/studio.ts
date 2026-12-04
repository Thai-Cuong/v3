import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiRequest } from '@/shared/api/httpClient'
import type { components } from '@/api/schema'

export type StudioVideoItem = components['schemas']['StudioVideoItem']
export type StudioVideoListResponse = components['schemas']['StudioVideoListResponse']
export type MixPresetItem = components['schemas']['MixPresetItem']
export type MixPresetListResponse = components['schemas']['MixPresetListResponse']
export type CreateMixPresetRequest = components['schemas']['CreateMixPresetRequest']
export type UpdateMixPresetRequest = components['schemas']['UpdateMixPresetRequest']
export type DeleteMixPresetResponse = components['schemas']['DeleteMixPresetResponse']
export type ApplyMixBulkRequest = components['schemas']['ApplyMixBulkRequest']
export type ApplyMixBulkResponse = components['schemas']['ApplyMixBulkResponse']
export type TestPresetRequest = components['schemas']['TestPresetRequest']
export type RenderJobResultItem = components['schemas']['RenderJobResultItem']

export interface StudioVideosParams {
  page?: number
  page_size?: number
  mix_status?: string
  search?: string
}

export const STUDIO_QUERY_KEYS = {
  root: ['studio'] as const,
  videosRoot: ['studio', 'videos'] as const,
  videos: (params: StudioVideosParams) =>
    [
      'studio',
      'videos',
      params.page ?? 1,
      params.page_size ?? 20,
      params.mix_status ?? '',
      (params.search ?? '').trim(),
    ] as const,
  presets: ['studio', 'presets'] as const,
}

export function useStudioVideos(params: StudioVideosParams = {}, enabled = true) {
  const page = params.page ?? 1
  const pageSize = params.page_size ?? 20
  const mixStatus = (params.mix_status ?? '').trim()
  const search = (params.search ?? '').trim()

  return useQuery<StudioVideoListResponse>({
    queryKey: STUDIO_QUERY_KEYS.videos({
      page,
      page_size: pageSize,
      mix_status: mixStatus,
      search,
    }),
    queryFn: async () => {
      const qs = new URLSearchParams()
      qs.set('page', String(page))
      qs.set('page_size', String(pageSize))
      if (mixStatus && mixStatus !== 'ALL') qs.set('mix_status', mixStatus)
      if (search) qs.set('search', search)
      const res = await apiRequest<Partial<StudioVideoListResponse>>(
        `/studio/videos?${qs.toString()}`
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
        counts: res?.counts && typeof res.counts === 'object' ? res.counts : {},
      }
    },
    enabled,
  })
}

export function useStudioPresets(enabled = true) {
  return useQuery<MixPresetListResponse>({
    queryKey: STUDIO_QUERY_KEYS.presets,
    queryFn: async () => {
      const res = await apiRequest<Partial<MixPresetListResponse>>('/studio/presets')
      const items = Array.isArray(res?.items) ? res.items : []
      return {
        items,
        total: typeof res?.total === 'number' ? res.total : items.length,
      }
    },
    enabled,
  })
}

export function useCreateStudioPreset() {
  const qc = useQueryClient()
  return useMutation<MixPresetItem, Error, Partial<CreateMixPresetRequest> & { name: string }>({
    mutationFn: (body) =>
      apiRequest<MixPresetItem>('/studio/presets', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: STUDIO_QUERY_KEYS.presets })
    },
  })
}

export function useUpdateStudioPreset() {
  const qc = useQueryClient()
  return useMutation<MixPresetItem, Error, { presetId: string; body: UpdateMixPresetRequest }>({
    mutationFn: ({ presetId, body }) =>
      apiRequest<MixPresetItem>(`/studio/presets/${encodeURIComponent(presetId)}`, {
        method: 'PATCH',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: STUDIO_QUERY_KEYS.presets })
    },
  })
}

export function useDeleteStudioPreset() {
  const qc = useQueryClient()
  return useMutation<DeleteMixPresetResponse, Error, string>({
    mutationFn: (presetId) =>
      apiRequest<DeleteMixPresetResponse>(`/studio/presets/${encodeURIComponent(presetId)}`, {
        method: 'DELETE',
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: STUDIO_QUERY_KEYS.presets })
    },
  })
}

export function useResetDefaultPresets() {
  const qc = useQueryClient()
  return useMutation<MixPresetListResponse, Error, void>({
    mutationFn: () =>
      apiRequest<MixPresetListResponse>('/studio/presets/reset-defaults', {
        method: 'POST',
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: STUDIO_QUERY_KEYS.presets })
    },
  })
}

export function useApplyMixBulk() {
  const qc = useQueryClient()
  return useMutation<ApplyMixBulkResponse, Error, ApplyMixBulkRequest>({
    mutationFn: (body) =>
      apiRequest<ApplyMixBulkResponse>('/studio/mix/apply-bulk', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: STUDIO_QUERY_KEYS.videosRoot })
      void qc.invalidateQueries({ queryKey: ['library'] })
      void qc.invalidateQueries({ queryKey: ['publishing'] })
    },
  })
}

export function useTestMixPreset() {
  const qc = useQueryClient()
  return useMutation<RenderJobResultItem, Error, TestPresetRequest>({
    mutationFn: (body) =>
      apiRequest<RenderJobResultItem>('/studio/mix/test-preset', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: STUDIO_QUERY_KEYS.videosRoot })
      void qc.invalidateQueries({ queryKey: ['library'] })
    },
  })
}
