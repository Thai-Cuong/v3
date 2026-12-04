import { useQuery } from '@tanstack/react-query'
import { apiRequest } from '@/shared/api/httpClient'
import type { components } from '@/api/schema'

export type HealthCheckResponse = components['schemas']['HealthCheckResponse']

export const HEALTH_QUERY_KEY = ['system', 'health'] as const

export function useHealthQuery(enabled = true) {
  return useQuery<HealthCheckResponse>({
    queryKey: HEALTH_QUERY_KEY,
    queryFn: () => apiRequest<HealthCheckResponse>('/health', { skipAuthRefresh: true }),
    enabled,
  })
}
