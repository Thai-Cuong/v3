import React, { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Archive,
  Edit3,
  KeyRound,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  Share2,
} from 'lucide-react'
import { ApiError } from '@/api/client'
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
import {
  Button,
  ConfirmDialog,
  DataTable,
  Dialog,
  FormField,
  Input,
  PageHeader,
  RowActionMenu,
  SectionPanel,
  SegmentedControl,
  Select,
  SelectionToolbar,
  StatusText,
  Switch,
  Textarea,
  type ColumnSpec,
} from '@/components/ui'
import { useStudio } from '@/shared/context'
import { fmtCompact, fmtInt, fmtRelativeTime } from '@/shared/format'
import { readLocationQuery } from '@/shared/router'

type ChannelFilter = 'ALL' | 'COMPLETED' | 'FAILED'

function isChannelErrorStatus(status: string): boolean {
  return status === 'ERROR' || status === 'FAILED'
}

function isChannelCrawlingStatus(status: string): boolean {
  return status === 'CRAWLING' || status === 'RUNNING'
}

function formatChannelApiError(err: unknown, desktopOnline: boolean): string {
  if (err instanceof ApiError) {
    if (err.code === 'CHANNEL_LIMIT_REACHED' || (err.status === 429 && err.code.includes('CHANNEL'))) {
      return err.message || 'Đã đạt giới hạn số kênh TikTok của gói dịch vụ hiện tại.'
    }
    if (err.code === 'API_QUOTA_EXCEEDED' || err.status === 429) {
      return err.message || 'Đã hết hạn mức lượt gọi trong ngày.'
    }
    if (err.code === 'PLAN_EXPIRED' || err.status === 403) {
      return err.message || 'Gói dịch vụ đã hết hạn.'
    }
    if (err.code === 'DESKTOP_OFFLINE' || err.status === 503) {
      return 'App máy tính đang mất kết nối. Hãy mở ShopeeVideo.exe để quét kênh TikTok.'
    }
    return err.message || `Thao tác thất bại (HTTP ${err.status})`
  }
  if (!desktopOnline) {
    return `${err instanceof Error ? err.message : String(err)} (hãy kiểm tra kết nối ShopeeVideo.exe)`
  }
  return err instanceof Error ? err.message : String(err)
}

export default function ChannelsPage() {
  const { pushToast, navigate, desktopOnline } = useStudio()

  const initialQuery = readLocationQuery(window.location.search, window.location.hash)
  const [filter, setFilter] = useState<ChannelFilter>('ALL')
  const [cartModeFilter, setCartModeFilter] = useState<'ALL' | 'ONLY_CART' | 'ALL_VIDEOS'>('ALL')
  const [search, setSearch] = useState(() => initialQuery.q || initialQuery.query || '')
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [crawlingIds, setCrawlingIds] = useState<Record<string, boolean>>({})

  // Add / Edit Channel Dialog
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

  // TikTok Cookie Fallback Dialog
  const [cookieOpen, setCookieOpen] = useState(false)
  const [tiktokCookie, setTiktokCookie] = useState('')

  // Archive confirm & Error details modal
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

  const columns = useMemo<ColumnSpec<ChannelItem>[]>(
    () => [
      {
        id: 'channel',
        header: 'Kênh TikTok',
        width: '28%',
        sortValue: (c) => c.display_name || c.handle,
        cell: (c) => (
          <div className="min-w-0">
            <div className="truncate font-semibold text-ink">
              {c.display_name || c.nickname || `@${c.handle}`}
            </div>
            <div className="mt-0.5 truncate text-[12px] text-ink-muted">
              @{c.handle} · <span className="font-mono tabular-nums">{fmtCompact(c.follower_count)}</span>
            </div>
            {c.notes && <div className="mt-0.5 truncate text-[11.5px] text-ink-faint">{c.notes}</div>}
          </div>
        ),
      },
      {
        id: 'videos',
        header: 'Video',
        width: '15%',
        sortValue: (c) => c.video_count_saved,
        cell: (c) => (
          <div className="font-mono tabular-nums">
            <div className="font-semibold text-ink">{fmtInt(c.video_count_saved)}</div>
            <div className="truncate text-[11.5px] text-ink-muted">
              Tối đa {c.max_videos}
              {c.last_new_videos > 0 ? ` · +${c.last_new_videos}` : ''}
            </div>
          </div>
        ),
      },
      {
        id: 'ec',
        header: 'Có giỏ / SP',
        width: '15%',
        sortValue: (c) => c.ec_video_count ?? 0,
        cell: (c) => (
          <div className="font-mono tabular-nums">
            <div className="font-semibold text-ink">{fmtInt(c.ec_video_count ?? 0)} video</div>
            <div className="text-[11.5px] text-ink-muted">{fmtInt(c.product_count ?? 0)} SP</div>
          </div>
        ),
      },
      {
        id: 'downloaded',
        header: 'Đã tải',
        width: '12%',
        sortValue: (c) => c.downloaded_video_count ?? 0,
        cell: (c) => (
          <span className="font-mono font-medium text-ink-secondary tabular-nums">
            {fmtInt(c.downloaded_video_count ?? 0)}/{fmtInt(c.video_count_saved)}
          </span>
        ),
      },
      {
        id: 'status',
        header: 'Trạng thái',
        width: '21%',
        sortValue: (c) => c.crawl_status,
        cell: (c) => {
          const isRunning = Boolean(crawlingIds[c.id]) || isChannelCrawlingStatus(c.crawl_status)
          if (isRunning) {
            return (
              <div className="min-w-0">
                <StatusText tone="info">Đang quét...</StatusText>
              </div>
            )
          }
          const isError = isChannelErrorStatus(c.crawl_status)
          const isDone = c.crawl_status === 'COMPLETED'
          return (
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <StatusText tone={isDone ? 'success' : isError ? 'danger' : 'neutral'}>
                  {isDone ? 'Đã quét' : isError ? 'Lỗi quét' : 'Chưa quét'}
                </StatusText>
                {isError && c.crawl_error && (
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation()
                      setErrorChannel(c)
                    }}
                    className="shrink-0 text-[11.5px] font-medium text-red-600 underline decoration-red-300 underline-offset-2 transition-colors hover:text-red-700"
                  >
                    Xem lỗi
                  </button>
                )}
              </div>
              <div className="mt-0.5 truncate text-[11.5px] text-ink-muted">
                {c.last_crawled_at ? fmtRelativeTime(c.last_crawled_at) : 'Chưa quét lần nào'}
              </div>
            </div>
          )
        },
      },
      {
        id: 'actions',
        header: 'Thao tác',
        align: 'center',
        width: '92px',
        cell: (c) => {
          const isRunning = Boolean(crawlingIds[c.id]) || isChannelCrawlingStatus(c.crawl_status)
          return (
            <div
              className="flex items-center justify-center gap-1"
              onClick={(e) => e.stopPropagation()}
            >
              <Button
                size="sm"
                variant="ghost"
                loading={isRunning}
                disabled={isRunning}
                title={isRunning ? 'Đang quét kênh' : 'Quét video mới'}
                aria-label={`Quét video mới cho ${c.display_name || c.handle}`}
                data-testid={`channel-crawl-btn-${c.id}`}
                onClick={() => void handleRefreshChannels([c.id])}
                className="w-8 px-0"
              >
                <RefreshCw className="h-3.5 w-3.5" />
              </Button>
              <RowActionMenu
                items={[
                  {
                    label: 'Sửa',
                    icon: <Edit3 className="h-3.5 w-3.5" />,
                    onClick: () => openEdit(c),
                  },
                  {
                    label: 'Gỡ kênh',
                    icon: <Archive className="h-3.5 w-3.5" />,
                    danger: true,
                    onClick: () => setArchiveIds([c.id]),
                  },
                ]}
              />
            </div>
          )
        },
      },
    ],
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
          minWidth="860px"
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

      {/* Add / Edit Channel Dialog */}
      <Dialog
        open={formOpen}
        onOpenChange={setFormOpen}
        title={editing ? `Sửa kênh @${editing.handle}` : 'Thêm kênh TikTok'}
        description="Nhập @ID hoặc link kênh để quét video và sản phẩm gắn giỏ."
        size="md"
        footer={
          <>
            <Button variant="secondary" onClick={() => setFormOpen(false)}>
              Hủy
            </Button>
            <Button variant="primary" loading={busy} onClick={() => void handleSaveChannel()}>
              {editing
                ? 'Lưu'
                : addMode === 'bulk'
                  ? 'Nhập danh sách'
                  : 'Thêm & Quét video'}
            </Button>
          </>
        }
      >
        <form onSubmit={(e) => void handleSaveChannel(e)} className="flex flex-col gap-4">
          {!editing && (
            <div className="flex items-center justify-between">
              <SegmentedControl
                value={addMode}
                onChange={setAddMode}
                options={[
                  { value: 'single', label: 'Thêm 1 kênh' },
                  { value: 'bulk', label: 'Nhập nhiều kênh' },
                ]}
              />
            </div>
          )}

          {!editing && addMode === 'bulk' ? (
            <FormField
              label="Danh sách kênh TikTok (mỗi dòng 1 @ID hoặc link)"
              required
            >
              <Textarea
                rows={5}
                value={bulkLines}
                onChange={(e) => setBulkLines(e.target.value)}
                placeholder={'@bepgon_lab\nhttps://www.tiktok.com/@review_giadung'}
                className="font-mono text-xs"
              />
            </FormField>
          ) : (
            <>
              <FormField label="Link hoặc @ID kênh TikTok" required>
                <Input
                  value={handleInput}
                  disabled={Boolean(editing)}
                  onChange={(e) => setHandleInput(e.target.value)}
                  placeholder="@bepgon_lab hoặc https://www.tiktok.com/@bepgon_lab"
                />
              </FormField>

              <FormField label="Tên gợi nhớ">
                <Input
                  value={displayName}
                  onChange={(e) => setDisplayName(e.target.value)}
                  placeholder="Ví dụ: Kênh Đồ Bếp Gọn"
                />
              </FormField>
            </>
          )}

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <FormField label="Số video tối đa / lần quét">
              <Input
                type="number"
                min={1}
                max={500}
                value={maxVideos}
                onChange={(e) => setMaxVideos(e.target.value)}
              />
            </FormField>
            <FormField label="Lượt xem tối thiểu" hint="0 = lấy tất cả video trên kênh">
              <Input
                type="number"
                min={0}
                max={2000000000}
                value={minViews}
                onChange={(e) => setMinViews(e.target.value)}
                placeholder="0"
              />
            </FormField>
          </div>

          <div className="flex items-center justify-between gap-4 rounded-xl border border-line bg-surface-subtle/50 px-3.5 py-3">
            <div className="min-w-0">
              <div className="text-[13px] font-medium text-ink">
                Chỉ quét video có giỏ hàng
              </div>
              <p className="mt-0.5 text-[12px] text-ink-muted">
                Bỏ qua video không gắn sản phẩm TikTok Shop khi quét kênh này.
              </p>
            </div>
            <Switch
              checked={onlyWithProducts}
              label="Chỉ quét video có giỏ hàng"
              onChange={setOnlyWithProducts}
            />
          </div>

          {addMode === 'single' && (
            <FormField label="Ghi chú">
              <Textarea
                rows={2}
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
                placeholder="Ghi chú nguồn video, tỷ lệ gắn giỏ, lưu ý cho đội vận hành..."
              />
            </FormField>
          )}
        </form>
      </Dialog>

      {/* TikTok Cookie Fallback Dialog */}
      <Dialog
        open={cookieOpen}
        onOpenChange={setCookieOpen}
        title="Cookie TikTok (tùy chọn)"
        description="Chỉ cần nhập khi TikTok chặn quét sâu. Kênh công khai thường không cần."
        size="md"
        footer={
          <>
            <Button variant="secondary" onClick={() => setCookieOpen(false)}>
              Đóng
            </Button>
            <Button
              variant="primary"
              loading={putCookieMut.isPending}
              onClick={() => void handleSaveTiktokCookie()}
            >
              Lưu cấu hình
            </Button>
          </>
        }
      >
        <FormField
          label="Chuỗi Cookie TikTok (để trống và lưu để tắt)"
          hint={
            fallbackCookieQuery.data?.preview
              ? `Đang lưu: ${fallbackCookieQuery.data.preview}`
              : 'Chỉ trích xuất sessionid / sid_tt để dự phòng an toàn.'
          }
        >
          <Textarea
            rows={4}
            value={tiktokCookie}
            onChange={(e) => setTiktokCookie(e.target.value)}
            placeholder="sessionid=...; ttwid=..."
            className="font-mono text-xs"
          />
        </FormField>
      </Dialog>

      <ConfirmDialog
        open={Boolean(archiveIds?.length)}
        onOpenChange={(open) => !open && setArchiveIds(null)}
        title={`Gỡ ${archiveIds?.length || 0} kênh TikTok?`}
        description="Kênh sẽ bị ẩn khỏi danh sách. Các video đã tải vẫn được giữ trong Thư viện."
        confirmLabel="Gỡ kênh"
        loading={bulkArchiveMut.isPending}
        onConfirm={handleArchive}
      />

      {/* Crawl Error Details Modal */}
      <Dialog
        open={Boolean(errorChannel)}
        onOpenChange={(open) => !open && setErrorChannel(null)}
        title="Chi tiết lỗi quét kênh"
        description={
          errorChannel
            ? `${errorChannel.display_name || errorChannel.handle} (@${errorChannel.handle})`
            : undefined
        }
        size="sm"
        footer={
          errorChannel && (
            <>
              <Button
                variant="secondary"
                onClick={() => {
                  setErrorChannel(null)
                  setCookieOpen(true)
                }}
              >
                <KeyRound className="h-3.5 w-3.5" /> Cookie TikTok
              </Button>
              <Button
                variant="primary"
                loading={Boolean(crawlingIds[errorChannel.id])}
                onClick={() => {
                  const id = errorChannel.id
                  setErrorChannel(null)
                  void handleRefreshChannels([id])
                }}
              >
                <RefreshCw className="h-3.5 w-3.5" /> Quét lại ngay
              </Button>
            </>
          )
        }
      >
        {errorChannel && (
          <div className="space-y-3">
            <div className="rounded-xl border border-red-200 bg-red-50/70 p-3.5 text-[13px] leading-relaxed text-red-900">
              {errorChannel.crawl_error}
            </div>
            <div className="text-[12px] text-ink-muted">
              Lần quét gần nhất:{' '}
              <span className="font-medium text-ink-secondary">
                {errorChannel.last_crawled_at ? fmtRelativeTime(errorChannel.last_crawled_at) : 'Chưa có'}
              </span>
            </div>
          </div>
        )}
      </Dialog>
    </div>
  )
}
