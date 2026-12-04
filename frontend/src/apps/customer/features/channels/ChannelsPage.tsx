import React, { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Archive,
  KeyRound,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  Share2,
} from 'lucide-react'
import {
  useBulkArchiveChannels,
  useBulkImportChannels,
  useChannels,
  useCrawlChannel,
  useCreateChannel,
  useFallbackCookie,
  usePutFallbackCookie,
  useUpdateChannel,
  type ChannelItem,
} from '@/api/queries/channels'
import { useSettingsValues } from '@/api/queries/system'
import { useCustomerAuth } from '@/apps/customer/shell/CustomerAuthProvider'
import { useShellUI } from '@/apps/customer/shell/ShellUIProvider'
import { readLocationQuery } from '@/shared/router'
import {
  Button,
  ConfirmDialog,
  DataTable,
  Input,
  PageHeader,
  SectionPanel,
  Select,
  SelectionToolbar,
} from '@/shared/ui'
import {
  buildChannelColumns,
  formatChannelApiError,
  isChannelErrorStatus,
} from './channelColumns'
import { ChannelFormModal } from './ChannelFormModal'
import { ChannelCookieModal, ChannelVideosDrawer } from './ChannelVideosDrawer'

type ChannelFilter = 'ALL' | 'COMPLETED' | 'FAILED'

export default function ChannelsPage() {
  const { desktopOnline } = useCustomerAuth()
  const { pushToast, navigate } = useShellUI()

  const initialQuery = readLocationQuery(window.location.search, window.location.hash)
  const [filter, setFilter] = useState<ChannelFilter>('ALL')
  const [cartModeFilter, setCartModeFilter] = useState<'ALL' | 'ONLY_CART' | 'ALL_VIDEOS'>('ALL')
  const [search, setSearch] = useState(() => initialQuery.q || initialQuery.query || '')
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [crawlingIds, setCrawlingIds] = useState<Record<string, boolean>>({})

  const [formOpen, setFormOpen] = useState(false)
  const [addMode, setAddMode] = useState<'single' | 'bulk'>('single')
  const [editing, setEditing] = useState<ChannelItem | null>(null)
  const [handleInput, setHandleInput] = useState('')
  const [bulkLines, setBulkLines] = useState('')
  const [displayName, setDisplayName] = useState('')
  const [maxVideos, setMaxVideos] = useState('30')
  const [minViews, setMinViews] = useState('0')
  const [onlyWithProducts, setOnlyWithProducts] = useState(true)
  const [notes, setNotes] = useState('')

  const [cookieOpen, setCookieOpen] = useState(false)
  const [tiktokCookie, setTiktokCookie] = useState('')

  const [archiveIds, setArchiveIds] = useState<string[] | null>(null)
  const [errorChannel, setErrorChannel] = useState<ChannelItem | null>(null)

  const channelsQuery = useChannels({ include_archived: false })
  const settingsQuery = useSettingsValues(true)
  const fallbackCookieQuery = useFallbackCookie(true)
  const createChannelMut = useCreateChannel()
  const bulkImportMut = useBulkImportChannels()
  const updateChannelMut = useUpdateChannel()
  const bulkArchiveMut = useBulkArchiveChannels()
  const crawlChannelMut = useCrawlChannel()
  const putCookieMut = usePutFallbackCookie()

  useEffect(() => {
    const q = readLocationQuery(window.location.search, window.location.hash)
    if (q.q || q.query) setSearch(q.q || q.query || '')
  }, [])

  const channels = channelsQuery.data?.items ?? []
  const cookieConfigured = Boolean(fallbackCookieQuery.data?.has_cookie)

  const defaultMaxVideos = useMemo(() => {
    const v = settingsQuery.data?.values?.['tiktok.default_video_count']
    return typeof v === 'number' && v > 0 ? v : 30
  }, [settingsQuery.data?.values])

  const tiktokSyncConcurrency = useMemo(() => {
    const v =
      settingsQuery.data?.values?.['tiktok.sync_max_concurrency'] ??
      settingsQuery.data?.values?.['sync.max_concurrency']
    return typeof v === 'number' && v >= 1 ? Math.min(4, Math.round(v)) : 2
  }, [settingsQuery.data?.values])

  const defaultMinViews = useMemo(() => {
    const v = settingsQuery.data?.values?.['tiktok.min_views']
    if (typeof v === 'number' && v >= 0) return v
    return channelsQuery.data?.default_min_views ?? 0
  }, [settingsQuery.data?.values, channelsQuery.data?.default_min_views])

  const defaultOnlyWithProducts = useMemo(() => {
    const v = settingsQuery.data?.values?.['tiktok.only_with_products']
    if (typeof v === 'boolean') return v
    return channelsQuery.data?.default_only_with_products ?? true
  }, [settingsQuery.data?.values, channelsQuery.data?.default_only_with_products])

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    return channels.filter((c) => {
      if (filter === 'COMPLETED' && c.crawl_status !== 'COMPLETED') return false
      if (filter === 'FAILED' && !isChannelErrorStatus(c.crawl_status)) return false
      const isOnlyCart = c.only_with_products ?? c.effective_only_with_products ?? defaultOnlyWithProducts
      if (cartModeFilter === 'ONLY_CART' && !isOnlyCart) return false
      if (cartModeFilter === 'ALL_VIDEOS' && isOnlyCart) return false
      if (q && !`${c.handle} ${c.display_name} ${c.nickname} ${c.notes}`.toLowerCase().includes(q)) {
        return false
      }
      return true
    })
  }, [channels, filter, cartModeFilter, defaultOnlyWithProducts, search])

  const summary = useMemo(() => {
    const completed = channels.filter((c) => c.crawl_status === 'COMPLETED').length
    const failed = channels.filter((c) => isChannelErrorStatus(c.crawl_status)).length
    return { completed, failed }
  }, [channels])

  const hasActiveFilters =
    filter !== 'ALL' || cartModeFilter !== 'ALL' || search.trim() !== ''

  const resetFilters = () => {
    setFilter('ALL')
    setCartModeFilter('ALL')
    setSearch('')
  }

  const openCreate = () => {
    setEditing(null)
    setAddMode('single')
    setHandleInput('')
    setBulkLines('')
    setDisplayName('')
    setMaxVideos(String(defaultMaxVideos))
    setMinViews(String(defaultMinViews))
    setOnlyWithProducts(defaultOnlyWithProducts)
    setNotes('')
    setFormOpen(true)
  }

  const openEdit = useCallback(
    (c: ChannelItem) => {
      setEditing(c)
      setAddMode('single')
      setHandleInput(c.source_url || `@${c.handle}`)
      setDisplayName(c.display_name || '')
      setMaxVideos(String(c.max_videos || defaultMaxVideos))
      setMinViews(String(c.min_views ?? defaultMinViews))
      setOnlyWithProducts(c.only_with_products ?? defaultOnlyWithProducts)
      setNotes(c.notes || '')
      setFormOpen(true)
    },
    [defaultMaxVideos, defaultMinViews, defaultOnlyWithProducts]
  )

  const crawlSingleChannel = useCallback(
    async (channelId: string, maxVids?: number, silentSuccess = false) => {
      setCrawlingIds((prev) => ({ ...prev, [channelId]: true }))
      try {
        const res = await crawlChannelMut.mutateAsync({
          channelId,
          body: { max_videos: maxVids || defaultMaxVideos },
        })
        if (res.crawl_status === 'FAILED') {
          pushToast(
            'error',
            res.crawl_error || `Không tìm thấy kênh TikTok @${res.handle} hoặc kênh chưa có video công khai.`
          )
        } else if (!silentSuccess) {
          pushToast(
            'success',
            `Đã quét @${res.handle}${res.new_videos > 0 ? ` (+${res.new_videos} video mới)` : ''}`
          )
        }
      } catch (err) {
        pushToast('error', formatChannelApiError(err, desktopOnline))
      } finally {
        setCrawlingIds((prev) => {
          const next = { ...prev }
          delete next[channelId]
          return next
        })
      }
    },
    [crawlChannelMut, defaultMaxVideos, desktopOnline, pushToast]
  )

  const handleRefreshChannels = useCallback(
    async (ids: string[]) => {
      if (!ids.length) return
      const pendingIds = ids.filter((id) => !crawlingIds[id])
      if (!pendingIds.length) {
        pushToast('info', 'Các kênh đã chọn hiện đang được quét.')
        return
      }
      setSelectedIds((prev) => prev.filter((id) => !pendingIds.includes(id)))
      const queue = [...pendingIds]
      const workerCount = Math.min(tiktokSyncConcurrency, queue.length)
      await Promise.all(
        Array.from({ length: workerCount }, async () => {
          while (queue.length > 0) {
            const id = queue.shift()
            if (!id) break
            const ch = channels.find((c) => c.id === id)
            await crawlSingleChannel(id, ch?.max_videos || defaultMaxVideos, pendingIds.length > 1)
          }
        })
      )
      if (pendingIds.length > 1) {
        pushToast('success', `Hoàn tất quét ${pendingIds.length} kênh TikTok.`)
      }
    },
    [channels, crawlingIds, crawlSingleChannel, defaultMaxVideos, pushToast, tiktokSyncConcurrency]
  )

  const handleSaveChannel = async (e?: React.FormEvent) => {
    if (e) e.preventDefault()
    const parsedMax = Math.max(1, Math.min(500, Number(maxVideos) || defaultMaxVideos))
    const parsedMinViews = Math.max(0, Number(minViews) || 0)

    try {
      if (editing) {
        await updateChannelMut.mutateAsync({
          channelId: editing.id,
          body: {
            display_name: displayName.trim() || editing.display_name,
            max_videos: parsedMax,
            min_views: parsedMinViews,
            only_with_products: onlyWithProducts,
            notes: notes.trim(),
          },
        })
        pushToast('success', `Đã cập nhật thông tin kênh @${editing.handle}`)
        setFormOpen(false)
        return
      }

      if (addMode === 'bulk') {
        const lines = bulkLines
          .split(/\r?\n/)
          .map((l) => l.trim())
          .filter(Boolean)
        if (lines.length === 0) {
          pushToast('warning', 'Vui lòng nhập ít nhất 1 @ID hoặc đường dẫn kênh TikTok.')
          return
        }
        const res = await bulkImportMut.mutateAsync({
          handles: lines,
          max_videos: parsedMax,
          min_views: parsedMinViews,
          only_with_products: onlyWithProducts,
        })
        pushToast(
          res.errors > 0 ? 'warning' : 'success',
          `Đã thêm ${res.created} kênh, bỏ qua ${res.skipped}${res.errors > 0 ? `, lỗi ${res.errors}` : ''}.`
        )
        setFormOpen(false)
        return
      }

      const rawInput = handleInput.trim()
      if (!rawInput) {
        pushToast('warning', 'Vui lòng nhập @ID hoặc đường dẫn kênh TikTok.')
        return
      }
      const isUrl = rawInput.toLowerCase().includes('tiktok.com/')
      const created = await createChannelMut.mutateAsync({
        handle: rawInput,
        source_url: isUrl ? rawInput : '',
        display_name: displayName.trim(),
        max_videos: parsedMax,
        min_views: parsedMinViews,
        only_with_products: onlyWithProducts,
        notes: notes.trim(),
      })
      setFormOpen(false)
      if (desktopOnline) {
        pushToast('info', `Đã thêm kênh @${created.handle} — đang tự động quét video...`)
        void crawlSingleChannel(created.id, parsedMax)
      } else {
        pushToast('success', `Đã thêm kênh @${created.handle}. Mở App máy tính để bắt đầu quét video.`)
      }
    } catch (err) {
      pushToast('error', formatChannelApiError(err, desktopOnline))
    }
  }

  const handleArchive = async () => {
    if (!archiveIds?.length) return
    try {
      await bulkArchiveMut.mutateAsync({ channel_ids: archiveIds })
      pushToast('success', `Đã gỡ ${archiveIds.length} kênh khỏi danh sách`)
      setArchiveIds(null)
      setSelectedIds((prev) => prev.filter((id) => !archiveIds.includes(id)))
    } catch (err) {
      pushToast('error', formatChannelApiError(err, desktopOnline))
    }
  }

  const handleSaveTiktokCookie = async () => {
    try {
      const res = await putCookieMut.mutateAsync({ cookie: tiktokCookie.trim() })
      setCookieOpen(false)
      setTiktokCookie('')
      pushToast(
        'success',
        res.has_cookie ? 'Đã lưu Cookie TikTok' : 'Đã xóa Cookie TikTok'
      )
    } catch (err) {
      pushToast('error', formatChannelApiError(err, desktopOnline))
    }
  }

  const busy =
    createChannelMut.isPending ||
    bulkImportMut.isPending ||
    updateChannelMut.isPending ||
    bulkArchiveMut.isPending ||
    putCookieMut.isPending

  const columns = useMemo(
    () =>
      buildChannelColumns({
        crawlingIds,
        onRefresh: (ids) => void handleRefreshChannels(ids),
        onEdit: openEdit,
        onArchive: (ids) => setArchiveIds(ids),
        onShowError: (c) => setErrorChannel(c),
      }),
    [crawlingIds, handleRefreshChannels, openEdit]
  )

  return (
    <div className="flex flex-col gap-5 pb-10">
      <PageHeader
        title="Kênh TikTok"
        count={channels.length}
        subtitle="Quản lý kênh TikTok và quét video về Thư viện."
        actions={
          <>
            <Button variant="secondary" onClick={() => setCookieOpen(true)}>
              <KeyRound className="h-3.5 w-3.5" />
              {cookieConfigured ? 'Cookie TikTok (Đã lưu)' : 'Cookie TikTok'}
            </Button>
            <Button variant="primary" data-testid="channels-add-btn" onClick={openCreate}>
              <Plus className="h-3.5 w-3.5" /> Thêm kênh
            </Button>
          </>
        }
      />

      <SectionPanel
        selectionBar={
          selectedIds.length > 0 ? (
            <SelectionToolbar
              count={selectedIds.length}
              label="kênh"
              onClear={() => setSelectedIds([])}
            >
              <Button
                size="sm"
                variant="primary"
                loading={crawlChannelMut.isPending}
                onClick={() => void handleRefreshChannels(selectedIds)}
              >
                <RefreshCw className="h-3.5 w-3.5" /> Quét video mới
              </Button>
              <Button
                size="sm"
                variant="danger"
                onClick={() => setArchiveIds(selectedIds)}
              >
                <Archive className="h-3.5 w-3.5" /> Gỡ kênh
              </Button>
            </SelectionToolbar>
          ) : undefined
        }
        toolbar={
          <div className="flex w-full flex-wrap items-center gap-2 lg:flex-nowrap">
            <div className="relative min-w-[200px] flex-1">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-muted" />
              <Input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Tìm @handle, tên kênh, ghi chú..."
                className="pl-9"
              />
            </div>

            <Select
              value={filter}
              onChange={(e) => setFilter(e.target.value as ChannelFilter)}
              className="w-40 shrink-0"
            >
              <option value="ALL">Tất cả ({channels.length})</option>
              <option value="COMPLETED">Đã quét ({summary.completed})</option>
              <option value="FAILED">Lỗi quét ({summary.failed})</option>
            </Select>

            <Select
              value={cartModeFilter}
              onChange={(e) =>
                setCartModeFilter(e.target.value as 'ALL' | 'ONLY_CART' | 'ALL_VIDEOS')
              }
              className="w-44 shrink-0"
            >
              <option value="ALL">Loại video</option>
              <option value="ONLY_CART">Chỉ video có giỏ</option>
              <option value="ALL_VIDEOS">Tất cả video</option>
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
      >
        <DataTable
          columns={columns}
          data={filtered}
          getRowId={(c) => c.id}
          loading={channelsQuery.isPending}
          selectable
          selectedIds={selectedIds}
          onSelectedChange={setSelectedIds}
          onRowClick={(c) => navigate('library', { channel: c.handle })}
          minWidth="700px"
          emptyIcon={<Share2 className="h-5 w-5" />}
          emptyTitle="Chưa có kênh TikTok nào"
          emptyDetail="Thêm kênh TikTok bằng @ID hoặc link kênh để bắt đầu quét video."
          emptyAction={
            <Button size="sm" variant="primary" onClick={openCreate}>
              <Plus className="h-3.5 w-3.5" /> Thêm kênh ngay
            </Button>
          }
        />
      </SectionPanel>

      <ChannelFormModal
        open={formOpen}
        onOpenChange={setFormOpen}
        editing={editing}
        addMode={addMode}
        onAddModeChange={setAddMode}
        handleInput={handleInput}
        onHandleInputChange={setHandleInput}
        bulkLines={bulkLines}
        onBulkLinesChange={setBulkLines}
        displayName={displayName}
        onDisplayNameChange={setDisplayName}
        maxVideos={maxVideos}
        onMaxVideosChange={setMaxVideos}
        minViews={minViews}
        onMinViewsChange={setMinViews}
        onlyWithProducts={onlyWithProducts}
        onOnlyWithProductsChange={setOnlyWithProducts}
        notes={notes}
        onNotesChange={setNotes}
        busy={busy}
        onSubmit={(e) => void handleSaveChannel(e)}
      />

      <ChannelCookieModal
        open={cookieOpen}
        onOpenChange={setCookieOpen}
        preview={fallbackCookieQuery.data?.preview}
        cookie={tiktokCookie}
        onCookieChange={setTiktokCookie}
        loading={putCookieMut.isPending}
        onSave={() => void handleSaveTiktokCookie()}
      />

      <ConfirmDialog
        open={Boolean(archiveIds?.length)}
        onOpenChange={(open) => !open && setArchiveIds(null)}
        title={`Gỡ ${archiveIds?.length || 0} kênh TikTok?`}
        description="Kênh sẽ bị ẩn khỏi danh sách. Các video đã tải vẫn được giữ trong Thư viện."
        confirmLabel="Gỡ kênh"
        loading={bulkArchiveMut.isPending}
        onConfirm={handleArchive}
      />

      <ChannelVideosDrawer
        errorChannel={errorChannel}
        onClose={() => setErrorChannel(null)}
        crawling={Boolean(errorChannel && crawlingIds[errorChannel.id])}
        onOpenCookieModal={() => setCookieOpen(true)}
        onRetryCrawl={(id) => void handleRefreshChannels([id])}
      />
    </div>
  )
}
