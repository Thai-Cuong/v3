import React, { useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  Bookmark,
  Check,
  CheckCircle2,
  Clapperboard,
  Download,
  ExternalLink,
  Film,
  LayoutGrid,
  List,
  LoaderCircle,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  ShoppingBag,
  X,
  Zap,
} from 'lucide-react'
import { ApiError } from '@/api/client'
import { useAccounts } from '@/api/queries/accounts'
import { useChannels } from '@/api/queries/channels'
import { useDesktopDevices } from '@/api/queries/desktop'
import {
  useCreateDownloads,
  useDownloads,
  useLibraryVideos,
  useQuickRunPipeline,
  useRefreshLibraryVideoUrl,
  useRetryDownload,
  type DownloadJobItem,
  type LibraryVideoItem,
} from '@/api/queries/library'
import { useApplyMixBulk, useStudioPresets } from '@/api/queries/studio'
import {
  Button,
  DataTable,
  DesktopNoticeBanner,
  Dialog,
  EmptyState,
  FormField,
  Input,
  KeyValueGrid,
  MediaThumb,
  PageHeader,
  Pagination,
  RowActionMenu,
  SectionPanel,
  Select,
  SelectionToolbar,
  SideSheet,
  StatusText,
  type ColumnSpec,
} from '@/components/ui'
import { useStudio, type AutoPrepareState } from '@/shared/context'
import {
  cn,
  fmtBytes,
  fmtCompact,
  fmtDuration,
  fmtRelativeTime,
  fmtShortDateTime,
} from '@/shared/format'
import { buildLocalMediaUrl, buildLocalThumbUrl } from '@/shared/localPreview'
import { readLocationQuery, videoIdFromLocation } from '@/shared/router'
import {
  computeAutoScheduleSummary,
  generateAutoSchedulePreview,
  todayYmd,
} from '@/shared/schedule'
import { safeExternalHttpUrl } from '@/shared/url'

const SAVED_VIEWS_KEY = 'svs_library_saved_views_v3'

type DownloadedFilter = 'all' | 'yes' | 'no' | 'mixed'
type MappingFilter = 'all' | 'mapped' | 'unmapped' | 'has_products' | 'no_products'

interface SavedView {
  id: string
  name: string
  builtin?: boolean
  channelFilter: string
  dlFilter: DownloadedFilter
  mapFilter: MappingFilter
  minViews: number
}

const BUILTIN_VIEWS: SavedView[] = [
  {
    id: 'view_all',
    name: 'Tất cả',
    builtin: true,
    channelFilter: '',
    dlFilter: 'all',
    mapFilter: 'all',
    minViews: 0,
  },
  {
    id: 'view_ready',
    name: 'Sẵn sàng đăng',
    builtin: true,
    channelFilter: '',
    dlFilter: 'yes',
    mapFilter: 'mapped',
    minViews: 0,
  },
  {
    id: 'view_mixed',
    name: 'Đã Mix',
    builtin: true,
    channelFilter: '',
    dlFilter: 'mixed',
    mapFilter: 'all',
    minViews: 0,
  },
  {
    id: 'view_not_downloaded',
    name: 'Chưa tải MP4',
    builtin: true,
    channelFilter: '',
    dlFilter: 'no',
    mapFilter: 'all',
    minViews: 0,
  },
  {
    id: 'view_high_views',
    name: '> 100K xem',
    builtin: true,
    channelFilter: '',
    dlFilter: 'all',
    mapFilter: 'all',
    minViews: 100_000,
  },
]

function resolveMappingMeta(video: LibraryVideoItem): {
  label: string
  tone: 'success' | 'info' | 'warning' | 'neutral'
  needsMapping: boolean
} {
  const products = Array.isArray(video.products) ? video.products : []
  if (products.length === 0 && !video.has_shop_product) {
    return { label: 'Không có giỏ', tone: 'neutral', needsMapping: false }
  }
  if (products.length === 0) {
    return { label: 'Chưa ghép', tone: 'warning', needsMapping: true }
  }
  const confirmed = products.filter((p) => (p.confirmed_match_count || 0) > 0).length
  if (confirmed === products.length) {
    return { label: 'Đã ghép', tone: 'success', needsMapping: false }
  }
  if (confirmed > 0) {
    return {
      label: `Ghép ${confirmed}/${products.length}`,
      tone: 'info',
      needsMapping: true,
    }
  }
  return { label: 'Chưa ghép', tone: 'warning', needsMapping: true }
}

function resolveLocalMp4Badge(
  video: LibraryVideoItem,
  autoPrep?: AutoPrepareState
): {
  label: string
  tone: 'success' | 'info' | 'neutral' | 'danger'
  inProgress?: boolean
} {
  if (autoPrep) {
    if (autoPrep.stage === 'queued') {
      return { label: 'Đang chờ', tone: 'neutral', inProgress: true }
    }
    if (autoPrep.stage === 'downloading') {
      return { label: 'Đang tải', tone: 'info', inProgress: true }
    }
    if (autoPrep.stage === 'mixing') {
      return { label: 'Đang Mix', tone: 'info', inProgress: true }
    }
    if (autoPrep.stage === 'done') {
      return { label: 'Đã Mix', tone: 'success' }
    }
    if (autoPrep.stage === 'error') {
      return { label: 'Lỗi', tone: 'danger' }
    }
  }
  if (video.local_status === 'MIXED') {
    return { label: 'Đã Mix', tone: 'info' }
  }
  if (video.local_status === 'DOWNLOADED') {
    return { label: 'Đã tải', tone: 'success' }
  }
  return { label: 'Chưa tải', tone: 'neutral' }
}

function formatLibraryError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.code === 'DESKTOP_OFFLINE' || err.status === 503) {
      return 'App máy tính đang mất kết nối. Hãy mở ShopeeVideo.exe để tải hoặc Mix video.'
    }
    if (err.code === 'API_QUOTA_EXCEEDED' || err.status === 429) {
      return `Đã hết hạn mức trong ngày. ${err.message}`
    }
    return err.message || `Thao tác thất bại (HTTP ${err.status})`
  }
  return err instanceof Error ? err.message : String(err)
}

export default function LibraryPage() {
  const {
    user,
    pushToast,
    navigate,
    desktopOnline: ctxDesktopOnline,
    previewToken: ctxToken,
    previewAddr: ctxAddr,
    openVideoPreview,
    autoPrepareByVideo,
  } = useStudio()
  const savedViewsStorageKey = user?.id ? `${SAVED_VIEWS_KEY}_${user.id}` : SAVED_VIEWS_KEY

  const initialQuery = useMemo(
    () => readLocationQuery(window.location.search, window.location.hash),
    []
  )
  const deepLinkedVideoId = useMemo(
    () => videoIdFromLocation(window.location.pathname, window.location.hash),
    []
  )

  const [viewMode, setViewMode] = useState<'table' | 'grid'>('table')
  const [page, setPage] = useState(1)
  const pageSize = 20

  const [channelFilter, setChannelFilter] = useState(initialQuery.channel || '')
  const [dlFilter, setDlFilter] = useState<DownloadedFilter>('all')
  const [mapFilter, setMapFilter] = useState<MappingFilter>('all')
  const [minViews, setMinViews] = useState(0)
  const [search, setSearch] = useState(
    initialQuery.q || initialQuery.query || deepLinkedVideoId || ''
  )
  const [activeViewId, setActiveViewId] = useState<string>(
    initialQuery.channel || initialQuery.q || initialQuery.query || deepLinkedVideoId ? '' : 'view_all'
  )
  const [customViews, setCustomViews] = useState<SavedView[]>(() => {
    try {
      const raw = window.localStorage.getItem(savedViewsStorageKey)
      const parsed: unknown = raw ? JSON.parse(raw) : []
      return Array.isArray(parsed)
        ? parsed.filter((v): v is SavedView => Boolean(v && typeof v === 'object' && typeof (v as SavedView).id === 'string'))
        : []
    } catch {
      return []
    }
  })

  useEffect(() => {
    try {
      const raw = window.localStorage.getItem(savedViewsStorageKey)
      const parsed: unknown = raw ? JSON.parse(raw) : []
      setCustomViews(
        Array.isArray(parsed)
          ? parsed.filter((v): v is SavedView => Boolean(v && typeof v === 'object' && typeof (v as SavedView).id === 'string'))
          : []
      )
    } catch {
      setCustomViews([])
    }
  }, [savedViewsStorageKey])
  const [savingViewOpen, setSavingViewOpen] = useState(false)
  const [newViewName, setNewViewName] = useState('')

  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [detailVideo, setDetailVideo] = useState<LibraryVideoItem | null>(null)
  const [detailVideoFailed, setDetailVideoFailed] = useState(false)
  const [queueOpen, setQueueOpen] = useState(false)
  const [quickOpen, setQuickOpen] = useState(false)
  const [quickTargetIds, setQuickTargetIds] = useState<string[]>([])
  const [qpAccountId, setQpAccountId] = useState('')
  const [qpPresetId, setQpPresetId] = useState('')
  const [qpMode, setQpMode] = useState<'schedule' | 'now'>('schedule')
  const [qpDate, setQpDate] = useState(() => todayYmd())
  const [qpStartTime, setQpStartTime] = useState('08:00')
  const [qpEndTime, setQpEndTime] = useState('22:00')
  const [qpJitterMin, setQpJitterMin] = useState('15')

  const accountsQuery = useAccounts(quickOpen)
  const channelsQuery = useChannels({})
  const desktopDevicesQuery = useDesktopDevices(true)
  const videosQuery = useLibraryVideos({
    page,
    page_size: pageSize,
    channel: channelFilter,
    downloaded: dlFilter,
    mapping: mapFilter,
    search,
  })
  useEffect(() => {
    setSelectedIds([])
  }, [page, channelFilter, dlFilter, mapFilter, search, minViews])
  const downloadsQuery = useDownloads({ page: 1, page_size: 20 }, true)
  const presetsQuery = useStudioPresets(true)

  const createDownloadsMut = useCreateDownloads()
  const refreshUrlMut = useRefreshLibraryVideoUrl()
  const retryDownloadMut = useRetryDownload()
  const applyMixBulkMut = useApplyMixBulk()
  const quickRunMut = useQuickRunPipeline()

  const accounts = accountsQuery.data?.items ?? []

  const rawItems = videosQuery.data?.items ?? []
  const items = useMemo(
    () => (minViews > 0 ? rawItems.filter((v) => (v.views || 0) >= minViews) : rawItems),
    [rawItems, minViews]
  )
  const total = minViews > 0 ? items.length : (videosQuery.data?.total ?? items.length)
  const totalPages = Math.max(1, videosQuery.data?.total_pages ?? 1)
  const channels = channelsQuery.data?.items ?? []
  const downloads = downloadsQuery.data?.items ?? []
  const downloadsTotal = downloadsQuery.data?.total ?? downloads.length
  const failedDownloads = downloads.filter((d) => d.status === 'FAILED').length
  const presets = presetsQuery.data?.items ?? []
  const defaultPreset = useMemo(
    () => presets.find((p) => p.is_default) ?? presets[0] ?? null,
    [presets]
  )

  const allSavedViews = useMemo(() => [...BUILTIN_VIEWS, ...customViews], [customViews])
  const allFilteredIds = useMemo(() => items.map((v) => v.video_id), [items])

  useEffect(() => {
    if (quickOpen && !qpAccountId && accounts.length > 0) {
      setQpAccountId(accounts[0].id)
    }
  }, [quickOpen, qpAccountId, accounts])

  useEffect(() => {
    if (quickOpen && !qpPresetId && defaultPreset) {
      setQpPresetId(defaultPreset.id)
    }
  }, [quickOpen, qpPresetId, defaultPreset])

  const quickSplit = useMemo(() => {
    const activeIds = quickTargetIds.length > 0 ? quickTargetIds : selectedIds
    const chosen = items.filter((v) => activeIds.includes(v.video_id))
    const eligible = chosen.filter((v) => !resolveMappingMeta(v).needsMapping)
    const blockedUnmapped = chosen.filter((v) => resolveMappingMeta(v).needsMapping)
    return { eligible, blockedUnmapped }
  }, [items, quickTargetIds, selectedIds])

  const openQuickPipeline = (explicitIds?: string[]) => {
    const targetIds = explicitIds && explicitIds.length > 0 ? explicitIds : selectedIds
    setQuickTargetIds(targetIds)
    if (defaultPreset && !qpPresetId) setQpPresetId(defaultPreset.id)
    setQpDate(todayYmd())
    setQuickOpen(true)
  }

  const handleRunQuickPipeline = async () => {
    if (quickSplit.eligible.length === 0) {
      pushToast('warning', 'Không có video nào đã ghép sản phẩm để đăng nhanh.')
      return
    }
    if (!qpAccountId) {
      pushToast('warning', 'Vui lòng chọn tài khoản đăng.')
      return
    }
    const eligible = quickSplit.eligible
    const parsedJitter = Number.isFinite(Number(qpJitterMin)) ? Math.max(0, Number(qpJitterMin)) : 15
    const preview =
      qpMode === 'schedule'
        ? generateAutoSchedulePreview(qpDate, eligible.length, qpStartTime, qpEndTime, parsedJitter)
        : null
    let done = 0
    let failed = 0
    for (let idx = 0; idx < eligible.length; idx++) {
      const v = eligible[idx]
      try {
        await quickRunMut.mutateAsync({
          video_id: v.video_id,
          account_id: qpAccountId,
          preset_id: qpPresetId || defaultPreset?.id || null,
          caption: (v.description || '').slice(0, 150),
          scheduled_at: qpMode === 'schedule' ? preview?.slotsIso[idx] ?? null : null,
        })
        done++
      } catch {
        failed++
      }
    }
    setQuickOpen(false)
    setQuickTargetIds([])
    setSelectedIds([])
    pushToast(
      failed > 0 ? 'warning' : 'success',
      failed > 0
        ? `Đăng nhanh xong ${done}/${eligible.length} video · ${failed} lỗi.`
        : `Đã tạo lệnh đăng nhanh cho ${done}/${eligible.length} video.`
    )
  }

  const toggleGridSelect = (id: string) => {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))
  }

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

  const desktopDevices = desktopDevicesQuery.data?.items ?? []
  const resolveDesktopForVideo = (deviceMachineId?: string | null) => {
    if (deviceMachineId) {
      const exact = desktopDevices.find((d) => d.online && d.machine_id === deviceMachineId)
      if (exact) {
        return {
          online: true,
          previewToken: exact.preview_token || ctxToken || '',
          previewAddr: exact.preview_addr || ctxAddr || '',
        }
      }
      if (desktopDevices.length > 0) {
        return { online: false, previewToken: '', previewAddr: '' }
      }
    }
    const fallback = desktopDevices.find((d) => d.online) ?? null
    return {
      online: Boolean(fallback?.online) || ctxDesktopOnline,
      previewToken: fallback?.preview_token || ctxToken || '',
      previewAddr: fallback?.preview_addr || ctxAddr || '',
    }
  }

  // Sync open detailVideo when items refetch
  useEffect(() => {
    if (!detailVideo) return
    const updated = items.find((v) => v.video_id === detailVideo.video_id)
    if (updated && updated !== detailVideo) {
      setDetailVideo(updated)
      setDetailVideoFailed(false)
    }
  }, [items, detailVideo])

  const consumedDeepLinkRef = useRef<string>('')
  useEffect(() => {
    if (!deepLinkedVideoId || consumedDeepLinkRef.current === deepLinkedVideoId || items.length === 0) {
      return
    }
    const found = items.find((v) => v.video_id === deepLinkedVideoId || v.id === deepLinkedVideoId)
    if (found) {
      consumedDeepLinkRef.current = deepLinkedVideoId
      setDetailVideo(found)
      setDetailVideoFailed(false)
    }
  }, [deepLinkedVideoId, items])

  const hasActiveFilters =
    search.trim() !== '' ||
    channelFilter !== '' ||
    dlFilter !== 'all' ||
    mapFilter !== 'all' ||
    minViews > 0

  const resetFilters = () => {
    setSearch('')
    applySavedView(BUILTIN_VIEWS[0])
  }

  const handleDownloadIds = async (videoIds: string[]) => {
    if (videoIds.length === 0) return
    try {
      const payload =
        videoIds.length === 1
          ? { video_id: videoIds[0], refresh_url: false }
          : { video_ids: videoIds, refresh_url: false }
      const res = await createDownloadsMut.mutateAsync(payload)
      if (videoIds.length === 1) {
        pushToast(
          res.failed > 0 ? 'warning' : 'success',
          res.failed > 0
            ? `Tải MP4 gặp lỗi (${res.failed} thất bại). Kiểm tra hàng đợi tải.`
            : `Đã tải MP4 cho video ${videoIds[0]} về máy tính.`
        )
      } else {
        pushToast(
          res.failed > 0 ? 'warning' : 'success',
          `Tải MP4 hàng loạt: ${res.completed} hoàn tất, ${res.failed} lỗi.`
        )
        setSelectedIds([])
      }
    } catch (err) {
      pushToast('error', formatLibraryError(err))
    }
  }

  const handleBulkManualMix = async (videoIds: string[]) => {
    if (videoIds.length === 0) return
    const chosen = items.filter((v) => videoIds.includes(v.video_id))
    const downloadable = chosen.filter((v) => v.local_status !== 'REMOTE')
    if (downloadable.length === 0) {
      pushToast('warning', 'Cần tải MP4 về máy tính trước khi chạy Mix.')
      return
    }
    if (!defaultPreset) {
      navigate('studio', { q: downloadable[0]?.video_id })
      return
    }
    try {
      const res = await applyMixBulkMut.mutateAsync({
        preset_id: defaultPreset.id,
        video_ids: downloadable.map((v) => v.video_id),
      })
      pushToast(
        res.failed > 0 ? 'warning' : 'success',
        `Mix hàng loạt (${defaultPreset.name}): ${res.completed} hoàn tất, ${res.failed} lỗi.`
      )
      setSelectedIds([])
    } catch (err) {
      pushToast('error', formatLibraryError(err))
    }
  }

  const handleRefreshUrl = async (video: LibraryVideoItem) => {
    try {
      const res = await refreshUrlMut.mutateAsync({
        videoId: video.video_id,
        body: { force_page_refetch: true },
      })
      if (detailVideo && detailVideo.video_id === video.video_id) {
        setDetailVideo((prev) =>
          prev && prev.video_id === video.video_id
            ? {
                ...prev,
                has_playable_url: res.has_playable_url ?? prev.has_playable_url,
                cover_url: res.cover_url || prev.cover_url,
              }
            : prev
        )
        setDetailVideoFailed(false)
      }
      const extras: string[] = []
      if (res.cover_url) extras.push('ảnh bìa')
      if ((res.products_refreshed ?? 0) > 0) extras.push(`${res.products_refreshed} ảnh SP`)
      const extraNote = extras.length > 0 ? ` (${extras.join(' & ')})` : ''
      pushToast('success', `Đã làm mới link tải${extraNote} cho video ${video.video_id}.`)
    } catch (err) {
      pushToast('error', formatLibraryError(err))
    }
  }

  const handleRetryDownload = async (job: DownloadJobItem) => {
    try {
      await retryDownloadMut.mutateAsync(job.id)
      pushToast('success', `Đã thử tải lại video ${job.video_id}.`)
    } catch (err) {
      pushToast('error', formatLibraryError(err))
    }
  }

  const resolveThumbForVideo = (v: LibraryVideoItem): string => {
    const localId = v.latest_render_asset_id || v.asset_id
    const pc = resolveDesktopForVideo(v.device_machine_id)
    if (v.local_status !== 'REMOTE' && localId && pc.online && pc.previewToken) {
      return buildLocalThumbUrl(localId, pc.previewToken, pc.previewAddr || undefined)
    }
    return v.cover_url || ''
  }

  const openPreviewForVideo = (v: LibraryVideoItem) => {
    const localId = v.latest_render_asset_id || v.asset_id
    openVideoPreview({
      videoId: v.video_id,
      handle: v.channel_handle || 'tiktok',
      caption: v.description || '',
      thumbnailUrl: v.cover_url || '',
      durationSeconds: v.duration_sec || 0,
      productTitle: v.products?.[0]?.title,
      localAssetId: v.local_status !== 'REMOTE' ? localId : undefined,
      deviceMachineId: v.device_machine_id || undefined,
    })
  }

  const columns = useMemo<ColumnSpec<LibraryVideoItem>[]>(
    () => [
      {
        id: 'video',
        header: 'Video',
        width: '29%',
        sortValue: (v) => v.created_time || v.updated_at,
        cell: (v) => (
          <div className="flex min-w-0 items-center gap-3">
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation()
                openPreviewForVideo(v)
              }}
              className="group relative h-16 w-11 shrink-0 overflow-hidden rounded-md border border-line bg-slate-900"
              title="Xem trước video"
            >
              <MediaThumb src={resolveThumbForVideo(v)} alt={v.video_id} className="h-full w-full" />
              <span className="absolute bottom-0.5 right-0.5 rounded bg-black/75 px-1 font-mono text-[9.5px] font-semibold text-white">
                {fmtDuration(v.duration_sec)}
              </span>
              <span className="absolute inset-0 flex items-center justify-center bg-black/35 opacity-0 transition-opacity group-hover:opacity-100">
                <Play className="h-3.5 w-3.5 text-white" />
              </span>
            </button>
            <div className="min-w-0" title={`ID: ${v.video_id}`}>
              <div className="line-clamp-2 text-[13px] font-semibold text-ink">
                {v.description || '(Không có mô tả)'}
              </div>
              <div className="mt-1 truncate text-[11.5px] text-ink-muted">
                <span className="font-medium text-ink-secondary">
                  @{v.channel_handle || 'tiktok'}
                </span>{' '}
                · {fmtShortDateTime(v.created_time || v.updated_at)}
              </div>
            </div>
          </div>
        ),
      },
      {
        id: 'product',
        header: 'Sản phẩm',
        width: '23%',
        cell: (v) => {
          const first = v.products?.[0]
          return first ? (
            <div className="flex min-w-0 items-center gap-2.5">
              <MediaThumb
                src={first.cover_url}
                alt={first.title}
                className="h-10 w-10 shrink-0 rounded-md border border-line"
              />
              <div className="min-w-0">
                <div className="line-clamp-2 text-[12.5px] font-medium text-ink">
                  {first.title || first.product_id}
                </div>
                <div className="truncate text-[11.5px] text-ink-muted">
                  {(v.products ?? []).length} SP gắn giỏ
                </div>
              </div>
            </div>
          ) : (
            <span className="text-[12px] text-ink-faint">Không có giỏ</span>
          )
        },
      },
      {
        id: 'mapping',
        header: 'Ghép SP',
        width: '13%',
        sortValue: (v) => resolveMappingMeta(v).label,
        cell: (v) => {
          const m = resolveMappingMeta(v)
          return <StatusText tone={m.tone}>{m.label}</StatusText>
        },
      },
      {
        id: 'views',
        header: 'Tương tác',
        width: '11%',
        sortValue: (v) => v.views,
        cell: (v) => (
          <div className="font-mono tabular-nums">
            <div className="font-semibold text-ink">{fmtCompact(v.views)} xem</div>
            <div className="text-[11.5px] text-ink-muted">{fmtCompact(v.likes)} lượt thích</div>
          </div>
        ),
      },
      {
        id: 'mp4',
        header: 'Trạng thái',
        width: '11%',
        sortValue: (v) => (v.local_status === 'MIXED' ? 2 : v.local_status === 'DOWNLOADED' ? 1 : 0),
        cell: (v) => {
          const autoPrep = autoPrepareByVideo[v.video_id]
          const badge = resolveLocalMp4Badge(v, autoPrep)
          return (
            <div className="min-w-0">
              <div className="inline-flex items-center gap-1.5">
                {badge.inProgress && <LoaderCircle className="h-3.5 w-3.5 animate-spin text-brand" />}
                <StatusText tone={badge.tone}>{badge.label}</StatusText>
              </div>
              {autoPrep && typeof autoPrep.progress === 'number' && badge.inProgress && (
                <div className="mt-1.5 h-1 w-full overflow-hidden rounded-full bg-surface-muted">
                  <div
                    className="h-full rounded-full bg-brand transition-all duration-200"
                    style={{ width: `${Math.max(5, Math.min(100, autoPrep.progress))}%` }}
                  />
                </div>
              )}
            </div>
          )
        },
      },
      {
        id: 'actions',
        header: 'Thao tác',
        align: 'center',
        width: '144px',
        cell: (v) => {
          const m = resolveMappingMeta(v)
          const isRemote = v.local_status === 'REMOTE'
          const primaryAction: 'download' | 'match' | 'quick' = isRemote
            ? 'download'
            : m.needsMapping
              ? 'match'
              : 'quick'

          const menuItems = [
            ...(primaryAction !== 'quick' && !m.needsMapping
              ? [
                  {
                    label: 'Đăng nhanh (Tải + Mix + Lịch)',
                    icon: <Zap className="h-3.5 w-3.5" />,
                    onClick: () => openQuickPipeline([v.video_id]),
                  },
                ]
              : []),
            {
              label: 'Mở trong Mix video',
              icon: <Clapperboard className="h-3.5 w-3.5" />,
              onClick: () => navigate('studio', { q: v.video_id, query: v.video_id }),
            },
            ...(!isRemote && defaultPreset
              ? [
                  {
                    label: `Mix nhanh (${defaultPreset.name})`,
                    icon: <Clapperboard className="h-3.5 w-3.5" />,
                    onClick: () => void handleBulkManualMix([v.video_id]),
                  },
                ]
              : []),
            ...((v.products ?? []).length > 0 || v.has_shop_product
              ? [
                  {
                    label: 'Ghép sản phẩm',
                    icon: <ShoppingBag className="h-3.5 w-3.5" />,
                    onClick: () =>
                      navigate('matching', {
                        q: v.products?.[0]?.title || v.channel_handle,
                        query: v.products?.[0]?.title || v.channel_handle,
                      }),
                  },
                ]
              : []),
            {
              label: 'Làm mới link & ảnh',
              icon: <RefreshCw className="h-3.5 w-3.5" />,
              onClick: () => void handleRefreshUrl(v),
            },
            ...(!isRemote
              ? [
                  {
                    label: 'Tải lại MP4',
                    icon: <Download className="h-3.5 w-3.5" />,
                    onClick: () => void handleDownloadIds([v.video_id]),
                  },
                ]
              : []),
          ]

          return (
            <div className="flex items-center justify-end gap-1" onClick={(e) => e.stopPropagation()}>
              {primaryAction === 'download' ? (
                <Button
                  size="sm"
                  variant="ghost"
                  className="min-w-[96px]"
                  loading={createDownloadsMut.isPending}
                  onClick={() => void handleDownloadIds([v.video_id])}
                >
                  <Download className="h-3.5 w-3.5" /> Tải MP4
                </Button>
              ) : primaryAction === 'match' ? (
                <Button
                  size="sm"
                  variant="ghost"
                  className="min-w-[96px]"
                  onClick={() =>
                    navigate('matching', {
                      q: v.products?.[0]?.title || v.channel_handle,
                      query: v.products?.[0]?.title || v.channel_handle,
                    })
                  }
                >
                  <ShoppingBag className="h-3.5 w-3.5" /> Ghép SP
                </Button>
              ) : (
                <Button
                  size="sm"
                  variant="ghost"
                  className="min-w-[96px]"
                  onClick={() => openQuickPipeline([v.video_id])}
                >
                  <Zap className="h-3.5 w-3.5" /> Đăng nhanh
                </Button>
              )}
              <RowActionMenu items={menuItems} />
            </div>
          )
        },
      },
    ],
    [
      autoPrepareByVideo,
      createDownloadsMut.isPending,
      defaultPreset,
      desktopDevices,
      ctxDesktopOnline,
      ctxToken,
      ctxAddr,
      navigate,
    ]
  )

  const detailLocalId = detailVideo
    ? detailVideo.latest_render_asset_id || detailVideo.asset_id
    : ''
  const detailPc = resolveDesktopForVideo(detailVideo?.device_machine_id)
  const canStreamDetail = Boolean(
    detailVideo &&
      detailVideo.local_status !== 'REMOTE' &&
      detailLocalId &&
      detailPc.online &&
      detailPc.previewToken &&
      !detailVideoFailed
  )
  const detailStreamUrl = canStreamDetail
    ? buildLocalMediaUrl(detailLocalId, detailPc.previewToken, detailPc.previewAddr || undefined)
    : ''

  return (
    <div className="flex flex-col gap-5 pb-10">
      <PageHeader
        title="Thư viện video"
        count={total}
        subtitle="Xem video đã quét, tải MP4 không logo và đưa sang Mix hoặc đăng bài."
        actions={
          <>
            <div className="inline-flex rounded-lg border border-line bg-surface p-0.5">
              <button
                type="button"
                onClick={() => setViewMode('table')}
                className={cn(
                  'inline-flex h-8 items-center gap-1.5 rounded-md px-2.5 text-[12.5px] font-medium transition-colors',
                  viewMode === 'table'
                    ? 'bg-surface-subtle font-semibold text-ink'
                    : 'text-ink-muted hover:text-ink'
                )}
              >
                <List className="h-3.5 w-3.5" /> Bảng
              </button>
              <button
                type="button"
                onClick={() => setViewMode('grid')}
                className={cn(
                  'inline-flex h-8 items-center gap-1.5 rounded-md px-2.5 text-[12.5px] font-medium transition-colors',
                  viewMode === 'grid'
                    ? 'bg-surface-subtle font-semibold text-ink'
                    : 'text-ink-muted hover:text-ink'
                )}
              >
                <LayoutGrid className="h-3.5 w-3.5" /> Lưới
              </button>
            </div>
            <Button
              variant="secondary"
              onClick={() => setQueueOpen(true)}
              title={failedDownloads > 0 ? `${failedDownloads} lượt tải gặp lỗi` : undefined}
              className="relative"
            >
              <Download className="h-3.5 w-3.5" />
              Hàng đợi tải (<span className="font-mono tabular-nums">{downloadsTotal}</span>)
              <span
                aria-hidden="true"
                className={cn(
                  'h-1.5 w-1.5 rounded-full transition-opacity',
                  failedDownloads > 0 ? 'bg-red-600 opacity-100' : 'bg-transparent opacity-0'
                )}
              />
            </Button>
            <Button
              variant="secondary"
              loading={videosQuery.isFetching}
              onClick={() => void videosQuery.refetch()}
            >
              <RefreshCw className="h-3.5 w-3.5" /> Làm mới
            </Button>
          </>
        }
      />

      <DesktopNoticeBanner contextText="Cần mở App máy tính để tải video MP4 không logo về máy." />

      {/* Saved Views Strip (1:1 V2) */}
      <div
        className="flex flex-wrap items-center gap-2"
        data-testid="library-saved-views"
        role="group"
        aria-label="Bộ lọc nhanh"
      >
        <span className="inline-flex items-center gap-1.5 text-[12px] font-medium text-ink-muted">
          <Bookmark className="h-3.5 w-3.5" /> Bộ lọc nhanh:
        </span>
        {allSavedViews.map((v) => {
          const active = activeViewId === v.id
          return (
            <div
              key={v.id}
              className={cn(
                'inline-flex items-center rounded-lg border text-[12.5px] transition-colors',
                active
                  ? 'border-brand bg-brand-soft/60 font-semibold text-brand'
                  : 'border-line bg-surface text-ink-secondary hover:bg-surface-subtle hover:text-ink'
              )}
            >
              <button
                type="button"
                data-testid={`saved-view-${v.id}`}
                onClick={() => applySavedView(v)}
                className="px-2.5 py-1.5"
              >
                {v.name}
              </button>
              {!v.builtin && (
                <button
                  type="button"
                  title="Xóa bộ lọc đã lưu"
                  aria-label={`Xóa bộ lọc ${v.name}`}
                  onClick={() => handleDeleteCustomView(v.id)}
                  className="pr-2 text-ink-muted hover:text-red-600"
                >
                  <X className="h-3 w-3" />
                </button>
              )}
            </div>
          )
        })}

        <button
          type="button"
          onClick={() => {
            setNewViewName('')
            setSavingViewOpen(true)
          }}
          className="inline-flex items-center gap-1 rounded-lg border border-dashed border-line-strong px-2.5 py-1.5 text-[12px] font-medium text-ink-muted transition-colors hover:border-brand hover:text-brand"
        >
          <Plus className="h-3 w-3" /> Lưu bộ lọc
        </button>
      </div>

      <SectionPanel
        selectionBar={
          selectedIds.length > 0 ? (
            <SelectionToolbar
              count={selectedIds.length}
              label="video"
              onClear={() => setSelectedIds([])}
            >
              <Button
                size="sm"
                variant="primary"
                loading={quickRunMut.isPending}
                onClick={() => openQuickPipeline()}
              >
                <Zap className="h-3.5 w-3.5" /> Đăng nhanh
              </Button>
              <Button
                size="sm"
                variant="secondary"
                loading={createDownloadsMut.isPending}
                onClick={() => void handleDownloadIds(selectedIds)}
              >
                <Download className="h-3.5 w-3.5" /> Tải MP4
              </Button>
              <Button size="sm" variant="secondary" onClick={() => navigate('studio')}>
                <Clapperboard className="h-3.5 w-3.5" /> Mix video
              </Button>
              <Button size="sm" variant="secondary" onClick={() => navigate('matching')}>
                <ShoppingBag className="h-3.5 w-3.5" /> Ghép SP
              </Button>
            </SelectionToolbar>
          ) : undefined
        }
        toolbar={
          <div className="flex w-full flex-wrap items-center gap-2 lg:flex-nowrap">
            <div className="relative min-w-[160px] flex-1">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-muted" />
              <Input
                value={search}
                onChange={(e) => {
                  setSearch(e.target.value)
                  setActiveViewId('')
                  setPage(1)
                }}
                placeholder="Tìm mô tả, Video ID, tên sản phẩm..."
                className="pl-9"
              />
            </div>

            <Select
              aria-label="Lọc theo kênh"
              value={channelFilter}
              onChange={(e) => {
                setChannelFilter(e.target.value)
                setActiveViewId('')
                setPage(1)
              }}
              className="w-40 shrink-0"
            >
              <option value="">Tất cả kênh ({channels.length})</option>
              {channels.map((c) => (
                <option key={c.id} value={c.handle}>
                  @{c.handle}
                </option>
              ))}
            </Select>

            <Select
              aria-label="Lọc file MP4"
              value={dlFilter}
              onChange={(e) => {
                setDlFilter(e.target.value as DownloadedFilter)
                setActiveViewId('')
                setPage(1)
              }}
              className="w-32 shrink-0"
            >
              <option value="all">File MP4</option>
              <option value="no">Chưa tải</option>
              <option value="yes">Đã tải</option>
              <option value="mixed">Đã Mix</option>
            </Select>

            <Select
              aria-label="Lọc trạng thái ghép sản phẩm"
              value={mapFilter}
              onChange={(e) => {
                setMapFilter(e.target.value as MappingFilter)
                setActiveViewId('')
                setPage(1)
              }}
              className="w-36 shrink-0"
            >
              <option value="all">Ghép SP</option>
              <option value="mapped">Đã ghép</option>
              <option value="unmapped">Chưa ghép</option>
              <option value="has_products">Có giỏ hàng</option>
              <option value="no_products">Không có giỏ</option>
            </Select>

            <Select
              aria-label="Lọc lượt xem"
              value={String(minViews)}
              onChange={(e) => {
                setMinViews(Number(e.target.value))
                setActiveViewId('')
                setPage(1)
              }}
              className="w-36 shrink-0"
            >
              <option value="0">Lượt xem</option>
              <option value="50000">≥ 50K xem</option>
              <option value="100000">≥ 100K xem</option>
            </Select>

            <Button
              variant="secondary"
              disabled={!hasActiveFilters}
              onClick={resetFilters}
              className="shrink-0"
            >
              <RotateCcw className="h-3.5 w-3.5" /> Đặt lại
            </Button>
          </div>
        }
        footer={
          <Pagination
            page={page}
            totalPages={totalPages}
            totalItems={total}
            itemLabel="video"
            onPageChange={setPage}
          />
        }
      >
        {viewMode === 'table' ? (
          <DataTable
            columns={columns}
            data={items}
            getRowId={(v) => v.video_id}
            loading={videosQuery.isLoading}
            selectable
            selectedIds={selectedIds}
            onSelectedChange={setSelectedIds}
            allFilteredIds={allFilteredIds}
            onRowClick={(v) => {
              setDetailVideo(v)
              setDetailVideoFailed(false)
            }}
            minWidth="960px"
            emptyIcon={<Film className="h-5 w-5" />}
            emptyTitle="Không tìm thấy video phù hợp"
            emptyDetail="Thử bỏ bớt bộ lọc hoặc quay lại Kênh TikTok để quét thêm video mới."
          />
        ) : items.length === 0 ? (
          <EmptyState
            icon={<Film className="h-5 w-5" />}
            title="Không tìm thấy video phù hợp"
            detail="Thử điều chỉnh bộ lọc kênh hoặc trạng thái MP4."
          />
        ) : (
          <div
            className="grid grid-cols-2 gap-4 p-5 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5"
            data-testid="library-grid-view"
          >
            {items.map((v) => {
              const checked = selectedIds.includes(v.video_id)
              const m = resolveMappingMeta(v)
              const mp4Badge = resolveLocalMp4Badge(v, autoPrepareByVideo[v.video_id])
              return (
                <div
                  key={v.video_id}
                  data-testid={`library-grid-card-${v.video_id}`}
                  onClick={() => {
                    setDetailVideo(v)
                    setDetailVideoFailed(false)
                  }}
                  className={cn(
                    'group flex cursor-pointer flex-col overflow-hidden rounded-xl border bg-surface transition-all',
                    checked ? 'border-brand ring-1 ring-brand/25' : 'border-line hover:border-line-strong'
                  )}
                >
                  <div className="relative aspect-[9/16] w-full overflow-hidden bg-slate-900">
                    <MediaThumb src={resolveThumbForVideo(v)} alt={v.video_id} className="h-full w-full" />
                    <div className="pointer-events-none absolute inset-0 bg-gradient-to-t from-black/75 via-transparent to-black/30" />
                    <button
                      type="button"
                      aria-label="Chọn video"
                      onClick={(e) => {
                        e.stopPropagation()
                        toggleGridSelect(v.video_id)
                      }}
                      className={cn(
                        'absolute left-2.5 top-2.5 flex h-6 w-6 items-center justify-center rounded-md border transition-colors',
                        checked
                          ? 'border-brand bg-brand text-white'
                          : 'border-white/70 bg-black/40 text-transparent hover:bg-black/60'
                      )}
                    >
                      <Check className="h-3.5 w-3.5" />
                    </button>
                    <button
                      type="button"
                      aria-label="Xem trước"
                      onClick={(e) => {
                        e.stopPropagation()
                        openPreviewForVideo(v)
                      }}
                      className="absolute right-2.5 top-2.5 flex h-7 w-7 items-center justify-center rounded-full bg-black/50 text-white opacity-0 transition-opacity group-hover:opacity-100"
                    >
                      <Play className="h-3.5 w-3.5 translate-x-0.5" />
                    </button>
                    <div className="absolute inset-x-2.5 bottom-2.5 flex items-center justify-between text-[11px] font-medium text-white">
                      <span className="truncate">@{v.channel_handle || 'tiktok'}</span>
                      <span className="font-mono tabular-nums">{fmtDuration(v.duration_sec)}</span>
                    </div>
                  </div>

                  <div className="flex flex-1 flex-col justify-between gap-2.5 p-3">
                    <div>
                      <div className="line-clamp-2 text-[12.5px] font-semibold leading-snug text-ink">
                        {v.description || '(Không có mô tả)'}
                      </div>
                      <div className="mt-1.5 flex items-center justify-between font-mono text-[11px] text-ink-muted tabular-nums">
                        <span>{fmtCompact(v.views)} xem</span>
                        <span>{mp4Badge.label}</span>
                      </div>
                    </div>
                    <div className="border-t border-line-subtle pt-2">
                      <StatusText tone={m.tone} className="text-[11.5px]">
                        {m.label}
                      </StatusText>
                    </div>
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </SectionPanel>

      {/* 1-CLICK QUICK PIPELINE DIALOG (1:1 V2) */}
      <Dialog
        open={quickOpen}
        onOpenChange={setQuickOpen}
        title="Đăng nhanh"
        description="Áp dụng cho video đã ghép sản phẩm Shopee (hoặc video không có giỏ)."
        size="lg"
        footer={
          <>
            <Button variant="secondary" onClick={() => setQuickOpen(false)}>
              Đóng
            </Button>
            <Button
              variant="primary"
              loading={quickRunMut.isPending}
              disabled={quickSplit.eligible.length === 0 || !qpAccountId}
              onClick={() => void handleRunQuickPipeline()}
            >
              <Zap className="h-3.5 w-3.5" /> Đăng nhanh {quickSplit.eligible.length} video
            </Button>
          </>
        }
      >
        <div className="flex flex-col gap-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="rounded-xl border border-emerald-200 bg-emerald-50/70 p-3.5">
              <div className="flex items-center gap-2 text-[13px] font-semibold text-emerald-800">
                <CheckCircle2 className="h-4 w-4" />
                Sẵn sàng chạy: {quickSplit.eligible.length} video
              </div>
              <p className="mt-1 text-[12px] text-emerald-900/80">
                Tự động tải MP4 (nếu chưa có), Mix video và lên lịch đăng.
              </p>
            </div>

            <div
              className={cn(
                'rounded-xl border p-3.5',
                quickSplit.blockedUnmapped.length > 0
                  ? 'border-amber-200 bg-amber-50/80'
                  : 'border-line bg-surface-subtle/50'
              )}
            >
              <div
                className={cn(
                  'flex items-center gap-2 text-[13px] font-semibold',
                  quickSplit.blockedUnmapped.length > 0 ? 'text-amber-900' : 'text-ink-secondary'
                )}
              >
                <AlertTriangle className="h-4 w-4" />
                Chưa ghép sản phẩm: {quickSplit.blockedUnmapped.length} video
              </div>
              {quickSplit.blockedUnmapped.length > 0 ? (
                <div className="mt-1 flex flex-col gap-2">
                  <p className="text-[12px] text-amber-900/85">
                    Cần ghép đúng sản phẩm Shopee trước để không gắn nhầm giỏ hàng.
                  </p>
                  <button
                    type="button"
                    onClick={() => {
                      setQuickOpen(false)
                      navigate('matching', { status: 'UNMATCHED' })
                    }}
                    className="self-start text-[12px] font-semibold text-brand hover:underline"
                  >
                    Mở trang Ghép sản phẩm →
                  </button>
                </div>
              ) : (
                <p className="mt-1 text-[12px] text-ink-muted">
                  Tất cả video đã chọn đều sẵn sàng.
                </p>
              )}
            </div>
          </div>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <FormField label="Tài khoản đăng" required className="sm:col-span-2">
              <Select value={qpAccountId} onChange={(e) => setQpAccountId(e.target.value)}>
                {accounts.length === 0 && <option value="">-- Chọn tài khoản Shopee --</option>}
                {accounts.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name} ({a.cookie_status === 'LIVE' ? 'Hoạt động' : 'Hết hạn'})
                  </option>
                ))}
              </Select>
            </FormField>

            <FormField label="Mẫu Mix" required>
              <Select value={qpPresetId} onChange={(e) => setQpPresetId(e.target.value)}>
                {presets.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </Select>
            </FormField>

            <FormField label="Thời gian đăng">
              <Select
                value={qpMode}
                onChange={(e) => setQpMode(e.target.value as 'schedule' | 'now')}
              >
                <option value="schedule">Lên lịch rải đều</option>
                <option value="now">Đăng ngay sau khi Mix</option>
              </Select>
            </FormField>
          </div>

          {qpMode === 'schedule' &&
            (() => {
              const qpSummary = computeAutoScheduleSummary(
                quickSplit.eligible.length,
                qpStartTime,
                qpEndTime,
                Number(qpJitterMin) || 0
              )
              return (
                <div className="flex flex-col gap-3">
                  <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                    <FormField label="Ngày đăng">
                      <Input
                        type="date"
                        value={qpDate}
                        onChange={(e) => setQpDate(e.target.value)}
                      />
                    </FormField>
                    <FormField label="Từ giờ">
                      <Input
                        type="time"
                        value={qpStartTime}
                        onChange={(e) => setQpStartTime(e.target.value)}
                      />
                    </FormField>
                    <FormField label="Đến giờ">
                      <Input
                        type="time"
                        value={qpEndTime}
                        onChange={(e) => setQpEndTime(e.target.value)}
                      />
                    </FormField>
                    <FormField label="Lệch giờ (± phút)">
                      <Input
                        type="number"
                        min={0}
                        max={60}
                        value={qpJitterMin}
                        onChange={(e) => setQpJitterMin(e.target.value)}
                        className="font-mono tabular-nums"
                      />
                    </FormField>
                  </div>
                  <div
                    className={cn(
                      'rounded-lg border px-3 py-2 text-[12px]',
                      qpSummary.wasCapped
                        ? 'border-amber-200 bg-amber-50/75 text-amber-900'
                        : 'border-line-subtle bg-surface-subtle/60 text-ink-secondary'
                    )}
                  >
                    {qpSummary.summaryText}
                  </div>
                </div>
              )
            })()}
        </div>
      </Dialog>

      {/* Video Detail Side Sheet */}
      <SideSheet
        open={Boolean(detailVideo)}
        onOpenChange={(open) => {
          if (!open) setDetailVideo(null)
        }}
        title={detailVideo ? `Video #${detailVideo.video_id}` : ''}
        subtitle={
          detailVideo
            ? `@${detailVideo.channel_handle || 'tiktok'} · ${fmtShortDateTime(detailVideo.created_time || detailVideo.updated_at)}`
            : ''
        }
        width="lg"
        footer={
          detailVideo && (
            <>
              {!resolveMappingMeta(detailVideo).needsMapping && (
                <Button
                  variant="primary"
                  onClick={() => {
                    const id = detailVideo.video_id
                    setDetailVideo(null)
                    openQuickPipeline([id])
                  }}
                >
                  <Zap className="h-3.5 w-3.5" /> Đăng nhanh
                </Button>
              )}
              <Button
                variant="secondary"
                loading={refreshUrlMut.isPending}
                onClick={() => void handleRefreshUrl(detailVideo)}
              >
                <RefreshCw className="h-3.5 w-3.5" /> Làm mới link &amp; ảnh
              </Button>
              {detailVideo.local_status === 'REMOTE' && (
                <Button
                  variant="secondary"
                  loading={createDownloadsMut.isPending}
                  onClick={() => void handleDownloadIds([detailVideo.video_id])}
                >
                  <Download className="h-3.5 w-3.5" /> Tải MP4
                </Button>
              )}
              <Button
                variant="secondary"
                onClick={() => {
                  const id = detailVideo.video_id
                  setDetailVideo(null)
                  navigate('studio', { q: id, query: id })
                }}
              >
                <Clapperboard className="h-3.5 w-3.5" /> Sang Mix video
              </Button>
            </>
          )
        }
      >
        {detailVideo && (
          <div className="flex flex-col gap-5">
            <div className="grid grid-cols-1 gap-5 sm:grid-cols-[170px_1fr]">
              <div className="relative aspect-[9/16] w-full overflow-hidden rounded-xl border border-line bg-slate-900">
                {canStreamDetail && detailStreamUrl ? (
                  <video
                    key={detailStreamUrl}
                    src={detailStreamUrl}
                    poster={detailVideo.cover_url || undefined}
                    controls
                    playsInline
                    onError={() => setDetailVideoFailed(true)}
                    className="h-full w-full object-contain"
                  />
                ) : (
                  <button
                    type="button"
                    onClick={() => openPreviewForVideo(detailVideo)}
                    className="group relative h-full w-full"
                  >
                    <MediaThumb
                      src={detailVideo.cover_url}
                      alt={detailVideo.video_id}
                      className="h-full w-full"
                    />
                    <span className="absolute inset-0 flex items-center justify-center bg-black/35 text-white transition-opacity group-hover:bg-black/45">
                      <Play className="h-7 w-7" />
                    </span>
                  </button>
                )}
              </div>

              <div className="flex flex-col gap-3.5">
                <div>
                  <div className="text-[12px] text-ink-muted">Mô tả gốc</div>
                  <p className="mt-1 whitespace-pre-wrap text-[13.5px] leading-relaxed text-ink">
                    {detailVideo.description || '(Không có mô tả)'}
                  </p>
                </div>
                <KeyValueGrid
                  cols={2}
                  items={[
                    { label: 'Lượt xem', value: fmtCompact(detailVideo.views), mono: true },
                    { label: 'Lượt thích', value: fmtCompact(detailVideo.likes), mono: true },
                    { label: 'Thời lượng', value: fmtDuration(detailVideo.duration_sec), mono: true },
                    {
                      label: 'Trạng thái file',
                      value: resolveLocalMp4Badge(detailVideo, autoPrepareByVideo[detailVideo.video_id])
                        .label,
                    },
                  ]}
                />

                {(() => {
                  const cleanHandle = (detailVideo.channel_handle || '').replace(/^@+/, '').trim()
                  const originUrl = cleanHandle
                    ? `https://www.tiktok.com/@${encodeURIComponent(cleanHandle)}/video/${encodeURIComponent(detailVideo.video_id)}`
                    : `https://www.tiktok.com/video/${encodeURIComponent(detailVideo.video_id)}`
                  const safeOriginUrl = safeExternalHttpUrl(originUrl)
                  if (!safeOriginUrl) return null
                  return (
                    <div>
                      <a
                        href={safeOriginUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-line bg-surface px-2.5 text-[12.5px] font-medium text-ink-secondary hover:bg-surface-subtle hover:text-ink"
                      >
                        <ExternalLink className="h-3.5 w-3.5" /> Mở trên TikTok
                      </a>
                    </div>
                  )
                })()}
              </div>
            </div>

            {(detailVideo.products ?? []).length > 0 && (
              <div className="rounded-xl border border-line bg-surface-subtle/50 p-4">
                <div className="mb-2.5 flex items-center justify-between gap-2">
                  <span className="text-[13px] font-semibold text-ink">
                    Sản phẩm trong giỏ TikTok ({(detailVideo.products ?? []).length})
                  </span>
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => {
                      const q = detailVideo.products?.[0]?.title || detailVideo.video_id
                      setDetailVideo(null)
                      navigate('matching', { q, query: q })
                    }}
                  >
                    <ShoppingBag className="h-3.5 w-3.5" /> Mở Ghép SP
                  </Button>
                </div>
                <div className="flex flex-col gap-2">
                  {(detailVideo.products ?? []).map((p) => (
                    <div
                      key={p.product_id}
                      className="flex items-center gap-3 rounded-lg border border-line bg-surface p-2.5"
                    >
                      <MediaThumb
                        src={p.cover_url}
                        alt={p.title}
                        className="h-14 w-14 shrink-0 rounded-lg border border-line"
                      />
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-[13.5px] font-medium text-ink">
                          {p.title || p.product_id}
                        </div>
                        <div className="mt-0.5 text-[12px] text-ink-muted">
                          {p.confirmed_match_count > 0
                            ? `Đã ghép ${p.confirmed_match_count} SP Shopee`
                            : 'Chưa ghép sản phẩm Shopee'}
                        </div>
                      </div>
                      <StatusText tone={p.confirmed_match_count > 0 ? 'success' : 'warning'}>
                        {p.confirmed_match_count > 0 ? 'Đã ghép' : 'Chưa ghép'}
                      </StatusText>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}
      </SideSheet>

      {/* Download Queue Side Sheet (1:1 V2) */}
      <SideSheet
        open={queueOpen}
        onOpenChange={setQueueOpen}
        title="Hàng đợi tải MP4"
        subtitle="Danh sách video đang tải về máy tính."
        width="lg"
      >
        <div className="flex flex-col gap-3">
          {downloads.length === 0 ? (
            <EmptyState
              icon={<Download className="h-5 w-5" />}
              title="Hàng đợi tải đang trống"
              detail="Chọn một hoặc nhiều video trong Thư viện và bấm Tải MP4 để bắt đầu."
            />
          ) : (
            downloads.map((dl) => {
              const matchedVid = items.find((v) => v.video_id === dl.video_id)
              return (
                <div
                  key={dl.id}
                  className="flex items-center gap-3.5 rounded-xl border border-line bg-surface p-3.5"
                >
                  {matchedVid && (
                    <MediaThumb
                      src={matchedVid.cover_url}
                      alt={dl.video_id}
                      className="h-14 w-10 shrink-0 rounded-md"
                    />
                  )}
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-[13px] font-semibold text-ink">
                      {matchedVid?.description || `Video #${dl.video_id}`}
                    </div>
                    <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[11.5px] text-ink-muted">
                      {matchedVid?.channel_handle && (
                        <>
                          <span>@{matchedVid.channel_handle}</span>
                          <span>·</span>
                        </>
                      )}
                      <span className="font-mono">{dl.video_id}</span>
                      {dl.byte_size > 0 && (
                        <>
                          <span>·</span>
                          <span className="font-mono">{fmtBytes(dl.byte_size)}</span>
                        </>
                      )}
                      <span>·</span>
                      <span>{fmtRelativeTime(dl.updated_at)}</span>
                    </div>
                    {dl.error && <div className="mt-1 text-[12px] text-red-600">{dl.error}</div>}
                  </div>
                  <div className="shrink-0">
                    {dl.status === 'COMPLETED' ? (
                      <StatusText tone="success">Hoàn tất</StatusText>
                    ) : dl.status === 'FAILED' ? (
                      <Button
                        size="sm"
                        variant="secondary"
                        loading={retryDownloadMut.isPending}
                        onClick={() => void handleRetryDownload(dl)}
                      >
                        <RefreshCw className="h-3.5 w-3.5" /> Thử lại
                      </Button>
                    ) : (
                      <StatusText tone="info">Đang tải</StatusText>
                    )}
                  </div>
                </div>
              )
            })
          )}
        </div>
      </SideSheet>

      {/* SAVE CUSTOM VIEW DIALOG */}
      <Dialog
        open={savingViewOpen}
        onOpenChange={setSavingViewOpen}
        title="Lưu bộ lọc hiện tại"
        description="Đặt tên ngắn gọn để gọi nhanh tổ hợp bộ lọc này trên thanh Bộ lọc nhanh."
        size="sm"
        footer={
          <>
            <Button variant="secondary" onClick={() => setSavingViewOpen(false)}>
              Hủy
            </Button>
            <Button
              variant="primary"
              disabled={newViewName.trim() === ''}
              onClick={handleSaveCustomView}
            >
              Lưu bộ lọc
            </Button>
          </>
        }
      >
        <form
          onSubmit={(e) => {
            e.preventDefault()
            if (newViewName.trim() !== '') handleSaveCustomView()
          }}
        >
          <FormField label="Tên bộ lọc" required>
            <Input
              value={newViewName}
              onChange={(e) => setNewViewName(e.target.value)}
              placeholder="Ví dụ: Video > 50K đã tải chưa ghép SP"
              autoFocus
            />
          </FormField>
        </form>
      </Dialog>
    </div>
  )
}
