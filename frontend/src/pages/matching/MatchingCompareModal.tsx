import React from 'react'
import { Check, ExternalLink, Percent, ShieldCheck, Star, X } from 'lucide-react'
import type { MatchedShopeeItem, MatchingTableRow } from '@/api/queries/matching'
import { Button, Dialog, MediaThumb, StatusText } from '@/components/ui'
import { fmtCompact, fmtVndFull } from '@/shared/format'
import { safeExternalHttpUrl } from '@/shared/url'

export const MAX_SELECTED_SHOPEE = 5

export interface CompareModalState {
  row: MatchingTableRow
  candidate: MatchedShopeeItem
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
  const cand = state?.candidate ?? null

  const confidencePct = cand ? Math.round((cand.confidence <= 1 ? cand.confidence * 100 : cand.confidence)) : 0
  const estCommissionVnd =
    cand && cand.price_vnd > 0 && cand.comm_rate > 0
      ? Math.round((cand.price_vnd * cand.comm_rate) / 100)
      : 0

  return (
    <Dialog
      open={Boolean(state)}
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      title="So sánh sản phẩm TikTok ↔ Shopee"
      description="Kiểm tra kỹ hình ảnh, tên sản phẩm, giá bán và hoa hồng trước khi xác nhận hoặc loại bỏ."
      size="lg"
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
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          {/* Left: TikTok source product */}
          <div className="flex flex-col gap-3 rounded-xl border border-line bg-surface-subtle/40 p-4">
            <div className="flex items-center justify-between">
              <span className="rounded-md bg-slate-900 px-2 py-0.5 text-[11px] font-semibold text-white">
                TikTok Nguồn
              </span>
              <span className="font-mono text-[11px] text-ink-muted">ID: {String(row.product_id)}</span>
            </div>

            <div className="aspect-square w-full overflow-hidden rounded-lg border border-line bg-surface">
              <MediaThumb
                src={row.images?.[row.selected_image_index] || row.cover_url}
                alt={row.title}
                className="h-full w-full object-contain bg-surface"
              />
            </div>

            <div>
              <div className="text-[14px] font-semibold leading-snug text-ink">{row.title}</div>
              {row.anchor_keyword && (
                <div className="mt-1 text-[12px] text-ink-muted">
                  Từ khóa neo: <strong className="text-ink-secondary">{row.anchor_keyword}</strong>
                </div>
              )}
              {row.category_path && (
                <div className="mt-0.5 text-[11.5px] text-ink-muted">{row.category_path}</div>
              )}
            </div>
          </div>

          {/* Right: Shopee candidate */}
          <div className="flex flex-col gap-3 rounded-xl border border-brand-border bg-brand-soft/15 p-4">
            <div className="flex items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1 rounded-md bg-brand px-2 py-0.5 text-[11px] font-semibold text-white">
                {cand.is_mall && <ShieldCheck className="h-3 w-3" />}
                Shopee {cand.is_mall ? 'Mall' : 'Affiliate'}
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

            <div className="aspect-square w-full overflow-hidden rounded-lg border border-line bg-surface">
              <MediaThumb
                src={cand.image_url}
                alt={cand.title}
                className="h-full w-full object-contain bg-surface"
              />
            </div>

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
                <span className="font-mono">
                  item_id: {String(cand.item_id)} · shop_id: {String(cand.shop_id)}
                </span>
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
      )}
    </Dialog>
  )
}
