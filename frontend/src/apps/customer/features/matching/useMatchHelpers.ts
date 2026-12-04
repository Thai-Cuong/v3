import type {
  MatchedShopeeItem,
  MatchingTableRow,
  SaveMatchShopeeItem,
} from '@/api/queries/matching'

export const MAX_SELECTED_SHOPEE = 5
export const PLACEHOLDER_SHOP_ICON_SUBSTR = '6805474799129724943shopify.png'

export interface CompareModalState {
  row: MatchingTableRow
  candidate: MatchedShopeeItem
  candidates?: MatchedShopeeItem[]
}

export function candidateKey(item: { shop_id: string; item_id: string }): string {
  return `${String(item.shop_id)}:${String(item.item_id)}`
}

export function dedupeUrls(urls: (string | null | undefined)[]): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const raw of urls) {
    if (typeof raw !== 'string') continue
    const trimmed = raw.trim()
    if (!trimmed || trimmed.includes(PLACEHOLDER_SHOP_ICON_SUBSTR) || seen.has(trimmed)) continue
    seen.add(trimmed)
    out.push(trimmed)
  }
  return out
}

export function filterValidProductImages(rawImages: unknown, coverUrl?: string | null): string[] {
  const urls: (string | null | undefined)[] = Array.isArray(rawImages)
    ? rawImages.filter((u): u is string => typeof u === 'string')
    : []
  const cleaned = dedupeUrls(urls)
  if (cleaned.length === 0 && coverUrl) {
    return dedupeUrls([coverUrl]).slice(0, 9)
  }
  return cleaned.slice(0, 9)
}

export function resolveCleanRowImages(row: MatchingTableRow): string[] {
  const cleaned = dedupeUrls(Array.isArray(row.images) ? row.images : [])
  if (cleaned.length === 0 && row.cover_url) {
    return dedupeUrls([row.cover_url])
  }
  return cleaned
}

export function toSaveItem(item: MatchedShopeeItem): SaveMatchShopeeItem {
  return {
    item_id: String(item.item_id),
    shop_id: String(item.shop_id),
    title: item.title || '',
    price_vnd: Number(item.price_vnd || 0),
    comm_rate: Number(item.comm_rate || 0),
    sold_count: Number(item.sold_count || 0),
    rating_star: Number(item.rating_star || 0),
    image_url: item.image_url || '',
    images: Array.isArray(item.images) ? item.images.slice(0, 8) : [],
    offer_link: item.offer_link || '',
    shop_name: item.shop_name || '',
    is_mall: Boolean(item.is_mall),
    confidence: Number(item.confidence <= 1 ? item.confidence : item.confidence / 100) || 1,
  }
}

export function resolveRowStatusMeta(row: MatchingTableRow): {
  kind: 'CONFIRMED' | 'REVIEW' | 'UNMATCHED' | 'REJECTED'
  label: string
  tone: 'success' | 'info' | 'warning' | 'neutral'
} {
  const confirmed = (row.matches ?? []).filter((m) => m.status === 'CONFIRMED')
  if ((row.confirmed_count || 0) > 0 || confirmed.length > 0 || row.auto_match_status === 'CONFIRMED') {
    return { kind: 'CONFIRMED', label: 'Đã ghép', tone: 'success' }
  }
  if (row.auto_match_status === 'REJECTED') {
    return { kind: 'REJECTED', label: 'Đã bỏ qua', tone: 'neutral' }
  }
  const activeReview = (row.matches ?? []).filter((m) => m.status !== 'REJECTED')
  if (row.auto_match_status === 'REVIEW' || activeReview.length > 0) {
    return { kind: 'REVIEW', label: 'Chờ duyệt', tone: 'info' }
  }
  return { kind: 'UNMATCHED', label: 'Chưa ghép', tone: 'warning' }
}
