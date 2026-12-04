import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { apiRequest, getAccessToken } from '@/shared/api/httpClient'
import { useRealtime, type RealtimeEvent } from '@/shared/realtime'
import { useOptionalCustomerAuth } from './CustomerAuthProvider'
import {
  capAndOrderJobs,
  mergeBackgroundJob,
  normalizeJobFromEvent,
  resolveItemMs,
  type AutoPrepareState,
  type BackgroundJobItem,
  type BackgroundJobKind,
  type BackgroundJobStatus,
} from './jobTrayNormalizer'

export type { AutoPrepareState, BackgroundJobItem, BackgroundJobKind, BackgroundJobStatus }

export interface JobTrayContextValue {
  backgroundJobs: BackgroundJobItem[]
  autoPrepareByVideo: Record<string, AutoPrepareState>
  syncServerTasks: (items: BackgroundJobItem[], fetchedAtMs: number) => void
  clearFinishedJobs: () => void
  ingestRealtimeEvent: (ev: RealtimeEvent) => void
}

const JobTrayContext = createContext<JobTrayContextValue | null>(null)

export function JobTrayProvider({ children }: { children: React.ReactNode }) {
  const qc = useQueryClient()
  const auth = useOptionalCustomerAuth()
  const user = auth?.user ?? null
  const registerSessionResetListener = auth?.registerSessionResetListener

  const [backgroundJobs, setBackgroundJobs] = useState<BackgroundJobItem[]>([])
  const [autoPrepareByVideo, setAutoPrepareByVideo] = useState<Record<string, AutoPrepareState>>({})
  const clearedAtMsRef = useRef<number>(0)

  const prevUserIdRef = useRef<string | null>(user?.id ?? null)
  useEffect(() => {
    const uid = user?.id ?? null
    if (prevUserIdRef.current !== uid) {
      prevUserIdRef.current = uid
      clearedAtMsRef.current = 0
      setBackgroundJobs([])
      setAutoPrepareByVideo({})
    }
  }, [user?.id])

  useEffect(() => {
    if (!registerSessionResetListener) return
    return registerSessionResetListener(() => {
      clearedAtMsRef.current = 0
      setBackgroundJobs([])
      setAutoPrepareByVideo({})
    })
  }, [registerSessionResetListener])

  const syncServerTasks = useCallback((serverItems: BackgroundJobItem[], fetchedAtMs: number) => {
    setBackgroundJobs((prev) => {
      const localById = new Map(prev.map((item) => [item.id, item]))
      const merged = new Map<string, BackgroundJobItem>()
      const clearedAt = clearedAtMsRef.current

      for (const srv of serverItems) {
        const srvMs = resolveItemMs(srv)
        const isFinished = srv.status === 'done' || srv.status === 'error'
        if (isFinished && clearedAt > 0 && srvMs <= clearedAt) {
          continue
        }
        const local = localById.get(srv.id)
        if (local && resolveItemMs(local) > srvMs) {
          merged.set(srv.id, local)
        } else {
          merged.set(srv.id, { ...srv, updatedMs: srvMs })
        }
      }

      for (const local of prev) {
        if (merged.has(local.id)) continue
        const localMs = resolveItemMs(local)
        const isFinished = local.status === 'done' || local.status === 'error'
        if (isFinished && clearedAt > 0 && localMs <= clearedAt) continue
        if (localMs >= fetchedAtMs - 1500) {
          merged.set(local.id, local)
        }
      }

      return capAndOrderJobs(Array.from(merged.values()))
    })
  }, [])

  const ingestRealtimeEvent = useCallback((ev: RealtimeEvent) => {
    if (ev.type === 'task.cleared') {
      const p = (ev.payload || {}) as Record<string, unknown>
      const clearedMs =
        typeof p.cleared_at_ms === 'number' && Number.isFinite(p.cleared_at_ms)
          ? p.cleared_at_ms
          : Date.now()
      clearedAtMsRef.current = Math.max(clearedAtMsRef.current, clearedMs)
      setBackgroundJobs((prev) =>
        prev.filter(
          (item) =>
            item.status === 'queued' ||
            item.status === 'running' ||
            resolveItemMs(item) > clearedMs
        )
      )
      return
    }
    const { job, autoPrep } = normalizeJobFromEvent(ev)
    if (job) {
      setBackgroundJobs((prev) => mergeBackgroundJob(prev, job))
    }
    if (autoPrep) {
      setAutoPrepareByVideo((prev) => ({
        ...prev,
        [autoPrep.videoId]: autoPrep,
      }))
    }
  }, [])

  const clearFinishedJobs = useCallback(() => {
    const nowMs = Date.now()
    clearedAtMsRef.current = Math.max(clearedAtMsRef.current, nowMs)
    setBackgroundJobs((prev) =>
      prev.filter((item) => item.status === 'queued' || item.status === 'running')
    )
    qc.setQueryData(['tasks'], (prev: unknown) => {
      if (!prev || typeof prev !== 'object') return prev
      const obj = prev as { items?: BackgroundJobItem[] }
      if (!Array.isArray(obj.items)) return prev
      const kept = obj.items.filter((i) => i.status === 'queued' || i.status === 'running')
      return {
        ...obj,
        items: kept,
        queued_count: kept.filter((i) => i.status === 'queued').length,
        running_count: kept.filter((i) => i.status === 'running').length,
        finished_count: 0,
        error_count: 0,
      }
    })
    void apiRequest('/tasks/finished', { method: 'DELETE' }).catch(() => undefined)
  }, [qc])

  useRealtime(Boolean(user) && Boolean(getAccessToken()), ingestRealtimeEvent)

  useEffect(() => {
    const onCustomRealtime = (e: Event) => {
      const custom = e as CustomEvent<RealtimeEvent>
      if (custom.detail && typeof custom.detail.type === 'string') {
        ingestRealtimeEvent(custom.detail)
      }
    }
    window.addEventListener('svs:realtime-event', onCustomRealtime)
    return () => window.removeEventListener('svs:realtime-event', onCustomRealtime)
  }, [ingestRealtimeEvent])

  const value = useMemo<JobTrayContextValue>(
    () => ({
      backgroundJobs,
      autoPrepareByVideo,
      syncServerTasks,
      clearFinishedJobs,
      ingestRealtimeEvent,
    }),
    [backgroundJobs, autoPrepareByVideo, syncServerTasks, clearFinishedJobs, ingestRealtimeEvent]
  )

  return <JobTrayContext.Provider value={value}>{children}</JobTrayContext.Provider>
}

export function useJobTray(): JobTrayContextValue {
  const ctx = useContext(JobTrayContext)
  if (!ctx) {
    throw new Error('useJobTray phải được sử dụng bên trong JobTrayProvider')
  }
  return ctx
}
