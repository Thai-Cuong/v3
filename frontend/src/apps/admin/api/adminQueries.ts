import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type { components } from '@/api/schema'
import { adminApiRequest } from './adminHttpClient'

export type AdminProfile = components['schemas']['AdminProfile']
export type AdminTokenResponse = components['schemas']['AdminTokenResponse']
export type AdminMeResponse = components['schemas']['AdminMeResponse']
export type AdminUsersListResponse = components['schemas']['AdminUsersListResponse']
export type AdminUserOverviewRow = components['schemas']['AdminUserOverviewRow']
export type AdminUpdateUserPlanRequest = components['schemas']['AdminUpdateUserPlanRequest']
export type AdminUpdateUserPlanResponse = components['schemas']['AdminUpdateUserPlanResponse']
export type AdminUsageSummaryResponse = components['schemas']['AdminUsageSummaryResponse']
export type AdminUsageSummaryRow = components['schemas']['AdminUsageSummaryRow']
export type AdminPlansListResponse = components['schemas']['AdminPlansListResponse']
export type PlanResponse = components['schemas']['PlanResponse']
export type AdminCreatePlanRequest = components['schemas']['AdminCreatePlanRequest']
export type AdminUpdatePlanRequest = components['schemas']['AdminUpdatePlanRequest']
export type AdminDeletePlanResponse = components['schemas']['AdminDeletePlanResponse']
export type AdminCustomLimitsPayload = components['schemas']['AdminCustomLimitsPayload']
export type AdminShopeeUidListResponse = components['schemas']['AdminShopeeUidListResponse']
export type AdminShopeeUidRow = components['schemas']['AdminShopeeUidRow']
export type AdminReleaseUidResponse = components['schemas']['AdminReleaseUidResponse']
export type AdminUserWorkspaceResponse = components['schemas']['AdminUserWorkspaceResponse']
export type AdminWorkspaceUsageOverview = components['schemas']['AdminWorkspaceUsageOverview']
export type AdminUserShopeeAccountDetail = components['schemas']['AdminUserShopeeAccountDetail']
export type AdminShopeeRecentVideoItem = components['schemas']['AdminShopeeRecentVideoItem']
export type AdminShopeeAccountFullDetailResponse =
  components['schemas']['AdminShopeeAccountFullDetailResponse']
export type AdminShopeeAccountFullDetail = components['schemas']['AdminShopeeAccountFullDetail']
export type AdminShopeeAccountNotificationItem =
  components['schemas']['AdminShopeeAccountNotificationItem']
export type AdminUserTiktokChannelItem = components['schemas']['AdminUserTiktokChannelItem']
export type AdminUserDesktopDeviceItem = components['schemas']['AdminUserDesktopDeviceItem']
export type AdminGlobalShopeeAccountsResponse = components['schemas']['AdminGlobalShopeeAccountsResponse']
export type AdminGlobalShopeeAccountRow = components['schemas']['AdminGlobalShopeeAccountRow']
export type AdminAuditLogsResponse = components['schemas']['AdminAuditLogsResponse']
export type AdminAuditLogRow = components['schemas']['AdminAuditLogRow']
export type AdminSystemHealthResponse = components['schemas']['AdminSystemHealthResponse']

export const ADMIN_QUERY_KEYS = {
  usersRoot: ['admin', 'users'] as const,
  users: (params: { search?: string; usage_date?: string; limit?: number; offset?: number }) =>
    ['admin', 'users', params] as const,
  userWorkspaceRoot: ['admin', 'user-workspace'] as const,
  userWorkspace: (userId: string) => ['admin', 'user-workspace', userId] as const,
  shopeeAccountsRoot: ['admin', 'shopee-accounts'] as const,
  shopeeAccounts: (params: {
    search?: string
    status?: string
    user_id?: string
    limit?: number
    offset?: number
  }) => ['admin', 'shopee-accounts', params] as const,
  shopeeAccountDetail: (userId: string, accountId: string) =>
    ['admin', 'shopee-account-detail', userId, accountId] as const,
  usageRoot: ['admin', 'usage'] as const,
  usage: (params: { date_from?: string; date_to?: string; user_id?: string }) =>
    ['admin', 'usage', params] as const,
  plans: ['admin', 'plans'] as const,
  uidsRoot: ['admin', 'shopee-uids'] as const,
  uids: (params: { search?: string; limit?: number; offset?: number }) =>
    ['admin', 'shopee-uids', params] as const,
  auditLogsRoot: ['admin', 'audit-logs'] as const,
  auditLogs: (params: { target_type?: string; action?: string; limit?: number; offset?: number }) =>
    ['admin', 'audit-logs', params] as const,
  systemHealth: ['admin', 'system-health'] as const,
}

function toQueryString(params: Record<string, string | number | undefined | null>): string {
  const qs = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && String(v).trim() !== '') {
      qs.set(k, String(v).trim())
    }
  }
  const str = qs.toString()
  return str ? `?${str}` : ''
}

export function useAdminSystemHealthQuery(enabled = true) {
  return useQuery<AdminSystemHealthResponse>({
    queryKey: ADMIN_QUERY_KEYS.systemHealth,
    queryFn: () => adminApiRequest<AdminSystemHealthResponse>('/system/health'),
    enabled,
    refetchInterval: 30_000,
  })
}

export function useAdminUsersQuery(
  params: { search?: string; usage_date?: string; limit?: number; offset?: number },
  enabled = true
) {
  return useQuery<AdminUsersListResponse>({
    queryKey: ADMIN_QUERY_KEYS.users(params),
    queryFn: () => adminApiRequest<AdminUsersListResponse>(`/users${toQueryString(params)}`),
    enabled,
  })
}

export function useUpdateUserPlanMutation() {
  const qc = useQueryClient()
  return useMutation<AdminUpdateUserPlanResponse, Error, { userId: string; body: AdminUpdateUserPlanRequest }>({
    mutationFn: ({ userId, body }) =>
      adminApiRequest<AdminUpdateUserPlanResponse>(`/users/${encodeURIComponent(userId)}/plan`, {
        method: 'PATCH',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.usersRoot })
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.userWorkspaceRoot })
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.shopeeAccountsRoot })
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.auditLogsRoot })
    },
  })
}

export function useAdminUserWorkspaceQuery(userId: string | null, enabled = true) {
  return useQuery<AdminUserWorkspaceResponse>({
    queryKey: ADMIN_QUERY_KEYS.userWorkspace(userId || ''),
    queryFn: () =>
      adminApiRequest<AdminUserWorkspaceResponse>(`/users/${encodeURIComponent(userId || '')}/workspace`),
    enabled: Boolean(userId) && enabled,
  })
}

export function useAdminShopeeAccountsQuery(
  params: { search?: string; status?: string; user_id?: string; limit?: number; offset?: number },
  enabled = true
) {
  return useQuery<AdminGlobalShopeeAccountsResponse>({
    queryKey: ADMIN_QUERY_KEYS.shopeeAccounts(params),
    queryFn: () =>
      adminApiRequest<AdminGlobalShopeeAccountsResponse>(`/shopee-accounts${toQueryString(params)}`),
    enabled,
  })
}

export function useAdminShopeeAccountDetailQuery(
  userId: string | null,
  accountId: string | null,
  enabled = true
) {
  return useQuery<AdminShopeeAccountFullDetailResponse>({
    queryKey: ADMIN_QUERY_KEYS.shopeeAccountDetail(userId || '', accountId || ''),
    queryFn: () =>
      adminApiRequest<AdminShopeeAccountFullDetailResponse>(
        `/users/${encodeURIComponent(userId || '')}/shopee-accounts/${encodeURIComponent(accountId || '')}`
      ),
    enabled: Boolean(userId && accountId) && enabled,
  })
}

export function useAdminUsageQuery(
  params: { date_from?: string; date_to?: string; user_id?: string },
  enabled = true
) {
  return useQuery<AdminUsageSummaryResponse>({
    queryKey: ADMIN_QUERY_KEYS.usage(params),
    queryFn: () => adminApiRequest<AdminUsageSummaryResponse>(`/usage${toQueryString(params)}`),
    enabled,
    refetchInterval: 30_000,
  })
}

export function useAdminPlansQuery(enabled = true) {
  return useQuery<AdminPlansListResponse>({
    queryKey: ADMIN_QUERY_KEYS.plans,
    queryFn: () => adminApiRequest<AdminPlansListResponse>('/plans'),
    enabled,
  })
}

export function useCreatePlanMutation() {
  const qc = useQueryClient()
  return useMutation<PlanResponse, Error, AdminCreatePlanRequest>({
    mutationFn: (body) =>
      adminApiRequest<PlanResponse>('/plans', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.plans })
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.usersRoot })
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.auditLogsRoot })
    },
  })
}

export function useUpdatePlanMutation() {
  const qc = useQueryClient()
  return useMutation<PlanResponse, Error, { code: string; body: AdminUpdatePlanRequest }>({
    mutationFn: ({ code, body }) =>
      adminApiRequest<PlanResponse>(`/plans/${encodeURIComponent(code)}`, {
        method: 'PATCH',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.plans })
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.usersRoot })
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.auditLogsRoot })
    },
  })
}

export function useDeletePlanMutation() {
  const qc = useQueryClient()
  return useMutation<AdminDeletePlanResponse, Error, { code: string; reason?: string } | string>({
    mutationFn: (arg) => {
      const code = typeof arg === 'string' ? arg : arg.code
      const reason = typeof arg === 'string' ? '' : arg.reason || ''
      return adminApiRequest<AdminDeletePlanResponse>(
        `/plans/${encodeURIComponent(code)}${toQueryString({ reason })}`,
        { method: 'DELETE' }
      )
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.plans })
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.usersRoot })
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.auditLogsRoot })
    },
  })
}

export function useAdminShopeeUidsQuery(
  params: { search?: string; limit?: number; offset?: number },
  enabled = true
) {
  return useQuery<AdminShopeeUidListResponse>({
    queryKey: ADMIN_QUERY_KEYS.uids(params),
    queryFn: () => adminApiRequest<AdminShopeeUidListResponse>(`/shopee-uids${toQueryString(params)}`),
    enabled,
  })
}

export function useReleaseShopeeUidMutation() {
  const qc = useQueryClient()
  return useMutation<AdminReleaseUidResponse, Error, { spcU: string; reason?: string }>({
    mutationFn: ({ spcU, reason }) =>
      adminApiRequest<AdminReleaseUidResponse>(
        `/shopee-uids/${encodeURIComponent(spcU)}/release${toQueryString({ reason })}`,
        { method: 'POST' }
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.uidsRoot })
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.shopeeAccountsRoot })
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.userWorkspaceRoot })
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.usersRoot })
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.auditLogsRoot })
    },
  })
}

export function useAdminAuditLogsQuery(
  params: { target_type?: string; action?: string; limit?: number; offset?: number },
  enabled = true
) {
  return useQuery<AdminAuditLogsResponse>({
    queryKey: ADMIN_QUERY_KEYS.auditLogs(params),
    queryFn: () => adminApiRequest<AdminAuditLogsResponse>(`/audit-logs${toQueryString(params)}`),
    enabled,
  })
}
