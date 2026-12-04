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
  cached_at?: string
}

export interface AuthUser {
  id: string
  email: string
  name: string
  avatar_url?: string
  role: 'user' | 'admin' | string
  email_verified?: boolean
  is_suspended?: boolean
  plan_code: string
  plan_expires_at?: string | null
  created_at?: string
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

/**
 * Unified Quota shape matching OpenAPI `QuotaSnapshot` (flat fields)
 * while staying compatible with the nested `effective_plan` fixture shape from P1_T3a tests.
 */
export interface QuotaStatus {
  plan_code?: string
  effective_plan_code?: string
  plan_display_name?: string
  effective_plan?: PlanLimits
  plan_expired: boolean
  plan_expires_at?: string | null
  max_shopee_accounts?: number
  daily_publish_per_account?: number
  daily_api_units_limit: number
  max_tiktok_channels?: number
  max_desktop_devices?: number
  tiktok_requests_used: number
  shopee_requests_used: number
  shopee_signs_used?: number
  total_api_units_used: number
  publish_total_used?: number
  shopee_accounts_used?: number
  tiktok_channels_used?: number
  desktop_devices_used?: number
  reset_at?: string
}

export interface NormalizedQuota {
  planCode: string
  displayName: string
  planExpired: boolean
  planExpiresAt: string | null
  maxShopeeAccounts: number
  dailyPublishPerAccount: number
  dailyApiUnitsLimit: number
  maxTiktokChannels: number
  maxDesktopDevices: number
  tiktokRequestsUsed: number
  shopeeRequestsUsed: number
  shopeeSignsUsed: number
  totalApiUnitsUsed: number
  publishTotalUsed: number
  shopeeAccountsUsed: number
  tiktokChannelsUsed: number
  desktopDevicesUsed: number
  resetAt: string | null
}

export function normalizeQuota(quota: QuotaStatus | null | undefined): NormalizedQuota {
  const nested = quota?.effective_plan
  const tiktokUsed = quota?.tiktok_requests_used ?? 0
  const shopeeUsed = quota?.shopee_requests_used ?? 0
  return {
    planCode: quota?.effective_plan_code || quota?.plan_code || nested?.code || 'free',
    displayName: quota?.plan_display_name || nested?.display_name || 'Free',
    planExpired: Boolean(quota?.plan_expired),
    planExpiresAt: quota?.plan_expires_at ?? null,
    maxShopeeAccounts: quota?.max_shopee_accounts ?? nested?.max_shopee_accounts ?? 1,
    dailyPublishPerAccount: quota?.daily_publish_per_account ?? nested?.daily_publish_per_account ?? 2,
    dailyApiUnitsLimit: quota?.daily_api_units_limit ?? nested?.daily_api_units_limit ?? 30,
    maxTiktokChannels: quota?.max_tiktok_channels ?? nested?.max_tiktok_channels ?? 3,
    maxDesktopDevices: quota?.max_desktop_devices ?? nested?.max_desktop_devices ?? 1,
    tiktokRequestsUsed: tiktokUsed,
    shopeeRequestsUsed: shopeeUsed,
    shopeeSignsUsed: quota?.shopee_signs_used ?? 0,
    totalApiUnitsUsed: quota?.total_api_units_used ?? shopeeUsed,
    publishTotalUsed: quota?.publish_total_used ?? 0,
    shopeeAccountsUsed: quota?.shopee_accounts_used ?? 0,
    tiktokChannelsUsed: quota?.tiktok_channels_used ?? 0,
    desktopDevicesUsed: quota?.desktop_devices_used ?? 0,
    resetAt: quota?.reset_at ?? null,
  }
}

export interface DesktopDeviceInfo {
  machine_id: string
  hostname: string
  os_label?: string
  app_version?: string
  preview_token?: string
  preview_addr?: string
  connected_at?: string | null
  last_seen_at?: string | null
  created_at?: string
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
  deviceMachineId?: string | null
  presetName?: string | null
  productTitle?: string | null
  productPrice?: number | null
  productCommission?: number | null
}
