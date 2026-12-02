import React, { useEffect, useMemo, useRef, useState } from 'react'
import {
  Bookmark,
  CheckCircle2,
  Clapperboard,
  Download,
  ExternalLink,
  Film,
  HardDrive,
  LayoutGrid,
  List,
  LoaderCircle,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  ShoppingBag,
  Sparkles,
  X,
} from 'lucide-react'
import { ApiError } from '@/api/client'
import { safeExternalHttpUrl } from '@/shared/url'
import { useChannels } from '@/api/queries/channels'
import { useDesktopDevices } from '@/api/queries/desktop'
import {
  useCreateDownloads,
  useDownloads,
  useLibraryVideos,
  useRefreshLibraryVideoUrl,
  useRetryDownload,
  type DownloadJobItem,
  type LibraryVideoItem,
} from '@/api/queries/library'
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
  SegmentedControl,
  Select,
  SelectionToolbar,
  SideSheet,
  StatusText,
  type ColumnSpec,
} from '@/components/ui'
import { useStudio, type AutoPrepareState } from '@/shared/context'
import { cn, fmtBytes, fmtCompact, fmtDuration, fmtRelativeTime } from '@/shared/format'
import { buildLocalMediaUrl, buildLocalThumbUrl } from '@/shared/localPreview'
import { readLocationQuery, videoIdFromLocation } from '@/shared/router'

const PAGE_SIZE = 20
const SAVED_VIEWS_KEY = 'svs_library_saved_views_v3'

type DownloadedFilter = 'all' | 'yes' | 'no'
type MappingFilter = 'all' | 'mapped' | 'unmapped' | 'has_products'

interface SavedView {
  id: string
  name: string
  builtin?: boolean
  channelFilter: string
  dlFilter: DownloadedFilter
  mapFilter: MappingFilter
  minViews: number
  onlyMixed?: boolean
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
    dlFilter: 'yes',
    mapFilter: 'all',
    minViews: 0,
    onlyMixed: true,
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

function resolveMappingState(video: LibraryVideoItem): {
  label: string
  tone: 'success' | 'warning' | 'neutral'
} {
  const products = Array.isArray(video.products) ? video.products : []
  if (products.length === 0) {
    return { label: 'Không có SP', tone: 'neutral' }
  }
  const confirmed = products.filter((p) => (p.confirmed_match_count || 0) > 0).length
  if (confirmed === products.length) {
    return { label: `Đã ghép (${confirmed}/${products.length})`, tone: 'success' }
  }
  if (confirmed > 0) {
    return { label: `Ghép một phần (${confirmed}/${products.length})`, tone: 'warning' }
  }
  return { label: `Chưa ghép (${products.length} SP)`, tone: 'warning' }
}

function resolveLocalBadge(
  video: LibraryVideoItem,
  autoPrep?: AutoPrepareState
): {
  label: string
  tone: 'success' | 'info' | 'warning' | 'danger'
  inProgress?: boolean
} {
  if (autoPrep) {
    if (autoPrep.stage === 'queued') {
      return { label: 'Chờ tự chuẩn bị...', tone: 'info', inProgress: true }
    }
    if (autoPrep.stage === 'downloading') {
      return { label: 'Đang tải...', tone: 'info', inProgress: true }
    }
    if (autoPrep.stage === 'mixing') {
      return { label: 'Đang Mix...', tone: 'info', inProgress: true }
    }
    if (autoPrep.stage === 'done') {
      return { label: 'Đã Mix', tone: 'success' }
    }
    if (autoPrep.stage === 'error') {
      return { label: 'Lỗi chuẩn bị', tone: 'danger' }
    }
  }
  if (video.local_status === 'MIXED') {
    return { label: 'Đã Mix', tone: 'info' }
  }
  if (video.local_status === 'DOWNLOADED') {
    return { label: 'Đã tải', tone: 'success' }
  }
  return { label: 'Chưa tải', tone: 'warning' }
}

function formatLibraryError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.code === 'DESKTOP_OFFLINE' || err.status === 503) {
      return 'Ứng dụng máy tính ShopeeVideo đang ngoại tuyến. Hãy mở ứng dụng để tải hoặc xử lý video.'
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
    pushToast,
    navigate,
    desktopOnline: ctxDesktopOnline,
    previewToken: ctxToken,
    previewAddr: ctxAddr,
    openVideoPreview,
    autoPrepareByVideo,
  } = useStudio()

  const initialQuery = useMemo(
    () => readLocationQuery(window.location.search, window.location.hash),
    []
  )
  const deepLinkedVideoId = useMemo(
    () => videoIdFromLocation(window.location.pathname, window.location.hash),
    []
  )

  const [page, setPage] = useState(1)
  const [channelFilter, setChannelFilter] = useState(initialQuery.channel || '')
  const [dlFilter, setDlFilter] = useState<DownloadedFilter>('all')
  const [mapFilter, setMapFilter] = useState<MappingFilter>('all')
  const [minViews, setMinViews] = useState(0)
  const [onlyMixed, setOnlyMixed] = useState(false)
  const [activeViewId, setActiveViewId] = useState('view_all')
  const [customViews, setCustomViews] = useState<SavedView[]>(() => {
    try {
      const raw = window.localStorage.getItem(SAVED_VIEWS_KEY)
      return raw ? (JSON.parse(raw) as SavedView[]) : []
    } catch {
      return []
    }
  })
  const [savingViewOpen, setSavingViewOpen] = useState(false)
  const [newViewName, setNewViewName] = useState('')
  const [search, setSearch] = useState(initialQuery.q || deepLinkedVideoId || '')
  const [viewMode, setViewMode] = useState<'table' | 'grid'>('table')
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [drawerVideo, setDrawerVideo] = useState<LibraryVideoItem | null>(null)
  const [downloadsOpen, setDownloadsOpen] = useState(false)
  const [drawerVideoFailed, setDrawerVideoFailed] = useState(false)

  const channelsQuery = useChannels({})
  const desktopDevicesQuery = useDesktopDevices(true)
  const videosQuery = useLibraryVideos({
    page,
    page_size: PAGE_SIZE,
    channel: channelFilter,
    downloaded: dlFilter,
    mapping: mapFilter,
    search,
  })
  const downloadsQuery = useDownloads({ page: 1, page_size: 20 }, downloadsOpen)

  const createDownloadsMut = useCreateDownloads()
  const refreshUrlMut = useRefreshLibraryVideoUrl()
  const retryDownloadMut = useRetryDownload()

  const rawItems = videosQuery.data?.items ?? []
  const items = useMemo(() => {
    return rawItems.filter((v) => {
      if (minViews > 0 && (v.views || 0) < minViews) return false
      if (onlyMixed && v.local_status !== 'MIXED') return false
      return true
    })
  }, [rawItems, minViews, onlyMixed])
  const total = videosQuery.data?.total ?? 0
  const totalPages = Math.max(1, videosQuery.data?.total_pages ?? 1)
  const channels = channelsQuery.data?.items ?? []

  const allSavedViews = useMemo(() => [...BUILTIN_VIEWS, ...customViews], [customViews])

  const applySavedView = (view: SavedView) => {
    setActiveViewId(view.id)
    setChannelFilter(view.channelFilter)
    setDlFilter(view.dlFilter)
    setMapFilter(view.mapFilter)
    setMinViews(view.minViews)
    setOnlyMixed(Boolean(view.onlyMixed))
    setPage(1)
  }

  const handleSaveCustomView = () => {
    const trimmed = newViewName.trim()
    if (!trimmed) return
    const nextView: SavedView = {
      id: `custom_${Date.now()}`,
      name: trimmed,
      channelFilter,
      dlFilter,
      mapFilter,
      minViews,
      onlyMixed,
    }
    const nextList = [...customViews, nextView]
    setCustomViews(nextList)
    setActiveViewId(nextView.id)
    setNewViewName('')
    setSavingViewOpen(false)
    try {
      window.localStorage.setItem(SAVED_VIEWS_KEY, JSON.stringify(nextList))
    } catch {
      // ignore storage errors
    }
    pushToast('success', `Đã lưu bộ lọc "${trimmed}".`)
  }

  const handleDeleteCustomView = (id: string) => {
    const nextList = customViews.filter((v) => v.id !== id)
    setCustomViews(nextList)
    if (activeViewId === id) setActiveViewId('view_all')
    try {
      window.localStorage.setItem(SAVED_VIEWS_KEY, JSON.stringify(nextList))
    } catch {
      // ignore
    }
  }

  // Resolve online desktop session (prefer live device matching video's device_machine_id, then first online PC)
  const desktopDevices = desktopDevicesQuery.data?.items ?? []
  const resolveDesktopForVideo = (deviceMachineId?: string | null) => {
    if (deviceMachineId) {
      const exact = desktopDevices.find((d) => d.online && d.machine_id === deviceMachineId)
      if (exact) {
        return {
          online: true,
          previewToken: exact.preview_token || ctxToken || '',
          previewAddr: exact.preview_addr || ctxAddr || 'http://127.0.0.1:17890',
        }
      }
    }
    const fallback = desktopDevices.find((d) => d.online) ?? null
    return {
      online: Boolean(fallback?.online) || ctxDesktopOnline,
      previewToken: fallback?.preview_token || ctxToken || '',
      previewAddr: fallback?.preview_addr || ctxAddr || 'http://127.0.0.1:17890',
    }
  }

  // Sync open drawerVideo when items refetch (e.g. REMOTE -> DOWNLOADED after POST /downloads)
  useEffect(() => {
    if (!drawerVideo) return
    const updated = items.find((v) => v.video_id === drawerVideo.video_id)
    if (updated && updated !== drawerVideo) {
      setDrawerVideo(updated)
      setDrawerVideoFailed(false)
    }
  }, [items, drawerVideo])

  const consumedDeepLinkRef = useRef<string>('')

  // Honor deep link `/tiktok/videos/:videoId` at most once so closing the SideSheet never re-opens it
  useEffect(() => {
    if (!deepLinkedVideoId || consumedDeepLinkRef.current === deepLinkedVideoId || items.length === 0) {
      return
    }
    const found = items.find((v) => v.video_id === deepLinkedVideoId || v.id === deepLinkedVideoId)
    if (found) {
      consumedDeepLinkRef.current = deepLinkedVideoId
      setDrawerVideo(found)
      setDrawerVideoFailed(false)
    }
  }, [deepLinkedVideoId, items])

  const hasActiveFilters =
    channelFilter !== '' ||
    dlFilter !== 'all' ||
    mapFilter !== 'all' ||
    minViews > 0 ||
    onlyMixed ||
    search.trim() !== ''

  const resetFilters = () => {
    setActiveViewId('view_all')
    setChannelFilter('')
    setDlFilter('all')
    setMapFilter('all')
    setMinViews(0)
    setOnlyMixed(false)
    setSearch('')
    setPage(1)
  }

  const handleDownloadSingle = async (video: LibraryVideoItem) => {
    try {
      const res = await createDownloadsMut.mutateAsync({
        video_id: video.video_id,
        refresh_url: false,
      })
      pushToast(
        res.failed > 0 ? 'warning' : 'success',
        res.failed > 0
          ? `Tải MP4 gặp lỗi (${res.failed} thất bại). Kiểm tra hàng đợi tải xuống.`
          : `Đã đưa video ${video.video_id} vào hàng đợi tải MP4 về PC.`
      )
    } catch (err) {
      pushToast('error', formatLibraryError(err))
    }
  }

  const handleDownloadBulk = async () => {
    if (selectedIds.length === 0) return
    try {
      const res = await createDownloadsMut.mutateAsync({
        video_ids: selectedIds,
        refresh_url: false,
      })
      pushToast(
        res.failed > 0 ? 'warning' : 'success',
        `Tải hàng loạt: ${res.completed} thành công, ${res.failed} lỗi.`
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
      if (drawerVideo && drawerVideo.video_id === video.video_id) {
        setDrawerVideo((prev) =>
          prev && prev.video_id === video.video_id
            ? {
                ...prev,
                play_url: res.play_url || prev.play_url,
                cover_url: res.cover_url || prev.cover_url,
              }
            : prev
        )
        setDrawerVideoFailed(false)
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
    const localAsset = v.latest_render_asset_id || v.asset_id
    const pc = resolveDesktopForVideo(v.device_machine_id)
    if (v.local_status !== 'REMOTE' && localAsset && pc.online && pc.previewToken) {
      return buildLocalThumbUrl(localAsset, pc.previewToken, pc.previewAddr)
    }
    return v.cover_url || ''
  }

  const openPreviewForVideo = (v: LibraryVideoItem) => {
    const localAsset = v.latest_render_asset_id || v.asset_id
    openVideoPreview({
      videoId: v.video_id,
      handle: v.channel_handle || 'tiktok',
      caption: v.description || '',
      thumbnailUrl: v.cover_url || '',
      durationSeconds: v.duration_sec || 0,
      productTitle: v.products?.[0]?.title,
      localAssetId: v.local_status !== 'REMOTE' ? localAsset : undefined,
    })
  }

  const columns: ColumnSpec<LibraryVideoItem>[] = [
    {
      id: 'video',
      header: 'Video TikTok',
      width: '34%',
      cell: (v) => (
        <div className="flex min-w-0 items-center gap-3">
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation()
              openPreviewForVideo(v)
            }}
            className="group relative h-14 w-10 shrink-0 overflow-hidden rounded-lg border border-line bg-slate-900"
            title="Xem trước video"
          >
            <MediaThumb
              src={resolveThumbForVideo(v)}
              alt={v.description || v.video_id}
              className="h-full w-full"
            />
            <span className="absolute inset-0 flex items-center justify-center bg-black/30 opacity-0 transition-opacity group-hover:opacity-100">
              <Play className="h-3.5 w-3.5 fill-white text-white" />
            </span>
          </button>
          <div className="min-w-0">
            <div className="line-clamp-2 text-[13px] font-medium leading-snug text-ink">
              {v.description || '(Không có mô tả)'}
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-2 text-[11.5px] text-ink-muted">
              <span className="font-medium text-ink-secondary">@{v.channel_handle || 'unknown'}</span>
              <span className="font-mono text-[11px]">{fmtDuration(v.duration_sec)}</span>
              <span className="font-mono text-[11px] tabular-nums">{fmtCompact(v.views)} xem</span>
            </div>
          </div>
        </div>
      ),
    },
    {
      id: 'local_status',
      header: 'MP4',
      width: '18%',
      cell: (v) => {
        const autoPrep = autoPrepareByVideo[v.video_id]
        const badge = resolveLocalBadge(v, autoPrep)
        return (
          <div>
            <div className="inline-flex items-center gap-1.5">
              {badge.inProgress && (
                <LoaderCircle className="h-3.5 w-3.5 animate-spin text-brand" />
              )}
              <StatusText tone={badge.tone}>{badge.label}</StatusText>
            </div>
            <div className="mt-0.5 text-[11px] text-ink-muted">
              {autoPrep?.message
                ? autoPrep.message
                : v.local_status === 'REMOTE'
                  ? 'Chưa tải về máy'
                  : 'Tệp video trên máy'}
            </div>
          </div>
        )
      },
    },
    {
      id: 'mapping',
      header: 'Ghép sản phẩm',
      width: '18%',
      cell: (v) => {
        const mp = resolveMappingState(v)
        return (
          <div>
            <StatusText tone={mp.tone}>{mp.label}</StatusText>
            {v.products && v.products[0]?.title && (
              <div className="mt-0.5 truncate text-[11.5px] text-ink-muted">
                {v.products[0].title}
              </div>
            )}
          </div>
        )
      },
    },
    {
      id: 'updated',
      header: 'Cập nhật',
      width: '12%',
      cell: (v) => (
        <span className="text-[12px] text-ink-muted">{fmtRelativeTime(v.updated_at)}</span>
      ),
    },
    {
      id: 'actions',
      header: 'Thao tác',
      width: '18%',
      align: 'right',
      cell: (v) => (
        <div className="flex items-center justify-end gap-1.5" onClick={(e) => e.stopPropagation()}>
          {v.local_status === 'REMOTE' ? (
            <Button
              size="sm"
              variant="primary"
              loading={createDownloadsMut.isPending}
              onClick={() => void handleDownloadSingle(v)}
            >
              <Download className="h-3.5 w-3.5" /> Tải MP4
            </Button>
          ) : (
            <Button
              size="sm"
              variant="secondary"
              onClick={() => navigate('studio', { q: v.video_id })}
            >
              <Clapperboard className="h-3.5 w-3.5" /> Mix
            </Button>
          )}
          <RowActionMenu
            items={[
              {
                label: 'Xem chi tiết & phát thử',
                icon: <Play className="h-3.5 w-3.5" />,
                onClick: () => {
                  setDrawerVideo(v)
                  setDrawerVideoFailed(false)
                },
              },
              {
                label: 'Làm mới link & ảnh bìa',
                icon: <RefreshCw className="h-3.5 w-3.5" />,
                onClick: () => void handleRefreshUrl(v),
              },
              {
                label: 'Mở Ghép sản phẩm',
                icon: <ShoppingBag className="h-3.5 w-3.5" />,
                onClick: () => navigate('matching', { q: v.products?.[0]?.title || v.video_id }),
              },
            ]}
          />
        </div>
      ),
    },
  ]

  const drawerAssetId = drawerVideo
    ? drawerVideo.latest_render_asset_id || drawerVideo.asset_id
    : ''
  const drawerPc = resolveDesktopForVideo(drawerVideo?.device_machine_id)
  const canStreamDrawer = Boolean(
    drawerVideo &&
      drawerVideo.local_status !== 'REMOTE' &&
      drawerAssetId &&
      drawerPc.online &&
      drawerPc.previewToken &&
      !drawerVideoFailed
  )
  const drawerStreamUrl = canStreamDrawer
    ? buildLocalMediaUrl(drawerAssetId, drawerPc.previewToken, drawerPc.previewAddr)
    : ''

  return (
    <div className="mx-auto flex w-full max-w-[1440px] flex-col gap-5">
      <PageHeader
        title="Thư viện video"
        count={total}
        subtitle="Danh sách video TikTok đã quét. Sau khi khóa sản phẩm ở trang Ghép sản phẩm, hệ thống sẽ tự tải MP4 và Mix sẵn trên máy tính."
        actions={
          <>
            <Button variant="secondary" onClick={() => setDownloadsOpen(true)}>
              <HardDrive className="h-4 w-4" /> Hàng đợi tải MP4
            </Button>
            <div className="inline-flex rounded-lg border border-line bg-surface p-0.5">
              <button
                type="button"
                aria-label="Xem dạng bảng"
                onClick={() => setViewMode('table')}
                className={cn(
                  'inline-flex h-8 w-8 items-center justify-center rounded-md',
                  viewMode === 'table' ? 'bg-surface-subtle text-ink' : 'text-ink-muted hover:text-ink'
                )}
              >
                <List className="h-4 w-4" />
              </button>
              <button
                type="button"
                aria-label="Xem dạng lưới"
                onClick={() => setViewMode('grid')}
                className={cn(
                  'inline-flex h-8 w-8 items-center justify-center rounded-md',
                  viewMode === 'grid' ? 'bg-surface-subtle text-ink' : 'text-ink-muted hover:text-ink'
                )}
              >
                <LayoutGrid className="h-4 w-4" />
              </button>
            </div>
          </>
        }
      />

      <DesktopNoticeBanner contextText="Mở ứng dụng máy tính ShopeeVideo để tự động tải MP4, Mix video và xem trước trực tiếp." />

      {/* Saved Views Quick Filters (AI Studio 1:1) */}
      <div
        className="flex flex-wrap items-center gap-1.5"
        data-testid="library-saved-views"
        role="group"
        aria-label="Bộ lọc nhanh"
      >
        <span className="mr-1 inline-flex items-center gap-1 text-[12px] font-medium text-ink-muted">
          <Bookmark className="h-3.5 w-3.5" /> Bộ lọc nhanh:
        </span>
        {allSavedViews.map((view) => {
          const active = activeViewId === view.id
          return (
            <div key={view.id} className="inline-flex items-center">
              <button
                type="button"
                data-testid={`saved-view-${view.id}`}
                onClick={() => applySavedView(view)}
                className={cn(
                  'inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[12px] font-medium transition-colors',
                  active
                    ? 'border-brand bg-brand-soft text-brand'
                    : 'border-line bg-surface text-ink-secondary hover:border-line-strong hover:text-ink'
                )}
              >
                <span>{view.name}</span>
                {!view.builtin && (
                  <span
                    role="button"
                    aria-label={`Xóa bộ lọc ${view.name}`}
                    onClick={(e) => {
                      e.stopPropagation()
                      handleDeleteCustomView(view.id)
                    }}
                    className="rounded-full p-0.5 hover:bg-black/10"
                  >
                    <X className="h-3 w-3" />
                  </span>
                )}
              </button>
            </div>
          )
        })}
        <button
          type="button"
          onClick={() => setSavingViewOpen(true)}
          className="inline-flex items-center gap-1 rounded-full border border-dashed border-line-strong bg-surface px-2.5 py-1 text-[12px] font-medium text-ink-muted transition-colors hover:border-brand hover:text-brand"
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
                loading={createDownloadsMut.isPending}
                onClick={() => void handleDownloadBulk()}
              >
                <Download className="h-3.5 w-3.5" /> Tải MP4 hàng loạt
              </Button>
            </SelectionToolbar>
          ) : undefined
        }
        toolbar={
          <div className="flex w-full flex-wrap items-center justify-between gap-2.5">
            <div className="flex flex-wrap items-center gap-2">
              <SegmentedControl
                value={dlFilter}
                onChange={(next) => {
                  setDlFilter(next)
                  setPage(1)
                }}
                options={[
                  { value: 'all', label: 'Tất cả' },
                  { value: 'no', label: 'Chưa tải MP4' },
                  { value: 'yes', label: 'Đã tải MP4' },
                ]}
              />

              <Select
                aria-label="Lọc theo kênh"
                className="w-[175px]"
                value={channelFilter}
                onChange={(e) => {
                  setChannelFilter(e.target.value)
                  setPage(1)
                }}
              >
                <option value="">Tất cả kênh</option>
                {channels.map((ch) => (
                  <option key={ch.id} value={ch.handle}>
                    @{ch.handle}
                  </option>
                ))}
              </Select>

              <Select
                aria-label="Lọc trạng thái ghép sản phẩm"
                className="w-[185px]"
                value={mapFilter}
                onChange={(e) => {
                  setMapFilter(e.target.value as MappingFilter)
                  setPage(1)
                }}
              >
                <option value="all">Mọi trạng thái ghép</option>
                <option value="mapped">Đã ghép SP</option>
                <option value="unmapped">Chưa ghép SP</option>
                <option value="has_products">Có sản phẩm gắn giỏ</option>
              </Select>
            </div>

            <div className="flex items-center gap-2">
              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-faint" />
                <Input
                  value={search}
                  onChange={(e) => {
                    setSearch(e.target.value)
                    setPage(1)
                  }}
                  placeholder="Tìm mô tả, mã video..."
                  className="w-[220px] pl-8"
                />
              </div>
              {hasActiveFilters && (
                <Button size="sm" variant="ghost" onClick={resetFilters}>
                  <RotateCcw className="h-3.5 w-3.5" /> Đặt lại
                </Button>
              )}
            </div>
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
            onRowClick={(v) => {
              setDrawerVideo(v)
              setDrawerVideoFailed(false)
            }}
            minWidth="860px"
            emptyTitle={hasActiveFilters ? 'Không tìm thấy video phù hợp' : 'Thư viện video đang trống'}
            emptyDetail={
              hasActiveFilters
                ? 'Hãy thử điều chỉnh bộ lọc kênh, trạng thái tải MP4 hoặc từ khóa tìm kiếm.'
                : 'Hãy vào mục Kênh TikTok để thêm kênh và quét video về thư viện.'
            }
            emptyAction={
              hasActiveFilters ? (
                <Button variant="secondary" onClick={resetFilters}>
                  Đặt lại bộ lọc
                </Button>
              ) : (
                <Button variant="primary" onClick={() => navigate('channels')}>
                  Mở Kênh TikTok
                </Button>
              )
            }
          />
        ) : items.length === 0 ? (
          <EmptyState
            icon={<Film className="h-5 w-5" />}
            title="Không có video nào để hiển thị"
            detail="Thử đổi bộ lọc hoặc quét thêm kênh TikTok mới."
          />
        ) : (
          <div className="grid grid-cols-1 gap-4 p-5 sm:grid-cols-2 lg:grid-cols-4" data-testid="library-grid-view">
            {items.map((v) => {
              const localBadge = resolveLocalBadge(v, autoPrepareByVideo[v.video_id])
              const mp = resolveMappingState(v)
              return (
                <div
                  key={v.video_id}
                  data-testid={`library-grid-card-${v.video_id}`}
                  onClick={() => {
                    setDrawerVideo(v)
                    setDrawerVideoFailed(false)
                  }}
                  className="flex cursor-pointer flex-col overflow-hidden rounded-xl border border-line bg-surface transition-shadow hover:shadow-md"
                >
                  <div className="relative aspect-[9/12] w-full overflow-hidden bg-slate-950">
                    <MediaThumb
                      src={resolveThumbForVideo(v)}
                      alt={v.description || v.video_id}
                      className="h-full w-full"
                    />
                    <div className="absolute left-2 top-2 rounded-md bg-black/65 px-2 py-0.5 text-[11px] font-medium text-white">
                      {localBadge.label}
                    </div>
                    <div className="absolute bottom-2 right-2 rounded bg-black/65 px-1.5 py-0.5 font-mono text-[11px] text-white">
                      {fmtDuration(v.duration_sec)}
                    </div>
                  </div>
                  <div className="flex flex-1 flex-col gap-2 p-3">
                    <div className="line-clamp-2 text-[13px] font-medium text-ink">
                      {v.description || '(Không có mô tả)'}
                    </div>
                    <div className="flex items-center justify-between text-[11.5px] text-ink-muted">
                      <span>@{v.channel_handle}</span>
                      <StatusText tone={mp.tone} showIcon={false}>
                        {mp.label}
                      </StatusText>
                    </div>
                    <div
                      className="mt-auto flex items-center gap-1.5 pt-1"
                      onClick={(e) => e.stopPropagation()}
                    >
                      {v.local_status === 'REMOTE' ? (
                        <Button
                          size="sm"
                          variant="primary"
                          className="flex-1"
                          onClick={() => void handleDownloadSingle(v)}
                        >
                          <Download className="h-3.5 w-3.5" /> Tải MP4
                        </Button>
                      ) : (
                        <Button
                          size="sm"
                          variant="secondary"
                          className="flex-1"
                          onClick={() => navigate('studio', { q: v.video_id })}
                        >
                          <Clapperboard className="h-3.5 w-3.5" /> Mở Studio
                        </Button>
                      )}
                    </div>
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </SectionPanel>

      {/* Video Detail SideSheet */}
      <SideSheet
        open={Boolean(drawerVideo)}
        onOpenChange={(open) => {
          if (!open) setDrawerVideo(null)
        }}
        title={drawerVideo ? `Video @${drawerVideo.channel_handle}` : 'Chi tiết video'}
        subtitle={drawerVideo ? `ID: ${drawerVideo.video_id}` : undefined}
        width="xl"
        footer={
          drawerVideo && (
            <>
              <Button
                variant="secondary"
                loading={refreshUrlMut.isPending}
                onClick={() => void handleRefreshUrl(drawerVideo)}
              >
                <RefreshCw className="h-4 w-4" /> Làm mới link & ảnh bìa
              </Button>
              {drawerVideo.local_status === 'REMOTE' ? (
                <Button
                  variant="primary"
                  loading={createDownloadsMut.isPending}
                  onClick={() => void handleDownloadSingle(drawerVideo)}
                >
                  <Download className="h-4 w-4" /> Tải MP4 về PC
                </Button>
              ) : (
                <Button
                  variant="primary"
                  onClick={() => {
                    const vid = drawerVideo.video_id
                    setDrawerVideo(null)
                    navigate('studio', { q: vid })
                  }}
                >
                  <Clapperboard className="h-4 w-4" /> Mở Video Mix Studio
                </Button>
              )}
            </>
          )
        }
      >
        {drawerVideo && (
          <div className="grid grid-cols-1 gap-5 md:grid-cols-[260px_1fr]">
            <div className="flex flex-col gap-2">
              <div className="relative flex aspect-[9/16] w-full items-center justify-center overflow-hidden rounded-xl border border-line bg-slate-950">
                {canStreamDrawer && drawerStreamUrl ? (
                  <video
                    key={drawerStreamUrl}
                    src={drawerStreamUrl}
                    poster={drawerVideo.cover_url || undefined}
                    controls
                    playsInline
                    onError={() => setDrawerVideoFailed(true)}
                    className="h-full w-full object-contain"
                  />
                ) : (
                  <>
                    <MediaThumb
                      src={drawerVideo.cover_url}
                      alt={drawerVideo.description || drawerVideo.video_id}
                      className="h-full w-full"
                    />
                    <div className="absolute inset-x-3 bottom-3 rounded-lg bg-black/70 px-2.5 py-2 text-center text-[11.5px] text-white">
                      {drawerVideo.local_status === 'REMOTE'
                        ? 'Video chưa được tải về máy tính'
                        : !drawerPc.online
                          ? 'Mở ứng dụng máy tính ShopeeVideo để phát trực tiếp'
                          : 'Không thể phát trực tiếp — hiển thị ảnh bìa'}
                    </div>
                  </>
                )}
              </div>
              <div className="flex items-center justify-between text-[11.5px] text-ink-muted">
                <span>Trạng thái MP4</span>
                <span className="font-medium text-ink-secondary">
                  {resolveLocalBadge(drawerVideo, autoPrepareByVideo[drawerVideo.video_id]).label}
                </span>
              </div>
            </div>

            <div className="flex flex-col gap-4">
              <div>
                <div className="text-[12px] font-medium text-ink-muted">Mô tả video</div>
                <p className="mt-1 whitespace-pre-wrap text-[13.5px] leading-relaxed text-ink">
                  {drawerVideo.description || '(Không có mô tả)'}
                </p>
              </div>

              <KeyValueGrid
                cols={3}
                items={[
                  { label: 'Lượt xem', value: fmtCompact(drawerVideo.views), mono: true },
                  { label: 'Lượt thích', value: fmtCompact(drawerVideo.likes), mono: true },
                  { label: 'Thời lượng', value: fmtDuration(drawerVideo.duration_sec), mono: true },
                  {
                    label: 'MP4',
                    value: resolveLocalBadge(drawerVideo, autoPrepareByVideo[drawerVideo.video_id]).label,
                  },
                  {
                    label: 'Video gốc',
                    value: drawerVideo.asset_id ? 'Đã tải trên máy' : 'Chưa tải',
                  },
                  {
                    label: 'Video đã Mix',
                    value: drawerVideo.latest_render_asset_id ? 'Đã Mix sẵn sàng' : 'Chưa Mix',
                  },
                ]}
              />

              <div className="rounded-xl border border-line bg-surface-subtle/40 p-3.5">
                <div className="mb-2 flex items-center justify-between">
                  <div className="text-[13px] font-semibold text-ink">
                    Sản phẩm gắn giỏ ({drawerVideo.products?.length ?? 0})
                  </div>
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => {
                      const q = drawerVideo.products?.[0]?.title || drawerVideo.video_id
                      setDrawerVideo(null)
                      navigate('matching', { q })
                    }}
                  >
                    <Sparkles className="h-3.5 w-3.5" /> Ghép sản phẩm
                  </Button>
                </div>
                {!drawerVideo.products || drawerVideo.products.length === 0 ? (
                  <p className="text-[12.5px] text-ink-muted">
                    Video này chưa có sản phẩm TikTok nào được trích xuất.
                  </p>
                ) : (
                  <div className="flex flex-col gap-2">
                    {drawerVideo.products.map((p) => (
                      <div
                        key={p.product_id}
                        className="flex items-center gap-3 rounded-lg border border-line bg-surface p-2.5"
                      >
                        <MediaThumb
                          src={p.cover_url}
                          alt={p.title}
                          className="h-10 w-10 shrink-0 rounded-md"
                        />
                        <div className="min-w-0 flex-1">
                          <div className="truncate text-[12.5px] font-medium text-ink">
                            {p.title || p.product_id}
                          </div>
                          <div className="font-mono text-[11px] text-ink-muted">
                            ID: {p.product_id}
                          </div>
                        </div>
                        <StatusText tone={p.confirmed_match_count > 0 ? 'success' : 'warning'}>
                          {p.confirmed_match_count > 0
                            ? `${p.confirmed_match_count} SP Shopee`
                            : 'Chưa ghép'}
                        </StatusText>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              <div className="flex flex-wrap items-center gap-2">
                {(() => {
                  const safePlayUrl = safeExternalHttpUrl(drawerVideo.play_url)
                  if (!safePlayUrl) return null
                  return (
                    <a
                      href={safePlayUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-line bg-surface px-2.5 text-[12.5px] font-medium text-ink-secondary hover:bg-surface-subtle hover:text-ink"
                    >
                      <ExternalLink className="h-3.5 w-3.5" /> Mở link nguồn
                    </a>
                  )
                })()}
              </div>
            </div>
          </div>
        )}
      </SideSheet>

      {/* Downloads Queue Dialog */}
      <Dialog
        open={downloadsOpen}
        onOpenChange={setDownloadsOpen}
        title="Hàng đợi tải MP4"
        description="Theo dõi trạng thái tải video về máy tính và thử lại các tác vụ lỗi."
        size="lg"
        footer={
          <Button variant="secondary" onClick={() => setDownloadsOpen(false)}>
            Đóng
          </Button>
        }
      >
        {(downloadsQuery.data?.items ?? []).length === 0 ? (
          <EmptyState
            icon={<CheckCircle2 className="h-5 w-5" />}
            title="Chưa có tác vụ tải nào"
            detail="Bấm Tải MP4 ở bất kỳ video chưa tải nào để tải tệp về máy tính."
          />
        ) : (
          <div className="flex flex-col gap-2">
            {(downloadsQuery.data?.items ?? []).map((job) => (
              <div
                key={job.id}
                className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-line bg-surface-subtle/40 px-3.5 py-2.5"
              >
                <div className="min-w-0">
                  <div className="font-mono text-[12.5px] font-semibold text-ink">
                    Video {job.video_id}
                  </div>
                  <div className="text-[11.5px] text-ink-muted">
                    {job.status} · {fmtBytes(job.byte_size)} · {fmtRelativeTime(job.updated_at)}
                  </div>
                  {job.error && (
                    <div className="mt-0.5 text-[11.5px] text-red-600">{job.error}</div>
                  )}
                </div>
                {job.status === 'FAILED' && (
                  <Button
                    size="sm"
                    variant="secondary"
                    loading={retryDownloadMut.isPending}
                    onClick={() => void handleRetryDownload(job)}
                  >
                    <RefreshCw className="h-3.5 w-3.5" /> Thử lại
                  </Button>
                )}
              </div>
            ))}
          </div>
        )}
      </Dialog>

      {/* Save Custom View Dialog */}
      <Dialog
        open={savingViewOpen}
        onOpenChange={setSavingViewOpen}
        title="Lưu bộ lọc nhanh"
        description="Lưu trạng thái lọc kênh, MP4 và ghép sản phẩm hiện tại để dùng lại chỉ với 1 lần nhấn."
        size="sm"
        footer={
          <>
            <Button variant="secondary" onClick={() => setSavingViewOpen(false)}>
              Hủy
            </Button>
            <Button
              variant="primary"
              disabled={!newViewName.trim()}
              onClick={handleSaveCustomView}
            >
              Lưu bộ lọc
            </Button>
          </>
        }
      >
        <FormField label="Tên bộ lọc" required>
          <Input
            value={newViewName}
            onChange={(e) => setNewViewName(e.target.value)}
            placeholder="VD: Gia dụng đã Mix sẵn sàng"
          />
        </FormField>
      </Dialog>
    </div>
  )
}
