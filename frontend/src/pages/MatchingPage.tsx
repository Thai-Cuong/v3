import React, { useEffect, useMemo, useState } from 'react'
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
  X,
  ZoomIn,
} from 'lucide-react'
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
  type MatchedShopeeItem,
  type MatchingTableRow,
} from '@/api/queries/matching'
import {
  Button,
  DataTable,
  Input,
  MediaThumb,
  PageHeader,
  Pagination,
  SectionPanel,
  SegmentedControl,
  Select,
  SelectionToolbar,
  StatusText,
  type ColumnSpec,
} from '@/components/ui'
import { useStudio } from '@/shared/context'
import { fmtVndFull } from '@/shared/format'
import { readLocationQuery } from '@/shared/router'
import {
  MatchingCompareModal,
  MAX_SELECTED_SHOPEE,
  type CompareModalState,
} from './matching/MatchingCompareModal'
import { MatchingSearchModal } from './matching/MatchingSearchModal'

type MatchFilter = 'ALL' | 'REVIEW' | 'UNMATCHED' | 'CONFIRMED'
type SortOrder = 'updated_desc' | 'title_asc'
const PAGE_SIZE = 20

function resolveRowStatus(row: MatchingTableRow): {
  label: string
  tone: 'success' | 'warning' | 'danger' | 'neutral'
} {
  if ((row.confirmed_count || 0) > 0 || row.auto_match_status === 'CONFIRMED') {
    return { label: `Đã ghép (${row.confirmed_count || 1})`, tone: 'success' }
  }
  if (row.auto_match_status === 'REVIEW' || (row.matches && row.matches.length > 0)) {
    return { label: 'Chờ duyệt', tone: 'warning' }
  }
  if (row.auto_match_status === 'REJECTED') {
    return { label: 'Đã loại', tone: 'danger' }
  }
  return { label: 'Chưa ghép', tone: 'neutral' }
}

export default function MatchingPage() {
  const { pushToast } = useStudio()
  const qc = useQueryClient()
  const initialQuery = useMemo(
    () => readLocationQuery(window.location.search, window.location.hash),
    []
  )

  const [page, setPage] = useState(1)
  const [filter, setFilter] = useState<MatchFilter>('ALL')
  const [sortOrder, setSortOrder] = useState<SortOrder>('updated_desc')
  const [search, setSearch] = useState(initialQuery.q || '')
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [bulkPolling, setBulkPolling] = useState(false)

  const [searchModalRow, setSearchModalRow] = useState<MatchingTableRow | null>(null)
  const [compareState, setCompareState] = useState<CompareModalState | null>(null)
  const [focusedRowIdx, setFocusedRowIdx] = useState(0)

  const tableQuery = useMatchingTable({
    page,
    page_size: PAGE_SIZE,
    status: filter,
    sort: sortOrder === 'updated_desc' ? '' : sortOrder,
    search,
  })
  const bulkStatusQuery = useMatchingBulkStatus(bulkPolling, bulkPolling ? 2500 : false)

  // Stop polling & refresh matching/quota queries once bulk-auto finishes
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

  const rows = tableQuery.data?.items ?? []
  const total = tableQuery.data?.total ?? 0
  const totalPages = Math.max(1, tableQuery.data?.total_pages ?? 1)
  const bulkRunning = Boolean(bulkStatusQuery.data?.running)

  const hasActiveFilters = filter !== 'ALL' || sortOrder !== 'updated_desc' || search.trim() !== ''

  const resetFilters = () => {
    setFilter('ALL')
    setSortOrder('updated_desc')
    setSearch('')
    setPage(1)
  }

  const handleBulkAuto = async () => {
    try {
      const targetIds = selectedIds.length > 0 ? selectedIds : rows.map((r) => r.product_id)
      const res = await bulkAutoMut.mutateAsync({
        mode: 'hybrid',
        product_ids: targetIds,
      })
      if (res.running) {
        setBulkPolling(true)
      }
      pushToast(
        'success',
        `Tự động ghép: đã xử lý ${res.processed}/${res.total} (tự duyệt ${res.auto_confirmed}, chờ duyệt ${res.review_needed}).`
      )
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : String(err))
    }
  }

  const handleBulkConfirm = async () => {
    const targetRows = selectedIds.length > 0 ? rows.filter((r) => selectedIds.includes(r.product_id)) : rows
    const matchIds = targetRows
      .flatMap((r) => r.matches ?? [])
      .filter((m) => m.match_id && m.status !== 'CONFIRMED')
      .map((m) => m.match_id!)
    if (matchIds.length === 0) {
      pushToast('warning', 'Không có ứng viên chờ duyệt nào trong danh sách đã chọn.')
      return
    }
    try {
      await bulkConfirmMut.mutateAsync({ match_ids: matchIds })
      pushToast('success', `Đã duyệt hàng loạt ${matchIds.length} liên kết sản phẩm.`)
      setSelectedIds([])
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : String(err))
    }
  }

  const handleRefreshCommissions = async () => {
    const targetRows = selectedIds.length > 0 ? rows.filter((r) => selectedIds.includes(r.product_id)) : rows
    const items = targetRows
      .flatMap((r) => r.matches ?? [])
      .filter((m) => m.item_id && m.shop_id)
      .map((m) => ({ item_id: String(m.item_id), shop_id: String(m.shop_id) }))
    if (items.length === 0) {
      pushToast('warning', 'Chưa có sản phẩm Shopee nào để cập nhật hoa hồng.')
      return
    }
    try {
      const res = await refreshCommMut.mutateAsync({ items })
      pushToast('success', `Đã cập nhật hoa hồng cho ${res.updated_count} sản phẩm Shopee.`)
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : String(err))
    }
  }

  const handleConfirmSingle = async (matchId: string) => {
    try {
      await confirmMut.mutateAsync({ match_id: matchId })
      pushToast('success', 'Đã xác nhận ghép sản phẩm.')
      setCompareState(null)
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : String(err))
    }
  }

  const handleRejectSingle = async (matchId: string) => {
    try {
      await rejectMut.mutateAsync({ match_ids: [matchId] })
      pushToast('info', 'Đã loại bỏ ứng viên Shopee.')
      setCompareState(null)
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

  // Keyboard quick-review bar (↑ / ↓ select row, A confirm, X reject, Enter open search modal)
  useEffect(() => {
    if (rows.length === 0) return
    setFocusedRowIdx((idx) => Math.min(idx, rows.length - 1))
  }, [rows.length])

  useEffect(() => {
    if (searchModalRow || compareState || rows.length === 0) return
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null
      if (
        target &&
        (target.tagName === 'INPUT' ||
          target.tagName === 'TEXTAREA' ||
          target.tagName === 'SELECT' ||
          target.isContentEditable)
      ) {
        return
      }
      if (e.key === 'ArrowDown') {
        e.preventDefault()
        setFocusedRowIdx((i) => Math.min(rows.length - 1, i + 1))
      } else if (e.key === 'ArrowUp') {
        e.preventDefault()
        setFocusedRowIdx((i) => Math.max(0, i - 1))
      } else if (e.key === 'Enter') {
        const current = rows[focusedRowIdx]
        if (current) {
          e.preventDefault()
          setSearchModalRow(current)
        }
      } else if (e.key.toLowerCase() === 'a') {
        const current = rows[focusedRowIdx]
        const pending = (current?.matches ?? []).find((m) => m.match_id && m.status !== 'CONFIRMED')
        if (pending?.match_id) {
          e.preventDefault()
          void handleConfirmSingle(pending.match_id)
        }
      } else if (e.key.toLowerCase() === 'x') {
        const current = rows[focusedRowIdx]
        const pending = (current?.matches ?? []).find((m) => m.match_id && m.status !== 'CONFIRMED')
        if (pending?.match_id) {
          e.preventDefault()
          void handleRejectSingle(pending.match_id)
        }
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [rows, focusedRowIdx, searchModalRow, compareState])

  const columns: ColumnSpec<MatchingTableRow>[] = [
    {
      id: 'tiktok_product',
      header: 'Sản phẩm TikTok',
      width: '32%',
      cell: (r) => (
        <div className="flex min-w-0 items-center gap-3">
          <MediaThumb
            src={r.images?.[r.selected_image_index] || r.cover_url}
            alt={r.title}
            className="h-12 w-12 shrink-0 rounded-lg border border-line"
          />
          <div className="min-w-0">
            <div className="line-clamp-2 text-[13px] font-semibold leading-snug text-ink">
              {r.title || r.product_id}
            </div>
            <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[11.5px] text-ink-muted">
              <span className="font-mono">ID: {String(r.product_id)}</span>
              <span>· {r.video_count} video</span>
            </div>
          </div>
        </div>
      ),
    },
    {
      id: 'status',
      header: 'Trạng thái',
      width: '14%',
      cell: (r) => {
        const st = resolveRowStatus(r)
        return <StatusText tone={st.tone}>{st.label}</StatusText>
      },
    },
    {
      id: 'shopee_matches',
      header: `Sản phẩm Shopee (tối đa ${MAX_SELECTED_SHOPEE})`,
      width: '36%',
      cell: (r) => {
        const matches = Array.isArray(r.matches) ? r.matches : []
        if (matches.length === 0) {
          return (
            <span className="text-[12.5px] text-ink-muted">
              Chưa có ứng viên — bấm Tìm & ghép để tìm trên Shopee.
            </span>
          )
        }
        const confirmed = matches.filter((m) => m.status === 'CONFIRMED').slice(0, MAX_SELECTED_SHOPEE)
        const displayItems: MatchedShopeeItem[] = confirmed.length > 0 ? confirmed : matches.slice(0, 2)
        return (
          <div className="flex flex-wrap items-center gap-1.5" onClick={(e) => e.stopPropagation()}>
            {displayItems.map((item) => (
              <div
                key={`${item.shop_id}:${item.item_id}`}
                className="inline-flex max-w-[230px] items-center gap-1.5 rounded-lg border border-line bg-surface-subtle/60 px-2 py-1"
              >
                <MediaThumb
                  src={item.image_url}
                  alt={item.title}
                  className="h-7 w-7 shrink-0 rounded border border-line"
                />
                <div className="min-w-0">
                  <div className="truncate text-[11.5px] font-medium text-ink">{item.title}</div>
                  <div className="flex items-center gap-1.5 font-mono text-[10.5px]">
                    <span className="font-semibold text-brand tabular-nums">
                      {fmtVndFull(item.price_vnd)}
                    </span>
                    <span className="font-semibold text-emerald-700 tabular-nums">
                      {item.comm_rate.toFixed(1)}%
                    </span>
                  </div>
                </div>
                <button
                  type="button"
                  title="Soi so sánh"
                  onClick={() =>
                    setCompareState({ row: r, candidate: item, candidates: matches })
                  }
                  className="rounded p-0.5 text-ink-muted hover:bg-surface hover:text-brand"
                >
                  <ZoomIn className="h-3.5 w-3.5" />
                </button>
                {item.match_id && (
                  <button
                    type="button"
                    title="Gỡ sản phẩm này"
                    aria-label={`Gỡ ${item.title}`}
                    onClick={() => void handleRejectSingle(item.match_id!)}
                    className="rounded p-0.5 text-ink-muted hover:bg-red-50 hover:text-red-600"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                )}
              </div>
            ))}
          </div>
        )
      },
    },
    {
      id: 'actions',
      header: 'Thao tác',
      width: '18%',
      align: 'right',
      cell: (r) => {
        const pendingMatch = (r.matches ?? []).find((m) => m.match_id && m.status !== 'CONFIRMED')
        return (
          <div className="flex items-center justify-end gap-1.5" onClick={(e) => e.stopPropagation()}>
            <Button
              size="icon-sm"
              variant="ghost"
              title="Làm mới ảnh sản phẩm"
              loading={refreshMediaMut.isPending}
              onClick={() => void handleRefreshRowMedia(r.product_id)}
            >
              <RefreshCw className="h-3.5 w-3.5" />
            </Button>
            <Button size="sm" variant="secondary" onClick={() => setSearchModalRow(r)}>
              <Search className="h-3.5 w-3.5" /> Tìm &amp; ghép
            </Button>
            {pendingMatch?.match_id && (
              <>
                <Button
                  size="icon-sm"
                  variant="primary"
                  title="Xác nhận ghép (phím A)"
                  onClick={() => void handleConfirmSingle(pendingMatch.match_id!)}
                >
                  <Check className="h-3.5 w-3.5" />
                </Button>
                <Button
                  size="icon-sm"
                  variant="danger"
                  title="Loại bỏ (phím X)"
                  onClick={() => void handleRejectSingle(pendingMatch.match_id!)}
                >
                  <X className="h-3.5 w-3.5" />
                </Button>
              </>
            )}
          </div>
        )
      },
    },
  ]

  return (
    <div className="mx-auto flex w-full max-w-[1440px] flex-col gap-5">
      <PageHeader
        title="Ghép sản phẩm"
        count={total}
        subtitle="Tìm kiếm bằng ảnh tự bắt khung hoặc từ khóa, khóa tối đa 5 sản phẩm Shopee cho mỗi sản phẩm TikTok."
        actions={
          <>
            <Button
              variant="secondary"
              loading={refreshCommMut.isPending}
              onClick={() => void handleRefreshCommissions()}
            >
              <Percent className="h-4 w-4" /> Cập nhật hoa hồng
            </Button>
            <Button
              variant="secondary"
              loading={bulkConfirmMut.isPending}
              onClick={() => void handleBulkConfirm()}
            >
              <Check className="h-4 w-4" /> Duyệt hàng loạt
            </Button>
            <Button
              variant="primary"
              loading={bulkAutoMut.isPending || bulkRunning}
              onClick={() => void handleBulkAuto()}
            >
              {bulkRunning ? (
                <LoaderCircle className="h-4 w-4 animate-spin" />
              ) : (
                <Sparkles className="h-4 w-4" />
              )}
              Tự động ghép
            </Button>
          </>
        }
      />

      {bulkRunning && bulkStatusQuery.data && (
        <div className="flex items-center justify-between rounded-xl border border-blue-200 bg-blue-50/75 px-4 py-2.5 text-[13px] text-blue-900">
          <div className="flex items-center gap-2">
            <LoaderCircle className="h-4 w-4 animate-spin text-blue-600" />
            <span>
              Đang tự động ghép sản phẩm: <strong>{bulkStatusQuery.data.processed}</strong>/
              {bulkStatusQuery.data.total} (Tự duyệt {bulkStatusQuery.data.auto_confirmed} · Chờ duyệt{' '}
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
              <Button size="sm" variant="primary" onClick={() => void handleBulkAuto()}>
                <Sparkles className="h-3.5 w-3.5" /> Tự động ghép đã chọn
              </Button>
              <Button size="sm" variant="secondary" onClick={() => void handleBulkConfirm()}>
                <Check className="h-3.5 w-3.5" /> Duyệt đã chọn
              </Button>
              <Button size="sm" variant="secondary" onClick={() => void handleRefreshCommissions()}>
                <Percent className="h-3.5 w-3.5" /> Cập nhật hoa hồng
              </Button>
            </SelectionToolbar>
          ) : undefined
        }
        toolbar={
          <div className="flex w-full flex-wrap items-center justify-between gap-2.5">
            <div className="flex flex-wrap items-center gap-2">
              <SegmentedControl
                value={filter}
                onChange={(next) => {
                  setFilter(next)
                  setPage(1)
                }}
                options={[
                  { value: 'ALL', label: 'Tất cả' },
                  { value: 'REVIEW', label: 'Chờ duyệt' },
                  { value: 'UNMATCHED', label: 'Chưa ghép' },
                  { value: 'CONFIRMED', label: 'Đã ghép' },
                ]}
              />

              <Select
                aria-label="Sắp xếp sản phẩm"
                className="w-[185px]"
                value={sortOrder}
                onChange={(e) => {
                  setSortOrder(e.target.value as SortOrder)
                  setPage(1)
                }}
              >
                <option value="updated_desc">Mặc định mới nhất</option>
                <option value="title_asc">Tên sản phẩm A → Z</option>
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
                  placeholder="Tìm tên SP, mã sản phẩm..."
                  className="w-[230px] pl-8"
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
            itemLabel="sản phẩm"
            onPageChange={setPage}
          />
        }
      >
        <DataTable
          columns={columns}
          data={rows}
          getRowId={(r) => r.product_id}
          loading={tableQuery.isLoading}
          selectable
          selectedIds={selectedIds}
          onSelectedChange={setSelectedIds}
          onRowClick={(r) => setSearchModalRow(r)}
          minWidth="900px"
          emptyTitle={hasActiveFilters ? 'Không có sản phẩm nào khớp bộ lọc' : 'Chưa có sản phẩm TikTok để ghép'}
          emptyDetail={
            hasActiveFilters
              ? 'Thử chuyển tab trạng thái hoặc đặt lại bộ lọc tìm kiếm.'
              : 'Hãy quét video có gắn giỏ hàng ở mục Kênh TikTok để danh sách sản phẩm xuất hiện tại đây.'
          }
          emptyIcon={<ShoppingBag className="h-5 w-5" />}
          emptyAction={
            hasActiveFilters ? (
              <Button variant="secondary" onClick={resetFilters}>
                Đặt lại bộ lọc
              </Button>
            ) : undefined
          }
        />
      </SectionPanel>

      <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-surface-subtle/50 px-3.5 py-2 text-[11.5px] text-ink-muted">
        <span>
          Duyệt nhanh bàn phím:{' '}
          <kbd className="rounded border border-line bg-surface px-1 py-0.5 font-mono text-[10.5px]">↑ / ↓</kbd> chọn dòng ·{' '}
          <kbd className="rounded border border-line bg-surface px-1 py-0.5 font-mono text-[10.5px]">Enter</kbd> mở tìm kiếm ·{' '}
          <kbd className="rounded border border-line bg-surface px-1 py-0.5 font-mono text-[10.5px]">A</kbd> xác nhận ·{' '}
          <kbd className="rounded border border-line bg-surface px-1 py-0.5 font-mono text-[10.5px]">X</kbd> loại bỏ
        </span>
        {rows[focusedRowIdx] && (
          <span className="truncate font-medium text-ink-secondary">
            Đang chọn: {rows[focusedRowIdx].title}
          </span>
        )}
      </div>

      <MatchingSearchModal
        row={searchModalRow}
        onClose={() => setSearchModalRow(null)}
        onOpenCompare={(st) => setCompareState(st)}
      />

      <MatchingCompareModal
        state={compareState}
        onClose={() => setCompareState(null)}
        onConfirm={handleConfirmSingle}
        onReject={handleRejectSingle}
        confirmLoading={confirmMut.isPending}
        rejectLoading={rejectMut.isPending}
      />
    </div>
  )
}
