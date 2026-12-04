import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Check, LoaderCircle, Percent, RotateCcw, Search, ShoppingBag, Sparkles } from 'lucide-react'
import { AUTH_ME_QUERY_KEY } from '@/api/queries/auth'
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
} from '@/api/queries/matching'
import { useSettingsValues } from '@/api/queries/system'
import { useShellUI } from '@/apps/customer/shell/ShellUIProvider'
import { readLocationQuery } from '@/shared/router'
import { Button, EmptyState, Input, PageHeader, Pagination, SectionPanel, Select, SelectionToolbar } from '@/shared/ui'
import { MatchingCompareModal } from './CompareModal'
import { MatchRowCard, MatchingListHeader } from './MatchRowCard'
import { MatchingSearchModal, type ModalSearchMode } from './SearchModal'
import {
  MAX_SELECTED_SHOPEE,
  candidateKey,
  toSaveItem,
  type CompareModalState,
} from './useMatchHelpers'

type MatchFilter = 'ALL' | 'REVIEW' | 'UNMATCHED' | 'CONFIRMED' | 'REJECTED'
type SortOrder = 'default' | 'videos_desc' | 'title_asc'
const PAGE_SIZE = 20

export default function MatchingPage() {
  const { pushToast } = useShellUI()
  const qc = useQueryClient()
  const initialQuery = useMemo(
    () => readLocationQuery(window.location.search, window.location.hash),
    []
  )

  const [page, setPage] = useState(1)
  const [filter, setFilter] = useState<MatchFilter>(() =>
    initialQuery.status === 'REVIEW' ||
    initialQuery.status === 'UNMATCHED' ||
    initialQuery.status === 'CONFIRMED' ||
    initialQuery.status === 'REJECTED'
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
  const [lastRejected, setLastRejected] = useState<{
    title: string
    tiktokProductId?: string
    matchIds: string[]
  } | null>(null)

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
      .filter((m) => m.match_id && m.status === 'REVIEW')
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
        pushToast('success', `Đã ghép sản phẩm cho ${row.video_count || 0} video.`)
        setCompareState(null)
      } catch (err) {
        pushToast('error', err instanceof Error ? err.message : String(err))
      }
    },
    [confirmMut, saveMatchesMut, pushToast]
  )

  const handleRejectRow = useCallback(
    async (row: MatchingTableRow) => {
      const activeIds = (row.matches ?? [])
        .filter((m) => m.status !== 'REJECTED')
        .map((m) => m.match_id)
        .filter((id): id is string => Boolean(id))
      if (row.auto_match_status === 'REJECTED' || activeIds.length === 0) {
        pushToast('info', 'Chưa có gợi ý chờ duyệt nào trên sản phẩm này để bỏ qua.')
        return
      }
      try {
        const res = await rejectMut.mutateAsync({ tiktok_product_id: row.id, match_ids: activeIds })
        if (Number(res?.updated ?? 0) > 0) {
          setLastRejected({ title: row.title || row.product_id, tiktokProductId: row.id, matchIds: activeIds })
          pushToast('info', `Đã bỏ qua ghép sản phẩm cho "${row.title}".`)
        } else {
          pushToast('info', 'Không có gợi ý nào cần bỏ qua trên sản phẩm này.')
        }
        setCompareState(null)
      } catch (err) {
        pushToast('error', err instanceof Error ? err.message : String(err))
      }
    },
    [rejectMut, pushToast]
  )

  const handleRestoreMatches = useCallback(
    async (opts: { tiktokProductId?: string; matchIds?: string[]; title?: string }) => {
      if (!opts.tiktokProductId && !(opts.matchIds && opts.matchIds.length > 0)) return
      try {
        await rejectMut.mutateAsync({
          tiktok_product_id: opts.tiktokProductId,
          match_ids: opts.matchIds,
          restore: true,
        })
        setLastRejected(null)
        pushToast('success', opts.title ? `Đã khôi phục "${opts.title}".` : 'Đã khôi phục sản phẩm vừa bỏ qua.')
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
      pushToast('success', `Đã làm mới ${(res?.images ?? []).length} ảnh sản phẩm từ video gốc.`)
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : String(err))
    }
  }

  const toggleSelect = (pid: string, checked: boolean) => {
    setSelectedIds((prev) =>
      checked ? Array.from(new Set([...prev, pid])) : prev.filter((x) => x !== pid)
    )
  }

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
        const reviewOnly = (currentRow.matches ?? []).filter((m) => m.status === 'REVIEW')
        const previewKey = activeReviewPreview[currentRow.product_id]
        const cand = reviewOnly.find((m) => candidateKey(m) === previewKey) || reviewOnly[0]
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
              <option value="REJECTED">Đã bỏ qua</option>
            </Select>

            <Select
              aria-label="Sắp xếp sản phẩm"
              value={sortOrder}
              onChange={(e) => {
                setSortOrder(e.target.value as SortOrder)
                setPage(1)
              }}
              className="w-48 shrink-0"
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
        <MatchingListHeader
          lastRejected={lastRejected}
          restoring={rejectMut.isPending}
          showShortcuts={rows.length > 0}
          onRestore={() =>
            lastRejected &&
            void handleRestoreMatches({
              tiktokProductId: lastRejected.tiktokProductId,
              matchIds: lastRejected.matchIds,
              title: lastRejected.title,
            })
          }
          onDismissUndo={() => setLastRejected(null)}
        />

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
            {rows.map((row) => (
              <MatchRowCard
                key={row.product_id}
                row={row}
                isSelected={selectedIds.includes(row.product_id)}
                isFocused={focusedProductId === row.product_id}
                activeSavedKey={activeSavedPreview[row.product_id]}
                activeReviewKey={activeReviewPreview[row.product_id]}
                busy={busy}
                refreshMediaPending={refreshMediaMut.isPending}
                onRowClick={() => {
                  setFocusedProductId(row.product_id)
                  setSearchModalRow(row)
                }}
                onToggleSelect={(val) => toggleSelect(row.product_id, val)}
                onRefreshRowMedia={() => void handleRefreshRowMedia(row.product_id)}
                onOpenCompare={setCompareState}
                onSelectSavedPreview={(key) =>
                  setActiveSavedPreview((prev) => ({ ...prev, [row.product_id]: key }))
                }
                onSelectReviewPreview={(key) =>
                  setActiveReviewPreview((prev) => ({ ...prev, [row.product_id]: key }))
                }
                onRemoveSavedChip={(cand) => void handleRemoveSavedChip(row, cand)}
                onConfirm={(cand) => void handleConfirmMatchItem(row, cand)}
                onReject={() => void handleRejectRow(row)}
                onRestore={() =>
                  void handleRestoreMatches({ tiktokProductId: row.id, title: row.title || row.product_id })
                }
              />
            ))}
          </div>
        )}
      </SectionPanel>

      <MatchingSearchModal
        row={searchModalRow}
        defaultMode={defaultSearchMode}
        defaultLimit={defaultSearchLimit}
        onClose={() => setSearchModalRow(null)}
        onRejectRow={handleRejectRow}
        onOpenCompare={setCompareState}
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
