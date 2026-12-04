import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiRequest } from '@/shared/api/httpClient'
import type { components } from '@/api/schema'
import { AUTH_ME_QUERY_KEY } from './auth'

export type ChannelItem = components['schemas']['ChannelItem']
export type ChannelListResponse = components['schemas']['ChannelListResponse']
export type CreateChannelRequest = components['schemas']['CreateChannelRequest']
export type UpdateChannelRequest = components['schemas']['UpdateChannelRequest']
export type DeleteChannelResponse = components['schemas']['DeleteChannelResponse']
export type BulkImportChannelsRequest = components['schemas']['BulkImportChannelsRequest']
export type BulkImportChannelsResponse = components['schemas']['BulkImportChannelsResponse']
export type BulkArchiveChannelsRequest = components['schemas']['BulkArchiveChannelsRequest']
export type BulkArchiveChannelsResponse = components['schemas']['BulkArchiveChannelsResponse']
export type FallbackCookieResponse = components['schemas']['FallbackCookieResponse']
export type UpdateFallbackCookieRequest = components['schemas']['UpdateFallbackCookieRequest']
export type CrawlChannelRequest = components['schemas']['CrawlChannelRequest']
export type CrawlChannelResponse = components['schemas']['CrawlChannelResponse']

export interface ChannelsListParams {
  include_archived?: boolean
  search?: string
}

export const CHANNELS_QUERY_KEYS = {
  root: ['channels'] as const,
  listRoot: ['channels', 'list'] as const,
  list: (includeArchived = false, search = '') =>
    ['channels', 'list', includeArchived, search] as const,
  fallbackCookie: ['channels', 'fallback-cookie'] as const,
}

export function useChannels(params: ChannelsListParams = {}, enabled = true) {
  const includeArchived = Boolean(params.include_archived)
  const search = (params.search ?? '').trim()

  return useQuery<ChannelListResponse>({
    queryKey: CHANNELS_QUERY_KEYS.list(includeArchived, search),
    queryFn: async () => {
      const qs = new URLSearchParams()
      if (includeArchived) qs.set('include_archived', 'true')
      if (search) qs.set('search', search)
      const suffix = qs.toString() ? `?${qs.toString()}` : ''
      const res = await apiRequest<Partial<ChannelListResponse>>(`/channels${suffix}`)
      const items = Array.isArray(res?.items) ? res.items : []
      return {
        items,
        total: typeof res?.total === 'number' ? res.total : items.length,
        active_count:
          typeof res?.active_count === 'number'
            ? res.active_count
            : items.filter((c) => !c.archived_at).length,
        max_tiktok_channels:
          typeof res?.max_tiktok_channels === 'number' ? res.max_tiktok_channels : 3,
        plan_expired: Boolean(res?.plan_expired),
        default_min_views:
          typeof res?.default_min_views === 'number' ? res.default_min_views : 0,
        default_only_with_products: Boolean(res?.default_only_with_products),
      }
    },
    enabled,
  })
}

export function useFallbackCookie(enabled = true) {
  return useQuery<FallbackCookieResponse>({
    queryKey: CHANNELS_QUERY_KEYS.fallbackCookie,
    queryFn: async () => {
      const res = await apiRequest<Partial<FallbackCookieResponse>>('/channels/fallback-cookie')
      return {
        has_cookie: Boolean(res?.has_cookie),
        preview: typeof res?.preview === 'string' ? res.preview : '',
        updated_at: res?.updated_at ?? null,
      }
    },
    enabled,
  })
}

export function usePutFallbackCookie() {
  const qc = useQueryClient()
  return useMutation<FallbackCookieResponse, Error, UpdateFallbackCookieRequest>({
    mutationFn: (body) =>
      apiRequest<FallbackCookieResponse>('/channels/fallback-cookie', {
        method: 'PUT',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: CHANNELS_QUERY_KEYS.fallbackCookie })
    },
  })
}

export function useCreateChannel() {
  const qc = useQueryClient()
  return useMutation<ChannelItem, Error, Partial<CreateChannelRequest> & { handle: string }>({
    mutationFn: (body) =>
      apiRequest<ChannelItem>('/channels', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: CHANNELS_QUERY_KEYS.listRoot })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}

export function useBulkImportChannels() {
  const qc = useQueryClient()
  return useMutation<
    BulkImportChannelsResponse,
    Error,
    Partial<BulkImportChannelsRequest> & { handles: string[] }
  >({
    mutationFn: (body) =>
      apiRequest<BulkImportChannelsResponse>('/channels/bulk-import', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: CHANNELS_QUERY_KEYS.listRoot })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}

export function useUpdateChannel() {
  const qc = useQueryClient()
  return useMutation<ChannelItem, Error, { channelId: string; body: UpdateChannelRequest }>({
    mutationFn: ({ channelId, body }) =>
      apiRequest<ChannelItem>(`/channels/${encodeURIComponent(channelId)}`, {
        method: 'PATCH',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: CHANNELS_QUERY_KEYS.listRoot })
    },
  })
}

export function useDeleteChannel() {
  const qc = useQueryClient()
  return useMutation<
    DeleteChannelResponse,
    Error,
    string | { channelId: string; hard?: boolean }
  >({
    mutationFn: (arg) => {
      const channelId = typeof arg === 'string' ? arg : arg.channelId
      const hard = typeof arg === 'string' ? false : Boolean(arg.hard)
      const qs = hard ? '?hard=true' : ''
      return apiRequest<DeleteChannelResponse>(
        `/channels/${encodeURIComponent(channelId)}${qs}`,
        {
          method: 'DELETE',
        }
      )
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: CHANNELS_QUERY_KEYS.listRoot })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}

export function useBulkArchiveChannels() {
  const qc = useQueryClient()
  return useMutation<BulkArchiveChannelsResponse, Error, BulkArchiveChannelsRequest>({
    mutationFn: (body) =>
      apiRequest<BulkArchiveChannelsResponse>('/channels/bulk-archive', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: CHANNELS_QUERY_KEYS.listRoot })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}

export function useCrawlChannel() {
  const qc = useQueryClient()
  return useMutation<
    CrawlChannelResponse,
    Error,
    { channelId: string; body?: CrawlChannelRequest }
  >({
    mutationFn: ({ channelId, body }) =>
      apiRequest<CrawlChannelResponse>(`/channels/${encodeURIComponent(channelId)}/crawl`, {
        method: 'POST',
        body: body ?? {},
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: CHANNELS_QUERY_KEYS.listRoot })
      void qc.invalidateQueries({ queryKey: ['library'] })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}
