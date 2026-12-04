import React from 'react'
import {
  Check,
  Clapperboard,
  Download,
  Film,
  LoaderCircle,
  Play,
  RefreshCw,
  ShoppingBag,
  Zap,
} from 'lucide-react'
import type { LibraryVideoItem } from '@/api/queries/library'
import type { MixPresetItem } from '@/api/queries/studio'
import type { AutoPrepareState } from '@/apps/customer/shell/JobTrayProvider'
import { cleanDisplayText, cn, fmtCompact, fmtDuration, fmtShortDateTime } from '@/shared/format'
import type { RouteQueryParams } from '@/shared/router'
import type { NavRoute } from '@/shared/types'
import {
  Button,
  EmptyState,
  MediaThumb,
  RowActionMenu,
  StatusText,
  type ColumnSpec,
} from '@/shared/ui'
import { resolveLocalMp4Badge, resolveMappingMeta } from './libraryHelpers'

export function buildLibraryColumns(params: {
  autoPrepareByVideo: Record<string, AutoPrepareState>
  defaultPreset: MixPresetItem | null
  downloading: boolean
  resolveThumbForVideo: (v: LibraryVideoItem) => string
  onOpenDetail: (v: LibraryVideoItem) => void
  openQuickPipeline: (ids: string[]) => void
  handleDownloadIds: (ids: string[]) => void
  handleBulkManualMix: (ids: string[]) => void
  handleRefreshUrl: (v: LibraryVideoItem) => void
  navigate: (next: NavRoute, query?: RouteQueryParams) => void
}): ColumnSpec<LibraryVideoItem>[] {
  const {
    autoPrepareByVideo,
    defaultPreset,
    downloading,
    resolveThumbForVideo,
    onOpenDetail,
    openQuickPipeline,
    handleDownloadIds,
    handleBulkManualMix,
    handleRefreshUrl,
    navigate,
  } = params

  return [
    {
      id: 'video',
      header: 'Video',
      width: '29%',
      sortValue: (v) => v.created_time || v.updated_at,
      cell: (v) => (
        <div className="flex min-w-0 items-center gap-3">
          <button
            type="button"
            aria-label={`Xem chi tiết video ${v.video_id}`}
            onClick={(e) => {
              e.stopPropagation()
              onOpenDetail(v)
            }}
            className="group relative h-16 w-11 shrink-0 overflow-hidden rounded-md border border-line bg-slate-900"
            title="Xem chi tiết & phát video"
          >
            <MediaThumb src={resolveThumbForVideo(v)} alt={v.video_id} className="h-full w-full" />
            <span className="absolute bottom-0.5 right-0.5 rounded bg-black/75 px-1 font-mono text-[9.5px] font-semibold text-white">
              {fmtDuration(v.duration_sec)}
            </span>
            <span className="absolute inset-0 flex items-center justify-center bg-black/35 opacity-0 transition-opacity group-hover:opacity-100">
              <Play className="h-3.5 w-3.5 text-white" />
            </span>
          </button>
          <div className="min-w-0" title={`ID: ${v.video_id}`}>
            <div className="line-clamp-2 text-[13px] font-semibold text-ink">
              {cleanDisplayText(v.description) || '(Không có mô tả)'}
            </div>
            <div className="mt-1 truncate text-[11.5px] text-ink-muted">
              <span className="font-medium text-ink-secondary">
                @{v.channel_handle || 'tiktok'}
              </span>{' '}
              · {fmtShortDateTime(v.created_time || v.updated_at)}
            </div>
          </div>
        </div>
      ),
    },
    {
      id: 'product',
      header: 'Sản phẩm',
      width: '23%',
      cell: (v) => {
        const first = v.products?.[0]
        return first ? (
          <div className="flex min-w-0 items-center gap-2.5">
            <MediaThumb
              src={first.cover_url}
              alt={first.title}
              className="h-10 w-10 shrink-0 rounded-md border border-line"
            />
            <div className="min-w-0">
              <div className="line-clamp-2 text-[12.5px] font-medium text-ink">
                {cleanDisplayText(first.title) || first.product_id}
              </div>
              <div className="truncate text-[11.5px] text-ink-muted">
                {(v.products ?? []).length} SP gắn giỏ
              </div>
            </div>
          </div>
        ) : (
          <span className="text-[12px] text-ink-faint">Không có giỏ</span>
        )
      },
    },
    {
      id: 'mapping',
      header: 'Ghép SP',
      width: '13%',
      sortValue: (v) => resolveMappingMeta(v).label,
      cell: (v) => {
        const m = resolveMappingMeta(v)
        return <StatusText tone={m.tone}>{m.label}</StatusText>
      },
    },
    {
      id: 'views',
      header: 'Tương tác',
      width: '11%',
      sortValue: (v) => v.views,
      cell: (v) => (
        <div className="font-mono tabular-nums">
          <div className="font-semibold text-ink">{fmtCompact(v.views)} xem</div>
          <div className="text-[11.5px] text-ink-muted">{fmtCompact(v.likes)} lượt thích</div>
        </div>
      ),
    },
    {
      id: 'mp4',
      header: 'Trạng thái',
      width: '11%',
      sortValue: (v) => (v.local_status === 'MIXED' ? 2 : v.local_status === 'DOWNLOADED' ? 1 : 0),
      cell: (v) => {
        const autoPrep = autoPrepareByVideo[v.video_id]
        const badge = resolveLocalMp4Badge(v, autoPrep)
        return (
          <div className="min-w-0">
            <div className="inline-flex items-center gap-1.5">
              {badge.inProgress && <LoaderCircle className="h-3.5 w-3.5 animate-spin text-brand" />}
              <StatusText tone={badge.tone}>{badge.label}</StatusText>
            </div>
            {autoPrep && typeof autoPrep.progress === 'number' && badge.inProgress && (
              <div className="mt-1.5 h-1 w-full overflow-hidden rounded-full bg-surface-muted">
                <div
                  className="h-full rounded-full bg-brand transition-all duration-200"
                  style={{ width: `${Math.max(5, Math.min(100, autoPrep.progress))}%` }}
                />
              </div>
            )}
          </div>
        )
      },
    },
    {
      id: 'actions',
      header: 'Thao tác',
      align: 'center',
      width: '144px',
      cell: (v) => {
        const m = resolveMappingMeta(v)
        const isRemote = v.local_status === 'REMOTE'
        const primaryAction: 'download' | 'match' | 'quick' = isRemote
          ? 'download'
          : m.needsMapping
            ? 'match'
            : 'quick'

        const menuItems = [
          ...(primaryAction !== 'quick' && !m.needsMapping
            ? [
                {
                  label: 'Đăng nhanh (Tải + Mix + Lịch)',
                  icon: <Zap className="h-3.5 w-3.5" />,
                  onClick: () => openQuickPipeline([v.video_id]),
                },
              ]
            : []),
          {
            label: 'Mở trong Mix video',
            icon: <Clapperboard className="h-3.5 w-3.5" />,
            onClick: () => navigate('studio', { q: v.video_id, query: v.video_id }),
          },
          ...(!isRemote && defaultPreset
            ? [
                {
                  label: `Mix nhanh (${defaultPreset.name})`,
                  icon: <Clapperboard className="h-3.5 w-3.5" />,
                  onClick: () => handleBulkManualMix([v.video_id]),
                },
              ]
            : []),
          ...((v.products ?? []).length > 0 || v.has_shop_product
            ? [
                {
                  label: 'Ghép sản phẩm',
                  icon: <ShoppingBag className="h-3.5 w-3.5" />,
                  onClick: () =>
                    navigate('matching', {
                      q: v.products?.[0]?.title || v.channel_handle,
                      query: v.products?.[0]?.title || v.channel_handle,
                    }),
                },
              ]
            : []),
          {
            label: 'Làm mới link & ảnh',
            icon: <RefreshCw className="h-3.5 w-3.5" />,
            onClick: () => handleRefreshUrl(v),
          },
          ...(!isRemote
            ? [
                {
                  label: 'Tải lại MP4',
                  icon: <Download className="h-3.5 w-3.5" />,
                  onClick: () => handleDownloadIds([v.video_id]),
                },
              ]
            : []),
        ]

        return (
          <div className="flex items-center justify-end gap-1" onClick={(e) => e.stopPropagation()}>
            {primaryAction === 'download' ? (
              <Button
                size="sm"
                variant="ghost"
                className="min-w-[96px]"
                loading={downloading}
                onClick={() => handleDownloadIds([v.video_id])}
              >
                <Download className="h-3.5 w-3.5" /> Tải MP4
              </Button>
            ) : primaryAction === 'match' ? (
              <Button
                size="sm"
                variant="ghost"
                className="min-w-[96px]"
                onClick={() =>
                  navigate('matching', {
                    q: v.products?.[0]?.title || v.channel_handle,
                    query: v.products?.[0]?.title || v.channel_handle,
                  })
                }
              >
                <ShoppingBag className="h-3.5 w-3.5" /> Ghép SP
              </Button>
            ) : (
              <Button
                size="sm"
                variant="ghost"
                className="min-w-[96px]"
                onClick={() => openQuickPipeline([v.video_id])}
              >
                <Zap className="h-3.5 w-3.5" /> Đăng nhanh
              </Button>
            )}
            <RowActionMenu items={menuItems} />
          </div>
        )
      },
    },
  ]
}

export function LibraryGridView({
  items,
  selectedIds,
  autoPrepareByVideo,
  resolveThumbForVideo,
  onToggleSelect,
  onOpenDetail,
  emptyTitle = 'Chưa có video nào',
  emptyDetail = 'Hãy quay lại Kênh TikTok để quét video mới.',
}: {
  items: LibraryVideoItem[]
  selectedIds: string[]
  autoPrepareByVideo: Record<string, AutoPrepareState>
  resolveThumbForVideo: (v: LibraryVideoItem) => string
  onToggleSelect: (id: string) => void
  onOpenDetail: (v: LibraryVideoItem) => void
  emptyTitle?: string
  emptyDetail?: string
}) {
  if (items.length === 0) {
    return (
      <EmptyState
        icon={<Film className="h-5 w-5" />}
        title={emptyTitle}
        detail={emptyDetail}
      />
    )
  }

  return (
    <div
      className="grid grid-cols-2 gap-4 p-5 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5"
      data-testid="library-grid-view"
    >
      {items.map((v) => {
        const checked = selectedIds.includes(v.video_id)
        const m = resolveMappingMeta(v)
        const mp4Badge = resolveLocalMp4Badge(v, autoPrepareByVideo[v.video_id])
        return (
          <div
            key={v.video_id}
            data-testid={`library-grid-card-${v.video_id}`}
            onClick={() => onOpenDetail(v)}
            className={cn(
              'group flex cursor-pointer flex-col overflow-hidden rounded-xl border bg-surface transition-all',
              checked ? 'border-brand ring-1 ring-brand/25' : 'border-line hover:border-line-strong'
            )}
          >
            <div className="relative aspect-[9/16] w-full overflow-hidden bg-slate-900">
              <MediaThumb src={resolveThumbForVideo(v)} alt={v.video_id} className="h-full w-full" />
              <div className="pointer-events-none absolute inset-0 bg-gradient-to-t from-black/75 via-transparent to-black/30" />
              <button
                type="button"
                aria-label="Chọn video"
                onClick={(e) => {
                  e.stopPropagation()
                  onToggleSelect(v.video_id)
                }}
                className={cn(
                  'absolute left-2.5 top-2.5 flex h-6 w-6 items-center justify-center rounded-md border transition-colors',
                  checked
                    ? 'border-brand bg-brand text-white'
                    : 'border-white/70 bg-black/40 text-transparent hover:bg-black/60'
                )}
              >
                <Check className="h-3.5 w-3.5" />
              </button>
              <button
                type="button"
                aria-label={`Xem chi tiết video ${v.video_id}`}
                onClick={(e) => {
                  e.stopPropagation()
                  onOpenDetail(v)
                }}
                className="absolute right-2.5 top-2.5 flex h-7 w-7 items-center justify-center rounded-full bg-black/50 text-white opacity-0 transition-opacity group-hover:opacity-100"
              >
                <Play className="h-3.5 w-3.5 translate-x-0.5" />
              </button>
              <div className="absolute inset-x-2.5 bottom-2.5 flex items-center justify-between text-[11px] font-medium text-white">
                <span className="truncate">@{v.channel_handle || 'tiktok'}</span>
                <span className="font-mono tabular-nums">{fmtDuration(v.duration_sec)}</span>
              </div>
            </div>

            <div className="flex flex-1 flex-col justify-between gap-2.5 p-3">
              <div>
                <div className="line-clamp-2 text-[12.5px] font-semibold leading-snug text-ink">
                  {cleanDisplayText(v.description) || '(Không có mô tả)'}
                </div>
                <div className="mt-1.5 flex items-center justify-between font-mono text-[11px] text-ink-muted tabular-nums">
                  <span>{fmtCompact(v.views)} xem</span>
                  <span>{mp4Badge.label}</span>
                </div>
              </div>
              <div className="border-t border-line-subtle pt-2">
                <StatusText tone={m.tone} className="text-[11.5px]">
                  {m.label}
                </StatusText>
              </div>
            </div>
          </div>
        )
      })}
    </div>
  )
}
