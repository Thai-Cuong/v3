import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  API_BASE,
  apiRequest,
  getAccessToken,
  normalizeApiError,
  refreshSession,
} from '@/api/client'
import { AUTH_ME_QUERY_KEY } from '@/api/queries/auth'
import { SYSTEM_QUERY_KEYS } from '@/api/queries/system'
import type { components } from '@/api/schema'

export type PublishJobStatus = components['schemas']['PublishJobResponse']['status']
export type PublishProductInput = components['schemas']['PublishProductInput']
export type PublishProductItem = components['schemas']['PublishProductItem']
export type PublishJobTransitionItem = components['schemas']['PublishJobTransitionItem']
export type PublishJobResponse = components['schemas']['PublishJobResponse']
export type PublishCampaignResponse = components['schemas']['PublishCampaignResponse']
export type PublishingAccountSummary = components['schemas']['PublishingAccountSummary']
export type PublishingChannelSummary = components['schemas']['PublishingChannelSummary']
export type PublishingReadyVideo = components['schemas']['PublishingReadyVideo']
export type AccountDailyQuotaItem = components['schemas']['AccountDailyQuotaItem']
export type PublishingOverviewResponse = components['schemas']['PublishingOverviewResponse']
export type CreatePublishJobRequest = components['schemas']['CreatePublishJobRequest']
export type ReschedulePublishJobRequest = components['schemas']['ReschedulePublishJobRequest']
export type DeletePublishJobResponse = components['schemas']['DeletePublishJobResponse']
export type ExecutePublishJobResponse = components['schemas']['ExecutePublishJobResponse']
export type OutcomeReviewRequest = components['schemas']['OutcomeReviewRequest']
export type CreateCampaignRequest = components['schemas']['CreateCampaignRequest']
export type UpdateCampaignRequest = components['schemas']['UpdateCampaignRequest']
export type ToggleCampaignRequest = components['schemas']['ToggleCampaignRequest']
export type DeleteCampaignResponse = components['schemas']['DeleteCampaignResponse']
export type ScheduleCampaignRequest = components['schemas']['ScheduleCampaignRequest']
export type ScheduleCampaignResponse = components['schemas']['ScheduleCampaignResponse']
export type ScheduleAllCampaignsRequest = components['schemas']['ScheduleAllCampaignsRequest']
export type ScheduleAllCampaignsResponse = components['schemas']['ScheduleAllCampaignsResponse']
export type SheetRowIssueResponse = components['schemas']['SheetRowIssueResponse']
export type SheetPreviewRowResponse = components['schemas']['SheetPreviewRowResponse']
export type SheetPreviewResponse = components['schemas']['SheetPreviewResponse']
export type SheetImportRowResult = components['schemas']['SheetImportRowResult']
export type SheetImportResponse = components['schemas']['SheetImportResponse']
export type SheetExportRequest = components['schemas']['SheetExportRequest']

export const PUBLISHING_QUERY_KEYS = {
  root: ['publishing'] as const,
  overview: (targetDate?: string) =>
    targetDate
      ? (['publishing', 'overview', targetDate] as const)
      : (['publishing', 'overview'] as const),
}

export function createIdempotencyKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `pub_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`
}

async function downloadAuthenticatedBlob(
  path: string,
  options: { method?: 'GET' | 'POST'; body?: unknown; filename: string }
): Promise<Blob> {
  const url = path.startsWith(API_BASE) ? path : `${API_BASE}${path.startsWith('/') ? path : `/${path}`}`
  const execute = async (tokenOverride?: string): Promise<Response> => {
    const headers = new Headers()
    const token = tokenOverride !== undefined ? tokenOverride : getAccessToken()
    if (token) {
      headers.set('Authorization', `Bearer ${token}`)
    }
    let finalBody: BodyInit | undefined
    if (options.body !== undefined && options.body !== null) {
      headers.set('Content-Type', 'application/json')
      finalBody = JSON.stringify(options.body)
    }
    return fetch(url, {
      method: options.method ?? 'GET',
      headers,
      body: finalBody,
      credentials: 'include',
    })
  }

  let resp = await execute()
  if (resp.status === 401) {
    const nextToken = await refreshSession()
    if (nextToken) {
      resp = await execute(nextToken)
    }
  }
  if (!resp.ok) {
    let parsed: unknown = null
    try {
      const text = await resp.text()
      parsed = text ? (JSON.parse(text) as unknown) : null
    } catch {
      parsed = null
    }
    throw normalizeApiError(resp.status, parsed)
  }

  const blob = await resp.blob()
  if (typeof window !== 'undefined' && typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
    const objectUrl = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = objectUrl
    a.download = options.filename
    document.body.appendChild(a)
    a.click()
    a.remove()
    window.setTimeout(() => {
      if (typeof URL.revokeObjectURL === 'function') {
        URL.revokeObjectURL(objectUrl)
      }
    }, 1000)
  }
  return blob
}

export function usePublishingOverview(targetDate?: string, enabled = true) {
  const qs = targetDate ? `?target_date=${encodeURIComponent(targetDate)}` : ''
  return useQuery<PublishingOverviewResponse>({
    queryKey: PUBLISHING_QUERY_KEYS.overview(targetDate),
    queryFn: () => apiRequest<PublishingOverviewResponse>(`/publishing/overview${qs}`),
    enabled,
  })
}

export type CreatePublishJobInput = Omit<CreatePublishJobRequest, 'idempotency_key'> & {
  idempotency_key?: string
}

export function useCreatePublishJob() {
  const qc = useQueryClient()
  return useMutation<PublishJobResponse, Error, CreatePublishJobInput>({
    mutationFn: (payload) => {
      const idempotencyKey = (payload.idempotency_key || '').trim() || createIdempotencyKey()
      return apiRequest<PublishJobResponse>('/publishing/jobs', {
        method: 'POST',
        headers: {
          'Idempotency-Key': idempotencyKey,
        },
        body: {
          ...payload,
          idempotency_key: idempotencyKey,
        },
      })
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: PUBLISHING_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: ['dashboard'] })
    },
  })
}

export function useReschedulePublishJob() {
  const qc = useQueryClient()
  return useMutation<PublishJobResponse, Error, { jobId: string; body: ReschedulePublishJobRequest }>({
    mutationFn: ({ jobId, body }) =>
      apiRequest<PublishJobResponse>(`/publishing/jobs/${encodeURIComponent(jobId)}/reschedule`, {
        method: 'PATCH',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: PUBLISHING_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: ['dashboard'] })
    },
  })
}

export function useDeletePublishJob() {
  const qc = useQueryClient()
  return useMutation<DeletePublishJobResponse, Error, string>({
    mutationFn: (jobId) =>
      apiRequest<DeletePublishJobResponse>(`/publishing/jobs/${encodeURIComponent(jobId)}`, {
        method: 'DELETE',
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: PUBLISHING_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: ['dashboard'] })
    },
  })
}

export function useExecutePublishJob() {
  const qc = useQueryClient()
  return useMutation<ExecutePublishJobResponse, Error, { jobId: string; dryRun?: boolean }>({
    mutationFn: ({ jobId, dryRun = false }) =>
      apiRequest<ExecutePublishJobResponse>(
        `/publishing/jobs/${encodeURIComponent(jobId)}/execute?dry_run=${dryRun ? 'true' : 'false'}`,
        { method: 'POST' }
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: PUBLISHING_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: SYSTEM_QUERY_KEYS.dashboard })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}

export function useOutcomeReviewPublishJob() {
  const qc = useQueryClient()
  return useMutation<PublishJobResponse, Error, { jobId: string; body: OutcomeReviewRequest }>({
    mutationFn: ({ jobId, body }) =>
      apiRequest<PublishJobResponse>(`/publishing/jobs/${encodeURIComponent(jobId)}/outcome-review`, {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: PUBLISHING_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: SYSTEM_QUERY_KEYS.dashboard })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    },
  })
}

export function useCreateCampaign() {
  const qc = useQueryClient()
  return useMutation<PublishCampaignResponse, Error, CreateCampaignRequest>({
    mutationFn: (body) =>
      apiRequest<PublishCampaignResponse>('/publishing/campaigns', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: PUBLISHING_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: ['dashboard'] })
    },
  })
}

export function useUpdateCampaign() {
  const qc = useQueryClient()
  return useMutation<PublishCampaignResponse, Error, { campaignId: string; body: UpdateCampaignRequest }>({
    mutationFn: ({ campaignId, body }) =>
      apiRequest<PublishCampaignResponse>(`/publishing/campaigns/${encodeURIComponent(campaignId)}`, {
        method: 'PATCH',
        body,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: PUBLISHING_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: ['dashboard'] })
    },
  })
}

export function useDeleteCampaign() {
  const qc = useQueryClient()
  return useMutation<DeleteCampaignResponse, Error, string>({
    mutationFn: (campaignId) =>
      apiRequest<DeleteCampaignResponse>(`/publishing/campaigns/${encodeURIComponent(campaignId)}`, {
        method: 'DELETE',
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: PUBLISHING_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: ['dashboard'] })
    },
  })
}

export function useToggleCampaign() {
  const qc = useQueryClient()
  return useMutation<PublishCampaignResponse, Error, { campaignId: string; body?: ToggleCampaignRequest }>({
    mutationFn: ({ campaignId, body }) =>
      apiRequest<PublishCampaignResponse>(
        `/publishing/campaigns/${encodeURIComponent(campaignId)}/toggle`,
        {
          method: 'PATCH',
          body: body ?? {},
        }
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: PUBLISHING_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: ['dashboard'] })
    },
  })
}

export function useScheduleCampaign() {
  const qc = useQueryClient()
  return useMutation<ScheduleCampaignResponse, Error, { campaignId: string; body?: ScheduleCampaignRequest }>({
    mutationFn: ({ campaignId, body }) =>
      apiRequest<ScheduleCampaignResponse>(
        `/publishing/campaigns/${encodeURIComponent(campaignId)}/schedule`,
        {
          method: 'POST',
          body: body ?? {},
        }
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: PUBLISHING_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: ['dashboard'] })
    },
  })
}

export function useScheduleAllCampaigns() {
  const qc = useQueryClient()
  return useMutation<ScheduleAllCampaignsResponse, Error, ScheduleAllCampaignsRequest | undefined>({
    mutationFn: (body) =>
      apiRequest<ScheduleAllCampaignsResponse>('/publishing/campaigns/schedule-all', {
        method: 'POST',
        body: body ?? {},
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: PUBLISHING_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: ['dashboard'] })
    },
  })
}

export function downloadSheetTemplate(): Promise<Blob> {
  return downloadAuthenticatedBlob('/publishing/sheets/template', {
    method: 'GET',
    filename: 'shopee_video_publish_template.xlsx',
  })
}

export type SheetSourceInput =
  | { kind: 'file'; file: File }
  | { kind: 'google_sheets'; google_sheet_url: string }

function buildSheetBody(source: SheetSourceInput): FormData | { google_sheet_url: string } {
  if (source.kind === 'file') {
    const fd = new FormData()
    fd.append('file', source.file)
    return fd
  }
  return { google_sheet_url: source.google_sheet_url.trim() }
}

export function usePreviewSheet() {
  return useMutation<SheetPreviewResponse, Error, SheetSourceInput>({
    mutationFn: (source) =>
      apiRequest<SheetPreviewResponse>('/publishing/sheets/preview', {
        method: 'POST',
        body: buildSheetBody(source),
      }),
  })
}

export function useImportSheet() {
  const qc = useQueryClient()
  return useMutation<SheetImportResponse, Error, SheetSourceInput>({
    mutationFn: (source) =>
      apiRequest<SheetImportResponse>('/publishing/sheets/import', {
        method: 'POST',
        body: buildSheetBody(source),
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: PUBLISHING_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: ['dashboard'] })
    },
  })
}

export function exportSheetJobs(payload?: SheetExportRequest): Promise<Blob> {
  return downloadAuthenticatedBlob('/publishing/sheets/export', {
    method: 'POST',
    body: payload ?? {},
    filename: 'shopee_video_publish_export.xlsx',
  })
}
