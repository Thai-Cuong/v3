import { useEffect, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { fetchWSTicket, getAccessToken, refreshSession } from '@/shared/api/httpClient'

export interface RealtimeEvent<TPayload = Record<string, unknown>> {
  type: string
  payload: TPayload
  timestamp: string
}

const EVENT_TO_QUERY_KEYS: Record<string, readonly (readonly string[])[]> = {
  'desktop.status': [['desktop']],
  'library.synced': [['library'], ['studio', 'videos'], ['dashboard']],
  'crawl.progress': [['channels', 'list'], ['library'], ['dashboard']],
  'download.progress': [['downloads'], ['library'], ['studio', 'videos']],
  'matching.updated': [['matching'], ['dashboard']],
  'mix.progress': [['studio', 'videos'], ['publishing']],
  'pipeline.progress': [['library'], ['studio', 'videos'], ['publishing']],
  'publish.progress': [['publishing'], ['accounts'], ['dashboard'], ['auth']],
  'account.updated': [['accounts'], ['dashboard']],
  'quota.updated': [['auth'], ['dashboard']],
  'event.logged': [['events']],
}

const PROGRESS_EVENTS_WITH_INTERMEDIATE_STATES = new Set([
  'crawl.progress',
  'download.progress',
  'mix.progress',
  'pipeline.progress',
  'matching.updated',
  'task.progress',
])

const INTERMEDIATE_PROGRESS_STATUSES = new Set([
  'CRAWLING',
  'DOWNLOADING',
  'RUNNING',
  'QUEUED',
  'STARTING',
  'MIXING',
])

const TERMINAL_PUBLISH_STATUSES = new Set([
  'PUBLISHED',
  'DRYRUN_OK',
  'FAILED',
  'ERROR',
  'OUTCOME_UNKNOWN',
  'RETRY_WAIT',
  'CANCELLED',
  'DONE',
])

const WS_KEEPALIVE_INTERVAL_MS = 25_000

const IMMEDIATE_REALTIME_PREFIXES = new Set(['desktop', 'events'])

export const REALTIME_INVALIDATE_DEBOUNCE_MS = 250
export const REALTIME_RECENT_FETCH_GUARD_MS = 1500

/**
 * Single WebSocket connection per logged-in tab (`/ws/web?ticket=...`) using short-lived
 * single-use tickets, duplicate-socket guards, exponential backoff, visibility resume,
 * and 250ms debounced TanStack Query cache invalidation.
 */
export function useRealtime(enabled: boolean, onEvent?: (ev: RealtimeEvent) => void): void {
  const queryClient = useQueryClient()
  const cbRef = useRef(onEvent)
  cbRef.current = onEvent

  useEffect(() => {
    if (!enabled) return
    let stopped = false
    let connecting = false
    let ws: WebSocket | null = null
    let timer: number | undefined
    let pingTimer: number | undefined
    let backoffMs = 2000
    const pendingKeys = new Map<string, readonly string[]>()
    let invalidateTimer: number | undefined

    const flushInvalidations = () => {
      invalidateTimer = undefined
      if (stopped || pendingKeys.size === 0) return
      const keys = Array.from(pendingKeys.values())
      pendingKeys.clear()
      const now = Date.now()
      for (const queryKey of keys) {
        const useRecentGuard = !IMMEDIATE_REALTIME_PREFIXES.has(queryKey[0] ?? '')
        void queryClient.invalidateQueries({
          queryKey,
          predicate: (q) => {
            if (q.state.fetchStatus === 'fetching') return false
            if (
              useRecentGuard &&
              q.state.dataUpdatedAt > 0 &&
              now - q.state.dataUpdatedAt <= REALTIME_RECENT_FETCH_GUARD_MS
            ) {
              return false
            }
            return true
          },
        })
      }
    }

    const scheduleInvalidation = (eventType: string, payload?: Record<string, unknown>) => {
      if (PROGRESS_EVENTS_WITH_INTERMEDIATE_STATES.has(eventType)) {
        const rawStatus = String(payload?.status ?? payload?.stage ?? '').toUpperCase()
        if (INTERMEDIATE_PROGRESS_STATUSES.has(rawStatus)) {
          return
        }
      }
      if (eventType === 'publish.progress') {
        const rawStatus = typeof payload?.status === 'string' ? payload.status.toUpperCase() : ''
        if (!TERMINAL_PUBLISH_STATUSES.has(rawStatus)) {
          if (
            INTERMEDIATE_PROGRESS_STATUSES.has(rawStatus) ||
            (typeof payload?.progress === 'number' && payload.progress < 95)
          ) {
            return
          }
        }
      }
      const queryKeys = EVENT_TO_QUERY_KEYS[eventType]
      if (!queryKeys || queryKeys.length === 0) return
      for (const qk of queryKeys) {
        pendingKeys.set(qk.join('\0'), qk)
      }
      if (invalidateTimer !== undefined) {
        window.clearTimeout(invalidateTimer)
      }
      invalidateTimer = window.setTimeout(flushInvalidations, REALTIME_INVALIDATE_DEBOUNCE_MS)
    }

    const clearTimer = () => {
      if (timer !== undefined) {
        window.clearTimeout(timer)
        timer = undefined
      }
    }

    const clearPingTimer = () => {
      if (pingTimer !== undefined) {
        window.clearInterval(pingTimer)
        pingTimer = undefined
      }
    }

    const scheduleReconnect = () => {
      if (stopped) return
      clearTimer()
      const delay = backoffMs + Math.floor(Math.random() * 500)
      backoffMs = Math.min(backoffMs * 2, 30000)
      timer = window.setTimeout(() => {
        timer = undefined
        void connect(true)
      }, delay)
    }

    const connect = async (needsRefresh: boolean) => {
      if (stopped || document.hidden || connecting) return
      if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
        return
      }
      clearTimer()
      connecting = true
      try {
        if (needsRefresh || !getAccessToken()) {
          const refreshed = await refreshSession()
          if (!refreshed && needsRefresh) {
            if (!stopped && !document.hidden) scheduleReconnect()
            return
          }
        }
        if (!getAccessToken() || stopped || document.hidden) {
          if (!stopped && !document.hidden) scheduleReconnect()
          return
        }
        let ticket = ''
        try {
          ticket = await fetchWSTicket()
        } catch {
          scheduleReconnect()
          return
        }
        if (!ticket || stopped || document.hidden) {
          if (!stopped && !document.hidden) scheduleReconnect()
          return
        }
        const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
        const openedAt = Date.now()
        const sock = new WebSocket(`${proto}//${window.location.host}/ws/web?ticket=${encodeURIComponent(ticket)}`)
        ws = sock

        sock.onopen = () => {
          backoffMs = 2000
          clearPingTimer()
          pingTimer = window.setInterval(() => {
            if (ws === sock && sock.readyState === WebSocket.OPEN) {
              try {
                sock.send('ping')
              } catch {
                // ignore send race during close
              }
            }
          }, WS_KEEPALIVE_INTERVAL_MS)
        }
        sock.onmessage = (e) => {
          try {
            const parsed = JSON.parse(String(e.data)) as RealtimeEvent
            scheduleInvalidation(parsed.type, parsed.payload)
            cbRef.current?.(parsed)
          } catch {
            // ignore malformed frames
          }
        }
        sock.onclose = () => {
          if (ws === sock) {
            ws = null
            clearPingTimer()
          }
          if (stopped || document.hidden) return
          const shortLived = Date.now() - openedAt < 5000
          if (shortLived) {
            scheduleReconnect()
          } else {
            backoffMs = 2000
            clearTimer()
            timer = window.setTimeout(() => {
              timer = undefined
              void connect(true)
            }, 2000)
          }
        }
      } finally {
        connecting = false
      }
    }

    const onVisibility = () => {
      if (
        !document.hidden &&
        !connecting &&
        (!ws || ws.readyState === WebSocket.CLOSED || ws.readyState === WebSocket.CLOSING)
      ) {
        backoffMs = 2000
        void connect(true)
      }
    }

    document.addEventListener('visibilitychange', onVisibility)
    void connect(false)

    return () => {
      stopped = true
      document.removeEventListener('visibilitychange', onVisibility)
      clearTimer()
      clearPingTimer()
      if (invalidateTimer !== undefined) {
        window.clearTimeout(invalidateTimer)
        invalidateTimer = undefined
      }
      pendingKeys.clear()
      const sock = ws
      ws = null
      sock?.close()
    }
  }, [enabled, queryClient])
}
