import { useEffect, useMemo, useState } from 'react'
import {
  BUILTIN_VIEWS,
  SAVED_VIEWS_KEY,
  type DownloadedFilter,
  type MappingFilter,
  type SavedView,
} from './libraryHelpers'

interface UseLibrarySavedViewsOptions {
  userId?: string
  channelFilter: string
  dlFilter: DownloadedFilter
  mapFilter: MappingFilter
  minViews: number
  initialActiveViewId: string
  setChannelFilter: (v: string) => void
  setDlFilter: (v: DownloadedFilter) => void
  setMapFilter: (v: MappingFilter) => void
  setMinViews: (v: number) => void
  setPage: (p: number) => void
  pushToast: (tone: 'success' | 'warning' | 'error' | 'info', msg: string) => void
}

function readStoredViews(storageKey: string): SavedView[] {
  try {
    const raw = window.localStorage.getItem(storageKey)
    const parsed: unknown = raw ? JSON.parse(raw) : []
    return Array.isArray(parsed)
      ? parsed.filter(
          (v): v is SavedView =>
            Boolean(v && typeof v === 'object' && typeof (v as SavedView).id === 'string')
        )
      : []
  } catch {
    return []
  }
}

export function useLibrarySavedViews({
  userId,
  channelFilter,
  dlFilter,
  mapFilter,
  minViews,
  initialActiveViewId,
  setChannelFilter,
  setDlFilter,
  setMapFilter,
  setMinViews,
  setPage,
  pushToast,
}: UseLibrarySavedViewsOptions) {
  const savedViewsStorageKey = userId ? `${SAVED_VIEWS_KEY}_${userId}` : SAVED_VIEWS_KEY

  const [activeViewId, setActiveViewId] = useState<string>(initialActiveViewId)
  const [customViews, setCustomViews] = useState<SavedView[]>(() =>
    readStoredViews(savedViewsStorageKey)
  )
  const [savingViewOpen, setSavingViewOpen] = useState(false)
  const [newViewName, setNewViewName] = useState('')

  useEffect(() => {
    setCustomViews(readStoredViews(savedViewsStorageKey))
  }, [savedViewsStorageKey])

  const allSavedViews = useMemo(() => [...BUILTIN_VIEWS, ...customViews], [customViews])

  const applySavedView = (view: SavedView) => {
    setActiveViewId(view.id)
    setChannelFilter(view.channelFilter)
    setDlFilter(view.dlFilter)
    setMapFilter(view.mapFilter)
    setMinViews(view.minViews)
    setPage(1)
  }

  const handleSaveCustomView = () => {
    const clean = newViewName.trim()
    if (!clean) {
      pushToast('warning', 'Vui lòng nhập tên bộ lọc cần lưu.')
      return
    }
    const created: SavedView = {
      id: `custom_${Date.now()}`,
      name: clean,
      channelFilter,
      dlFilter,
      mapFilter,
      minViews,
    }
    const next = [...customViews, created]
    setCustomViews(next)
    setActiveViewId(created.id)
    setNewViewName('')
    setSavingViewOpen(false)
    try {
      window.localStorage.setItem(savedViewsStorageKey, JSON.stringify(next))
    } catch {
      // ignore storage quota errors
    }
    pushToast('success', `Đã lưu bộ lọc nhanh "${clean}".`)
  }

  const handleDeleteCustomView = (id: string) => {
    const next = customViews.filter((v) => v.id !== id)
    setCustomViews(next)
    if (activeViewId === id) applySavedView(BUILTIN_VIEWS[0])
    try {
      window.localStorage.setItem(savedViewsStorageKey, JSON.stringify(next))
    } catch {
      // ignore
    }
  }

  return {
    activeViewId,
    setActiveViewId,
    allSavedViews,
    savingViewOpen,
    setSavingViewOpen,
    newViewName,
    setNewViewName,
    applySavedView,
    handleSaveCustomView,
    handleDeleteCustomView,
  }
}
