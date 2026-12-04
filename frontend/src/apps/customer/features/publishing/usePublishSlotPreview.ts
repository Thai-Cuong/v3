import { useEffect, useMemo, useRef, useState } from 'react'
import {
  usePreviewPublishSlots,
  type PreviewPublishSlotsResponse,
} from '@/api/queries/publishing'
import {
  generateAutoSchedulePreview,
  parseHhmmToMinutes,
  todayYmd,
} from '@/shared/schedule'

export function usePublishSlotPreview({
  enabled,
  targetDate,
  count,
  startTime,
  endTime,
  jitterMinutes,
  seed,
}: {
  enabled: boolean
  targetDate: string
  count: number
  startTime: string
  endTime: string
  jitterMinutes: number
  seed: number
}) {
  const previewSlotsMut = usePreviewPublishSlots()
  const previewSlotsMutRef = useRef(previewSlotsMut.mutateAsync)
  previewSlotsMutRef.current = previewSlotsMut.mutateAsync

  const [remotePreview, setRemotePreview] = useState<PreviewPublishSlotsResponse | null>(null)

  const effectiveDate = targetDate || todayYmd()
  const localPreview = useMemo(
    () =>
      generateAutoSchedulePreview(
        effectiveDate,
        count,
        startTime || '08:00',
        endTime || '22:00',
        jitterMinutes,
        seed
      ),
    [effectiveDate, count, startTime, endTime, jitterMinutes, seed]
  )

  useEffect(() => {
    if (!enabled) {
      setRemotePreview(null)
      return
    }
    const startH = Math.floor(parseHhmmToMinutes(startTime || '08:00', 480) / 60)
    const rawEndH = Math.ceil(parseHhmmToMinutes(endTime || '22:00', 1320) / 60)
    const endH = rawEndH > startH ? Math.min(24, rawEndH) : Math.min(24, startH + 1)
    let cancelled = false
    const timer = window.setTimeout(() => {
      void previewSlotsMutRef
        .current({
          target_date: effectiveDate,
          start_hour: startH,
          end_hour: endH,
          start_time_hhmm: startTime || '08:00',
          end_time_hhmm: endTime || '22:00',
          count,
          jitter_minutes: jitterMinutes,
          seed,
        })
        .then((res) => {
          if (!cancelled) setRemotePreview(res)
        })
        .catch(() => {
          if (!cancelled) setRemotePreview(null)
        })
    }, 120)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [enabled, effectiveDate, count, startTime, endTime, jitterMinutes, seed])

  const displayTimes =
    remotePreview && remotePreview.display_times.length > 0
      ? remotePreview.display_times
      : localPreview.displayTimes

  const slotsIso = useMemo(() => {
    if (remotePreview && remotePreview.slots.length === count) {
      return remotePreview.slots.map((s) =>
        /^\d{1,2}:\d{2}$/.test(s)
          ? new Date(`${effectiveDate}T${s.padStart(5, '0')}:00+07:00`).toISOString()
          : s
      )
    }
    return localPreview.slotsIso
  }, [remotePreview, count, effectiveDate, localPreview.slotsIso])

  const tooDense = remotePreview ? remotePreview.too_dense : localPreview.summary.tooDense
  const summaryMessage =
    remotePreview?.warning ||
    remotePreview?.summary_text ||
    localPreview.summary.summaryText

  return {
    displayTimes,
    slotsIso,
    tooDense,
    summaryMessage,
    clearRemotePreview: () => setRemotePreview(null),
  }
}
