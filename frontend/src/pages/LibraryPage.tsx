import React, { useEffect, useMemo, useRef, useState } from 'react'
import {
  CheckCircle2,
  Clapperboard,
  Download,
  ExternalLink,
  Film,
  HardDrive,
  LayoutGrid,
  List,
  Play,
  RefreshCw,
  RotateCcw,
  Search,
  ShoppingBag,
  Sparkles,
  Zap,
} from 'lucide-react'
import { ApiError } from '@/api/client'
import { safeExternalHttpUrl } from '@/shared/url'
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
  Textarea,
  type ColumnSpec,
} from '@/components/ui'
import { useStudio } from '@/shared/context'
import { cn, fmtBytes, fmtCompact, fmtDuration, fmtRelativeTime } from '@/shared/format'
import { buildLocalMediaUrl, buildLocalThumbUrl } from '@/shared/localPreview'
import { readLocationQuery, videoIdFromLocation } from '@/shared/router'

const PAGE_SIZE = 20

type DownloadedFilter = 'all' | 'yes' | 'no'
type MappingFilter = 'all' | 'mapped' | 'unmapped' | 'has_products'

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

function resolveLocalBadge(video: LibraryVideoItem): {
  label: string
  tone: 'success' | 'info' | 'warning'
} {
  if (video.local_status === 'MIXED') {
    return { label: 'Đã Mix', tone: 'info' }
  }
  if (video.local_status === 'DOWNLOADED') {
    return { label: 'Đã tải MP4', tone: 'success' }
  }
  return { label: 'Chưa tải MP4', tone: 'warning' }
}

function formatLibraryError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.code === 'DESKTOP_OFFLINE' || err.status === 503) {
      return 'ShopeeVideo.exe trên PC đang ngoại tuyến. Hãy bật ứng dụng PC để tải hoặc xử lý MP4 cục bộ.'
    }
    if (err.code === 'API_QUOTA_EXCEEDED' || err.status === 429) {
      return `Đã hết hạn mức API trong ngày (429). ${err.message}`
    }
    return err.message || `Thao tác thất bại (HTTP ${err.status})`
  }
  return err instanceof Error ? err.message : String(err)
}

export default function LibraryPage() {
  const { pushToast, navigate, desktopOnline: ctxDesktopOnline, previewToken: ctxToken, previewAddr: ctxAddr, openVideoPreview } =
    useStudio()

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
  const [search, setSearch] = useState(initialQuery.q || deepLinkedVideoId || '')
  const [viewMode, setViewMode] = useState<'table' | 'grid'>('table')
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [drawerVideo, setDrawerVideo] = useState<LibraryVideoItem | null>(null)
  const [downloadsOpen, setDownloadsOpen] = useState(false)
  const [quickRunVideo, setQuickRunVideo] = useState<LibraryVideoItem | null>(null)
  const [quickCaption, setQuickCaption] = useState('')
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
  const quickRunMut = useQuickRunPipeline()

  const items = videosQuery.data?.items ?? []
  const total = videosQuery.data?.total ?? 0
  const totalPages = Math.max(1, videosQuery.data?.total_pages ?? 1)
  const channels = channelsQuery.data?.items ?? []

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
    channelFilter !== '' || dlFilter !== 'all' || mapFilter !== 'all' || search.trim() !== ''

  const resetFilters = () => {
    setChannelFilter('')
    setDlFilter('all')
    setMapFilter('all')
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

  const handleConfirmQuickRun = async () => {
    if (!quickRunVideo) return
    try {
      const res = await quickRunMut.mutateAsync({
        video_id: quickRunVideo.video_id,
        caption: quickCaption.trim() || quickRunVideo.description || '',
      })
      pushToast(
        'success',
        `Chạy nhanh hoàn tất (${(res.steps_completed ?? []).join(' → ') || res.local_status}).`
      )
      setQuickRunVideo(null)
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
      header: 'Lưu trữ PC (0-byte VPS)',
      width: '18%',
      cell: (v) => {
        const badge = resolveLocalBadge(v)
        return (
          <div>
            <StatusText tone={badge.tone}>{badge.label}</StatusText>
            <div className="mt-0.5 font-mono text-[11px] text-ink-muted">
              {v.local_status === 'REMOTE' ? 'Chỉ lưu metadata trên VPS' : v.asset_id || 'Cục bộ trên PC'}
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
                label: 'Chạy nhanh Pipeline',
                icon: <Zap className="h-3.5 w-3.5" />,
                onClick: () => {
                  setQuickRunVideo(v)
                  setQuickCaption(v.description || '')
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
        subtitle="Danh sách video TikTok đã quét (VPS 0-byte media — tệp MP4 được tải và lưu cục bộ trên máy tính qua ShopeeVideo.exe)."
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

      <DesktopNoticeBanner contextText="Tải MP4 về máy tính và phát xem trước cục bộ (127.0.0.1:17890) yêu cầu ShopeeVideo.exe đang trực tuyến." />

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
          <div className="grid grid-cols-1 gap-4 p-5 sm:grid-cols-2 lg:grid-cols-4">
            {items.map((v) => {
              const localBadge = resolveLocalBadge(v)
              const mp = resolveMappingState(v)
              return (
                <div
                  key={v.video_id}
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
                        ? 'Chưa tải MP4 về PC (0-byte VPS)'
                        : !drawerPc.online
                          ? 'Bật ShopeeVideo.exe để phát MP4 cục bộ (:17890)'
                          : 'Không thể phát luồng cục bộ — hiển thị ảnh bìa'}
                    </div>
                  </>
                )}
              </div>
              <div className="flex items-center justify-between text-[11.5px] text-ink-muted">
                <span>Lưu trữ VPS: 0 byte</span>
                <span className="font-mono">{drawerVideo.local_status}</span>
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
                    label: 'Trạng thái cục bộ',
                    value: resolveLocalBadge(drawerVideo).label,
                  },
                  {
                    label: 'Asset gốc',
                    value: drawerVideo.asset_id || 'Chưa tải',
                    mono: true,
                  },
                  {
                    label: 'Asset đã Mix',
                    value: drawerVideo.latest_render_asset_id || 'Chưa Mix',
                    mono: true,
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
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => {
                    setQuickRunVideo(drawerVideo)
                    setQuickCaption(drawerVideo.description || '')
                  }}
                >
                  <Zap className="h-3.5 w-3.5" /> Chạy nhanh Pipeline
                </Button>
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
        title="Hàng đợi tải MP4 cục bộ"
        description="Theo dõi trạng thái tải video về ShopeeVideo.exe và thử lại các tác vụ lỗi."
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
            detail="Bấm Tải MP4 ở bất kỳ video REMOTE nào để tải tệp về máy tính."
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

      {/* Quick Run Pipeline Dialog */}
      <Dialog
        open={Boolean(quickRunVideo)}
        onOpenChange={(open) => {
          if (!open) setQuickRunVideo(null)
        }}
        title="Chạy nhanh Pipeline"
        description="Tự động tải MP4 (nếu đang REMOTE) → chuẩn bị video cho Studio / Đăng bài."
        size="sm"
        footer={
          <>
            <Button variant="secondary" onClick={() => setQuickRunVideo(null)}>
              Hủy
            </Button>
            <Button
              variant="primary"
              loading={quickRunMut.isPending}
              onClick={() => void handleConfirmQuickRun()}
            >
              <Zap className="h-4 w-4" /> Chạy ngay
            </Button>
          </>
        }
      >
        <div className="flex flex-col gap-3">
          <FormField label="Caption dự kiến (≤ 150 ký tự)">
            <Textarea
              rows={3}
              maxLength={150}
              value={quickCaption}
              onChange={(e) => setQuickCaption(e.target.value)}
            />
          </FormField>
        </div>
      </Dialog>
    </div>
  )
}
