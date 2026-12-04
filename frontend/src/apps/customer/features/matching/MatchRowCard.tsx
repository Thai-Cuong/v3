import React from 'react'
import { Check, RefreshCw, Star, X, ZoomIn } from 'lucide-react'
import type { MatchedShopeeItem, MatchingTableRow } from '@/api/queries/matching'
import { cleanDisplayText, cn, fmtCompact, fmtVndFull } from '@/shared/format'
import { Button, Checkbox, MediaThumb, StatusText } from '@/shared/ui'
import {
  MAX_SELECTED_SHOPEE,
  candidateKey,
  resolveCleanRowImages,
  resolveRowStatusMeta,
  type CompareModalState,
} from './useMatchHelpers'

export interface MatchRowCardProps {
  row: MatchingTableRow
  isSelected: boolean
  isFocused: boolean
  activeSavedKey?: string
  activeReviewKey?: string
  busy: boolean
  refreshMediaPending: boolean
  onRowClick: () => void
  onToggleSelect: (checked: boolean) => void
  onRefreshRowMedia: () => void
  onOpenCompare: (state: CompareModalState) => void
  onSelectSavedPreview: (key: string) => void
  onSelectReviewPreview: (key: string) => void
  onRemoveSavedChip: (cand: MatchedShopeeItem) => void
  onConfirm: (cand: MatchedShopeeItem | null) => void
  onReject: () => void
  onRestore?: () => void
}

export function MatchRowCard({
  row,
  isSelected,
  isFocused,
  activeSavedKey,
  activeReviewKey,
  busy,
  refreshMediaPending,
  onRowClick,
  onToggleSelect,
  onRefreshRowMedia,
  onOpenCompare,
  onSelectSavedPreview,
  onSelectReviewPreview,
  onRemoveSavedChip,
  onConfirm,
  onReject,
  onRestore,
}: MatchRowCardProps) {
  const st = resolveRowStatusMeta(row)
  const cleanImages = resolveCleanRowImages(row)
  const primarySourceImg = cleanImages[row.selected_image_index || 0] || cleanImages[0] || ''

  const matches = Array.isArray(row.matches) ? row.matches : []
  const savedCandidates = matches
    .filter((m) => m.status === 'CONFIRMED')
    .slice(0, MAX_SELECTED_SHOPEE)
  const reviewCandidates = matches.filter((m) => m.status !== 'REJECTED')

  const displayMatch: MatchedShopeeItem | null =
    savedCandidates.length > 0
      ? savedCandidates.find((c) => candidateKey(c) === activeSavedKey) || savedCandidates[0]
      : reviewCandidates.length > 0
        ? reviewCandidates.find((c) => candidateKey(c) === activeReviewKey) || reviewCandidates[0]
        : st.kind === 'REJECTED'
          ? matches[0] || null
          : null

  const confPct = displayMatch
    ? Math.round(
        displayMatch.confidence <= 1 ? displayMatch.confidence * 100 : displayMatch.confidence
      )
    : 0
  const estCommVnd = displayMatch
    ? Math.round((displayMatch.price_vnd * displayMatch.comm_rate) / 100)
    : 0
  const maxSavedComm =
    savedCandidates.length > 0 ? Math.max(...savedCandidates.map((c) => c.comm_rate || 0)) : 0

  return (
    <div
      data-testid={`matching-row-${row.product_id}`}
      onClick={onRowClick}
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
            onChange={onToggleSelect}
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
                onRefreshRowMedia()
              }}
              className="inline-flex items-center gap-1 font-medium text-ink-muted transition-colors hover:text-brand"
            >
              <RefreshCw className={cn('h-3 w-3', refreshMediaPending && 'animate-spin')} />
              Làm mới ảnh
            </button>
          </div>
          <div className="mt-0.5 line-clamp-2 text-[13.5px] font-semibold text-ink">
            {cleanDisplayText(row.title) || row.product_id}
          </div>
          {row.category_path && (
            <div className="mt-1 truncate text-[11.5px] text-ink-faint">{row.category_path}</div>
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
                    onOpenCompare({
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
                  {cleanDisplayText(displayMatch.title)}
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
                        onClick={() => onSelectSavedPreview(key)}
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
                            onRemoveSavedChip(cand)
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
                        onClick={() => onSelectReviewPreview(key)}
                        className={cn(
                          'rounded-md border px-2 py-0.5 font-mono text-[11.5px] transition-colors',
                          active
                            ? 'border-brand bg-brand-soft font-semibold text-brand'
                            : 'border-line bg-surface text-ink-secondary hover:bg-surface-subtle'
                        )}
                      >
                        #{idx + 1} · {fmtVndFull(cand.price_vnd)} · HH {cand.comm_rate.toFixed(1)}%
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
            disabled={!displayMatch || st.kind === 'CONFIRMED' || st.kind === 'REJECTED'}
            onClick={() => onConfirm(displayMatch)}
          >
            <Check className="h-3.5 w-3.5" />
            {st.kind === 'CONFIRMED' ? 'Đã ghép' : 'Duyệt (A)'}
          </Button>
          {st.kind === 'REJECTED' && onRestore ? (
            <Button size="sm" variant="secondary" loading={busy} onClick={onRestore}>
              <RefreshCw className="h-3.5 w-3.5" /> Khôi phục
            </Button>
          ) : (
            <Button
              size="sm"
              variant="ghost"
              disabled={st.kind === 'REJECTED' || matches.length === 0}
              onClick={onReject}
            >
              <X className="h-3.5 w-3.5" />
              {st.kind === 'REJECTED' ? 'Đã bỏ qua' : 'Bỏ qua (X)'}
            </Button>
          )}
        </div>
      </div>
    </div>
  )
}

export function MatchingListHeader({
  lastRejected,
  restoring,
  showShortcuts,
  onRestore,
  onDismissUndo,
}: {
  lastRejected: { title: string; matchIds: string[] } | null
  restoring: boolean
  showShortcuts: boolean
  onRestore: () => void
  onDismissUndo: () => void
}) {
  return (
    <>
      {lastRejected && (
        <div
          data-testid="matching-undo-banner"
          className="flex flex-wrap items-center justify-between gap-2 border-b border-amber-200 bg-amber-50/75 px-5 py-2 text-[12.5px] text-amber-900"
        >
          <span className="truncate">
            Đã bỏ qua <strong>{cleanDisplayText(lastRejected.title) || lastRejected.title}</strong>. Bạn có thể hoàn tác hoặc xem lại trong mục{' '}
            <strong>Đã bỏ qua</strong>.
          </span>
          <div className="flex shrink-0 items-center gap-2">
            <Button size="sm" variant="secondary" loading={restoring} onClick={onRestore}>
              Hoàn tác
            </Button>
            <button
              type="button"
              onClick={onDismissUndo}
              className="text-[12px] text-amber-700 hover:underline"
            >
              Đóng
            </button>
          </div>
        </div>
      )}

      {showShortcuts && (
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
      )}
    </>
  )
}
