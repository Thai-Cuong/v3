import React, { useEffect, useMemo, useRef, useState } from 'react'
import { Film } from 'lucide-react'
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
import { useCustomerAuth } from '@/apps/customer/shell/CustomerAuthProvider'
import { DesktopNoticeBanner } from '@/apps/customer/shell/DesktopNoticeBanner'
import { useJobTray } from '@/apps/customer/shell/JobTrayProvider'
import { useShellUI } from '@/apps/customer/shell/ShellUIProvider'
import { buildLocalMediaUrl, buildLocalThumbUrl } from '@/shared/localPreview'
import { readLocationQuery, videoIdFromLocation } from '@/shared/router'
import { generateAutoSchedulePreview, todayYmd } from '@/shared/schedule'
import { DataTable, PageHeader, Pagination, SectionPanel } from '@/shared/ui'
import { DownloadQueueDrawer } from './DownloadQueueDrawer'
import {
  LibraryFilterToolbar,
  LibraryHeaderActions,
  LibrarySelectionBar,
} from './LibraryFilterBar'
import { QuickRunModal } from './QuickRunModal'
import { SavedViewsBar } from './SavedViewsBar'
import { VideoDetailSheet } from './VideoDetailSheet'
import {
  BUILTIN_VIEWS,
  formatLibraryError,
  resolveMappingMeta,
  type DownloadedFilter,
  type MappingFilter,
} from './libraryHelpers'
import { LibraryGridView, buildLibraryColumns } from './libraryTableAndGrid'
import { useLibrarySavedViews } from './useLibrarySavedViews'

export default function LibraryPage() {
  const {
    user,
    desktopOnline: ctxDesktopOnline,
    previewToken: ctxToken,
    previewAddr: ctxAddr,
  } = useCustomerAuth()
  const { pushToast, navigate, openVideoPreview } = useShellUI()
  const { autoPrepareByVideo } = useJobTray()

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
  const {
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
  } = useLibrarySavedViews({
    userId: user?.id,
    channelFilter,
    dlFilter,
    mapFilter,
    minViews,
    initialActiveViewId:
      initialQuery.channel || initialQuery.q || initialQuery.query || deepLinkedVideoId
        ? ''
        : 'view_all',
    setChannelFilter,
    setDlFilter,
    setMapFilter,
    setMinViews,
    setPage,
    pushToast,
  })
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

  const allFilteredIds = useMemo(() => items.map((v) => v.video_id), [items])

  useEffect(() => {
    if (quickOpen && !qpAccountId && accounts.length > 0) setQpAccountId(accounts[0].id)
  }, [quickOpen, qpAccountId, accounts])

  useEffect(() => {
    if (quickOpen && !qpPresetId && defaultPreset) setQpPresetId(defaultPreset.id)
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

  const columns = useMemo(
    () =>
      buildLibraryColumns({
        autoPrepareByVideo,
        defaultPreset,
        downloading: createDownloadsMut.isPending,
        resolveThumbForVideo,
        openPreviewForVideo,
        openQuickPipeline,
        handleDownloadIds: (ids) => void handleDownloadIds(ids),
        handleBulkManualMix: (ids) => void handleBulkManualMix(ids),
        handleRefreshUrl: (v) => void handleRefreshUrl(v),
        navigate,
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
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
          <LibraryHeaderActions
            viewMode={viewMode}
            onViewModeChange={setViewMode}
            downloadsTotal={downloadsTotal}
            failedDownloads={failedDownloads}
            onOpenQueue={() => setQueueOpen(true)}
            isFetching={videosQuery.isFetching}
            onRefresh={() => void videosQuery.refetch()}
          />
        }
      />

      <DesktopNoticeBanner contextText="Cần mở App máy tính để tải video MP4 không logo về máy." />

      <SavedViewsBar
        views={allSavedViews}
        activeViewId={activeViewId}
        savingOpen={savingViewOpen}
        newViewName={newViewName}
        onSelectView={applySavedView}
        onDeleteCustomView={handleDeleteCustomView}
        onOpenSaveDialog={() => {
          setNewViewName('')
          setSavingViewOpen(true)
        }}
        onSavingOpenChange={setSavingViewOpen}
        onNewViewNameChange={setNewViewName}
        onSaveCustomView={handleSaveCustomView}
      />

      <SectionPanel
        selectionBar={
          selectedIds.length > 0 ? (
            <LibrarySelectionBar
              selectedCount={selectedIds.length}
              quickRunPending={quickRunMut.isPending}
              downloadPending={createDownloadsMut.isPending}
              onClear={() => setSelectedIds([])}
              onQuickRun={() => openQuickPipeline()}
              onDownload={() => void handleDownloadIds(selectedIds)}
              onNavigateStudio={() => navigate('studio')}
              onNavigateMatching={() => navigate('matching')}
            />
          ) : undefined
        }
        toolbar={
          <LibraryFilterToolbar
            search={search}
            onSearchChange={(val) => {
              setSearch(val)
              setActiveViewId('')
              setPage(1)
            }}
            channelFilter={channelFilter}
            onChannelFilterChange={(val) => {
              setChannelFilter(val)
              setActiveViewId('')
              setPage(1)
            }}
            channels={channels}
            dlFilter={dlFilter}
            onDlFilterChange={(val) => {
              setDlFilter(val)
              setActiveViewId('')
              setPage(1)
            }}
            mapFilter={mapFilter}
            onMapFilterChange={(val) => {
              setMapFilter(val)
              setActiveViewId('')
              setPage(1)
            }}
            minViews={minViews}
            onMinViewsChange={(val) => {
              setMinViews(val)
              setActiveViewId('')
              setPage(1)
            }}
            hasActiveFilters={hasActiveFilters}
            onResetFilters={resetFilters}
          />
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
        ) : (
          <LibraryGridView
            items={items}
            selectedIds={selectedIds}
            autoPrepareByVideo={autoPrepareByVideo}
            resolveThumbForVideo={resolveThumbForVideo}
            onToggleSelect={toggleGridSelect}
            onOpenDetail={(v) => {
              setDetailVideo(v)
              setDetailVideoFailed(false)
            }}
            onOpenPreview={openPreviewForVideo}
          />
        )}
      </SectionPanel>

      <QuickRunModal
        open={quickOpen}
        onOpenChange={setQuickOpen}
        eligible={quickSplit.eligible}
        blockedUnmapped={quickSplit.blockedUnmapped}
        accounts={accounts}
        presets={presets}
        accountId={qpAccountId}
        onAccountIdChange={setQpAccountId}
        presetId={qpPresetId}
        onPresetIdChange={setQpPresetId}
        mode={qpMode}
        onModeChange={setQpMode}
        date={qpDate}
        onDateChange={setQpDate}
        startTime={qpStartTime}
        onStartTimeChange={setQpStartTime}
        endTime={qpEndTime}
        onEndTimeChange={setQpEndTime}
        jitterMin={qpJitterMin}
        onJitterMinChange={setQpJitterMin}
        running={quickRunMut.isPending}
        onNavigateMatching={() => {
          setQuickOpen(false)
          navigate('matching', { status: 'UNMATCHED' })
        }}
        onSubmit={() => void handleRunQuickPipeline()}
      />

      <VideoDetailSheet
        video={detailVideo}
        autoPrep={detailVideo ? autoPrepareByVideo[detailVideo.video_id] : undefined}
        canStreamDetail={canStreamDetail}
        detailStreamUrl={detailStreamUrl}
        refreshPending={refreshUrlMut.isPending}
        downloadPending={createDownloadsMut.isPending}
        onClose={() => setDetailVideo(null)}
        onVideoError={() => setDetailVideoFailed(true)}
        onOpenPreview={openPreviewForVideo}
        onOpenQuickPipeline={(id) => openQuickPipeline([id])}
        onRefreshUrl={(v) => void handleRefreshUrl(v)}
        onDownload={(id) => void handleDownloadIds([id])}
        onNavigateStudio={(id) => navigate('studio', { q: id, query: id })}
        onNavigateMatching={(q) => navigate('matching', { q, query: q })}
      />

      <DownloadQueueDrawer
        open={queueOpen}
        onOpenChange={setQueueOpen}
        downloads={downloads}
        items={items}
        retrying={retryDownloadMut.isPending}
        onRetry={(dl) => void handleRetryDownload(dl)}
      />
    </div>
  )
}
