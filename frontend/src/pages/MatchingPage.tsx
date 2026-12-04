import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import {
  Check,
  LoaderCircle,
  Percent,
  RefreshCw,
  RotateCcw,
  Search,
  ShoppingBag,
  Sparkles,
  Star,
  X,
  ZoomIn,
} from 'lucide-react'
import { AUTH_ME_QUERY_KEY } from '@/api/queries/auth'
import { useSettingsValues } from '@/api/queries/system'
import {
  MATCHING_QUERY_KEYS,
  useBulkAutoMatch,
  useBulkConfirmMatches,
  useConfirmMatch,
  useMatchingBulkStatus,
  useMatchingTable,
  useRefreshCommissions,
  useRefreshProductMedia,
  useRejectMatches,
  useSaveProductMatches,
  type MatchedShopeeItem,
  type MatchingTableRow,
  type SaveMatchShopeeItem,
} from '@/api/queries/matching'
import {
  Button,
  Checkbox,
  EmptyState,
  Input,
  MediaThumb,
  PageHeader,
  Pagination,
  SectionPanel,
  Select,
  SelectionToolbar,
  StatusText,
} from '@/components/ui'
import { useStudio } from '@/shared/context'
import { cn, fmtCompact, fmtVndFull } from '@/shared/format'
import { readLocationQuery } from '@/shared/router'
import {
  MatchingCompareModal,
  MAX_SELECTED_SHOPEE,
  type CompareModalState,
} from './matching/MatchingCompareModal'
import {
  MatchingSearchModal,
  type ModalSearchMode,
} from './matching/MatchingSearchModal'

type MatchFilter = 'ALL' | 'REVIEW' | 'UNMATCHED' | 'CONFIRMED'
type SortOrder = 'default' | 'videos_desc' | 'title_asc'
const PAGE_SIZE = 20
const PLACEHOLDER_SHOP_ICON_SUBSTR = '6805474799129724943shopify.png'

function candidateKey(item: { shop_id: string; item_id: string }): string {
  return `${String(item.shop_id)}:${String(item.item_id)}`
}

function toSaveItem(item: MatchedShopeeItem): SaveMatchShopeeItem {
  return {
    item_id: String(item.item_id),
    shop_id: String(item.shop_id),
    title: item.title || '',
    price_vnd: Number(item.price_vnd || 0),
    comm_rate: Number(item.comm_rate || 0),
    sold_count: Number(item.sold_count || 0),
    rating_star: Number(item.rating_star || 0),
    image_url: item.image_url || '',
    images: Array.isArray(item.images) ? item.images.slice(0, 8) : [],
    offer_link: item.offer_link || '',
    shop_name: item.shop_name || '',
    is_mall: Boolean(item.is_mall),
    confidence: Number(item.confidence <= 1 ? item.confidence : item.confidence / 100) || 1,
  }
}

function resolveCleanRowImages(row: MatchingTableRow): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  const push = (u?: string | null) => {
    if (!u || typeof u !== 'string') return
    const trimmed = u.trim()
    if (!trimmed || trimmed.includes(PLACEHOLDER_SHOP_ICON_SUBSTR) || seen.has(trimmed)) return
    seen.add(trimmed)
    out.push(trimmed)
  }
  if (Array.isArray(row.images)) {
    for (const img of row.images) push(img)
  }
  if (out.length === 0) push(row.cover_url)
  return out
}

function resolveRowStatusMeta(row: MatchingTableRow): {
  kind: 'CONFIRMED' | 'REVIEW' | 'UNMATCHED' | 'REJECTED'
  label: string
  tone: 'success' | 'info' | 'warning' | 'neutral'
} {
  const confirmed = (row.matches ?? []).filter((m) => m.status === 'CONFIRMED')
  if ((row.confirmed_count || 0) > 0 || confirmed.length > 0 || row.auto_match_status === 'CONFIRMED') {
    return { kind: 'CONFIRMED', label: 'Đã ghép', tone: 'success' }
  }
  if (row.auto_match_status === 'REJECTED') {
    return { kind: 'REJECTED', label: 'Đã bỏ qua', tone: 'neutral' }
  }
  const activeReview = (row.matches ?? []).filter((m) => m.status !== 'REJECTED')
  if (row.auto_match_status === 'REVIEW' || activeReview.length > 0) {
    return { kind: 'REVIEW', label: 'Chờ duyệt', tone: 'info' }
  }
  return { kind: 'UNMATCHED', label: 'Chưa ghép', tone: 'warning' }
}

export default function MatchingPage() {
  const { pushToast } = useStudio()
  const qc = useQueryClient()
  const initialQuery = useMemo(
    () => readLocationQuery(window.location.search, window.location.hash),
    []
  )

  const [page, setPage] = useState(1)
  const [filter, setFilter] = useState<MatchFilter>(() =>
    initialQuery.status === 'REVIEW' ||
    initialQuery.status === 'UNMATCHED' ||
    initialQuery.status === 'CONFIRMED'
      ? initialQuery.status
      : initialQuery.status === 'UNMAPPED'
        ? 'UNMATCHED'
        : 'ALL'
  )
  const [sortOrder, setSortOrder] = useState<SortOrder>('default')
  const [search, setSearch] = useState(initialQuery.q || initialQuery.query || '')
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [focusedProductId, setFocusedProductId] = useState<string | null>(null)
  const [activeSavedPreview, setActiveSavedPreview] = useState<Record<string, string>>({})
  const [activeReviewPreview, setActiveReviewPreview] = useState<Record<string, string>>({})
  const [bulkPolling, setBulkPolling] = useState(false)

  const [searchModalRow, setSearchModalRow] = useState<MatchingTableRow | null>(null)
  const [compareState, setCompareState] = useState<CompareModalState | null>(null)

  const serverSortParam = sortOrder === 'title_asc' ? 'title_asc' : ''
  const settingsValuesQuery = useSettingsValues()
  const defaultSearchMode = useMemo<ModalSearchMode>(() => {
    const raw = String(settingsValuesQuery.data?.values?.['matching.default_mode'] ?? 'HYBRID')
      .trim()
      .toLowerCase()
    if (raw === 'image' || raw === 'text') return raw
    return 'hybrid'
  }, [settingsValuesQuery.data?.values])

  const defaultSearchLimit = useMemo(() => {
    const raw = Number(settingsValuesQuery.data?.values?.['shopee.search_result_limit'] ?? 30)
    return Number.isFinite(raw) && raw >= 5 ? Math.min(50, Math.round(raw)) : 30
  }, [settingsValuesQuery.data?.values])

  const tableQuery = useMatchingTable({
    page,
    page_size: PAGE_SIZE,
    status: filter,
    sort: serverSortParam,
    search,
  })
  const bulkStatusQuery = useMatchingBulkStatus(bulkPolling, bulkPolling ? 2500 : false)

  useEffect(() => {
    if (bulkPolling && bulkStatusQuery.data && !bulkStatusQuery.data.running) {
      setBulkPolling(false)
      void qc.invalidateQueries({ queryKey: MATCHING_QUERY_KEYS.root })
      void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY })
    }
  }, [bulkPolling, bulkStatusQuery.data, qc])

  const bulkAutoMut = useBulkAutoMatch()
  const bulkConfirmMut = useBulkConfirmMatches()
  const refreshCommMut = useRefreshCommissions()
  const refreshMediaMut = useRefreshProductMedia()
  const confirmMut = useConfirmMatch()
  const rejectMut = useRejectMatches()
  const saveMatchesMut = useSaveProductMatches()

  const rawRows = tableQuery.data?.items ?? []
  const rows = useMemo(() => {
    if (sortOrder === 'videos_desc') {
      return [...rawRows].sort((a, b) => (b.video_count || 0) - (a.video_count || 0))
    }
    return rawRows
  }, [rawRows, sortOrder])

  const total = tableQuery.data?.total ?? 0
  const totalPages = Math.max(1, tableQuery.data?.total_pages ?? 1)
  const bulkRunning = Boolean(bulkStatusQuery.data?.running)

  // Keep open search/compare row synced on table refetch
  useEffect(() => {
    if (!searchModalRow) return
    const updated = rows.find((r) => r.product_id === searchModalRow.product_id)
    if (updated && updated !== searchModalRow) {
      setSearchModalRow(updated)
    }
  }, [rows, searchModalRow])

  useEffect(() => {
    if (rows.length === 0) {
      setFocusedProductId(null)
    } else if (!focusedProductId || !rows.some((r) => r.product_id === focusedProductId)) {
      setFocusedProductId(rows[0].product_id)
    }
  }, [rows, focusedProductId])

  const hasActiveFilters = filter !== 'ALL' || sortOrder !== 'default' || search.trim() !== ''

  const resetFilters = () => {
    setFilter('ALL')
    setSortOrder('default')
    setSearch('')
    setPage(1)
  }

  const handleBulkAuto = async () => {
    const targetIds = selectedIds.length > 0 ? selectedIds : rows.map((r) => r.product_id)
    if (targetIds.length === 0) {
      pushToast('info', 'Chưa có sản phẩm nào trong danh sách để tự động tìm.')
      return
    }
    try {
      const res = await bulkAutoMut.mutateAsync({
        mode: defaultSearchMode,
        product_ids: targetIds,
      })
      if (res.running) {
        setBulkPolling(true)
      }
      pushToast(
        'success',
        res.auto_confirmed > 0
          ? `Tìm ghép SP Shopee: đã xử lý ${res.processed}/${res.total} (khớp sẵn từ ghi nhớ ${res.auto_confirmed}, chờ duyệt ${res.review_needed}).`
          : `Tìm ghép SP Shopee: đã tìm gợi ý cho ${res.review_needed}/${res.total} sản phẩm — bấm duyệt 1 click để xác nhận.`
      )
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : String(err))
    }
  }

  const handleBulkConfirm = async () => {
    const targetRows =
      selectedIds.length > 0 ? rows.filter((r) => selectedIds.includes(r.product_id)) : rows
    const matchIds = targetRows
      .flatMap((r) => r.matches ?? [])
      .filter((m) => m.match_id && m.status !== 'CONFIRMED')
      .map((m) => m.match_id!)
    if (matchIds.length === 0) {
      pushToast('warning', 'Không có sản phẩm gợi ý chờ duyệt nào trong danh sách đã chọn.')
      return
    }
    try {
      await bulkConfirmMut.mutateAsync({ match_ids: matchIds })
      pushToast('success', `Đã duyệt ghép ${matchIds.length} sản phẩm Shopee.`)
      setSelectedIds([])
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : String(err))
    }
  }

  const handleRefreshCommissions = async () => {
    const targetRows =
      selectedIds.length > 0 ? rows.filter((r) => selectedIds.includes(r.product_id)) : rows
    const seen = new Set<string>()
    const items: { item_id: string; shop_id: string }[] = []
    for (const r of targetRows) {
      for (const m of r.matches ?? []) {
        if (!m.item_id || !m.shop_id) continue
        const k = `${m.shop_id}:${m.item_id}`
        if (seen.has(k)) continue
        seen.add(k)
        items.push({ item_id: String(m.item_id), shop_id: String(m.shop_id) })
      }
    }
    if (items.length === 0) {
      pushToast('warning', 'Chưa có sản phẩm Shopee nào để làm mới hoa hồng.')
      return
    }
    try {
      const res = await refreshCommMut.mutateAsync({ items })
      pushToast('success', `Đã cập nhật hoa hồng mới nhất cho ${res.updated_count} sản phẩm Shopee.`)
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : String(err))
    }
  }

  const handleConfirmMatchItem = useCallback(
    async (row: MatchingTableRow, cand: MatchedShopeeItem | null | undefined) => {
      if (!cand) {
        pushToast('warning', 'Sản phẩm chưa có gợi ý Shopee. Bấm vào dòng để mở Tìm sản phẩm.')
        return
      }
      try {
        if (cand.match_id) {
          await confirmMut.mutateAsync({ match_id: cand.match_id })
        } else {
          await saveMatchesMut.mutateAsync({
            productId: row.product_id,
            body: {
              items: [toSaveItem(cand)],
              selected_image_index: row.selected_image_index || 0,
            },
          })
        }
        pushToast(
          'success',
          `Đã ghép sản phẩm cho ${row.video_count || 0} video.`
        )
        setCompareState(null)
      } catch (err) {
        pushToast('error', err instanceof Error ? err.message : String(err))
      }
    },
    [confirmMut, saveMatchesMut, pushToast]
  )

  const handleRejectRow = useCallback(
    async (row: MatchingTableRow) => {
      const matchIds = (row.matches ?? []).map((m) => m.match_id).filter((id): id is string => Boolean(id))
      if (matchIds.length === 0) {
        pushToast('info', 'Chưa có gợi ý nào trên sản phẩm này để bỏ qua.')
        return
      }
      try {
        await rejectMut.mutateAsync({ match_ids: matchIds })
        pushToast('info', `Đã bỏ qua ghép sản phẩm cho "${row.title}".`)
        setCompareState(null)
      } catch (err) {
        pushToast('error', err instanceof Error ? err.message : String(err))
      }
    },
    [rejectMut, pushToast]
  )

  const handleConfirmSingleById = async (matchId: string) => {
    try {
      await confirmMut.mutateAsync({ match_id: matchId })
      pushToast('success', 'Đã ghép sản phẩm Shopee.')
      setCompareState(null)
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : String(err))
    }
  }

  const handleRejectSingleById = async (matchId: string) => {
    try {
      await rejectMut.mutateAsync({ match_ids: [matchId] })
      pushToast('info', 'Đã bỏ qua sản phẩm này.')
      setCompareState(null)
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : String(err))
    }
  }

  const handleRemoveSavedChip = async (row: MatchingTableRow, target: MatchedShopeeItem) => {
    const confirmed = (row.matches ?? []).filter((m) => m.status === 'CONFIRMED')
    const remaining = confirmed.filter((m) => candidateKey(m) !== candidateKey(target))
    try {
      if (remaining.length === 0 && target.match_id) {
        await rejectMut.mutateAsync({ match_ids: [target.match_id] })
        pushToast('info', 'Đã gỡ sản phẩm cuối cùng.')
        return
      }
      await saveMatchesMut.mutateAsync({
        productId: row.product_id,
        body: {
          items: remaining.slice(0, MAX_SELECTED_SHOPEE).map(toSaveItem),
          selected_image_index: row.selected_image_index || 0,
        },
      })
      pushToast(
        'success',
        `Đã gỡ 1 sản phẩm — còn ${remaining.length}/${MAX_SELECTED_SHOPEE} sản phẩm Shopee.`
      )
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : String(err))
    }
  }

  const handleRefreshRowMedia = async (productId: string) => {
    try {
      const res = await refreshMediaMut.mutateAsync(productId)
      pushToast(
        'success',
        `Đã làm mới ${(res?.images ?? []).length} ảnh sản phẩm từ video gốc.`
      )
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : String(err))
    }
  }

  const toggleSelect = (pid: string, checked: boolean) => {
    setSelectedIds((prev) =>
      checked ? Array.from(new Set([...prev, pid])) : prev.filter((x) => x !== pid)
    )
  }

  // Keyboard Triage: ↑ / ↓ select row, A confirm, X reject, Enter open Search Modal
  useEffect(() => {
    if (searchModalRow || compareState || rows.length === 0) return
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null
      const tag = target?.tagName?.toUpperCase() || ''
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target?.isContentEditable) {
        return
      }
      if (e.ctrlKey || e.metaKey || e.altKey) return

      const currentIdx = Math.max(
        0,
        rows.findIndex((r) => r.product_id === focusedProductId)
      )
      const currentRow = rows[currentIdx]

      if (e.key === 'ArrowDown') {
        e.preventDefault()
        const next = rows[(currentIdx + 1) % rows.length]
        setFocusedProductId(next.product_id)
      } else if (e.key === 'ArrowUp') {
        e.preventDefault()
        const prev = rows[(currentIdx - 1 + rows.length) % rows.length]
        setFocusedProductId(prev.product_id)
      } else if (e.key === 'Enter' && currentRow) {
        e.preventDefault()
        setSearchModalRow(currentRow)
      } else if (e.key.toLowerCase() === 'a' && currentRow) {
        e.preventDefault()
        const previewKey = activeReviewPreview[currentRow.product_id]
        const cand =
          (currentRow.matches ?? []).find((m) => candidateKey(m) === previewKey) ||
          (currentRow.matches ?? []).find((m) => m.status !== 'CONFIRMED' && m.status !== 'REJECTED') ||
          currentRow.matches?.[0]
        void handleConfirmMatchItem(currentRow, cand)
      } else if (e.key.toLowerCase() === 'x' && currentRow) {
        e.preventDefault()
        void handleRejectRow(currentRow)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [
    rows,
    focusedProductId,
    searchModalRow,
    compareState,
    activeReviewPreview,
    handleConfirmMatchItem,
    handleRejectRow,
  ])

  const busy =
    confirmMut.isPending ||
    rejectMut.isPending ||
    saveMatchesMut.isPending ||
    bulkConfirmMut.isPending ||
    refreshCommMut.isPending

  return (
    <div className="flex flex-col gap-5 pb-10">
      <PageHeader
        title="Ghép sản phẩm"
        count={total}
        subtitle="Tìm và chọn tối đa 5 sản phẩm Shopee cho mỗi sản phẩm TikTok."
        actions={
          <>
            <Button
              variant="secondary"
              loading={refreshCommMut.isPending}
              onClick={() => void handleRefreshCommissions()}
            >
              <Percent className="h-3.5 w-3.5" /> Làm mới hoa hồng
            </Button>
            <Button
              variant="primary"
              loading={bulkAutoMut.isPending || bulkRunning}
              onClick={() => void handleBulkAuto()}
            >
              {bulkRunning ? (
                <LoaderCircle className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Sparkles className="h-3.5 w-3.5" />
              )}
              Tự động tìm
            </Button>
          </>
        }
      />

      {bulkRunning && bulkStatusQuery.data && (
        <div className="flex items-center justify-between rounded-xl border border-blue-200 bg-blue-50/75 px-4 py-2.5 text-[13px] text-blue-900">
          <div className="flex items-center gap-2">
            <LoaderCircle className="h-4 w-4 animate-spin text-blue-600" />
            <span>
              Đang tự động tìm sản phẩm Shopee: <strong>{bulkStatusQuery.data.processed}</strong>/
              {bulkStatusQuery.data.total} (Tự ghép {bulkStatusQuery.data.auto_confirmed} · Chờ duyệt{' '}
              {bulkStatusQuery.data.review_needed})
            </span>
          </div>
          <Button size="sm" variant="ghost" onClick={() => setBulkPolling(false)}>
            Ẩn tiến độ
          </Button>
        </div>
      )}

      <SectionPanel
        selectionBar={
          selectedIds.length > 0 ? (
            <SelectionToolbar
              count={selectedIds.length}
              label="sản phẩm"
              onClear={() => setSelectedIds([])}
            >
              <Button
                size="sm"
                variant="primary"
                loading={bulkConfirmMut.isPending}
                onClick={() => void handleBulkConfirm()}
              >
                <Check className="h-3.5 w-3.5" /> Duyệt đã chọn
              </Button>
              <Button
                size="sm"
                variant="secondary"
                loading={bulkAutoMut.isPending}
                onClick={() => void handleBulkAuto()}
              >
                <Sparkles className="h-3.5 w-3.5" /> Tự động tìm đã chọn
              </Button>
              <Button
                size="sm"
                variant="secondary"
                loading={refreshCommMut.isPending}
                onClick={() => void handleRefreshCommissions()}
              >
                <Percent className="h-3.5 w-3.5" /> Làm mới hoa hồng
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
                onChange={(e) => {
                  setSearch(e.target.value)
                  setPage(1)
                }}
                placeholder="Tìm sản phẩm TikTok, Shopee..."
                className="pl-9"
              />
            </div>

            <Select
              aria-label="Lọc trạng thái ghép"
              value={filter}
              onChange={(e) => {
                setFilter(e.target.value as MatchFilter)
                setPage(1)
              }}
              className="w-40 shrink-0"
            >
              <option value="ALL">Tất cả ({total})</option>
              <option value="REVIEW">Chờ duyệt</option>
              <option value="UNMATCHED">Chưa ghép</option>
              <option value="CONFIRMED">Đã ghép</option>
            </Select>

            <Select
              aria-label="Sắp xếp sản phẩm"
              value={sortOrder}
              onChange={(e) => {
                setSortOrder(e.target.value as SortOrder)
                setPage(1)
              }}
              className="w-44 shrink-0"
            >
              <option value="default">Sắp xếp: Mặc định</option>
              <option value="videos_desc">Nhiều video nhất</option>
              <option value="title_asc">Tên sản phẩm A → Z</option>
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
            itemLabel="sản phẩm"
            onPageChange={setPage}
          />
        }
      >
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line-subtle bg-surface-subtle/35 px-5 py-2 text-[12px] text-ink-muted">
          <span>
            Bấm vào dòng để tìm sản phẩm Shopee (tối đa {MAX_SELECTED_SHOPEE} sản phẩm).
          </span>
          <div className="hidden items-center gap-1.5 font-mono text-[11.5px] text-ink-secondary md:flex">
            <span>Phím tắt:</span>
            <kbd className="rounded border border-line bg-surface px-1.5 py-0.5 text-[11px]">↑↓</kbd>
            <span>Chọn</span>
            <span>·</span>
            <kbd className="rounded border border-line bg-surface px-1.5 py-0.5 text-[11px]">A</kbd>
            <span>Duyệt</span>
            <span>·</span>
            <kbd className="rounded border border-line bg-surface px-1.5 py-0.5 text-[11px]">X</kbd>
            <span>Bỏ qua</span>
            <span>·</span>
            <kbd className="rounded border border-line bg-surface px-1.5 py-0.5 text-[11px]">Enter</kbd>
            <span>Tìm</span>
          </div>
        </div>

        {tableQuery.isLoading ? (
          <div className="flex flex-col gap-3 p-5">
            {[1, 2, 3].map((i) => (
              <div key={i} className="h-36 rounded-xl svs-skeleton" />
            ))}
          </div>
        ) : rows.length === 0 ? (
          <EmptyState
            icon={<ShoppingBag className="h-5 w-5" />}
            title="Không có sản phẩm nào trong bộ lọc này"
            detail="Thử chuyển sang Tất cả hoặc quét thêm video có giỏ hàng TikTok Shop."
          />
        ) : (
          <div className="divide-y divide-line">
            {rows.map((row) => {
              const st = resolveRowStatusMeta(row)
              const cleanImages = resolveCleanRowImages(row)
              const primarySourceImg =
                cleanImages[row.selected_image_index || 0] || cleanImages[0] || ''

              const matches = Array.isArray(row.matches) ? row.matches : []
              const savedCandidates = matches
                .filter((m) => m.status === 'CONFIRMED')
                .slice(0, MAX_SELECTED_SHOPEE)
              const reviewCandidates = matches.filter((m) => m.status !== 'REJECTED')

              const activeSavedKey = activeSavedPreview[row.product_id]
              const activeReviewKey = activeReviewPreview[row.product_id]

              const displayMatch: MatchedShopeeItem | null =
                savedCandidates.length > 0
                  ? savedCandidates.find((c) => candidateKey(c) === activeSavedKey) ||
                    savedCandidates[0]
                  : reviewCandidates.find((c) => candidateKey(c) === activeReviewKey) ||
                    reviewCandidates[0] ||
                    null

              const confPct = displayMatch
                ? Math.round(
                    displayMatch.confidence <= 1
                      ? displayMatch.confidence * 100
                      : displayMatch.confidence
                  )
                : 0
              const estCommVnd = displayMatch
                ? Math.round((displayMatch.price_vnd * displayMatch.comm_rate) / 100)
                : 0
              const maxSavedComm =
                savedCandidates.length > 0
                  ? Math.max(...savedCandidates.map((c) => c.comm_rate || 0))
                  : 0
              const isSelected = selectedIds.includes(row.product_id)
              const isFocused = focusedProductId === row.product_id

              return (
                <div
                  key={row.product_id}
                  data-testid={`matching-row-${row.product_id}`}
                  onClick={() => {
                    setFocusedProductId(row.product_id)
                    setSearchModalRow(row)
                  }}
                  className={cn(
                    'grid cursor-pointer grid-cols-1 gap-5 px-5 py-4 transition-colors hover:bg-surface-subtle/60 lg:grid-cols-[minmax(300px,1fr)_minmax(420px,1.45fr)_152px]',
                    isSelected && 'bg-brand-soft/30',
                    isFocused && 'bg-brand-soft/45 ring-1 ring-inset ring-brand/45'
                  )}
                >
                  {/* LEFT: TikTok Source Product */}
                  <div className="flex items-start gap-3">
                    <div className="pt-1" onClick={(e) => e.stopPropagation()}>
                      <Checkbox
                        checked={isSelected}
                        onChange={(val) => toggleSelect(row.product_id, val)}
                        ariaLabel={`Chọn ${row.title || row.product_id}`}
                      />
                    </div>
                    <div className="relative h-20 w-20 shrink-0 overflow-hidden rounded-lg border border-line bg-surface-subtle">
                      <MediaThumb src={primarySourceImg} alt={row.title} className="h-full w-full" />
                      <span className="absolute bottom-1 right-1 rounded bg-black/70 px-1 py-0.5 font-mono text-[10px] font-semibold text-white">
                        {Math.max(1, cleanImages.length)} ảnh
                      </span>
                    </div>
                    <div className="min-w-0 flex-1" title={`ID: ${row.product_id}`}>
                      <div className="flex flex-wrap items-center gap-1.5 text-[11.5px]">
                        <span className="font-semibold text-brand">{row.video_count} video</span>
                        <span className="text-ink-faint">·</span>
                        <button
                          type="button"
                          title="Làm mới ảnh sản phẩm từ video gốc"
                          onClick={(e) => {
                            e.stopPropagation()
                            void handleRefreshRowMedia(row.product_id)
                          }}
                          className="inline-flex items-center gap-1 font-medium text-ink-muted transition-colors hover:text-brand"
                        >
                          <RefreshCw
                            className={cn('h-3 w-3', refreshMediaMut.isPending && 'animate-spin')}
                          />
                          Làm mới ảnh
                        </button>
                      </div>
                      <div className="mt-0.5 line-clamp-2 text-[13.5px] font-semibold text-ink">
                        {row.title || row.product_id}
                      </div>
                      {row.category_path && (
                        <div className="mt-1 truncate text-[11.5px] text-ink-faint">
                          {row.category_path}
                        </div>
                      )}
                    </div>
                  </div>

                  {/* MIDDLE: Shopee Candidate Spotlight + Multi-Product Tray (up to 5) */}
                  <div className="flex flex-col justify-between gap-2.5 lg:border-l lg:border-line-subtle lg:pl-5">
                    {displayMatch ? (
                      <>
                        <div className="flex items-start gap-3">
                          <div className="group relative h-20 w-20 shrink-0 overflow-hidden rounded-lg border border-line bg-surface-subtle">
                            <MediaThumb
                              src={displayMatch.image_url}
                              alt={displayMatch.title}
                              className="h-full w-full"
                            />
                            <button
                              type="button"
                              title="Soi & so sánh ảnh 2 bên TikTok và Shopee"
                              onClick={(e) => {
                                e.stopPropagation()
                                setCompareState({
                                  row,
                                  candidate: displayMatch,
                                  candidates: matches,
                                })
                              }}
                              className="absolute bottom-1 right-1 flex h-6 w-6 items-center justify-center rounded-full bg-black/70 text-white shadow transition-colors hover:bg-black/90"
                            >
                              <ZoomIn className="h-3.5 w-3.5" />
                            </button>
                          </div>
                          <div className="min-w-0 flex-1">
                            <div className="flex flex-wrap items-center gap-2 text-[11.5px]">
                              <span className="font-semibold text-brand">
                                {displayMatch.is_mall
                                  ? 'Shopee Mall'
                                  : displayMatch.shop_name || 'Shopee Affiliate'}
                              </span>
                              <span className="text-ink-faint">·</span>
                              <span className="font-mono text-ink-muted">Khớp {confPct}%</span>
                              <span className="text-ink-faint">·</span>
                              <span className="inline-flex items-center gap-0.5 font-mono text-ink-secondary">
                                <Star className="h-3 w-3 fill-amber-400 text-amber-400" />
                                {(displayMatch.rating_star || 0).toFixed(1)}
                              </span>
                              {savedCandidates.length > 0 && (
                                <>
                                  <span className="text-ink-faint">·</span>
                                  <span className="font-mono font-semibold text-emerald-700">
                                    Đã chọn {savedCandidates.length}/{MAX_SELECTED_SHOPEE} SP
                                  </span>
                                </>
                              )}
                            </div>
                            <div className="mt-0.5 line-clamp-2 text-[13.5px] font-semibold text-ink">
                              {displayMatch.title}
                            </div>

                            <div className="mt-2 flex flex-wrap items-baseline gap-x-4 gap-y-1 font-mono tabular-nums">
                              <span className="text-[14.5px] font-bold text-ink">
                                {fmtVndFull(displayMatch.price_vnd)}
                              </span>
                              <span
                                className={cn(
                                  'text-[13px] font-semibold',
                                  displayMatch.comm_rate > 0 ? 'text-emerald-700' : 'text-ink-muted'
                                )}
                              >
                                Hoa hồng {displayMatch.comm_rate.toFixed(1)}%
                                {estCommVnd > 0 ? ` (+${fmtVndFull(estCommVnd)}/đơn)` : ''}
                              </span>
                              <span className="text-[12px] text-ink-muted">
                                Đã bán {fmtCompact(displayMatch.sold_count)}
                              </span>
                            </div>
                          </div>
                        </div>

                        {/* Multi-Product Strip (when 2–5 Shopee products are attached, 1:1 V2) */}
                        {savedCandidates.length > 1 ? (
                          <div
                            className="flex flex-col gap-1.5 border-t border-line-subtle pt-2"
                            onClick={(e) => e.stopPropagation()}
                          >
                            <div className="flex items-center justify-between text-[11.5px] text-ink-muted">
                              <span>
                                Đã chọn {savedCandidates.length}/{MAX_SELECTED_SHOPEE} SP (bấm để xem)
                              </span>
                              <span className="font-mono font-medium text-emerald-700 tabular-nums">
                                HH cao nhất {maxSavedComm.toFixed(1)}%
                              </span>
                            </div>
                            <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-3 xl:grid-cols-5">
                              {savedCandidates.map((cand, idx) => {
                                const key = candidateKey(cand)
                                const isActive = key === candidateKey(displayMatch)
                                return (
                                  <div
                                    key={key}
                                    onClick={() =>
                                      setActiveSavedPreview((prev) => ({
                                        ...prev,
                                        [row.product_id]: key,
                                      }))
                                    }
                                    title={cand.title}
                                    className={cn(
                                      'group/chip relative flex cursor-pointer items-center gap-1.5 rounded-lg border p-1 pr-5 transition-colors',
                                      isActive
                                        ? 'border-brand bg-brand-soft/60'
                                        : 'border-line bg-surface hover:border-line-strong hover:bg-surface-subtle'
                                    )}
                                  >
                                    <div className="relative h-7 w-7 shrink-0 overflow-hidden rounded border border-line">
                                      <MediaThumb
                                        src={cand.image_url}
                                        alt={cand.title}
                                        className="h-full w-full"
                                      />
                                      <span className="absolute left-0 top-0 rounded-br bg-black/70 px-1 font-mono text-[8.5px] font-bold text-white">
                                        {idx + 1}
                                      </span>
                                    </div>
                                    <div className="min-w-0 flex-1 font-mono leading-tight tabular-nums">
                                      <div className="truncate text-[11px] font-semibold text-ink">
                                        {fmtVndFull(cand.price_vnd)}
                                      </div>
                                      <div
                                        className={cn(
                                          'truncate text-[10px] font-medium',
                                          cand.comm_rate > 0 ? 'text-emerald-700' : 'text-ink-faint'
                                        )}
                                      >
                                        HH {cand.comm_rate.toFixed(1)}%
                                      </div>
                                    </div>
                                    <button
                                      type="button"
                                      aria-label={`Gỡ ${cand.title}`}
                                      title="Gỡ sản phẩm này"
                                      onClick={(e) => {
                                        e.stopPropagation()
                                        void handleRemoveSavedChip(row, cand)
                                      }}
                                      className="absolute right-1 top-1 flex h-4 w-4 items-center justify-center rounded text-ink-faint transition-colors hover:bg-red-50 hover:text-red-600"
                                    >
                                      <X className="h-3 w-3" />
                                    </button>
                                  </div>
                                )
                              })}
                            </div>
                          </div>
                        ) : (
                          reviewCandidates.length > 1 && (
                            <div
                              className="flex flex-wrap items-center gap-2 pt-1 text-[12px]"
                              onClick={(e) => e.stopPropagation()}
                            >
                              <span className="text-ink-muted">Gợi ý khác:</span>
                              {reviewCandidates.slice(0, 4).map((cand, idx) => {
                                const key = candidateKey(cand)
                                const active = key === candidateKey(displayMatch)
                                return (
                                  <button
                                    key={key}
                                    type="button"
                                    onClick={() =>
                                      setActiveReviewPreview((prev) => ({
                                        ...prev,
                                        [row.product_id]: key,
                                      }))
                                    }
                                    className={cn(
                                      'rounded-md border px-2 py-0.5 font-mono text-[11.5px] transition-colors',
                                      active
                                        ? 'border-brand bg-brand-soft font-semibold text-brand'
                                        : 'border-line bg-surface text-ink-secondary hover:bg-surface-subtle'
                                    )}
                                  >
                                    #{idx + 1} · {fmtVndFull(cand.price_vnd)} · HH{' '}
                                    {cand.comm_rate.toFixed(1)}%
                                  </button>
                                )
                              })}
                            </div>
                          )
                        )}
                      </>
                    ) : (
                      <div className="flex h-full flex-col items-start justify-center gap-1 rounded-lg border border-dashed border-line-strong bg-surface-subtle/50 px-4 py-3.5">
                        <div className="text-[13px] font-medium text-ink-secondary">
                          Chưa ghép sản phẩm Shopee
                        </div>
                        <p className="text-[12px] text-ink-muted">
                          Bấm vào đây để tìm và chọn sản phẩm (tối đa {MAX_SELECTED_SHOPEE} sản phẩm).
                        </p>
                      </div>
                    )}
                  </div>

                  {/* RIGHT: Decision Column */}
                  <div
                    className="flex flex-row items-center justify-between gap-2 lg:flex-col lg:items-end lg:justify-center"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <StatusText tone={st.tone}>{st.label}</StatusText>
                    <div className="flex flex-wrap items-center justify-end gap-1.5 lg:mt-2 lg:w-full lg:flex-col lg:items-stretch">
                      <Button
                        size="sm"
                        variant={st.kind === 'CONFIRMED' ? 'secondary' : 'primary'}
                        loading={busy}
                        disabled={!displayMatch || st.kind === 'CONFIRMED'}
                        onClick={() => void handleConfirmMatchItem(row, displayMatch)}
                      >
                        <Check className="h-3.5 w-3.5" />
                        {st.kind === 'CONFIRMED' ? 'Đã ghép' : 'Duyệt (A)'}
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={st.kind === 'REJECTED' || matches.length === 0}
                        onClick={() => void handleRejectRow(row)}
                      >
                        <X className="h-3.5 w-3.5" />
                        {st.kind === 'REJECTED' ? 'Đã bỏ qua' : 'Bỏ qua (X)'}
                      </Button>
                    </div>
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </SectionPanel>

      <MatchingSearchModal
        row={searchModalRow}
        defaultMode={defaultSearchMode}
        defaultLimit={defaultSearchLimit}
        onClose={() => setSearchModalRow(null)}
        onRejectRow={handleRejectRow}
        onOpenCompare={(st) => setCompareState(st)}
      />

      <MatchingCompareModal
        state={compareState}
        onClose={() => setCompareState(null)}
        onConfirm={handleConfirmSingleById}
        onReject={handleRejectSingleById}
        confirmLoading={confirmMut.isPending}
        rejectLoading={rejectMut.isPending}
      />
    </div>
  )
}
