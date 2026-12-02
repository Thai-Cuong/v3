import React, { useEffect, useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import {
  Check,
  LoaderCircle,
  Percent,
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
        const primary: MatchedShopeeItem =
          matches.find((m) => m.status === 'CONFIRMED') ?? matches[0]
        return (
          <div className="flex items-center gap-2.5">
            <MediaThumb
              src={primary.image_url}
              alt={primary.title}
              className="h-11 w-11 shrink-0 rounded-lg border border-line"
            />
            <div className="min-w-0 flex-1">
              <div className="truncate text-[12.5px] font-medium text-ink">{primary.title}</div>
              <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[11.5px]">
                <span className="font-mono font-semibold text-brand tabular-nums">
                  {fmtVndFull(primary.price_vnd)}
                </span>
                <span className="font-mono font-semibold text-emerald-700 tabular-nums">
                  HH {primary.comm_rate.toFixed(1)}%
                </span>
                <span className="font-mono text-[10.5px] text-ink-faint">
                  #{String(primary.item_id)}
                </span>
                {matches.length > 1 && (
                  <span className="rounded bg-surface-subtle px-1.5 py-0.5 text-[10.5px] font-medium text-ink-secondary">
                    +{matches.length - 1} SP khác
                  </span>
                )}
              </div>
            </div>
            <Button
              size="icon-sm"
              variant="ghost"
              title="So sánh chi tiết"
              onClick={(e) => {
                e.stopPropagation()
                setCompareState({ row: r, candidate: primary })
              }}
            >
              <ZoomIn className="h-3.5 w-3.5" />
            </Button>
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
            <Button size="sm" variant="secondary" onClick={() => setSearchModalRow(r)}>
              <Search className="h-3.5 w-3.5" /> Tìm & ghép
            </Button>
            {pendingMatch?.match_id && (
              <>
                <Button
                  size="icon-sm"
                  variant="primary"
                  title="Xác nhận ghép"
                  onClick={() => void handleConfirmSingle(pendingMatch.match_id!)}
                >
                  <Check className="h-3.5 w-3.5" />
                </Button>
                <Button
                  size="icon-sm"
                  variant="danger"
                  title="Loại bỏ"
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
        subtitle="Tìm kiếm Hybrid / Ảnh (khoanh vùng) / Từ khóa, khóa tối đa 5 sản phẩm Shopee cho mỗi sản phẩm TikTok (giữ nguyên 64-bit ID dạng chuỗi)."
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

      <MatchingSearchModal row={searchModalRow} onClose={() => setSearchModalRow(null)} />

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
