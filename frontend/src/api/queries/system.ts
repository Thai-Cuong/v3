import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiRequest } from '@/shared/api/httpClient'
import { AUTH_ME_QUERY_KEY, type MeResponse } from '@/api/queries/auth'
import type { components } from '@/api/schema'

export type DashboardResponse = components['schemas']['DashboardResponse']
export type PipelineStepSummary = components['schemas']['PipelineStepSummary']
export type DashboardAccountDigest = components['schemas']['DashboardAccountDigest']
export type DashboardChannelDigest = components['schemas']['DashboardChannelDigest']
export type DashboardProgressCard = components['schemas']['DashboardProgressCard']
export type ActivityEventItem = components['schemas']['ActivityEventItem']
export type CommandSearchResponse = components['schemas']['CommandSearchResponse']
export type CommandSearchAccount = components['schemas']['CommandSearchAccount']
export type CommandSearchChannel = components['schemas']['CommandSearchChannel']
export type CommandSearchVideo = components['schemas']['CommandSearchVideo']
export type CommandSearchPublishJob = components['schemas']['CommandSearchPublishJob']
export type CommandSearchMatchingRow = components['schemas']['CommandSearchMatchingRow']
export type EventsListResponse = components['schemas']['EventsListResponse']
export type EventsSummaryResponse = components['schemas']['EventsSummaryResponse']
export type ActiveTasksSummary = components['schemas']['ActiveTasksSummary']
export type LiveTaskItem = components['schemas']['LiveTaskItem']
export type TaskProgressItem = components['schemas']['TaskProgressItem']
export type TasksListResponse = components['schemas']['TasksListResponse']
export type ClearFinishedTasksResponse = components['schemas']['ClearFinishedTasksResponse']
export type SettingSchemaItem = components['schemas']['SettingSchemaItem']
export type SettingsSchemaResponse = components['schemas']['SettingsSchemaResponse']
export type SettingsResponse = components['schemas']['SettingsResponse']
export type SettingsPatchRequest = components['schemas']['SettingsPatchRequest']
export type StorageDiagnostics = components['schemas']['StorageDiagnostics']
export type SystemDiagnosticsResponse = components['schemas']['SystemDiagnosticsResponse']
export type HardwareDiagnostics = NonNullable<SystemDiagnosticsResponse['hardware']>
export type CleanupStorageResponse = components['schemas']['CleanupStorageResponse']
export type PruneLogsResponse = components['schemas']['PruneLogsResponse']
export type TestWebhookRequest = components['schemas']['TestWebhookRequest']
export type TestWebhookResponse = components['schemas']['TestWebhookResponse']

export interface EventsListParams {
  page?: number
  page_size?: number
  level?: string
  area?: string
  search?: string
  days?: number
}

export const SYSTEM_QUERY_KEYS = {
  dashboard: ['dashboard'] as const,
  commandSearch: (q: string) => ['system', 'command-search', q] as const,
  tasks: ['tasks'] as const,
  eventsRoot: ['events'] as const,
  eventsSummary: ['events', 'summary'] as const,
  eventsSummaryByDays: (days?: number) =>
    days && days > 0 ? (['events', 'summary', days] as const) : (['events', 'summary'] as const),
  eventsList: (params: EventsListParams) => ['events', 'list', params] as const,
  settingsSchema: ['settings', 'schema'] as const,
  settingsValues: ['settings', 'values'] as const,
  diagnostics: ['system', 'diagnostics'] as const,
}

export function useDashboard(enabled = true) {
  const qc = useQueryClient()
  return useQuery<DashboardResponse>({
    queryKey: SYSTEM_QUERY_KEYS.dashboard,
    queryFn: async () => {
      const res = await apiRequest<DashboardResponse>('/dashboard')
      if (res?.daily_quota) {
        qc.setQueryData<MeResponse>(AUTH_ME_QUERY_KEY, (prev) =>
          prev?.user
            ? { ...prev, quota: res.daily_quota as MeResponse['quota'] }
            : prev
        )
      }
      return res
    },
    enabled,
  })
}

export function useCommandSearch(query: string, enabled = true) {
  const trimmed = query.trim()
  return useQuery<CommandSearchResponse>({
    queryKey: SYSTEM_QUERY_KEYS.commandSearch(trimmed),
    queryFn: () =>
      apiRequest<CommandSearchResponse>(`/command-search?q=${encodeURIComponent(trimmed)}`),
    enabled: enabled && trimmed.length > 0,
    staleTime: 10_000,
  })
}

export function useTasksList(enabled = true) {
  return useQuery<TasksListResponse>({
    queryKey: SYSTEM_QUERY_KEYS.tasks,
    queryFn: () => apiRequest<TasksListResponse>('/tasks'),
    enabled,
  })
}

export function useEventsSummary(enabled = true, days?: number) {
  const cleanDays =
    typeof days === 'number' && Number.isFinite(days) && days > 0 ? Math.round(days) : undefined
  return useQuery<EventsSummaryResponse>({
    queryKey: SYSTEM_QUERY_KEYS.eventsSummaryByDays(cleanDays),
    queryFn: () =>
      apiRequest<EventsSummaryResponse>(
        cleanDays ? `/events/summary?days=${cleanDays}` : '/events/summary'
      ),
    enabled,
  })
}

export function useEventsList(params: EventsListParams, enabled = true) {
  const page = params.page ?? 1
  const pageSize = params.page_size ?? 20
  const level = (params.level || '').trim()
  const area = (params.area || '').trim()
  const search = (params.search || '').trim()
  const days =
    typeof params.days === 'number' && Number.isFinite(params.days) && params.days > 0
      ? Math.round(params.days)
      : undefined

  const normalized: EventsListParams = {
    page,
    page_size: pageSize,
    level: level && level !== 'ALL' ? level : undefined,
    area: area && area !== 'all' ? area : undefined,
    search: search || undefined,
    days,
  }

  const qs = new URLSearchParams()
  qs.set('page', String(page))
  qs.set('page_size', String(pageSize))
  if (normalized.level) qs.set('level', normalized.level)
  if (normalized.area) qs.set('area', normalized.area)
  if (normalized.search) qs.set('search', normalized.search)
  if (normalized.days) qs.set('days', String(normalized.days))

  return useQuery<EventsListResponse>({
    queryKey: SYSTEM_QUERY_KEYS.eventsList(normalized),
    queryFn: () => apiRequest<EventsListResponse>(`/events?${qs.toString()}`),
    enabled,
  })
}

export function useSettingsSchema(enabled = true) {
  return useQuery<SettingsSchemaResponse>({
    queryKey: SYSTEM_QUERY_KEYS.settingsSchema,
    queryFn: () => apiRequest<SettingsSchemaResponse>('/settings/schema'),
    enabled,
    staleTime: Infinity,
  })
}

export function useSettingsValues(enabled = true) {
  return useQuery<SettingsResponse>({
    queryKey: SYSTEM_QUERY_KEYS.settingsValues,
    queryFn: () => apiRequest<SettingsResponse>('/settings'),
    enabled,
  })
}

export function usePatchSettings() {
  const qc = useQueryClient()
  return useMutation<SettingsResponse, Error, SettingsPatchRequest>({
    mutationFn: (body) =>
      apiRequest<SettingsResponse>('/settings', {
        method: 'PATCH',
        body,
      }),
    onSuccess: (next) => {
      qc.setQueryData<SettingsResponse>(SYSTEM_QUERY_KEYS.settingsValues, next)
    },
  })
}

export function useSystemDiagnostics(enabled = true) {
  return useQuery<SystemDiagnosticsResponse>({
    queryKey: SYSTEM_QUERY_KEYS.diagnostics,
    queryFn: () => apiRequest<SystemDiagnosticsResponse>('/system/diagnostics'),
    enabled,
  })
}

export function useRefreshSystemDiagnostics() {
  const qc = useQueryClient()
  return useMutation<SystemDiagnosticsResponse, Error, void>({
    mutationFn: () =>
      apiRequest<SystemDiagnosticsResponse>('/system/diagnostics?refresh=true'),
    onSuccess: (next) => {
      qc.setQueryData<SystemDiagnosticsResponse>(SYSTEM_QUERY_KEYS.diagnostics, next)
    },
  })
}

export function useCleanupStorage() {
  const qc = useQueryClient()
  return useMutation<CleanupStorageResponse, Error, { retentionDays?: number; targetMachineId?: string } | undefined>({
    mutationFn: (opts) => {
      const qs = new URLSearchParams()
      if (opts?.retentionDays !== undefined && opts.retentionDays >= 0) {
        qs.set('retention_days', String(Math.round(opts.retentionDays)))
      }
      if (opts?.targetMachineId) {
        qs.set('target_machine_id', opts.targetMachineId)
      }
      const suffix = qs.toString() ? `?${qs.toString()}` : ''
      return apiRequest<CleanupStorageResponse>(`/system/cleanup-storage${suffix}`, {
        method: 'POST',
      })
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: SYSTEM_QUERY_KEYS.diagnostics })
      void qc.invalidateQueries({ queryKey: ['library'] })
      void qc.invalidateQueries({ queryKey: ['studio', 'videos'] })
      void qc.invalidateQueries({ queryKey: SYSTEM_QUERY_KEYS.eventsRoot })
    },
  })
}

export function usePruneLogs() {
  const qc = useQueryClient()
  return useMutation<PruneLogsResponse, Error, { days?: number } | undefined>({
    mutationFn: (opts) => {
      const days = opts?.days ?? 30
      return apiRequest<PruneLogsResponse>(`/system/prune-logs?days=${encodeURIComponent(String(days))}`, {
        method: 'POST',
      })
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: SYSTEM_QUERY_KEYS.eventsRoot })
      void qc.invalidateQueries({ queryKey: SYSTEM_QUERY_KEYS.diagnostics })
    },
  })
}

export function useTestWebhook() {
  const qc = useQueryClient()
  return useMutation<TestWebhookResponse, Error, TestWebhookRequest | undefined>({
    mutationFn: (body) =>
      apiRequest<TestWebhookResponse>('/system/test-webhook', {
        method: 'POST',
        body: body ?? {},
      }),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: SYSTEM_QUERY_KEYS.eventsRoot })
    },
  })
}
