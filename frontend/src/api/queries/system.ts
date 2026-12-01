import { useQuery } from '@tanstack/react-query'
import { apiRequest } from '@/api/client'
import type { components } from '@/api/schema'

export type CommandSearchResponse = components['schemas']['CommandSearchResponse']
export type CommandSearchAccount = components['schemas']['CommandSearchAccount']
export type CommandSearchChannel = components['schemas']['CommandSearchChannel']
export type CommandSearchVideo = components['schemas']['CommandSearchVideo']
export type CommandSearchPublishJob = components['schemas']['CommandSearchPublishJob']
export type CommandSearchMatchingRow = components['schemas']['CommandSearchMatchingRow']

export const SYSTEM_QUERY_KEYS = {
  commandSearch: (q: string) => ['system', 'command-search', q] as const,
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
