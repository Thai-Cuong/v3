import React, { useEffect, useMemo, useState } from 'react'
import {
  Check,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  LoaderCircle,
  Percent,
  ShieldCheck,
  Star,
  X,
} from 'lucide-react'
import {
  fetchShopeeItemImages,
  type MatchedShopeeItem,
  type MatchingTableRow,
} from '@/api/queries/matching'
import { Button, Dialog, MediaThumb, StatusText } from '@/components/ui'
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

function dedupeUrls(urls: (string | null | undefined)[]): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const raw of urls) {
    if (typeof raw !== 'string') continue
    const trimmed = raw.trim()
    if (!trimmed || seen.has(trimmed)) continue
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

  // Lazy fetch full Shopee PDP album when candidate has <= 1 image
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

  const currentTiktokImg = tiktokImages[tiktokImgIdx] || tiktokImages[0] || ''
  const currentShopeeImg = shopeeImages[shopeeImgIdx] || shopeeImages[0] || ''

  return (
    <Dialog
      open={Boolean(state)}
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      title="Soi so sánh TikTok ↔ Shopee"
      description="Lật từng ảnh sản phẩm TikTok và album ảnh sản phẩm Shopee để kiểm tra khớp chính xác."
      size="xl"
      footer={
        cand && (
          <>
            <Button variant="secondary" onClick={onClose}>
              Đóng
            </Button>
            {cand.match_id && (
              <>
                <Button
                  variant="danger"
                  loading={rejectLoading}
                  onClick={() => void onReject(cand.match_id!)}
                >
                  <X className="h-4 w-4" /> Loại bỏ
                </Button>
                <Button
                  variant="primary"
                  loading={confirmLoading}
                  onClick={() => void onConfirm(cand.match_id!)}
                >
                  <Check className="h-4 w-4" /> Xác nhận ghép
                </Button>
              </>
            )}
          </>
        )
      }
    >
      {row && cand && (
        <div className="flex flex-col gap-4" data-testid="matching-compare-modal">
          {/* Quick candidate switcher */}
          {candidateList.length > 1 && (
            <div className="flex flex-wrap items-center gap-1.5 rounded-lg border border-line bg-surface-subtle/50 px-3 py-2">
              <span className="mr-1 text-[12px] font-medium text-ink-muted">Ứng viên:</span>
              {candidateList.map((item, idx) => (
                <button
                  key={candidateKey(item)}
                  type="button"
                  data-testid={`compare-cand-pill-${idx}`}
                  onClick={() => setActiveCandIdx(idx)}
                  className={cn(
                    'rounded-md border px-2.5 py-1 text-[12px] font-semibold transition-colors',
                    idx === activeCandIdx
                      ? 'border-brand bg-brand text-white'
                      : 'border-line bg-surface text-ink-secondary hover:border-line-strong'
                  )}
                >
                  #{idx + 1} · {item.comm_rate.toFixed(1)}%
                </button>
              ))}
            </div>
          )}

          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            {/* Left: TikTok source product carousel */}
            <div className="flex flex-col gap-3 rounded-xl border border-line bg-surface-subtle/40 p-4">
              <div className="flex items-center justify-between">
                <span className="rounded-md bg-slate-900 px-2 py-0.5 text-[11px] font-semibold text-white">
                  TikTok Nguồn
                </span>
                <span className="font-mono text-[11.5px] text-ink-muted" data-testid="compare-tiktok-counter">
                  {tiktokImages.length > 0 ? `${tiktokImgIdx + 1}/${tiktokImages.length}` : '0/0'}
                </span>
              </div>

              <div className="relative aspect-square w-full overflow-hidden rounded-lg border border-line bg-surface">
                <MediaThumb
                  src={currentTiktokImg}
                  alt={row.title}
                  className="h-full w-full bg-surface object-contain"
                />
                {tiktokImages.length > 1 && (
                  <>
                    <button
                      type="button"
                      aria-label="Ảnh TikTok trước"
                      data-testid="compare-tiktok-prev"
                      onClick={() =>
                        setTiktokImgIdx((i) => (i - 1 + tiktokImages.length) % tiktokImages.length)
                      }
                      className="absolute left-2 top-1/2 flex h-8 w-8 -translate-y-1/2 items-center justify-center rounded-full border border-line bg-white/90 text-ink shadow hover:bg-white"
                    >
                      <ChevronLeft className="h-4 w-4" />
                    </button>
                    <button
                      type="button"
                      aria-label="Ảnh TikTok tiếp"
                      data-testid="compare-tiktok-next"
                      onClick={() => setTiktokImgIdx((i) => (i + 1) % tiktokImages.length)}
                      className="absolute right-2 top-1/2 flex h-8 w-8 -translate-y-1/2 items-center justify-center rounded-full border border-line bg-white/90 text-ink shadow hover:bg-white"
                    >
                      <ChevronRight className="h-4 w-4" />
                    </button>
                  </>
                )}
              </div>

              {tiktokImages.length > 1 && (
                <div className="flex gap-1.5 overflow-x-auto pb-0.5">
                  {tiktokImages.map((url, idx) => (
                    <button
                      key={`${url}_${idx}`}
                      type="button"
                      onClick={() => setTiktokImgIdx(idx)}
                      className={cn(
                        'h-11 w-11 shrink-0 overflow-hidden rounded-md border-2',
                        idx === tiktokImgIdx ? 'border-slate-900' : 'border-line'
                      )}
                    >
                      <MediaThumb src={url} alt={`TikTok ${idx + 1}`} className="h-full w-full" />
                    </button>
                  ))}
                </div>
              )}

              <div>
                <div className="text-[14px] font-semibold leading-snug text-ink">{row.title}</div>
                {row.anchor_keyword && (
                  <div className="mt-1 text-[12px] text-ink-muted">
                    Từ khóa gợi ý: <strong className="text-ink-secondary">{row.anchor_keyword}</strong>
                  </div>
                )}
                {row.category_path && (
                  <div className="mt-0.5 text-[11.5px] text-ink-muted">{row.category_path}</div>
                )}
              </div>
            </div>

            {/* Right: Shopee candidate multi-image carousel */}
            <div className="flex flex-col gap-3 rounded-xl border border-brand-border bg-brand-soft/15 p-4">
              <div className="flex items-center justify-between gap-2">
                <span className="inline-flex items-center gap-1 rounded-md bg-brand px-2 py-0.5 text-[11px] font-semibold text-white">
                  {cand.is_mall && <ShieldCheck className="h-3 w-3" />}
                  Shopee {cand.is_mall ? 'Mall' : 'Affiliate'}
                </span>
                <div className="flex items-center gap-2">
                  {loadingShopeeImages && (
                    <LoaderCircle className="h-3.5 w-3.5 animate-spin text-brand" />
                  )}
                  <span
                    className="font-mono text-[11.5px] text-ink-muted"
                    data-testid="compare-shopee-counter"
                  >
                    {shopeeImages.length > 0 ? `${shopeeImgIdx + 1}/${shopeeImages.length}` : '0/0'}
                  </span>
                  <StatusText
                    tone={
                      cand.status === 'CONFIRMED'
                        ? 'success'
                        : cand.status === 'REJECTED'
                          ? 'danger'
                          : 'warning'
                    }
                  >
                    {cand.status === 'CONFIRMED'
                      ? 'Đã duyệt'
                      : cand.status === 'REJECTED'
                        ? 'Đã loại'
                        : `Độ khớp ${confidencePct}%`}
                  </StatusText>
                </div>
              </div>

              <div className="relative aspect-square w-full overflow-hidden rounded-lg border border-line bg-surface">
                <MediaThumb
                  src={currentShopeeImg}
                  alt={cand.title}
                  className="h-full w-full bg-surface object-contain"
                />
                {shopeeImages.length > 1 && (
                  <>
                    <button
                      type="button"
                      aria-label="Ảnh Shopee trước"
                      data-testid="compare-shopee-prev"
                      onClick={() =>
                        setShopeeImgIdx((i) => (i - 1 + shopeeImages.length) % shopeeImages.length)
                      }
                      className="absolute left-2 top-1/2 flex h-8 w-8 -translate-y-1/2 items-center justify-center rounded-full border border-line bg-white/90 text-ink shadow hover:bg-white"
                    >
                      <ChevronLeft className="h-4 w-4" />
                    </button>
                    <button
                      type="button"
                      aria-label="Ảnh Shopee tiếp"
                      data-testid="compare-shopee-next"
                      onClick={() => setShopeeImgIdx((i) => (i + 1) % shopeeImages.length)}
                      className="absolute right-2 top-1/2 flex h-8 w-8 -translate-y-1/2 items-center justify-center rounded-full border border-line bg-white/90 text-ink shadow hover:bg-white"
                    >
                      <ChevronRight className="h-4 w-4" />
                    </button>
                  </>
                )}
              </div>

              {shopeeImages.length > 1 && (
                <div className="flex gap-1.5 overflow-x-auto pb-0.5">
                  {shopeeImages.map((url, idx) => (
                    <button
                      key={`${url}_${idx}`}
                      type="button"
                      onClick={() => setShopeeImgIdx(idx)}
                      className={cn(
                        'h-11 w-11 shrink-0 overflow-hidden rounded-md border-2',
                        idx === shopeeImgIdx ? 'border-brand' : 'border-line'
                      )}
                    >
                      <MediaThumb src={url} alt={`Shopee ${idx + 1}`} className="h-full w-full" />
                    </button>
                  ))}
                </div>
              )}

              <div>
                <div className="text-[14px] font-semibold leading-snug text-ink">{cand.title}</div>
                <div className="mt-2 grid grid-cols-2 gap-2 text-[12.5px]">
                  <div className="rounded-lg border border-line bg-surface px-2.5 py-1.5">
                    <div className="text-[11px] text-ink-muted">Giá bán</div>
                    <div className="font-mono font-bold text-brand tabular-nums">
                      {fmtVndFull(cand.price_vnd)}
                    </div>
                  </div>
                  <div className="rounded-lg border border-line bg-surface px-2.5 py-1.5">
                    <div className="text-[11px] text-ink-muted">Hoa hồng</div>
                    <div className="inline-flex items-center gap-1 font-mono font-bold text-emerald-700 tabular-nums">
                      <Percent className="h-3 w-3" />
                      {cand.comm_rate.toFixed(1)}%
                      {estCommissionVnd > 0 && (
                        <span className="text-[11px] font-normal text-ink-muted">
                          (~{fmtVndFull(estCommissionVnd)})
                        </span>
                      )}
                    </div>
                  </div>
                </div>

                <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11.5px] text-ink-muted">
                  <span className="inline-flex items-center gap-1">
                    <Star className="h-3 w-3 fill-amber-400 text-amber-400" />
                    {cand.rating_star.toFixed(1)} · Đã bán {fmtCompact(cand.sold_count)}
                  </span>
                  {cand.shop_name && <span className="truncate">{cand.shop_name}</span>}
                </div>

                {(() => {
                  const safeOfferLink = safeExternalHttpUrl(cand.offer_link)
                  if (!safeOfferLink) return null
                  return (
                    <a
                      href={safeOfferLink}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="mt-2 inline-flex items-center gap-1 text-[12px] font-medium text-brand hover:underline"
                    >
                      <ExternalLink className="h-3.5 w-3.5" /> Mở link sản phẩm Shopee
                    </a>
                  )
                })()}
              </div>
            </div>
          </div>
        </div>
      )}
    </Dialog>
  )
}
