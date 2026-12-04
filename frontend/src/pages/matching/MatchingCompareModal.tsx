import React, { useEffect, useMemo, useState } from 'react'
import { createPortal } from 'react-dom'
import {
  Ban,
  Check,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  LoaderCircle,
  Star,
  X,
} from 'lucide-react'
import {
  fetchShopeeItemImages,
  type MatchedShopeeItem,
  type MatchingTableRow,
} from '@/api/queries/matching'
import { Button, MediaThumb } from '@/components/ui'
import { cn, fmtCompact, fmtVndFull } from '@/shared/format'
import { safeExternalHttpUrl } from '@/shared/url'

export const MAX_SELECTED_SHOPEE = 5

export interface CompareModalState {
  row: MatchingTableRow
  candidate: MatchedShopeeItem
  candidates?: MatchedShopeeItem[]
}

function candidateKey(item: { shop_id: string; item_id: string }): string {
  return `${String(item.shop_id)}:${String(item.item_id)}`
}

const PLACEHOLDER_SHOP_ICON_SUBSTR = '6805474799129724943shopify.png'

function dedupeUrls(urls: (string | null | undefined)[]): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const raw of urls) {
    if (typeof raw !== 'string') continue
    const trimmed = raw.trim()
    if (!trimmed || trimmed.includes(PLACEHOLDER_SHOP_ICON_SUBSTR) || seen.has(trimmed)) continue
    seen.add(trimmed)
    out.push(trimmed)
  }
  return out
}

export function MatchingCompareModal({
  state,
  onClose,
  onConfirm,
  onReject,
  confirmLoading = false,
  rejectLoading = false,
}: {
  state: CompareModalState | null
  onClose: () => void
  onConfirm: (matchId: string) => void | Promise<void>
  onReject: (matchId: string) => void | Promise<void>
  confirmLoading?: boolean
  rejectLoading?: boolean
}) {
  const row = state?.row ?? null
  const candidateList = useMemo(() => {
    if (!state) return []
    const base =
      Array.isArray(state.candidates) && state.candidates.length > 0
        ? state.candidates
        : Array.isArray(state.row.matches) && state.row.matches.length > 0
          ? state.row.matches
          : [state.candidate]
    const hasInitial = base.some((c) => candidateKey(c) === candidateKey(state.candidate))
    return hasInitial ? base : [state.candidate, ...base]
  }, [state])

  const [activeCandIdx, setActiveCandIdx] = useState(0)
  const [tiktokImgIdx, setTiktokImgIdx] = useState(0)
  const [shopeeImgIdx, setShopeeImgIdx] = useState(0)
  const [lazyImagesByKey, setLazyImagesByKey] = useState<Record<string, string[]>>({})
  const [loadingShopeeImages, setLoadingShopeeImages] = useState(false)

  useEffect(() => {
    if (!state) return
    const idx = candidateList.findIndex((c) => candidateKey(c) === candidateKey(state.candidate))
    setActiveCandIdx(idx >= 0 ? idx : 0)
    setTiktokImgIdx(Math.max(0, state.row.selected_image_index || 0))
    setShopeeImgIdx(0)
  }, [state, candidateList])

  const cand: MatchedShopeeItem | null =
    (candidateList[activeCandIdx] as MatchedShopeeItem | undefined) ?? state?.candidate ?? null
  const activeCandKey = cand ? candidateKey(cand) : ''

  const tiktokImages = useMemo(() => {
    if (!row) return []
    return dedupeUrls([...(Array.isArray(row.images) ? row.images : []), row.cover_url]).slice(0, 9)
  }, [row])

  const shopeeImages = useMemo(() => {
    if (!cand) return []
    const lazy = lazyImagesByKey[activeCandKey] ?? []
    const candImages = Array.isArray(cand.images) ? cand.images : []
    return dedupeUrls([...candImages, ...lazy, cand.image_url]).slice(0, 8)
  }, [cand, activeCandKey, lazyImagesByKey])

  useEffect(() => {
    setShopeeImgIdx(0)
  }, [activeCandKey])

  // Lazy fetch full Shopee PDP album when candidate has <= 1 image (0 Qiling calls)
  useEffect(() => {
    if (!state || !cand || !cand.shop_id || !cand.item_id) return
    const key = candidateKey(cand)
    const candImages = Array.isArray(cand.images) ? cand.images : []
    const existingCount = dedupeUrls([...candImages, cand.image_url]).length
    if (existingCount > 1 || key in lazyImagesByKey) return

    let cancelled = false
    setLoadingShopeeImages(true)
    void fetchShopeeItemImages(String(cand.shop_id), String(cand.item_id))
      .then((res) => {
        if (cancelled) return
        setLazyImagesByKey((prev) => ({
          ...prev,
          [key]: Array.isArray(res.images) ? res.images : [],
        }))
      })
      .catch(() => {
        if (cancelled) return
        setLazyImagesByKey((prev) => ({ ...prev, [key]: [] }))
      })
      .finally(() => {
        if (!cancelled) setLoadingShopeeImages(false)
      })

    return () => {
      cancelled = true
    }
  }, [state, cand, lazyImagesByKey])

  const confidencePct = cand
    ? Math.round(cand.confidence <= 1 ? cand.confidence * 100 : cand.confidence)
    : 0
  const estCommissionVnd =
    cand && cand.price_vnd > 0 && cand.comm_rate > 0
      ? Math.round((cand.price_vnd * cand.comm_rate) / 100)
      : 0

  const safeTiktokIdx = tiktokImages.length > 0 ? Math.min(tiktokImgIdx, tiktokImages.length - 1) : 0
  const safeShopeeIdx = shopeeImages.length > 0 ? Math.min(shopeeImgIdx, shopeeImages.length - 1) : 0
  const currentTiktokImg = tiktokImages[safeTiktokIdx] || ''
  const currentShopeeImg = shopeeImages[safeShopeeIdx] || ''
  const safeOfferLink = cand
    ? safeExternalHttpUrl(
        cand.offer_link
          ? cand.offer_link
          : cand.shop_id && cand.item_id
            ? `https://shopee.vn/product/${cand.shop_id}/${cand.item_id}`
            : ''
      )
    : undefined

  useEffect(() => {
    if (!state) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [state, onClose])

  if (!state || !row || !cand) return null

  return createPortal(
    <div
      className="fixed inset-0 z-[60] flex items-center justify-center bg-slate-950/65 p-3 sm:p-5 backdrop-blur-[1.5px]"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="So sánh sản phẩm"
        data-testid="matching-compare-modal"
        onClick={(e) => e.stopPropagation()}
        className="relative z-10 flex max-h-[92vh] w-full max-w-[1060px] flex-col overflow-hidden rounded-2xl border border-line bg-surface shadow-2xl"
      >
        {/* Header */}
        <div className="flex shrink-0 items-start justify-between gap-4 border-b border-line px-5 py-3.5">
          <div className="min-w-0">
            <h2 className="text-[16px] font-bold tracking-[-0.015em] text-ink">
              So sánh sản phẩm
            </h2>
            <p className="mt-0.5 truncate text-[12.5px] text-ink-muted">
              Đối chiếu ảnh TikTok và Shopee ·{' '}
              <span className="font-medium text-brand">
                Áp dụng cho {row.video_count || 0} video
              </span>
            </p>
          </div>
          <button
            type="button"
            aria-label="Đóng hộp thoại"
            onClick={onClose}
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-ink-muted transition-colors hover:bg-surface-hover hover:text-ink"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Full-Bleed Side-by-Side 2-Column Body (1:1 V2 :5178) */}
        <div className="grid min-h-0 flex-1 grid-cols-1 divide-y divide-line overflow-y-auto md:grid-cols-2 md:divide-x md:divide-y-0">
          {/* LEFT COLUMN: TikTok Source Product (up to 9 images) */}
          <div className="flex flex-col gap-3 p-4 sm:p-5">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <span className="inline-block h-2 w-2 rounded-full bg-slate-900" />
                <span className="text-[12.5px] font-semibold text-ink">
                  Sản phẩm TikTok
                </span>
              </div>
              <span
                className="font-mono text-[12px] font-semibold text-ink-muted tabular-nums"
                data-testid="compare-tiktok-counter"
              >
                {tiktokImages.length > 0 ? `Ảnh ${safeTiktokIdx + 1}/${tiktokImages.length}` : '0/0'}
              </span>
            </div>

            <div className="relative aspect-square w-full overflow-hidden rounded-xl border border-line bg-surface-subtle">
              <MediaThumb
                src={currentTiktokImg}
                alt={row.title}
                className="h-full w-full bg-surface-subtle object-contain"
              />
              {tiktokImages.length > 1 && (
                <>
                  <button
                    type="button"
                    aria-label="Ảnh TikTok trước"
                    data-testid="compare-tiktok-prev"
                    onClick={() =>
                      setTiktokImgIdx(
                        (i) => (i - 1 + tiktokImages.length) % tiktokImages.length
                      )
                    }
                    className="absolute left-2.5 top-1/2 flex h-9 w-9 -translate-y-1/2 items-center justify-center rounded-full bg-black/55 text-white shadow transition-colors hover:bg-black/80"
                  >
                    <ChevronLeft className="h-5 w-5" />
                  </button>
                  <button
                    type="button"
                    aria-label="Ảnh TikTok tiếp"
                    data-testid="compare-tiktok-next"
                    onClick={() => setTiktokImgIdx((i) => (i + 1) % tiktokImages.length)}
                    className="absolute right-2.5 top-1/2 flex h-9 w-9 -translate-y-1/2 items-center justify-center rounded-full bg-black/55 text-white shadow transition-colors hover:bg-black/80"
                  >
                    <ChevronRight className="h-5 w-5" />
                  </button>
                </>
              )}
            </div>

            {tiktokImages.length > 1 && (
              <div className="flex gap-2 overflow-x-auto pb-1">
                {tiktokImages.map((url, idx) => {
                  const active = idx === safeTiktokIdx
                  return (
                    <button
                      key={`tt_${url}_${idx}`}
                      type="button"
                      onClick={() => setTiktokImgIdx(idx)}
                      className={cn(
                        'relative h-14 w-14 shrink-0 overflow-hidden rounded-lg border-2 transition-all',
                        active
                          ? 'border-brand ring-2 ring-brand/20'
                          : 'border-line opacity-75 hover:opacity-100'
                      )}
                    >
                      <img
                        src={url}
                        alt={`Ảnh TikTok ${idx + 1}`}
                        referrerPolicy="no-referrer"
                        className="h-full w-full object-cover"
                      />
                      <span className="absolute bottom-0.5 right-0.5 rounded bg-black/70 px-1 font-mono text-[9.5px] text-white">
                        {idx + 1}
                      </span>
                    </button>
                  )
                })}
              </div>
            )}

            <div className="rounded-xl border border-line-subtle bg-surface-subtle/50 p-3">
              <div className="line-clamp-2 text-[13.5px] font-semibold leading-snug text-ink">
                {row.title}
              </div>
              <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-[12px] text-ink-muted">
                <span className="font-mono text-[11.5px]">{row.product_id}</span>
                {row.category_path && (
                  <>
                    <span>·</span>
                    <span>{row.category_path}</span>
                  </>
                )}
              </div>
            </div>
          </div>

          {/* RIGHT COLUMN: Shopee Candidate Product (multi-image lazy PDP) */}
          <div className="flex flex-col gap-3 p-4 sm:p-5">
            <div className="flex items-center justify-between gap-2">
              <div className="flex min-w-0 items-center gap-2">
                <span className="inline-block h-2 w-2 shrink-0 rounded-full bg-brand" />
                <span className="truncate text-[12.5px] font-semibold text-brand">
                  Sản phẩm Shopee · {cand.is_mall ? 'Shopee Mall' : cand.shop_name || 'Affiliate'}
                </span>
              </div>
              <div className="flex shrink-0 items-center gap-2.5">
                {loadingShopeeImages && (
                  <LoaderCircle className="h-3.5 w-3.5 animate-spin text-brand" />
                )}
                <span className="font-mono text-[12px] font-semibold text-blue-700 tabular-nums">
                  Khớp {confidencePct}%
                </span>
                <span
                  className="font-mono text-[12px] font-semibold text-ink-muted tabular-nums"
                  data-testid="compare-shopee-counter"
                >
                  {shopeeImages.length > 0 ? `Ảnh ${safeShopeeIdx + 1}/${shopeeImages.length}` : '0/0'}
                </span>
              </div>
            </div>

            <div className="relative aspect-square w-full overflow-hidden rounded-xl border border-line bg-surface-subtle">
              <MediaThumb
                src={currentShopeeImg}
                alt={cand.title}
                className="h-full w-full bg-surface-subtle object-contain"
              />
              {shopeeImages.length > 1 && (
                <>
                  <button
                    type="button"
                    aria-label="Ảnh Shopee trước"
                    data-testid="compare-shopee-prev"
                    onClick={() =>
                      setShopeeImgIdx(
                        (i) => (i - 1 + shopeeImages.length) % shopeeImages.length
                      )
                    }
                    className="absolute left-2.5 top-1/2 flex h-9 w-9 -translate-y-1/2 items-center justify-center rounded-full bg-black/55 text-white shadow transition-colors hover:bg-black/80"
                  >
                    <ChevronLeft className="h-5 w-5" />
                  </button>
                  <button
                    type="button"
                    aria-label="Ảnh Shopee tiếp"
                    data-testid="compare-shopee-next"
                    onClick={() => setShopeeImgIdx((i) => (i + 1) % shopeeImages.length)}
                    className="absolute right-2.5 top-1/2 flex h-9 w-9 -translate-y-1/2 items-center justify-center rounded-full bg-black/55 text-white shadow transition-colors hover:bg-black/80"
                  >
                    <ChevronRight className="h-5 w-5" />
                  </button>
                </>
              )}
            </div>

            {shopeeImages.length > 1 && (
              <div className="flex gap-2 overflow-x-auto pb-1">
                {shopeeImages.map((url, idx) => {
                  const active = idx === safeShopeeIdx
                  return (
                    <button
                      key={`sp_${url}_${idx}`}
                      type="button"
                      onClick={() => setShopeeImgIdx(idx)}
                      className={cn(
                        'relative h-14 w-14 shrink-0 overflow-hidden rounded-lg border-2 transition-all',
                        active
                          ? 'border-brand ring-2 ring-brand/20'
                          : 'border-line opacity-75 hover:opacity-100'
                      )}
                    >
                      <img
                        src={url}
                        alt={`Ảnh Shopee ${idx + 1}`}
                        referrerPolicy="no-referrer"
                        className="h-full w-full object-cover"
                      />
                      <span className="absolute bottom-0.5 right-0.5 rounded bg-black/70 px-1 font-mono text-[9.5px] text-white">
                        {idx + 1}
                      </span>
                    </button>
                  )
                })}
              </div>
            )}

            <div className="rounded-xl border border-line-subtle bg-surface-subtle/50 p-3">
              <div className="flex items-start justify-between gap-2">
                <div className="line-clamp-2 text-[13.5px] font-semibold leading-snug text-ink">
                  {cand.title}
                </div>
                {safeOfferLink && (
                  <a
                    href={safeOfferLink}
                    target="_blank"
                    rel="noopener noreferrer"
                    aria-label="Mở link sản phẩm Shopee"
                    title="Mở trang sản phẩm trên Shopee"
                    className="mt-0.5 shrink-0 text-ink-muted transition-colors hover:text-brand"
                  >
                    <ExternalLink className="h-4 w-4" />
                  </a>
                )}
              </div>

              <div className="mt-2 flex flex-wrap items-baseline gap-x-3.5 gap-y-1 font-mono tabular-nums">
                <span className="text-[14.5px] font-bold text-[#EE4D2D]">
                  {fmtVndFull(cand.price_vnd)}
                </span>
                <span
                  className={cn(
                    'text-[12.5px] font-semibold',
                    cand.comm_rate > 0 ? 'text-emerald-700' : 'text-ink-muted'
                  )}
                >
                  HH {cand.comm_rate.toFixed(1)}%
                  {estCommissionVnd > 0 ? ` (+${fmtVndFull(estCommissionVnd)}/đơn)` : ''}
                </span>
                <span className="text-[12px] text-ink-muted">
                  Bán {fmtCompact(cand.sold_count)}
                </span>
                <span className="inline-flex items-center gap-0.5 text-[12px] text-ink-secondary">
                  <Star className="h-3 w-3 fill-amber-400 text-amber-400" />
                  {(cand.rating_star || 0).toFixed(1)}
                </span>
              </div>

              {/* Quick Candidate Switcher (#1, #2, #3...) */}
              {candidateList.length > 1 && (
                <div className="mt-2.5 flex flex-wrap items-center gap-1.5 border-t border-line-subtle pt-2.5 text-[11.5px]">
                  <span className="text-ink-muted">SP gợi ý:</span>
                  {candidateList.map((c, idx) => {
                    const isCurrent = idx === activeCandIdx
                    return (
                      <button
                        key={candidateKey(c)}
                        type="button"
                        data-testid={`compare-cand-pill-${idx}`}
                        onClick={() => setActiveCandIdx(idx)}
                        className={cn(
                          'rounded-md border px-2 py-0.5 font-mono text-[11px] transition-colors',
                          isCurrent
                            ? 'border-brand bg-brand-soft font-semibold text-brand'
                            : 'border-line bg-surface text-ink-secondary hover:bg-surface-hover'
                        )}
                      >
                        #{idx + 1} · {fmtVndFull(c.price_vnd)} · HH {c.comm_rate.toFixed(1)}%
                      </button>
                    )
                  })}
                </div>
              )}
            </div>
          </div>
        </div>

        {/* Footer (1:1 V2 :5178) */}
        <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-t border-line bg-surface-subtle/50 px-5 py-3.5">
          <div className="flex flex-wrap items-center gap-2">
            {cand.match_id ? (
              <Button
                size="sm"
                variant="ghost"
                loading={rejectLoading}
                onClick={() => void onReject(cand.match_id!)}
              >
                <Ban className="h-3.5 w-3.5" /> Bỏ qua
              </Button>
            ) : (
              <span className="text-[12.5px] text-ink-muted">
                Đối chiếu kỹ hình ảnh thực tế trước khi chọn sản phẩm Shopee.
              </span>
            )}
          </div>

          <div className="flex items-center gap-2">
            <Button variant="secondary" onClick={onClose}>
              Đóng
            </Button>
            {cand.match_id && (
              <Button
                variant="primary"
                loading={confirmLoading}
                onClick={() => void onConfirm(cand.match_id!)}
              >
                <Check className="h-3.5 w-3.5" /> Chọn sản phẩm này
              </Button>
            )}
          </div>
        </div>
      </div>
    </div>,
    document.body
  )
}
