export function todayYmd(): string {
  const now = new Date()
  const y = now.getFullYear()
  const m = String(now.getMonth() + 1).padStart(2, '0')
  const d = String(now.getDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}

export function parseHhmmToMinutes(hhmm: string, fallbackMinutes: number): number {
  const m = /^(\d{1,2}):(\d{2})$/.exec((hhmm || '').trim())
  if (!m) return fallbackMinutes
  const hh = Math.min(23, Math.max(0, Number(m[1])))
  const mm = Math.min(59, Math.max(0, Number(m[2])))
  return hh * 60 + mm
}

export function getWindowMinutes(startHhmm: string, endHhmm: string): number {
  const start = parseHhmmToMinutes(startHhmm, 8 * 60)
  const end = parseHhmmToMinutes(endHhmm, 22 * 60)
  if (end > start) return end - start
  if (end === start) return 60
  return 24 * 60 - start + end
}

export interface AutoScheduleSummary {
  count: number
  windowMinutes: number
  avgStepMin: number
  requestedJitterMin: number
  effectiveJitterMin: number
  wasCapped: boolean
  tooDense: boolean
  warningLevel: 'none' | 'info' | 'danger'
  summaryText: string
}

export function computeAutoScheduleSummary(
  count: number,
  startHhmm: string,
  endHhmm: string,
  requestedJitterMin: number
): AutoScheduleSummary {
  const safeCount = Math.max(0, Math.floor(count))
  const safeReqJitter = Math.max(0, Math.min(60, Math.floor(requestedJitterMin || 0)))
  const windowMinutes = getWindowMinutes(startHhmm, endHhmm)
  const avgStepMin = safeCount > 0 ? windowMinutes / safeCount : windowMinutes
  const maxSafeJitter =
    safeCount <= 1
      ? Math.min(safeReqJitter, Math.floor(windowMinutes * 0.25))
      : Math.floor(avgStepMin * 0.35)
  const effectiveJitterMin = Math.max(0, Math.min(safeReqJitter, maxSafeJitter))
  const wasCapped = safeCount > 1 && safeReqJitter > effectiveJitterMin
  const tooDense = safeCount > 1 && avgStepMin < 5
  const warningLevel: 'none' | 'info' | 'danger' = tooDense
    ? 'danger'
    : wasCapped || safeCount > 0
      ? 'info'
      : 'none'

  const fmtStep = (min: number) => {
    if (min >= 60) {
      const h = Math.floor(min / 60)
      const r = Math.round(min % 60)
      return r > 0 ? `${h} giờ ${r} phút` : `${h} giờ`
    }
    return min >= 10 ? `${Math.round(min)} phút` : `${Number(min.toFixed(1))} phút`
  }

  let summaryText = ''
  if (safeCount === 0) {
    summaryText = `Khung giờ ${startHhmm} – ${endHhmm} (${fmtStep(windowMinutes)}), lệch giờ ngẫu nhiên ±${safeReqJitter} phút.`
  } else if (tooDense) {
    summaryText = `Cảnh báo: Các video đang cách nhau dưới 5 phút (~${fmtStep(
      avgStepMin
    )}/video) — mật độ đăng quá dày, hãy giãn khung giờ hoặc giảm số bài.`
  } else if (safeCount === 1) {
    summaryText = `Tự chọn 1 khung giờ ngẫu nhiên trong ${startHhmm} – ${endHhmm}${
      effectiveJitterMin > 0 ? ` (lệch ±${effectiveJitterMin} phút)` : ''
    }.`
  } else {
    const jitterPart =
      effectiveJitterMin > 0
        ? wasCapped
          ? `lệch giờ tự co còn ±${effectiveJitterMin} phút để tránh trùng giờ`
          : `lệch giờ ngẫu nhiên ±${effectiveJitterMin} phút`
        : wasCapped
          ? 'lịch quá dày, tự bỏ lệch giờ để tránh trùng phút'
          : 'không lệch giờ'
    summaryText = `Tự rải ${safeCount} video trong ${startHhmm} – ${endHhmm} · trung bình ~${fmtStep(
      avgStepMin
    )}/video (${jitterPart}).`
  }

  return {
    count: safeCount,
    windowMinutes,
    avgStepMin,
    requestedJitterMin: safeReqJitter,
    effectiveJitterMin,
    wasCapped,
    tooDense,
    warningLevel,
    summaryText,
  }
}

export function formatMinutesToHhmm(totalMin: number): string {
  const wrapped = ((Math.round(totalMin) % 1440) + 1440) % 1440
  const hh = String(Math.floor(wrapped / 60)).padStart(2, '0')
  const mm = String(wrapped % 60).padStart(2, '0')
  return `${hh}:${mm}`
}

export function generateAutoSchedulePreview(
  dateYmd: string,
  count: number,
  startHhmm: string,
  endHhmm: string,
  requestedJitterMin: number,
  seed?: number
): { slotsIso: string[]; displayTimes: string[]; summary: AutoScheduleSummary } {
  const safeCount = Math.max(0, Math.floor(count))
  const summary = computeAutoScheduleSummary(safeCount, startHhmm, endHhmm, requestedJitterMin)
  if (safeCount === 0) return { slotsIso: [], displayTimes: [], summary }

  const [y, m, d] = (dateYmd || todayYmd()).split('-').map(Number)
  const baseDate = new Date(
    Number.isFinite(y) ? y : new Date().getFullYear(),
    Number.isFinite(m) ? m - 1 : new Date().getMonth(),
    Number.isFinite(d) ? d : new Date().getDate(),
    0,
    0,
    0,
    0
  )

  const startMin = parseHhmmToMinutes(startHhmm, 8 * 60)
  const step = summary.windowMinutes / safeCount
  const jitter = summary.effectiveJitterMin
  const minGapMin = safeCount > 1 ? Math.min(1, step * 0.5) : 0

  let rngState = (seed ?? Math.floor(Math.random() * 1_000_000)) >>> 0
  const nextRand = () => {
    rngState = (rngState * 1664525 + 1013904223) >>> 0
    return rngState / 0xffffffff
  }

  const results: number[] = []
  for (let i = 0; i < safeCount; i++) {
    const center = startMin + (i + 0.5) * step
    const offset = jitter > 0 ? (nextRand() * 2 - 1) * jitter : 0
    let scheduledMin = center + offset
    if (i > 0 && scheduledMin <= results[i - 1] + minGapMin) {
      scheduledMin = results[i - 1] + minGapMin
    }
    const maxAllowed = startMin + summary.windowMinutes
    if (scheduledMin > maxAllowed) {
      scheduledMin = maxAllowed
    }
    results.push(scheduledMin)
  }

  const slotsIso = results.map((mins) =>
    new Date(baseDate.getTime() + Math.round(mins * 60_000)).toISOString()
  )
  const displayTimes = results.map((mins) => formatMinutesToHhmm(mins))
  return { slotsIso, displayTimes, summary }
}

export function generateAutoScheduleTimestamps(
  dateYmd: string,
  count: number,
  startHhmm: string,
  endHhmm: string,
  requestedJitterMin: number
): string[] {
  const safeCount = Math.max(0, Math.floor(count))
  if (safeCount === 0) return []

  const [y, m, d] = (dateYmd || todayYmd()).split('-').map(Number)
  const baseDate = new Date(
    Number.isFinite(y) ? y : new Date().getFullYear(),
    Number.isFinite(m) ? m - 1 : new Date().getMonth(),
    Number.isFinite(d) ? d : new Date().getDate(),
    0,
    0,
    0,
    0
  )

  const startMin = parseHhmmToMinutes(startHhmm, 8 * 60)
  const summary = computeAutoScheduleSummary(safeCount, startHhmm, endHhmm, requestedJitterMin)
  const step = summary.windowMinutes / safeCount
  const jitter = summary.effectiveJitterMin

  const results: number[] = []
  const minGapMin = safeCount > 1 ? Math.min(1, step * 0.5) : 0

  for (let i = 0; i < safeCount; i++) {
    const center = startMin + (i + 0.5) * step
    const offset = jitter > 0 ? (Math.random() * 2 - 1) * jitter : 0
    let scheduledMin = center + offset
    if (i > 0 && scheduledMin <= results[i - 1] + minGapMin) {
      scheduledMin = results[i - 1] + minGapMin
    }
    const maxAllowed = startMin + summary.windowMinutes
    if (scheduledMin > maxAllowed) {
      scheduledMin = maxAllowed
    }
    results.push(scheduledMin)
  }

  return results.map((mins) => new Date(baseDate.getTime() + Math.round(mins * 60_000)).toISOString())
}
