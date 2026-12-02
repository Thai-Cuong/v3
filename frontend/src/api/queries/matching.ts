import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiRequest } from '@/api/client'
import type { components } from '@/api/schema'
import { AUTH_ME_QUERY_KEY } from './auth'

export type MatchingTableRow = components['schemas']['MatchingTableRow']
export type MatchingTableResponse = components['schemas']['MatchingTableResponse']
export type MatchedShopeeItem = components['schemas']['MatchedShopeeItem']
export type CropBoxSchema = components['schemas']['CropBoxSchema']
export type MatchingSearchRequest = components['schemas']['MatchingSearchRequest']
export type MatchingSearchResponse = components['schemas']['MatchingSearchResponse']
export type BulkAutoMatchRequest = components['schemas']['BulkAutoMatchRequest']
export type BulkAutoMatchStatusResponse = components['schemas']['BulkAutoMatchStatusResponse']
export type RefreshCommissionsRequest = components['schemas']['RefreshCommissionsRequest']
export type RefreshCommissionsResponse = components['schemas']['RefreshCommissionsResponse']
export type ConfirmMatchRequest = components['schemas']['ConfirmMatchRequest']
export type BulkConfirmMatchesRequest = components['schemas']['BulkConfirmMatchesRequest']
export type RejectMatchesRequest = components['schemas']['RejectMatchesRequest']
export type SaveMatchShopeeItem = components['schemas']['SaveMatchShopeeItem']
export type SaveProductMatchesRequest = components['schemas']['SaveProductMatchesRequest']
export type SaveProductMatchesResponse = components['schemas']['SaveProductMatchesResponse']
export type RefreshProductMediaRequest = components['schemas']['RefreshProductMediaRequest']
export type RefreshProductMediaResponse = components['schemas']['RefreshProductMediaResponse']

export interface MatchingTableParams {
  page?: number
  page_size?: number
  status?: string
  sort?: string
  search?: string
}

export const MATCHING_QUERY_KEYS = {
  root: ['matching'] as const,
  table: (params: MatchingTableParams) =>
    [
      'matching',
      'table',
      params.page ?? 1,
      params.page_size ?? 20,
      params.status ?? '',
      params.sort ?? '',
      (params.search ?? '').trim(),
    ] as const,
  bulkStatus: ['matching', 'bulk-status'] as const,
}

export function useMatchingTable(params: MatchingTableParams = {}, enabled = true) {
  const page = params.page ?? 1
  const pageSize = params.page_size ?? 20
  const status = (params.status ?? '').trim()
  const sort = (params.sort ?? '').trim()
  const search = (params.search ?? '').trim()

  return useQuery<MatchingTableResponse>({
    queryKey: MATCHING_QUERY_KEYS.table({
      page,
      page_size: pageSize,
      status,
      sort,
      search,
    }),
    queryFn: async () => {
      const qs = new URLSearchParams()
      qs.set('page', String(page))
      qs.set('page_size', String(pageSize))
      if (status && status !== 'ALL') qs.set('status', status)
      if (sort && sort !== 'default') qs.set('sort', sort)
      if (search) qs.set('search', search)
      const res = await apiRequest<Partial<MatchingTableResponse>>(
        `/matching/table?${qs.toString()}`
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

export function useMatchingBulkStatus(enabled = false, refetchInterval: number | false = false) {
  return useQuery<BulkAutoMatchStatusResponse>({
    queryKey: MATCHING_QUERY_KEYS.bulkStatus,
    queryFn: async () => {
      const res = await apiRequest<Partial<BulkAutoMatchStatusResponse>>('/matching/bulk-status')
      return {
        running: Boolean(res?.running),
        total: typeof res?.total === 'number' ? res.total : 0,
        processed: typeof res?.processed === 'number' ? res.processed : 0,
        auto_confirmed: typeof res?.auto_confirmed === 'number' ? res.auto_confirmed : 0,
        review_needed: typeof res?.review_needed === 'number' ? res.review_needed : 0,
        errors: typeof res?.errors === 'number' ? res.errors : 0,
        updated_at: typeof res?.updated_at === 'string' ? res.updated_at : '',
      }
    },
    enabled,
    refetchInterval,
  })
}

export function useSearchMatchingProducts() {
  const qc = useQueryClient()
  return useMutation<MatchingSearchResponse, Error, Partial<MatchingSearchRequest>>({
    mutationFn: (body) =>
      apiRequest<MatchingSearchResponse>('/matching/search', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}

export function useBulkAutoMatch() {
  const qc = useQueryClient()
  return useMutation<BulkAutoMatchStatusResponse, Error, Partial<BulkAutoMatchRequest>>({
    mutationFn: (body) =>
      apiRequest<BulkAutoMatchStatusResponse>('/matching/bulk-auto', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: MATCHING_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}

export function useRefreshCommissions() {
  const qc = useQueryClient()
  return useMutation<RefreshCommissionsResponse, Error, RefreshCommissionsRequest>({
    mutationFn: (body) =>
      apiRequest<RefreshCommissionsResponse>('/matching/refresh-commissions', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: MATCHING_QUERY_KEYS.root })
    },
  })
}

export function useConfirmMatch() {
  const qc = useQueryClient()
  return useMutation<Record<string, unknown>, Error, ConfirmMatchRequest>({
    mutationFn: (body) =>
      apiRequest<Record<string, unknown>>('/matching/confirm', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: MATCHING_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: ['library'] })
    },
  })
}

export function useBulkConfirmMatches() {
  const qc = useQueryClient()
  return useMutation<Record<string, unknown>, Error, BulkConfirmMatchesRequest>({
    mutationFn: (body) =>
      apiRequest<Record<string, unknown>>('/matching/bulk-confirm', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: MATCHING_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: ['library'] })
    },
  })
}

export function useRejectMatches() {
  const qc = useQueryClient()
  return useMutation<Record<string, unknown>, Error, RejectMatchesRequest>({
    mutationFn: (body) =>
      apiRequest<Record<string, unknown>>('/matching/reject', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: MATCHING_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: ['library'] })
    },
  })
}

export function useSaveProductMatches() {
  const qc = useQueryClient()
  return useMutation<
    SaveProductMatchesResponse,
    Error,
    { productId: string; body: SaveProductMatchesRequest }
  >({
    mutationFn: ({ productId, body }) =>
      apiRequest<SaveProductMatchesResponse>(
        `/matching/${encodeURIComponent(productId)}/save-matches`,
        {
          method: 'POST',
          body,
        }
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: MATCHING_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: ['library'] })
    },
  })
}

export function useRefreshProductMedia() {
  const qc = useQueryClient()
  return useMutation<
    RefreshProductMediaResponse,
    Error,
    string | { productId: string; targetMachineId?: string }
  >({
    mutationFn: (input) => {
      const productId = typeof input === 'string' ? input : input.productId
      const targetMachineId = typeof input === 'string' ? undefined : input.targetMachineId
      const body: RefreshProductMediaRequest = targetMachineId
        ? { target_machine_id: targetMachineId }
        : {}
      return apiRequest<RefreshProductMediaResponse>(
        `/matching/products/${encodeURIComponent(productId)}/refresh-media`,
        {
          method: 'POST',
          body,
        }
      )
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: MATCHING_QUERY_KEYS.root })
    },
  })
}
