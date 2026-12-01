import { useEffect, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { fetchWSTicket, getAccessToken, refreshSession } from '@/api/client'

export interface RealtimeEvent<TPayload = Record<string, unknown>> {
  type: string
  payload: TPayload
  timestamp: string
}

const EVENT_TO_QUERY_DOMAIN: Record<string, string[]> = {
  'desktop.status': ['desktop'],
  'library.synced': ['library', 'studio', 'dashboard'],
  'crawl.progress': ['channels', 'library', 'dashboard'],
  'download.progress': ['downloads', 'library', 'studio'],
  'matching.updated': ['matching', 'dashboard'],
  'mix.progress': ['studio', 'publishing'],
  'pipeline.progress': ['library', 'studio', 'publishing'],
  'publish.progress': ['publishing', 'accounts', 'dashboard'],
  'account.updated': ['accounts', 'dashboard'],
  'quota.updated': ['auth', 'dashboard'],
  'event.logged': ['events'],
}

export const REALTIME_INVALIDATE_DEBOUNCE_MS = 250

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
    let backoffMs = 2000
    const pendingDomains = new Set<string>()
    let invalidateTimer: number | undefined

    const flushInvalidations = () => {
      invalidateTimer = undefined
      if (stopped || pendingDomains.size === 0) return
      const domains = Array.from(pendingDomains)
      pendingDomains.clear()
      for (const domain of domains) {
        void queryClient.invalidateQueries({ queryKey: [domain] })
      }
    }

    const scheduleInvalidation = (eventType: string) => {
      const domains = EVENT_TO_QUERY_DOMAIN[eventType]
      if (!domains || domains.length === 0) return
      for (const d of domains) pendingDomains.add(d)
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
          await refreshSession()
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
        }
        sock.onmessage = (e) => {
          try {
            const parsed = JSON.parse(String(e.data)) as RealtimeEvent
            scheduleInvalidation(parsed.type)
            cbRef.current?.(parsed)
          } catch {
            // ignore malformed frames
          }
        }
        sock.onclose = () => {
          if (ws === sock) ws = null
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
      if (invalidateTimer !== undefined) {
        window.clearTimeout(invalidateTimer)
        invalidateTimer = undefined
      }
      pendingDomains.clear()
      const sock = ws
      ws = null
      sock?.close()
    }
  }, [enabled, queryClient])
}
