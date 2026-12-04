import React from 'react'
import {
  Clapperboard,
  Download,
  LayoutGrid,
  List,
  RefreshCw,
  RotateCcw,
  Search,
  ShoppingBag,
  Zap,
} from 'lucide-react'
import type { ChannelItem } from '@/api/queries/channels'
import { cn } from '@/shared/format'
import { Button, Input, Select, SelectionToolbar } from '@/shared/ui'
import type { DownloadedFilter, MappingFilter } from './libraryHelpers'

export function LibraryHeaderActions({
  viewMode,
  onViewModeChange,
  downloadsTotal,
  failedDownloads,
  onOpenQueue,
  isFetching,
  onRefresh,
}: {
  viewMode: 'table' | 'grid'
  onViewModeChange: (mode: 'table' | 'grid') => void
  downloadsTotal: number
  failedDownloads: number
  onOpenQueue: () => void
  isFetching: boolean
  onRefresh: () => void
}) {
  return (
    <>
      <div className="inline-flex rounded-lg border border-line bg-surface p-0.5">
        <button
          type="button"
          onClick={() => onViewModeChange('table')}
          className={cn(
            'inline-flex h-8 items-center gap-1.5 rounded-md px-2.5 text-[12.5px] font-medium transition-colors',
            viewMode === 'table'
              ? 'bg-surface-subtle font-semibold text-ink'
              : 'text-ink-muted hover:text-ink'
          )}
        >
          <List className="h-3.5 w-3.5" /> Bảng
        </button>
        <button
          type="button"
          onClick={() => onViewModeChange('grid')}
          className={cn(
            'inline-flex h-8 items-center gap-1.5 rounded-md px-2.5 text-[12.5px] font-medium transition-colors',
            viewMode === 'grid'
              ? 'bg-surface-subtle font-semibold text-ink'
              : 'text-ink-muted hover:text-ink'
          )}
        >
          <LayoutGrid className="h-3.5 w-3.5" /> Lưới
        </button>
      </div>
      <Button
        variant="secondary"
        onClick={onOpenQueue}
        title={failedDownloads > 0 ? `${failedDownloads} lượt tải gặp lỗi` : undefined}
        className="relative"
      >
        <Download className="h-3.5 w-3.5" />
        Hàng đợi tải (<span className="font-mono tabular-nums">{downloadsTotal}</span>)
        <span
          aria-hidden="true"
          className={cn(
            'h-1.5 w-1.5 rounded-full transition-opacity',
            failedDownloads > 0 ? 'bg-red-600 opacity-100' : 'bg-transparent opacity-0'
          )}
        />
      </Button>
      <Button variant="secondary" loading={isFetching} onClick={onRefresh}>
        <RefreshCw className="h-3.5 w-3.5" /> Làm mới
      </Button>
    </>
  )
}

export function LibrarySelectionBar({
  selectedCount,
  quickRunPending,
  downloadPending,
  onClear,
  onQuickRun,
  onDownload,
  onNavigateStudio,
  onNavigateMatching,
}: {
  selectedCount: number
  quickRunPending: boolean
  downloadPending: boolean
  onClear: () => void
  onQuickRun: () => void
  onDownload: () => void
  onNavigateStudio: () => void
  onNavigateMatching: () => void
}) {
  return (
    <SelectionToolbar count={selectedCount} label="video" onClear={onClear}>
      <Button size="sm" variant="primary" loading={quickRunPending} onClick={onQuickRun}>
        <Zap className="h-3.5 w-3.5" /> Đăng nhanh
      </Button>
      <Button size="sm" variant="secondary" loading={downloadPending} onClick={onDownload}>
        <Download className="h-3.5 w-3.5" /> Tải MP4
      </Button>
      <Button size="sm" variant="secondary" onClick={onNavigateStudio}>
        <Clapperboard className="h-3.5 w-3.5" /> Mix video
      </Button>
      <Button size="sm" variant="secondary" onClick={onNavigateMatching}>
        <ShoppingBag className="h-3.5 w-3.5" /> Ghép SP
      </Button>
    </SelectionToolbar>
  )
}

export function LibraryFilterToolbar({
  search,
  onSearchChange,
  channelFilter,
  onChannelFilterChange,
  channels,
  dlFilter,
  onDlFilterChange,
  mapFilter,
  onMapFilterChange,
  minViews,
  onMinViewsChange,
  hasActiveFilters,
  onResetFilters,
}: {
  search: string
  onSearchChange: (val: string) => void
  channelFilter: string
  onChannelFilterChange: (val: string) => void
  channels: ChannelItem[]
  dlFilter: DownloadedFilter
  onDlFilterChange: (val: DownloadedFilter) => void
  mapFilter: MappingFilter
  onMapFilterChange: (val: MappingFilter) => void
  minViews: number
  onMinViewsChange: (val: number) => void
  hasActiveFilters: boolean
  onResetFilters: () => void
}) {
  return (
    <div className="flex w-full flex-wrap items-center gap-2 lg:flex-nowrap">
      <div className="relative min-w-[160px] flex-1">
        <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-muted" />
        <Input
          value={search}
          onChange={(e) => onSearchChange(e.target.value)}
          placeholder="Tìm mô tả, Video ID, tên sản phẩm..."
          className="pl-9"
        />
      </div>

      <Select
        aria-label="Lọc theo kênh"
        value={channelFilter}
        onChange={(e) => onChannelFilterChange(e.target.value)}
        className="w-40 shrink-0"
      >
        <option value="">Tất cả kênh ({channels.length})</option>
        {channels.map((c) => (
          <option key={c.id} value={c.handle}>
            @{c.handle}
          </option>
        ))}
      </Select>

      <Select
        aria-label="Lọc file MP4"
        value={dlFilter}
        onChange={(e) => onDlFilterChange(e.target.value as DownloadedFilter)}
        className="w-32 shrink-0"
      >
        <option value="all">File MP4</option>
        <option value="no">Chưa tải</option>
        <option value="yes">Đã tải</option>
        <option value="mixed">Đã Mix</option>
      </Select>

      <Select
        aria-label="Lọc trạng thái ghép sản phẩm"
        value={mapFilter}
        onChange={(e) => onMapFilterChange(e.target.value as MappingFilter)}
        className="w-36 shrink-0"
      >
        <option value="all">Ghép SP</option>
        <option value="mapped">Đã ghép</option>
        <option value="unmapped">Chưa ghép</option>
        <option value="has_products">Có giỏ hàng</option>
        <option value="no_products">Không có giỏ</option>
      </Select>

      <Select
        aria-label="Lọc lượt xem"
        value={String(minViews)}
        onChange={(e) => onMinViewsChange(Number(e.target.value))}
        className="w-36 shrink-0"
      >
        <option value="0">Lượt xem</option>
        <option value="50000">≥ 50K xem</option>
        <option value="100000">≥ 100K xem</option>
      </Select>

      <Button
        variant="secondary"
        disabled={!hasActiveFilters}
        onClick={onResetFilters}
        className="shrink-0"
      >
        <RotateCcw className="h-3.5 w-3.5" /> Đặt lại
      </Button>
    </div>
  )
}
