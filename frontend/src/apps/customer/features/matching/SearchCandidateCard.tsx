import React from 'react'
import { Check, ExternalLink, ZoomIn } from 'lucide-react'
import type { MatchedShopeeItem, MatchingTableRow } from '@/api/queries/matching'
import { cn, fmtCompact, fmtVndFull } from '@/shared/format'
import { safeExternalHttpUrl } from '@/shared/url'
import type { CompareModalState } from './useMatchHelpers'

export function SearchCandidateCard({
  row,
  cand,
  visibleCandidates,
  isSelected,
  isDisabled,
  onToggleSelect,
  onOpenCompare,
}: {
  row: MatchingTableRow
  cand: MatchedShopeeItem
  visibleCandidates: MatchedShopeeItem[]
  isSelected: boolean
  isDisabled: boolean
  onToggleSelect: (cand: MatchedShopeeItem) => void
  onOpenCompare?: (state: CompareModalState) => void
}) {
  const confPct = Math.round(cand.confidence <= 1 ? cand.confidence * 100 : cand.confidence)
  const galleryCount = Array.isArray(cand.images) && cand.images.length > 0 ? cand.images.length : 1
  const safeShopeeLink = safeExternalHttpUrl(
    cand.offer_link ||
      (cand.shop_id && cand.item_id
        ? `https://shopee.vn/product/${cand.shop_id}/${cand.item_id}`
        : '')
  )

  return (
    <div
      role="button"
      tabIndex={0}
      aria-disabled={isDisabled}
      aria-pressed={isSelected}
      data-testid={`candidate-${String(cand.item_id)}`}
      onClick={() => !isDisabled && onToggleSelect(cand)}
      onKeyDown={(e) => {
        if ((e.key === 'Enter' || e.key === ' ') && !isDisabled) {
          e.preventDefault()
          onToggleSelect(cand)
        }
      }}
      className={cn(
        'group flex cursor-pointer flex-col overflow-hidden rounded-xl border bg-surface transition-all',
        isSelected
          ? 'border-brand ring-2 ring-brand/20'
          : isDisabled
            ? 'cursor-not-allowed border-line opacity-65'
            : 'border-line hover:border-line-strong'
      )}
    >
      <div className="relative aspect-square w-full overflow-hidden bg-surface-subtle">
        <img
          src={cand.image_url}
          alt={cand.title}
          referrerPolicy="no-referrer"
          className="h-full w-full object-cover transition-transform duration-200 group-hover:scale-[1.03]"
        />

        <button
          type="button"
          aria-label="Chọn sản phẩm Shopee"
          onClick={(e) => {
            e.stopPropagation()
            if (!isDisabled) onToggleSelect(cand)
          }}
          className={cn(
            'absolute right-2 top-2 flex h-6 w-6 items-center justify-center rounded-md border shadow-sm transition-colors',
            isSelected
              ? 'border-brand bg-brand text-white'
              : 'border-white/80 bg-white/90 text-transparent hover:border-brand'
          )}
        >
          <Check className="h-3.5 w-3.5" />
        </button>

        <span className="absolute bottom-2 left-2 rounded bg-black/70 px-1.5 py-0.5 font-mono text-[10.5px] font-semibold text-white tabular-nums">
          1/{galleryCount}
        </span>

        {onOpenCompare && (
          <button
            type="button"
            data-testid={`candidate-compare-${String(cand.item_id)}`}
            title="Soi & so sánh ảnh 2 bên TikTok và Shopee"
            onClick={(e) => {
              e.stopPropagation()
              onOpenCompare({
                row,
                candidate: cand,
                candidates: visibleCandidates,
              })
            }}
            className="absolute bottom-2 right-2 flex h-7 w-7 items-center justify-center rounded-full bg-black/65 text-white transition-colors hover:bg-black/85"
          >
            <ZoomIn className="h-3.5 w-3.5" />
          </button>
        )}
      </div>

      <div className="flex flex-1 flex-col justify-between gap-2 p-3">
        <div className="line-clamp-2 text-[12.5px] font-semibold leading-snug text-ink">
          {cand.title}
        </div>

        <div className="space-y-1.5 font-mono tabular-nums">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[14px] font-bold text-[#EE4D2D]">
              {fmtVndFull(cand.price_vnd)}
            </span>
            <span
              className={cn(
                'text-[12px] font-semibold',
                cand.comm_rate > 0 ? 'text-emerald-700' : 'text-ink-faint'
              )}
            >
              HH {cand.comm_rate.toFixed(1)}%
            </span>
          </div>

          <div className="flex items-center justify-between gap-2 border-t border-line-subtle pt-1.5 text-[11.5px] text-ink-muted">
            <span>Bán {fmtCompact(cand.sold_count)}</span>
            <div className="flex items-center gap-2">
              <span className="font-semibold text-blue-700">{confPct}%</span>
              {safeShopeeLink && (
                <a
                  href={safeShopeeLink}
                  target="_blank"
                  rel="noopener noreferrer"
                  onClick={(e) => e.stopPropagation()}
                  title="Mở trang sản phẩm Shopee"
                  className="text-ink-muted hover:text-brand"
                >
                  <ExternalLink className="h-3.5 w-3.5" />
                </a>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
