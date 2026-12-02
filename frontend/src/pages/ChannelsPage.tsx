import React, { useMemo, useState } from 'react'
import {
  AlertTriangle,
  Archive,
  Edit3,
  KeyRound,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  Share2,
  Trash2,
} from 'lucide-react'
import { ApiError } from '@/api/client'
import {
  useBulkArchiveChannels,
  useBulkImportChannels,
  useChannels,
  useCrawlChannel,
  useCreateChannel,
  useDeleteChannel,
  useFallbackCookie,
  usePutFallbackCookie,
  useUpdateChannel,
  type ChannelItem,
} from '@/api/queries/channels'
import {
  Button,
  ConfirmDialog,
  DataTable,
  DesktopNoticeBanner,
  Dialog,
  FormField,
  Input,
  KpiStrip,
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

function isChannelErrorStatus(status: string): boolean {
  return status === 'ERROR' || status === 'FAILED'
}

function isChannelCrawlingStatus(status: string): boolean {
  return status === 'CRAWLING' || status === 'RUNNING'
}

type ChannelFilter = 'ALL' | 'COMPLETED' | 'FAILED'
type CartModeFilter = 'ALL' | 'ONLY_CART' | 'ALL_VIDEOS'

function formatChannelApiError(err: unknown, desktopOnline: boolean): string {
  if (err instanceof ApiError) {
    if (err.code === 'CHANNEL_LIMIT_REACHED' || (err.status === 429 && err.code.includes('CHANNEL'))) {
      return `Đã đạt giới hạn số kênh TikTok của gói hiện tại. ${err.message}`
    }
    if (err.code === 'API_QUOTA_EXCEEDED' || err.status === 429) {
      return `Đã hết hạn mức API trong ngày (429). Vui lòng chờ reset hoặc nâng cấp gói. ${err.message}`
    }
    if (err.code === 'PLAN_EXPIRED' || err.status === 403) {
      return `Gói dịch vụ đã hết hạn (403). Vui lòng gia hạn để tiếp tục quét kênh. ${err.message}`
    }
    if (err.code === 'DESKTOP_OFFLINE' || err.status === 503) {
      return 'ShopeeVideo.exe trên máy tính đang ngoại tuyến. Hãy bật ứng dụng PC để thực hiện quét kênh TikTok.'
    }
    return err.message || `Thao tác thất bại (HTTP ${err.status})`
  }
  if (!desktopOnline) {
    return `${err instanceof Error ? err.message : String(err)} (Gợi ý: kiểm tra kết nối ShopeeVideo.exe trên máy tính)`
  }
  return err instanceof Error ? err.message : String(err)
}

export default function ChannelsPage() {
  const { pushToast, navigate, desktopOnline, openQuotaModal } = useStudio()

  const [filter, setFilter] = useState<ChannelFilter>('ALL')
  const [cartModeFilter, setCartModeFilter] = useState<CartModeFilter>('ALL')
  const [includeArchived, setIncludeArchived] = useState(false)
  const [search, setSearch] = useState('')
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [crawlingIds, setCrawlingIds] = useState<Record<string, boolean>>({})

  // Add/Edit modal state
  const [formOpen, setFormOpen] = useState(false)
  const [addMode, setAddMode] = useState<'single' | 'bulk'>('single')
  const [editing, setEditing] = useState<ChannelItem | null>(null)
  const [handleInput, setHandleInput] = useState('')
  const [sourceUrlInput, setSourceUrlInput] = useState('')
  const [bulkLines, setBulkLines] = useState('')
  const [displayName, setDisplayName] = useState('')
  const [maxVideos, setMaxVideos] = useState('50')
  const [inheritMinViews, setInheritMinViews] = useState(true)
  const [minViews, setMinViews] = useState('0')
  const [onlyWithProductsMode, setOnlyWithProductsMode] = useState<'inherit' | 'true' | 'false'>('inherit')
  const [notes, setNotes] = useState('')

  // Fallback Cookie modal state
  const [cookieOpen, setCookieOpen] = useState(false)
  const [tiktokCookie, setTiktokCookie] = useState('')

  // Archive / Delete / Error modals
  const [archiveIds, setArchiveIds] = useState<string[] | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<ChannelItem | null>(null)
  const [errorChannel, setErrorChannel] = useState<ChannelItem | null>(null)

  const channelsQuery = useChannels({ include_archived: includeArchived })
  const fallbackCookieQuery = useFallbackCookie(true)
  const createChannelMut = useCreateChannel()
  const bulkImportMut = useBulkImportChannels()
  const updateChannelMut = useUpdateChannel()
  const deleteChannelMut = useDeleteChannel()
  const bulkArchiveMut = useBulkArchiveChannels()
  const crawlChannelMut = useCrawlChannel()
  const putCookieMut = usePutFallbackCookie()

  const channels = channelsQuery.data?.items ?? []
  const activeCount = channelsQuery.data?.active_count ?? 0
  const maxChannels = channelsQuery.data?.max_tiktok_channels ?? 3
  const planExpired = Boolean(channelsQuery.data?.plan_expired)
  const defaultMinViews = channelsQuery.data?.default_min_views ?? 0
  const defaultOnlyWithProducts = Boolean(channelsQuery.data?.default_only_with_products)

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    return channels.filter((c) => {
      if (filter === 'COMPLETED' && c.crawl_status !== 'COMPLETED' && c.crawl_status !== 'PARTIAL') {
        return false
      }
      if (filter === 'FAILED' && !isChannelErrorStatus(c.crawl_status)) return false
      const effectiveOnlyCart =
        c.only_with_products !== null && c.only_with_products !== undefined
          ? c.only_with_products
          : c.effective_only_with_products ?? defaultOnlyWithProducts
      if (cartModeFilter === 'ONLY_CART' && !effectiveOnlyCart) return false
      if (cartModeFilter === 'ALL_VIDEOS' && effectiveOnlyCart) return false
      if (
        q &&
        !`${c.handle} ${c.display_name} ${c.nickname} ${c.notes}`.toLowerCase().includes(q)
      ) {
        return false
      }
      return true
    })
  }, [channels, filter, cartModeFilter, defaultOnlyWithProducts, search])

  const summary = useMemo(() => {
    const completed = channels.filter(
      (c) => c.crawl_status === 'COMPLETED' || c.crawl_status === 'PARTIAL'
    ).length
    const failed = channels.filter((c) => isChannelErrorStatus(c.crawl_status)).length
    const totalSavedVideos = channels.reduce((sum, c) => sum + (c.video_count_saved || 0), 0)
    return { completed, failed, totalSavedVideos }
  }, [channels])

  const hasActiveFilters =
    filter !== 'ALL' || cartModeFilter !== 'ALL' || includeArchived || search.trim() !== ''

  const resetFilters = () => {
    setFilter('ALL')
    setCartModeFilter('ALL')
    setIncludeArchived(false)
    setSearch('')
  }

  const openCreate = () => {
    setEditing(null)
    setAddMode('single')
    setHandleInput('')
    setSourceUrlInput('')
    setBulkLines('')
    setDisplayName('')
    setMaxVideos('50')
    setInheritMinViews(true)
    setMinViews(String(defaultMinViews))
    setOnlyWithProductsMode('inherit')
    setNotes('')
    setFormOpen(true)
  }

  const openEdit = (c: ChannelItem) => {
    setEditing(c)
    setAddMode('single')
    setHandleInput(c.handle.startsWith('@') ? c.handle : `@${c.handle}`)
    setSourceUrlInput(c.source_url || '')
    setDisplayName(c.display_name || '')
    setMaxVideos(String(c.max_videos || 50))
    const hasCustomMinViews = c.min_views !== null && c.min_views !== undefined
    setInheritMinViews(!hasCustomMinViews)
    setMinViews(String(hasCustomMinViews ? c.min_views : defaultMinViews))
    setOnlyWithProductsMode(
      c.only_with_products === null || c.only_with_products === undefined
        ? 'inherit'
        : c.only_with_products
          ? 'true'
          : 'false'
    )
    setNotes(c.notes || '')
    setFormOpen(true)
  }

  const resolveOverrideFields = () => {
    const parsedMax = Math.max(1, Math.min(500, Number(maxVideos) || 50))
    const parsedMinViews = inheritMinViews ? null : Math.max(0, Number(minViews) || 0)
    const parsedOnlyWithProducts =
      onlyWithProductsMode === 'inherit' ? null : onlyWithProductsMode === 'true'
    return { parsedMax, parsedMinViews, parsedOnlyWithProducts }
  }

  const handleSaveChannel = async (e?: React.FormEvent) => {
    if (e) e.preventDefault()
    const { parsedMax, parsedMinViews, parsedOnlyWithProducts } = resolveOverrideFields()

    try {
      if (editing) {
        await updateChannelMut.mutateAsync({
          channelId: editing.id,
          body: {
            display_name: displayName.trim(),
            max_videos: parsedMax,
            min_views: parsedMinViews,
            only_with_products: parsedOnlyWithProducts,
            notes: notes.trim(),
          },
        })
        pushToast('success', `Đã cập nhật kênh @${editing.handle}.`)
        setFormOpen(false)
        return
      }

      if (addMode === 'bulk') {
        const lines = bulkLines
          .split(/\r?\n/)
          .map((l) => l.trim())
          .filter(Boolean)
        if (lines.length === 0) {
          pushToast('warning', 'Vui lòng nhập ít nhất 1 handle hoặc URL kênh TikTok.')
          return
        }
        const res = await bulkImportMut.mutateAsync({
          handles: lines,
          max_videos: parsedMax,
          min_views: parsedMinViews,
          only_with_products: parsedOnlyWithProducts,
        })
        pushToast(
          res.errors > 0 ? 'warning' : 'success',
          `Nhập hàng loạt hoàn tất: +${res.created} kênh mới, bỏ qua ${res.skipped}, lỗi ${res.errors}.`
        )
        setFormOpen(false)
        return
      }

      const rawHandle = handleInput.trim()
      if (!rawHandle) {
        pushToast('warning', 'Vui lòng nhập handle hoặc URL kênh TikTok.')
        return
      }
      await createChannelMut.mutateAsync({
        handle: rawHandle,
        source_url: sourceUrlInput.trim(),
        display_name: displayName.trim(),
        max_videos: parsedMax,
        min_views: parsedMinViews,
        only_with_products: parsedOnlyWithProducts,
        notes: notes.trim(),
      })
      pushToast('success', `Đã thêm kênh ${rawHandle}.`)
      setFormOpen(false)
    } catch (err) {
      pushToast('error', formatChannelApiError(err, desktopOnline))
    }
  }

  const handleCrawl = async (c: ChannelItem) => {
    setCrawlingIds((prev) => ({ ...prev, [c.id]: true }))
    try {
      const res = await crawlChannelMut.mutateAsync({
        channelId: c.id,
        body: { max_videos: c.max_videos || 50 },
      })
      pushToast(
        'success',
        `Quét xong @${res.handle}: +${res.new_videos} video mới, cập nhật ${res.updated_videos}, tìm thấy ${res.products_found} SP.`
      )
    } catch (err) {
      pushToast('error', formatChannelApiError(err, desktopOnline))
    } finally {
      setCrawlingIds((prev) => {
        const next = { ...prev }
        delete next[c.id]
        return next
      })
    }
  }

  const handleBulkCrawl = async () => {
    const targets = channels.filter((c) => selectedIds.includes(c.id))
    for (const ch of targets) {
      await handleCrawl(ch)
    }
    setSelectedIds([])
  }

  const handleConfirmArchive = async () => {
    if (!archiveIds || archiveIds.length === 0) return
    try {
      const res = await bulkArchiveMut.mutateAsync({ channel_ids: archiveIds })
      pushToast('success', `Đã lưu trữ ${res.archived_count} kênh TikTok.`)
      setSelectedIds((prev) => prev.filter((id) => !archiveIds.includes(id)))
      setArchiveIds(null)
    } catch (err) {
      pushToast('error', formatChannelApiError(err, desktopOnline))
    }
  }

  const handleConfirmDelete = async () => {
    if (!deleteTarget) return
    try {
      await deleteChannelMut.mutateAsync({ channelId: deleteTarget.id, hard: true })
      pushToast('success', `Đã xóa vĩnh viễn kênh @${deleteTarget.handle}.`)
      setSelectedIds((prev) => prev.filter((id) => id !== deleteTarget.id))
      setDeleteTarget(null)
    } catch (err) {
      pushToast('error', formatChannelApiError(err, desktopOnline))
    }
  }

  const handleSaveCookie = async (e?: React.FormEvent) => {
    if (e) e.preventDefault()
    try {
      await putCookieMut.mutateAsync({ cookie: tiktokCookie.trim() })
      pushToast(
        'success',
        tiktokCookie.trim()
          ? 'Đã lưu TikTok Fallback Cookie (đã mã hóa trên server).'
          : 'Đã xóa TikTok Fallback Cookie.'
      )
      setTiktokCookie('')
      setCookieOpen(false)
    } catch (err) {
      pushToast('error', formatChannelApiError(err, desktopOnline))
    }
  }

  const columns: ColumnSpec<ChannelItem>[] = [
    {
      id: 'channel',
      header: 'Kênh TikTok',
      width: '28%',
      sortValue: (c) => c.handle,
      cell: (c) => (
        <div className="flex min-w-0 items-center gap-3">
          {c.avatar_url ? (
            <img
              src={c.avatar_url}
              alt={c.handle}
              referrerPolicy="no-referrer"
              className="h-9 w-9 shrink-0 rounded-full border border-line object-cover"
            />
          ) : (
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full border border-line bg-surface-subtle font-mono text-[12px] font-bold text-ink-muted">
              {(c.handle || 'T').slice(0, 2).toUpperCase()}
            </div>
          )}
          <div className="min-w-0">
            <div className="flex items-center gap-1.5">
              <span className="truncate text-[13.5px] font-semibold text-ink">@{c.handle}</span>
              {c.archived_at && (
                <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10.5px] font-medium text-ink-muted">
                  Lưu trữ
                </span>
              )}
            </div>
            <div className="truncate text-[12px] text-ink-muted">
              {c.display_name || c.nickname || c.source_url || 'Chưa có tên hiển thị'}
              {c.follower_count > 0 && ` · ${fmtCompact(c.follower_count)} follower`}
            </div>
          </div>
        </div>
      ),
    },
    {
      id: 'status',
      header: 'Trạng thái quét',
      width: '17%',
      sortValue: (c) => c.crawl_status,
      cell: (c) => {
        const isRunning = Boolean(crawlingIds[c.id]) || isChannelCrawlingStatus(c.crawl_status)
        if (isRunning) {
          return <StatusText tone="info">Đang quét...</StatusText>
        }
        if (c.crawl_status === 'COMPLETED' || c.crawl_status === 'PARTIAL') {
          return (
            <div>
              <StatusText tone="success">
                {c.crawl_status === 'PARTIAL' ? 'Quét một phần' : 'Đã quét xong'}
              </StatusText>
              <div className="mt-0.5 text-[11.5px] text-ink-muted">
                {fmtRelativeTime(c.last_crawled_at)}
              </div>
            </div>
          )
        }
        if (isChannelErrorStatus(c.crawl_status)) {
          return (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation()
                setErrorChannel(c)
              }}
              className="text-left hover:underline"
            >
              <StatusText tone="danger">Lỗi quét</StatusText>
              {c.crawl_error && (
                <div className="mt-0.5 max-w-[160px] truncate text-[11px] text-red-600">
                  {c.crawl_error}
                </div>
              )}
            </button>
          )
        }
        return <StatusText tone="neutral">Chưa quét</StatusText>
      },
    },
    {
      id: 'videos',
      header: 'Video đã lưu',
      width: '14%',
      align: 'right',
      sortValue: (c) => c.video_count_saved,
      cell: (c) => (
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation()
            navigate('library', { channel: c.handle })
          }}
          className="text-right hover:text-brand"
        >
          <div className="font-mono text-[13.5px] font-semibold text-ink tabular-nums">
            {fmtInt(c.video_count_saved)}
          </div>
          <div className="text-[11px] text-ink-muted">
            +{fmtInt(c.last_new_videos)} mới · tối đa {c.max_videos}
          </div>
        </button>
      ),
    },
    {
      id: 'overrides',
      header: 'Quy tắc quét',
      width: '23%',
      cell: (c) => {
        const inheritProducts = c.only_with_products === null || c.only_with_products === undefined
        const inheritViews = c.min_views === null || c.min_views === undefined
        const effProducts = inheritProducts ? c.effective_only_with_products : Boolean(c.only_with_products)
        const effViews = inheritViews ? c.effective_min_views : c.min_views ?? 0
        return (
          <div className="flex flex-wrap gap-1.5">
            <span
              className="inline-flex items-center rounded-md border border-line bg-surface-subtle px-2 py-0.5 text-[11px] font-medium text-ink-secondary"
              title={inheritProducts ? 'Kế thừa cài đặt chung' : 'Ghi đè riêng cho kênh'}
            >
              {effProducts ? 'Chỉ video gắn giỏ' : 'Tất cả video'}
              {inheritProducts && <span className="ml-1 text-ink-faint">(chung)</span>}
            </span>
            <span
              className="inline-flex items-center rounded-md border border-line bg-surface-subtle px-2 py-0.5 font-mono text-[11px] text-ink-secondary"
              title={inheritViews ? 'Kế thừa cài đặt chung' : 'Ghi đè riêng cho kênh'}
            >
              ≥ {fmtCompact(effViews)} view{inheritViews ? ' (chung)' : ''}
            </span>
          </div>
        )
      },
    },
    {
      id: 'actions',
      header: 'Thao tác',
      width: '18%',
      align: 'right',
      cell: (c) => {
        const isCrawling = Boolean(crawlingIds[c.id])
        return (
          <div className="flex items-center justify-end gap-1.5" onClick={(e) => e.stopPropagation()}>
            <Button
              size="sm"
              variant="secondary"
              loading={isCrawling}
              onClick={() => void handleCrawl(c)}
            >
              <RefreshCw className="h-3.5 w-3.5" /> Quét
            </Button>
            <RowActionMenu
              items={[
                {
                  label: 'Xem video trong thư viện',
                  icon: <Share2 className="h-3.5 w-3.5" />,
                  onClick: () => navigate('library', { channel: c.handle }),
                },
                {
                  label: 'Chỉnh sửa cấu hình',
                  icon: <Edit3 className="h-3.5 w-3.5" />,
                  onClick: () => openEdit(c),
                },
                {
                  label: 'Lưu trữ kênh',
                  icon: <Archive className="h-3.5 w-3.5" />,
                  onClick: () => setArchiveIds([c.id]),
                },
                {
                  label: 'Xóa kênh vĩnh viễn',
                  icon: <Trash2 className="h-3.5 w-3.5" />,
                  danger: true,
                  onClick: () => setDeleteTarget(c),
                },
              ]}
            />
          </div>
        )
      },
    },
  ]

  const isSaving = createChannelMut.isPending || bulkImportMut.isPending || updateChannelMut.isPending

  return (
    <div className="mx-auto flex w-full max-w-[1440px] flex-col gap-5">
      <PageHeader
        title="Kênh TikTok"
        count={channels.length}
        subtitle="Quản lý danh sách kênh TikTok nguồn, cấu hình ghi đè quét video và theo dõi trạng thái đồng bộ qua ShopeeVideo.exe."
        actions={
          <>
            <Button variant="secondary" onClick={() => setCookieOpen(true)}>
              <KeyRound className="h-4 w-4" />
              Cookie TikTok dự phòng
              {fallbackCookieQuery.data?.has_cookie && (
                <span className="ml-1 h-2 w-2 rounded-full bg-emerald-500" />
              )}
            </Button>
            <Button variant="primary" onClick={openCreate}>
              <Plus className="h-4 w-4" /> Thêm kênh
            </Button>
          </>
        }
      />

      {planExpired && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50/80 px-4 py-3 text-[13px] text-red-900">
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0 text-red-600" />
            <span>
              <strong>Gói dịch vụ đã hết hạn.</strong> Hệ thống áp dụng giới hạn gói Dùng thử và có thể chặn quét kênh mới.
            </span>
          </div>
          <Button size="sm" variant="secondary" onClick={openQuotaModal}>
            Xem hạn mức gói
          </Button>
        </div>
      )}

      <DesktopNoticeBanner contextText="Cần mở ShopeeVideo.exe để quét video mới từ kênh TikTok qua trình duyệt cục bộ." />

      <KpiStrip
        cols={4}
        items={[
          {
            label: 'Kênh hoạt động / Gói',
            value: `${fmtInt(activeCount)} / ${fmtInt(maxChannels)}`,
            sub: activeCount >= maxChannels ? 'Đã chạm giới hạn kênh' : 'Còn chỗ thêm kênh mới',
            tone: activeCount >= maxChannels ? 'warning' : 'neutral',
          },
          {
            label: 'Đã quét thành công',
            value: fmtInt(summary.completed),
            sub: 'Trạng thái COMPLETED / PARTIAL',
            tone: 'success',
            active: filter === 'COMPLETED',
            onClick: () => setFilter(filter === 'COMPLETED' ? 'ALL' : 'COMPLETED'),
          },
          {
            label: 'Kênh lỗi quét',
            value: fmtInt(summary.failed),
            sub: 'Bấm vào lỗi để xem chi tiết',
            tone: summary.failed > 0 ? 'danger' : 'neutral',
            active: filter === 'FAILED',
            onClick: () => setFilter(filter === 'FAILED' ? 'ALL' : 'FAILED'),
          },
          {
            label: 'Tổng video đã lưu',
            value: fmtInt(summary.totalSavedVideos),
            sub: `Mặc định: ${defaultOnlyWithProducts ? 'Chỉ gắn giỏ' : 'Tất cả'} · ≥ ${fmtCompact(defaultMinViews)} view`,
            tone: 'info',
          },
        ]}
      />

      <SectionPanel
        selectionBar={
          selectedIds.length > 0 ? (
            <SelectionToolbar
              count={selectedIds.length}
              label="kênh"
              onClear={() => setSelectedIds([])}
            >
              <Button size="sm" variant="primary" onClick={() => void handleBulkCrawl()}>
                <RefreshCw className="h-3.5 w-3.5" /> Quét các kênh đã chọn
              </Button>
              <Button
                size="sm"
                variant="danger"
                onClick={() => setArchiveIds([...selectedIds])}
              >
                <Archive className="h-3.5 w-3.5" /> Lưu trữ hàng loạt
              </Button>
            </SelectionToolbar>
          ) : undefined
        }
        toolbar={
          <div className="flex w-full flex-wrap items-center justify-between gap-2.5">
            <div className="flex flex-wrap items-center gap-2.5">
              <SegmentedControl
                value={filter}
                onChange={setFilter}
                options={[
                  { value: 'ALL', label: 'Tất cả', count: channels.length },
                  { value: 'COMPLETED', label: 'Đã quét', count: summary.completed },
                  { value: 'FAILED', label: 'Lỗi', count: summary.failed },
                ]}
              />
              <Select
                aria-label="Chế độ lọc giỏ hàng"
                className="w-[175px]"
                value={cartModeFilter}
                onChange={(e) => setCartModeFilter(e.target.value as CartModeFilter)}
              >
                <option value="ALL">Mọi chế độ video</option>
                <option value="ONLY_CART">Chỉ video gắn giỏ</option>
                <option value="ALL_VIDEOS">Quét tất cả video</option>
              </Select>
              <label className="inline-flex cursor-pointer items-center gap-2 rounded-lg border border-line bg-surface px-2.5 py-1.5 text-[12.5px] text-ink-secondary">
                <Switch checked={includeArchived} onChange={setIncludeArchived} label="Hiện kênh lưu trữ" />
                <span>Hiện kênh lưu trữ</span>
              </label>
            </div>

            <div className="flex items-center gap-2">
              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-faint" />
                <Input
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Tìm @handle, tên kênh..."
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
      >
        <DataTable
          columns={columns}
          data={filtered}
          getRowId={(c) => c.id}
          loading={channelsQuery.isLoading}
          selectable
          selectedIds={selectedIds}
          onSelectedChange={setSelectedIds}
          minWidth="860px"
          emptyTitle={hasActiveFilters ? 'Không có kênh nào khớp bộ lọc' : 'Chưa có kênh TikTok nào'}
          emptyDetail={
            hasActiveFilters
              ? 'Thử đổi từ khóa tìm kiếm hoặc đặt lại bộ lọc.'
              : 'Thêm kênh TikTok đầu tiên để bắt đầu quét danh sách video và sản phẩm gắn giỏ.'
          }
          emptyAction={
            hasActiveFilters ? (
              <Button variant="secondary" onClick={resetFilters}>
                Đặt lại bộ lọc
              </Button>
            ) : (
              <Button variant="primary" onClick={openCreate}>
                <Plus className="h-4 w-4" /> Thêm kênh TikTok
              </Button>
            )
          }
        />
      </SectionPanel>

      {/* Add / Edit Channel Modal */}
      <Dialog
        open={formOpen}
        onOpenChange={setFormOpen}
        title={editing ? `Chỉnh sửa kênh @${editing.handle}` : 'Thêm kênh TikTok'}
        description={
          editing
            ? 'Để trống / chọn Kế thừa để dùng cài đặt chung của tài khoản (NULL override).'
            : 'Thêm một kênh hoặc nhập nhiều dòng cùng lúc.'
        }
        size="md"
        footer={
          <>
            <Button variant="secondary" onClick={() => setFormOpen(false)}>
              Hủy
            </Button>
            <Button variant="primary" loading={isSaving} onClick={() => void handleSaveChannel()}>
              {editing ? 'Lưu thay đổi' : addMode === 'bulk' ? 'Nhập hàng loạt' : 'Thêm kênh'}
            </Button>
          </>
        }
      >
        <form onSubmit={handleSaveChannel} className="flex flex-col gap-4">
          {!editing && (
            <SegmentedControl
              value={addMode}
              onChange={setAddMode}
              options={[
                { value: 'single', label: 'Thêm 1 kênh' },
                { value: 'bulk', label: 'Nhập hàng loạt' },
              ]}
            />
          )}

          {!editing && addMode === 'bulk' ? (
            <FormField
              label="Danh sách handle hoặc URL kênh TikTok"
              required
              hint="Mỗi dòng 1 @handle hoặc link https://www.tiktok.com/@username"
            >
              <Textarea
                rows={5}
                value={bulkLines}
                onChange={(e) => setBulkLines(e.target.value)}
                placeholder={'@reviewgiadung\nhttps://www.tiktok.com/@kenh_thoi_trang'}
                className="font-mono text-[12.5px]"
              />
            </FormField>
          ) : (
            <>
              <FormField label="Handle kênh TikTok" required>
                <Input
                  value={handleInput}
                  disabled={Boolean(editing)}
                  onChange={(e) => setHandleInput(e.target.value)}
                  placeholder="@reviewgiadung hoặc https://www.tiktok.com/@..."
                />
              </FormField>
              {!editing && (
                <FormField label="URL kênh gốc (tùy chọn)">
                  <Input
                    value={sourceUrlInput}
                    onChange={(e) => setSourceUrlInput(e.target.value)}
                    placeholder="https://www.tiktok.com/@reviewgiadung"
                  />
                </FormField>
              )}
              <FormField label="Tên hiển thị">
                <Input
                  value={displayName}
                  onChange={(e) => setDisplayName(e.target.value)}
                  placeholder="Tên gợi nhớ (tùy chọn)"
                />
              </FormField>
            </>
          )}

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <FormField label="Số video tối đa mỗi lần quét">
              <Input
                type="number"
                min={1}
                max={500}
                value={maxVideos}
                onChange={(e) => setMaxVideos(e.target.value)}
              />
            </FormField>

            <FormField
              label="Lọc video có sản phẩm"
              hint={`Mặc định chung: ${defaultOnlyWithProducts ? 'Chỉ video gắn giỏ' : 'Tất cả video'}`}
            >
              <Select
                value={onlyWithProductsMode}
                onChange={(e) =>
                  setOnlyWithProductsMode(e.target.value as 'inherit' | 'true' | 'false')
                }
              >
                <option value="inherit">Kế thừa cài đặt chung</option>
                <option value="true">Chỉ lấy video gắn giỏ hàng</option>
                <option value="false">Lấy tất cả video</option>
              </Select>
            </FormField>
          </div>

          <div className="rounded-lg border border-line bg-surface-subtle/50 p-3">
            <div className="flex items-center justify-between gap-2">
              <div>
                <div className="text-[12.5px] font-medium text-ink">
                  Kế thừa lượt xem tối thiểu từ cài đặt chung ({fmtInt(defaultMinViews)} view)
                </div>
                <div className="text-[11.5px] text-ink-muted">
                  Tắt tùy chọn này nếu muốn đặt ngưỡng view riêng cho kênh.
                </div>
              </div>
              <Switch
                checked={inheritMinViews}
                onChange={setInheritMinViews}
                label="Kế thừa lượt xem tối thiểu"
              />
            </div>
            {!inheritMinViews && (
              <div className="mt-3">
                <FormField label="Lượt xem tối thiểu riêng (min_views)">
                  <Input
                    type="number"
                    min={0}
                    value={minViews}
                    onChange={(e) => setMinViews(e.target.value)}
                  />
                </FormField>
              </div>
            )}
          </div>

          {(editing || addMode === 'single') && (
            <FormField label="Ghi chú">
              <Textarea
                rows={2}
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
                placeholder="Ghi chú nội bộ về ngành hàng hoặc nguồn video..."
              />
            </FormField>
          )}
        </form>
      </Dialog>

      {/* Fallback TikTok Cookie Modal */}
      <Dialog
        open={cookieOpen}
        onOpenChange={setCookieOpen}
        title="Cookie TikTok dự phòng"
        description="Được mã hóa lưu trên server, dùng khi cần bổ sung phiên quét TikTok từ máy tính."
        size="md"
        footer={
          <>
            <Button variant="secondary" onClick={() => setCookieOpen(false)}>
              Đóng
            </Button>
            <Button
              variant="primary"
              loading={putCookieMut.isPending}
              onClick={() => void handleSaveCookie()}
            >
              Lưu Cookie
            </Button>
          </>
        }
      >
        <form onSubmit={handleSaveCookie} className="flex flex-col gap-3">
          <div className="rounded-lg border border-line bg-surface-subtle/70 px-3.5 py-2.5 text-[12.5px]">
            <div className="font-medium text-ink">
              Trạng thái:{' '}
              {fallbackCookieQuery.data?.has_cookie ? (
                <span className="text-emerald-700">Đã cấu hình</span>
              ) : (
                <span className="text-ink-muted">Chưa thiết lập</span>
              )}
            </div>
            {fallbackCookieQuery.data?.preview && (
              <div className="mt-1 font-mono text-[11.5px] text-ink-muted">
                Masked: {fallbackCookieQuery.data.preview}
              </div>
            )}
          </div>
          <FormField
            label="Chuỗi Cookie TikTok mới"
            hint="Để trống và bấm Lưu Cookie để xóa cookie dự phòng hiện tại."
          >
            <Textarea
              rows={4}
              value={tiktokCookie}
              onChange={(e) => setTiktokCookie(e.target.value)}
              placeholder="ttwid=...; msToken=...; sessionid=..."
              className="font-mono text-[12px]"
            />
          </FormField>
        </form>
      </Dialog>

      {/* Archive Confirm */}
      <ConfirmDialog
        open={Boolean(archiveIds && archiveIds.length > 0)}
        onOpenChange={(open) => {
          if (!open) setArchiveIds(null)
        }}
        title="Lưu trữ kênh TikTok?"
        description={`Bạn sắp lưu trữ ${archiveIds?.length ?? 0} kênh đã chọn. Video đã quét vẫn được giữ nguyên trong Thư viện video.`}
        confirmLabel="Lưu trữ"
        danger={false}
        loading={bulkArchiveMut.isPending}
        onConfirm={handleConfirmArchive}
      />

      {/* Delete Confirm */}
      <ConfirmDialog
        open={Boolean(deleteTarget)}
        onOpenChange={(open) => {
          if (!open) setDeleteTarget(null)
        }}
        title="Xóa kênh TikTok?"
        description={`Xóa kênh @${deleteTarget?.handle ?? ''} khỏi danh sách theo dõi? Hành động này không thể hoàn tác.`}
        confirmLabel="Xóa kênh"
        danger
        loading={deleteChannelMut.isPending}
        onConfirm={handleConfirmDelete}
      />

      {/* Crawl Error Detail */}
      <Dialog
        open={Boolean(errorChannel)}
        onOpenChange={(open) => {
          if (!open) setErrorChannel(null)
        }}
        title={`Chi tiết lỗi quét @${errorChannel?.handle ?? ''}`}
        size="sm"
        footer={
          <Button variant="secondary" onClick={() => setErrorChannel(null)}>
            Đóng
          </Button>
        }
      >
        <div className="rounded-lg border border-red-200 bg-red-50/70 p-3 font-mono text-[12px] text-red-800 whitespace-pre-wrap break-words">
          {errorChannel?.crawl_error || 'Không có thông điệp lỗi chi tiết.'}
        </div>
      </Dialog>
    </div>
  )
}
