import type { LibraryVideoItem } from '@/api/queries/library'
import type { AutoPrepareState } from '@/apps/customer/shell/JobTrayProvider'
import { ApiError } from '@/shared/api/httpClient'

export const SAVED_VIEWS_KEY = 'svs_library_saved_views_v3'

export type DownloadedFilter = 'all' | 'yes' | 'no' | 'mixed'
export type MappingFilter = 'all' | 'mapped' | 'unmapped' | 'has_products' | 'no_products'

export interface SavedView {
  id: string
  name: string
  builtin?: boolean
  channelFilter: string
  dlFilter: DownloadedFilter
  mapFilter: MappingFilter
  minViews: number
}

export const BUILTIN_VIEWS: SavedView[] = [
  {
    id: 'view_all',
    name: 'Tất cả',
    builtin: true,
    channelFilter: '',
    dlFilter: 'all',
    mapFilter: 'all',
    minViews: 0,
  },
  {
    id: 'view_ready',
    name: 'Sẵn sàng đăng',
    builtin: true,
    channelFilter: '',
    dlFilter: 'yes',
    mapFilter: 'mapped',
    minViews: 0,
  },
  {
    id: 'view_mixed',
    name: 'Đã Mix',
    builtin: true,
    channelFilter: '',
    dlFilter: 'mixed',
    mapFilter: 'all',
    minViews: 0,
  },
  {
    id: 'view_not_downloaded',
    name: 'Chưa tải MP4',
    builtin: true,
    channelFilter: '',
    dlFilter: 'no',
    mapFilter: 'all',
    minViews: 0,
  },
  {
    id: 'view_high_views',
    name: '> 100K xem',
    builtin: true,
    channelFilter: '',
    dlFilter: 'all',
    mapFilter: 'all',
    minViews: 100_000,
  },
]

export function resolveMappingMeta(video: LibraryVideoItem): {
  label: string
  tone: 'success' | 'info' | 'warning' | 'neutral'
  needsMapping: boolean
} {
  const products = Array.isArray(video.products) ? video.products : []
  if (products.length === 0 && !video.has_shop_product) {
    return { label: 'Không có giỏ', tone: 'neutral', needsMapping: false }
  }
  if (products.length === 0) {
    return { label: 'Chưa ghép', tone: 'warning', needsMapping: true }
  }
  const confirmed = products.filter((p) => (p.confirmed_match_count || 0) > 0).length
  if (confirmed === products.length) {
    return { label: 'Đã ghép', tone: 'success', needsMapping: false }
  }
  if (confirmed > 0) {
    return {
      label: `Ghép ${confirmed}/${products.length}`,
      tone: 'info',
      needsMapping: true,
    }
  }
  return { label: 'Chưa ghép', tone: 'warning', needsMapping: true }
}

export function resolveLocalMp4Badge(
  video: LibraryVideoItem,
  autoPrep?: AutoPrepareState
): {
  label: string
  tone: 'success' | 'info' | 'neutral' | 'danger'
  inProgress?: boolean
} {
  if (autoPrep) {
    if (autoPrep.stage === 'queued') {
      return { label: 'Đang chờ', tone: 'neutral', inProgress: true }
    }
    if (autoPrep.stage === 'downloading') {
      return { label: 'Đang tải', tone: 'info', inProgress: true }
    }
    if (autoPrep.stage === 'mixing') {
      return { label: 'Đang Mix', tone: 'info', inProgress: true }
    }
    if (autoPrep.stage === 'done') {
      return { label: 'Đã Mix', tone: 'success' }
    }
    if (autoPrep.stage === 'error') {
      return { label: 'Lỗi', tone: 'danger' }
    }
  }
  if (video.local_status === 'MIXED') {
    return { label: 'Đã Mix', tone: 'info' }
  }
  if (video.local_status === 'DOWNLOADED') {
    return { label: 'Đã tải', tone: 'success' }
  }
  return { label: 'Chưa tải', tone: 'neutral' }
}

export function formatLibraryError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.code === 'DESKTOP_OFFLINE' || err.status === 503) {
      return 'App máy tính đang mất kết nối. Hãy mở ShopeeVideo.exe để tải hoặc Mix video.'
    }
    if (err.code === 'API_QUOTA_EXCEEDED' || err.status === 429) {
      return `Đã hết hạn mức trong ngày. ${err.message}`
    }
    return err.message || `Thao tác thất bại (HTTP ${err.status})`
  }
  return err instanceof Error ? err.message : String(err)
}
