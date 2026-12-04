import type { NavRoute } from './types'

/**
 * Pure History API + Hash fallback routing helpers for the 9 canonical V2 Next routes + Admin.
 */
export const ROUTE_PATHS: Record<NavRoute, string> = {
  dashboard: '/',
  accounts: '/accounts',
  channels: '/tiktok/channels',
  library: '/tiktok/videos',
  matching: '/matching/search',
  studio: '/studio',
  publishing: '/publishing',
  logs: '/logs',
  settings: '/settings',
  admin: '/admin',
}

const PATH_TO_ROUTE: Record<string, NavRoute> = {
  '': 'dashboard',
  dashboard: 'dashboard',
  accounts: 'accounts',
  'tiktok/channels': 'channels',
  channels: 'channels',
  'tiktok/videos': 'library',
  library: 'library',
  'matching/search': 'matching',
  matching: 'matching',
  studio: 'studio',
  publishing: 'publishing',
  logs: 'logs',
  settings: 'settings',
  admin: 'admin',
  // Legacy route aliases
  downloads: 'library',
  'matching/memory': 'matching',
  renders: 'studio',
  batch: 'studio',
  schedules: 'publishing',
  // Vietnamese tab names
  'Tổng quan': 'dashboard',
  'Tài khoản Shopee': 'accounts',
  'Kênh TikTok': 'channels',
  'Thư viện video': 'library',
  'Ghép sản phẩm': 'matching',
  'Mix video': 'studio',
  'Video Mix Studio': 'studio',
  'Lịch đăng': 'publishing',
  'Đăng & Lịch': 'publishing',
  'Nhật ký': 'logs',
  'Cài đặt': 'settings',
  'Quản trị': 'admin',
}

export interface RouteQueryParams {
  channel?: string
  q?: string
  query?: string
  status?: string
  tab?: string
  video?: string
  drawer?: string
}

function normalizePathSegment(raw: string): string {
  const withoutHash = raw.replace(/^#/, '')
  const beforeQuery = withoutHash.split('?')[0] || ''
  try {
    return decodeURIComponent(beforeQuery).replace(/^\/+|\/+$/g, '')
  } catch {
    return ''
  }
}

export function routeFromPath(rawPath: string): NavRoute {
  const cleaned = normalizePathSegment(rawPath)
  if (!cleaned) return 'dashboard'
  if (cleaned === 'tiktok/videos' || cleaned.startsWith('tiktok/videos/')) {
    return 'library'
  }
  if (Object.prototype.hasOwnProperty.call(PATH_TO_ROUTE, cleaned)) {
    return PATH_TO_ROUTE[cleaned]
  }
  return 'dashboard'
}

export function routeFromLocation(pathname: string, hash = ''): NavRoute {
  if (hash && hash !== '#' && hash !== '#/') {
    return routeFromPath(hash)
  }
  return routeFromPath(pathname || '/')
}

export function pathForRoute(route: NavRoute, query?: RouteQueryParams): string {
  const base = ROUTE_PATHS[route] || '/'
  if (!query) return base
  const params = new URLSearchParams()
  if (query.channel && query.channel.trim()) {
    params.set('channel', query.channel.trim())
  }
  const qVal = (query.q ?? query.query ?? '').trim()
  if (qVal) {
    params.set('q', qVal)
  }
  if (query.status && query.status.trim()) {
    params.set('status', query.status.trim())
  }
  if (query.tab && query.tab.trim()) {
    params.set('tab', query.tab.trim())
  }
  if (query.video && query.video.trim()) {
    params.set('video', query.video.trim())
  }
  if (query.drawer && query.drawer.trim()) {
    params.set('drawer', query.drawer.trim())
  }
  const qs = params.toString()
  return qs ? `${base}?${qs}` : base
}

export function readLocationQuery(search = '', hash = ''): RouteQueryParams {
  let rawQuery = ''
  if (hash && hash.includes('?')) {
    rawQuery = hash.slice(hash.indexOf('?') + 1)
  } else if (search) {
    rawQuery = search.startsWith('?') ? search.slice(1) : search
  }
  if (!rawQuery) return {}
  const params = new URLSearchParams(rawQuery)
  const out: RouteQueryParams = {}
  const channel = params.get('channel')
  const q = params.get('q')
  const query = params.get('query')
  const status = params.get('status')
  const tab = params.get('tab')
  const video = params.get('video')
  const drawer = params.get('drawer')
  if (channel) out.channel = channel
  if (q) out.q = q
  if (query) out.query = query
  if (status) out.status = status
  if (tab) out.tab = tab
  if (video) out.video = video
  if (drawer) out.drawer = drawer
  return out
}

export function videoIdFromLocation(pathname: string, hash = ''): string {
  const source = hash && hash !== '#' ? hash : pathname || ''
  const cleaned = normalizePathSegment(source)
  const match = cleaned.match(/^tiktok\/videos\/([^/?#]+)$/)
  return match ? match[1] : ''
}
