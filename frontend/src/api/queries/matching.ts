import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiRequest } from '@/shared/api/httpClient'
import type { components } from '@/api/schema'
import { AUTH_ME_QUERY_KEY } from './auth'

export type MatchingTableRow = components['schemas']['MatchingTableRow']
export type MatchingTableResponse = components['schemas']['MatchingTableResponse']
export type MatchedShopeeItem = components['schemas']['MatchedShopeeItem'] & {
  images?: string[]
}
export type CropBoxSchema = components['schemas']['CropBoxSchema']

export interface DetectedBoundingBox {
  x: number
  y: number
  w: number
  h: number
  score?: number
  label?: string
}

export interface DetectBoxesRequest {
  tiktok_product_id?: string
  video_id?: string
  image_index?: number
  account_id?: string | null
  target_machine_id?: string | null
}

export interface DetectBoxesResponse {
  image_url: string
  cached: boolean
  boxes: DetectedBoundingBox[]
}

export interface ShopeeItemImagesResponse {
  shop_id: string
  item_id: string
  images: string[]
  source: string
}

function clampUnit(n: number): number {
  if (!Number.isFinite(n)) return 0
  return Math.max(0, Math.min(1, Number(n.toFixed(4))))
}

export function normalizeDetectedBoxes(raw: Record<string, unknown> | null | undefined): DetectBoxesResponse {
  const imageUrl = typeof raw?.image_url === 'string' ? raw.image_url : ''
  const cached = Boolean(raw?.cached)
  const imgW = typeof raw?.img_w === 'number' && raw.img_w > 0 ? raw.img_w : 0
  const imgH = typeof raw?.img_h === 'number' && raw.img_h > 0 ? raw.img_h : 0
  const rawBoxes = Array.isArray(raw?.boxes) ? (raw.boxes as Record<string, unknown>[]) : []
  const boxes: DetectedBoundingBox[] = []

  for (const b of rawBoxes) {
    if (!b || typeof b !== 'object') continue
    let x = 0
    let y = 0
    let w = 0
    let h = 0

    const hasNormalizedLT =
      typeof b.left === 'number' &&
      typeof b.top === 'number' &&
      typeof b.width === 'number' &&
      typeof b.height === 'number' &&
      b.left <= 1 &&
      b.top <= 1 &&
      b.width <= 1 &&
      b.height <= 1

    if (hasNormalizedLT) {
      x = Number(b.left)
      y = Number(b.top)
      w = Number(b.width)
      h = Number(b.height)
    } else if (
      typeof b.x === 'number' &&
      typeof b.y === 'number' &&
      typeof b.w === 'number' &&
      typeof b.h === 'number'
    ) {
      if (b.x <= 1 && b.y <= 1 && b.w <= 1 && b.h <= 1) {
        x = b.x
        y = b.y
        w = b.w
        h = b.h
      } else if (imgW > 0 && imgH > 0) {
        x = b.x / imgW
        y = b.y / imgH
        w = b.w / imgW
        h = b.h / imgH
      }
    }

    const cx = clampUnit(x)
    const cy = clampUnit(y)
    const cw = clampUnit(Math.min(w, 1 - cx))
    const ch = clampUnit(Math.min(h, 1 - cy))
    if (cw <= 0.01 || ch <= 0.01) continue

    boxes.push({
      x: cx,
      y: cy,
      w: cw,
      h: ch,
      score: typeof b.score === 'number' ? b.score : undefined,
      label: typeof b.label === 'string' ? b.label : undefined,
    })
  }

  return { image_url: imageUrl, cached, boxes }
}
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
  return useMutation<
    Record<string, unknown>,
    Error,
    { match_ids?: string[]; tiktok_product_id?: string | null; restore?: boolean }
  >({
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

export function useDetectImageBoxes() {
  return useMutation<DetectBoxesResponse, Error, DetectBoxesRequest>({
    mutationFn: async (body) => {
      const raw = await apiRequest<Record<string, unknown>>('/matching/detect-boxes', {
        method: 'POST',
        body,
      })
      return normalizeDetectedBoxes(raw)
    },
  })
}

export async function fetchShopeeItemImages(
  shopId: string,
  itemId: string
): Promise<ShopeeItemImagesResponse> {
  const raw = await apiRequest<Record<string, unknown>>(
    `/matching/shopee-item/${encodeURIComponent(String(shopId))}/${encodeURIComponent(String(itemId))}/images`
  )
  return {
    shop_id: String(raw?.shop_id ?? shopId),
    item_id: String(raw?.item_id ?? itemId),
    images: Array.isArray(raw?.images) ? (raw.images as string[]).filter(Boolean) : [],
    source: typeof raw?.source === 'string' ? raw.source : 'db',
  }
}
