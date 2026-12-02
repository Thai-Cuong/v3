import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiRequest } from '@/api/client'
import type { components } from '@/api/schema'
import { AUTH_ME_QUERY_KEY } from './auth'

export type AdminUsersListResponse = components['schemas']['AdminUsersListResponse']
export type AdminUserOverviewRow = components['schemas']['AdminUserOverviewRow']
export type AdminUpdateUserPlanRequest = components['schemas']['AdminUpdateUserPlanRequest']
export type AdminUpdateUserPlanResponse = components['schemas']['AdminUpdateUserPlanResponse']
export type AdminUsageSummaryResponse = components['schemas']['AdminUsageSummaryResponse']
export type AdminUsageSummaryRow = components['schemas']['AdminUsageSummaryRow']
export type AdminPlansListResponse = components['schemas']['AdminPlansListResponse']
export type PlanResponse = components['schemas']['PlanResponse']
export type AdminUpdatePlanRequest = components['schemas']['AdminUpdatePlanRequest']
export type AdminShopeeUidListResponse = components['schemas']['AdminShopeeUidListResponse']
export type AdminShopeeUidRow = components['schemas']['AdminShopeeUidRow']
export type AdminReleaseUidResponse = components['schemas']['AdminReleaseUidResponse']

export const ADMIN_QUERY_KEYS = {
  usersRoot: ['admin', 'users'] as const,
  users: (params: { search?: string; usage_date?: string; limit?: number; offset?: number }) =>
    ['admin', 'users', params] as const,
  usageRoot: ['admin', 'usage'] as const,
  usage: (params: { date_from?: string; date_to?: string; user_id?: string }) =>
    ['admin', 'usage', params] as const,
  plans: ['admin', 'plans'] as const,
  uidsRoot: ['admin', 'shopee-uids'] as const,
  uids: (params: { search?: string; limit?: number; offset?: number }) =>
    ['admin', 'shopee-uids', params] as const,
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

export function useAdminUsersQuery(
  params: { search?: string; usage_date?: string; limit?: number; offset?: number },
  enabled = true
) {
  return useQuery<AdminUsersListResponse>({
    queryKey: ADMIN_QUERY_KEYS.users(params),
    queryFn: () =>
      apiRequest<AdminUsersListResponse>(`/admin/users${toQueryString(params)}`),
    enabled,
  })
}

export function useUpdateUserPlanMutation() {
  const qc = useQueryClient()
  return useMutation<
    AdminUpdateUserPlanResponse,
    Error,
    { userId: string; body: AdminUpdateUserPlanRequest }
  >({
    mutationFn: ({ userId, body }) =>
      apiRequest<AdminUpdateUserPlanResponse>(`/admin/users/${encodeURIComponent(userId)}/plan`, {
        method: 'PATCH',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.usersRoot })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}

export function useAdminUsageQuery(
  params: { date_from?: string; date_to?: string; user_id?: string },
  enabled = true
) {
  return useQuery<AdminUsageSummaryResponse>({
    queryKey: ADMIN_QUERY_KEYS.usage(params),
    queryFn: () =>
      apiRequest<AdminUsageSummaryResponse>(`/admin/usage${toQueryString(params)}`),
    enabled,
  })
}

export function useAdminPlansQuery(enabled = true) {
  return useQuery<AdminPlansListResponse>({
    queryKey: ADMIN_QUERY_KEYS.plans,
    queryFn: () => apiRequest<AdminPlansListResponse>('/admin/plans'),
    enabled,
  })
}

export function useUpdatePlanMutation() {
  const qc = useQueryClient()
  return useMutation<PlanResponse, Error, { code: string; body: AdminUpdatePlanRequest }>({
    mutationFn: ({ code, body }) =>
      apiRequest<PlanResponse>(`/admin/plans/${encodeURIComponent(code)}`, {
        method: 'PATCH',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.plans })
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.usersRoot })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}

export function useAdminShopeeUidsQuery(
  params: { search?: string; limit?: number; offset?: number },
  enabled = true
) {
  return useQuery<AdminShopeeUidListResponse>({
    queryKey: ADMIN_QUERY_KEYS.uids(params),
    queryFn: () =>
      apiRequest<AdminShopeeUidListResponse>(`/admin/shopee-uids${toQueryString(params)}`),
    enabled,
  })
}

export function useReleaseShopeeUidMutation() {
  const qc = useQueryClient()
  return useMutation<AdminReleaseUidResponse, Error, string>({
    mutationFn: (spcU) =>
      apiRequest<AdminReleaseUidResponse>(
        `/admin/shopee-uids/${encodeURIComponent(spcU)}/release`,
        {
          method: 'POST',
        }
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ADMIN_QUERY_KEYS.uidsRoot })
      void qc.invalidateQueries({ queryKey: ['accounts'] })
    },
  })
}
