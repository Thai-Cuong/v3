import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiRequest } from '@/shared/api/httpClient'
import type { components } from '@/api/schema'
import { AUTH_ME_QUERY_KEY } from './auth'

export type ShopeeAccountRow = components['schemas']['ShopeeAccountRow']
export type AccountSummary = components['schemas']['AccountSummary']
export type AccountListResponse = components['schemas']['AccountListResponse']
export type AccountDetailResponse = components['schemas']['AccountDetailResponse']
export type DeviceProfileReadOnly = components['schemas']['DeviceProfileReadOnly']
export type AccountPerformanceResponse = components['schemas']['AccountPerformanceResponse']
export type AccountNotificationItem = components['schemas']['AccountNotificationItem']
export type AccountNotificationsResponse = components['schemas']['AccountNotificationsResponse']
export type AccountVideoItem = components['schemas']['AccountVideoItem']
export type AccountVideosResponse = components['schemas']['AccountVideosResponse']
export type AccountCheckResponse = components['schemas']['AccountCheckResponse']
export type AccountCookieResponse = components['schemas']['AccountCookieResponse']
export type ParseCookieRequest = components['schemas']['ParseCookieRequest']
export type ParseCookieResponse = components['schemas']['ParseCookieResponse']
export type TestProxyRequest = components['schemas']['TestProxyRequest']
export type TestProxyResponse = components['schemas']['TestProxyResponse']
export type CreateAccountRequest = components['schemas']['CreateAccountRequest']
export type UpdateAccountRequest = components['schemas']['UpdateAccountRequest']
export type DeleteAccountResponse = components['schemas']['DeleteAccountResponse']
export type BulkImportAccountsRequest = components['schemas']['BulkImportAccountsRequest']
export type BulkImportAccountsResponse = components['schemas']['BulkImportAccountsResponse']
export type BulkCheckAccountsRequest = components['schemas']['BulkCheckAccountsRequest']
export type BulkCheckAccountsResponse = components['schemas']['BulkCheckAccountsResponse']
export type BulkDeleteAccountsRequest = components['schemas']['BulkDeleteAccountsRequest']
export type BulkDeleteAccountsResponse = components['schemas']['BulkDeleteAccountsResponse']
export type McnReplyRequest = components['schemas']['McnReplyRequest']
export type McnReplyResponse = components['schemas']['McnReplyResponse']
export type MarkNotificationsReadRequest = components['schemas']['MarkNotificationsReadRequest']
export type MarkNotificationsReadResponse = components['schemas']['MarkNotificationsReadResponse']
export type DeleteAccountVideoResponse = components['schemas']['DeleteAccountVideoResponse']
export type AccountPerfRange = AccountPerformanceResponse['range']

export interface BulkDeleteAccountVideosRequest {
  post_ids: string[]
  target_machine_id?: string | null
}

export interface BulkDeleteAccountVideoFailure {
  post_id: string
  error: string
}

export interface BulkDeleteAccountVideosResponse {
  deleted: string[]
  failed: BulkDeleteAccountVideoFailure[]
  deleted_count: number
  failed_count: number
}

export interface AccountCheckIpResponse {
  ok: boolean
  egress_mode: 'pc_tunnel' | 'proxy'
  ip: string
  country: string
  isp: string
  latency_ms?: number | null
  desktop_offline: boolean
  error: string
}

export interface AccountVideosQueryOptions {
  pageContext?: string
  limit?: number
  refresh?: boolean
}

export const ACCOUNTS_QUERY_KEYS = {
  root: ['accounts'] as const,
  list: ['accounts', 'list'] as const,
  detail: (accountId: string) => ['accounts', 'detail', accountId] as const,
  performance: (accountId: string, range: AccountPerfRange) =>
    ['accounts', 'performance', accountId, range] as const,
  notifications: (accountId: string) => ['accounts', 'notifications', accountId] as const,
  videos: (accountId: string, pageContext = '', limit = 50) =>
    ['accounts', 'videos', accountId, pageContext, limit] as const,
}

const EMPTY_SUMMARY: AccountSummary = {
  total: 0,
  enabled_count: 0,
  live: 0,
  no_spc_st: 0,
  expired: 0,
  unverified: 0,
  can_post: 0,
  can_cart: 0,
  tax_approved: 0,
  total_videos: 0,
  total_views: 0,
  total_likes: 0,
}

export function useAccounts(enabled = true) {
  return useQuery<AccountListResponse>({
    queryKey: ACCOUNTS_QUERY_KEYS.list,
    queryFn: async () => {
      const res = await apiRequest<Partial<AccountListResponse>>('/accounts')
      return {
        items: Array.isArray(res?.items) ? res.items : [],
        summary: res?.summary ?? EMPTY_SUMMARY,
      }
    },
    enabled,
  })
}

export function useAccountDetail(accountId: string | null, enabled = true) {
  return useQuery<AccountDetailResponse>({
    queryKey: ACCOUNTS_QUERY_KEYS.detail(accountId ?? ''),
    queryFn: () => apiRequest<AccountDetailResponse>(`/accounts/${encodeURIComponent(accountId!)}/detail`),
    enabled: enabled && Boolean(accountId),
  })
}

export function useAccountPerformance(
  accountId: string | null,
  range: AccountPerfRange,
  enabled = true
) {
  return useQuery<AccountPerformanceResponse>({
    queryKey: ACCOUNTS_QUERY_KEYS.performance(accountId ?? '', range),
    queryFn: () =>
      apiRequest<AccountPerformanceResponse>(
        `/accounts/${encodeURIComponent(accountId!)}/performance?range=${encodeURIComponent(range)}`
      ),
    enabled: enabled && Boolean(accountId),
  })
}

export function useAccountNotifications(accountId: string | null, enabled = true) {
  return useQuery<AccountNotificationsResponse>({
    queryKey: ACCOUNTS_QUERY_KEYS.notifications(accountId ?? ''),
    queryFn: () =>
      apiRequest<AccountNotificationsResponse>(
        `/accounts/${encodeURIComponent(accountId!)}/notifications`
      ),
    enabled: enabled && Boolean(accountId),
  })
}

export async function fetchAccountVideosPage(
  accountId: string,
  options: AccountVideosQueryOptions = {}
): Promise<AccountVideosResponse> {
  const qs = new URLSearchParams()
  qs.set('limit', String(options.limit ?? 50))
  if (options.pageContext) {
    qs.set('page_context', options.pageContext)
  }
  if (options.refresh) {
    qs.set('refresh', 'true')
  }
  return apiRequest<AccountVideosResponse>(
    `/accounts/${encodeURIComponent(accountId)}/videos?${qs.toString()}`
  )
}

export function useAccountVideos(
  accountId: string | null,
  pageContextOrOpts: string | AccountVideosQueryOptions = '',
  enabled = true
) {
  const opts: AccountVideosQueryOptions =
    typeof pageContextOrOpts === 'string'
      ? { pageContext: pageContextOrOpts, limit: 50, refresh: false }
      : {
          pageContext: pageContextOrOpts.pageContext ?? '',
          limit: pageContextOrOpts.limit ?? 50,
          refresh: pageContextOrOpts.refresh ?? false,
        }
  return useQuery<AccountVideosResponse>({
    queryKey: ACCOUNTS_QUERY_KEYS.videos(accountId ?? '', opts.pageContext ?? '', opts.limit ?? 50),
    queryFn: () => fetchAccountVideosPage(accountId!, opts),
    enabled: enabled && Boolean(accountId),
  })
}

export function useParseCookie() {
  return useMutation<ParseCookieResponse, Error, ParseCookieRequest>({
    mutationFn: (body) =>
      apiRequest<ParseCookieResponse>('/accounts/parse-cookie', {
        method: 'POST',
        body,
      }),
  })
}

export function useTestProxy() {
  return useMutation<TestProxyResponse, Error, TestProxyRequest>({
    mutationFn: (body) =>
      apiRequest<TestProxyResponse>('/accounts/test-proxy', {
        method: 'POST',
        body,
      }),
  })
}

export function useCreateAccount() {
  const qc = useQueryClient()
  return useMutation<ShopeeAccountRow, Error, Partial<CreateAccountRequest> & { cookie: string }>({
    mutationFn: (body) =>
      apiRequest<ShopeeAccountRow>('/accounts', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}

export function useBulkImportAccounts() {
  const qc = useQueryClient()
  return useMutation<BulkImportAccountsResponse, Error, BulkImportAccountsRequest>({
    mutationFn: (body) =>
      apiRequest<BulkImportAccountsResponse>('/accounts/bulk-import', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}

export function useUpdateAccount() {
  const qc = useQueryClient()
  return useMutation<
    ShopeeAccountRow,
    Error,
    { accountId: string; body: Partial<UpdateAccountRequest> }
  >({
    mutationFn: ({ accountId, body }) =>
      apiRequest<ShopeeAccountRow>(`/accounts/${encodeURIComponent(accountId)}`, {
        method: 'PATCH',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEYS.root })
    },
  })
}

export function useDeleteAccount() {
  const qc = useQueryClient()
  return useMutation<DeleteAccountResponse, Error, string>({
    mutationFn: (accountId) =>
      apiRequest<DeleteAccountResponse>(`/accounts/${encodeURIComponent(accountId)}`, {
        method: 'DELETE',
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}

export function useBulkDeleteAccounts() {
  const qc = useQueryClient()
  return useMutation<BulkDeleteAccountsResponse, Error, BulkDeleteAccountsRequest>({
    mutationFn: (body) =>
      apiRequest<BulkDeleteAccountsResponse>('/accounts/bulk-delete', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}

export function useCheckLiveAccount() {
  const qc = useQueryClient()
  return useMutation<AccountCheckResponse, Error, string>({
    mutationFn: (accountId) =>
      apiRequest<AccountCheckResponse>(`/accounts/${encodeURIComponent(accountId)}/check-live`, {
        method: 'POST',
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}

export function useFullPrecheckAccount() {
  const qc = useQueryClient()
  return useMutation<AccountCheckResponse, Error, string>({
    mutationFn: (accountId) =>
      apiRequest<AccountCheckResponse>(`/accounts/${encodeURIComponent(accountId)}/full-precheck`, {
        method: 'POST',
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}

export function useSyncAccount() {
  const qc = useQueryClient()
  return useMutation<ShopeeAccountRow, Error, string>({
    mutationFn: (accountId) =>
      apiRequest<ShopeeAccountRow>(`/accounts/${encodeURIComponent(accountId)}/sync`, {
        method: 'POST',
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}

export function useBulkCheckAccounts() {
  const qc = useQueryClient()
  return useMutation<BulkCheckAccountsResponse, Error, BulkCheckAccountsRequest>({
    mutationFn: (body) =>
      apiRequest<BulkCheckAccountsResponse>('/accounts/bulk-check', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}

export function useMcnReply() {
  const qc = useQueryClient()
  return useMutation<McnReplyResponse, Error, { accountId: string; body: McnReplyRequest }>({
    mutationFn: ({ accountId, body }) =>
      apiRequest<McnReplyResponse>(`/accounts/${encodeURIComponent(accountId)}/mcn-reply`, {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEYS.root })
    },
  })
}

export function useRefreshAccountNotifications() {
  const qc = useQueryClient()
  return useMutation<AccountNotificationsResponse, Error, string>({
    mutationFn: (accountId) =>
      apiRequest<AccountNotificationsResponse>(
        `/accounts/${encodeURIComponent(accountId)}/notifications?refresh=true`
      ),
    onSuccess: (data, accountId) => {
      qc.setQueryData<AccountNotificationsResponse>(
        ACCOUNTS_QUERY_KEYS.notifications(accountId),
        data
      )
      void qc.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEYS.detail(accountId) })
      void qc.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEYS.list })
    },
  })
}

export function useMarkNotificationsRead() {
  const qc = useQueryClient()
  return useMutation<
    MarkNotificationsReadResponse,
    Error,
    string | { accountId: string; body?: MarkNotificationsReadRequest }
  >({
    mutationFn: (arg) => {
      const accountId = typeof arg === 'string' ? arg : arg.accountId
      const payload: MarkNotificationsReadRequest =
        typeof arg === 'string' ? {} : (arg.body ?? {})
      return apiRequest<MarkNotificationsReadResponse>(
        `/accounts/${encodeURIComponent(accountId)}/notifications/mark-read`,
        {
          method: 'POST',
          body: payload,
        }
      )
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEYS.root })
    },
  })
}

export function useDeleteAccountVideo() {
  const qc = useQueryClient()
  return useMutation<DeleteAccountVideoResponse, Error, { accountId: string; postId: string }>({
    mutationFn: ({ accountId, postId }) =>
      apiRequest<DeleteAccountVideoResponse>(
        `/accounts/${encodeURIComponent(accountId)}/videos/${encodeURIComponent(postId)}`,
        {
          method: 'DELETE',
        }
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEYS.root })
    },
  })
}

export function useBulkDeleteAccountVideos() {
  const qc = useQueryClient()
  return useMutation<
    BulkDeleteAccountVideosResponse,
    Error,
    { accountId: string; body: BulkDeleteAccountVideosRequest }
  >({
    mutationFn: async ({ accountId, body }) => {
      const raw = await apiRequest<Record<string, unknown>>(
        `/accounts/${encodeURIComponent(accountId)}/videos/bulk-delete`,
        {
          method: 'POST',
          body,
        }
      )
      const deleted = Array.isArray(raw?.deleted)
        ? (raw.deleted as string[])
        : Array.isArray(raw?.deleted_post_ids)
          ? (raw.deleted_post_ids as string[])
          : []
      const failed = Array.isArray(raw?.failed)
        ? (raw.failed as BulkDeleteAccountVideoFailure[])
        : Array.isArray(raw?.failures)
          ? (raw.failures as BulkDeleteAccountVideoFailure[])
          : []
      return {
        deleted,
        failed,
        deleted_count:
          typeof raw?.deleted_count === 'number' ? raw.deleted_count : deleted.length,
        failed_count: typeof raw?.failed_count === 'number' ? raw.failed_count : failed.length,
      }
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEYS.root })
    },
  })
}

export function useAccountCookie() {
  return useMutation<AccountCookieResponse, Error, string>({
    mutationFn: (accountId) =>
      apiRequest<AccountCookieResponse>(`/accounts/${encodeURIComponent(accountId)}/cookie`),
  })
}

export function useCheckAccountIp() {
  const qc = useQueryClient()
  return useMutation<AccountCheckIpResponse, Error, string>({
    mutationFn: (accountId) =>
      apiRequest<AccountCheckIpResponse>(`/accounts/${encodeURIComponent(accountId)}/check-ip`, {
        method: 'POST',
      }),
    onSuccess: (data, accountId) => {
      if (data.ok && data.ip) {
        qc.setQueryData<AccountDetailResponse>(ACCOUNTS_QUERY_KEYS.detail(accountId), (prev) => {
          if (!prev) return prev
          return {
            ...prev,
            account: {
              ...prev.account,
              proxy_ip: data.ip,
              proxy_isp: data.isp || prev.account.proxy_isp,
              proxy_country: data.country || prev.account.proxy_country,
              proxy_latency_ms: data.latency_ms ?? prev.account.proxy_latency_ms,
            },
          }
        })
        void qc.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEYS.list })
      }
    },
  })
}
