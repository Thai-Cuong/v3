export type NavRoute =
  | 'dashboard'
  | 'accounts'
  | 'channels'
  | 'library'
  | 'matching'
  | 'studio'
  | 'publishing'
  | 'logs'
  | 'settings'
  | 'admin'

export type SemanticTone = 'success' | 'info' | 'warning' | 'danger' | 'neutral'

export interface HealthResponse {
  ok?: boolean
  status?: string
  version?: string
  postgres_ok?: boolean
  redis_queue_ok?: boolean
  redis_cache_ok?: boolean
  signer_ok?: boolean
}

export interface AuthUser {
  id: string
  email: string
  name: string
  avatar_url?: string
  role: 'user' | 'admin' | string
  email_verified?: boolean
  plan_code: string
  plan_expires_at?: string | null
}

export interface PlanLimits {
  code: string
  display_name: string
  max_shopee_accounts: number
  daily_publish_per_account: number
  daily_api_units_limit: number
  max_tiktok_channels: number
  max_desktop_devices: number
}

export interface QuotaStatus {
  effective_plan: PlanLimits
  plan_expired: boolean
  plan_expires_at?: string | null
  tiktok_requests_used: number
  shopee_requests_used: number
  total_api_units_used: number
  daily_api_units_limit: number
  shopee_accounts_count?: number
  tiktok_channels_count?: number
  desktop_devices_count?: number
}

export interface DesktopDeviceInfo {
  machine_id: string
  hostname: string
  os_label?: string
  app_version?: string
  preview_token?: string
  preview_addr?: string
  connected_at: string
  online: boolean
  active_jobs?: number
}

export interface ToastItem {
  id: string
  kind: 'success' | 'error' | 'warning' | 'info'
  message: string
}

export interface VideoPreviewRequest {
  videoId: string
  caption: string
  handle: string
  durationSeconds?: number | null
  thumbnailUrl?: string | null
  localAssetId?: string | null
  presetName?: string | null
  productTitle?: string | null
  productPrice?: number | null
  productCommission?: number | null
}
