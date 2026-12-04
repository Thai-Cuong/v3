import React from 'react'
import { CheckCircle2, Clock, ExternalLink, ShoppingBag } from 'lucide-react'
import type {
  PublishJobTransitionItem,
  PublishProductItem,
} from '@/api/queries/publishing'
import { fmtShortDateTime, fmtVndFull } from '@/shared/format'
import { safeExternalHttpUrl } from '@/shared/url'
import { MediaThumb } from '@/shared/ui'
import { formatPublishStepLabel, publishStatusMeta } from './publishingHelpers'

export function DryRunStepsBanner({ steps }: { steps: string[] }) {
  if (!steps.length) return null
  return (
    <div className="rounded-xl border border-blue-200 bg-blue-50/60 p-4">
      <div className="flex items-center gap-2 text-[13px] font-semibold text-blue-900">
        <CheckCircle2 className="h-4 w-4 text-blue-600" />
        Báo cáo Chạy thử
      </div>
      <ul className="mt-2 space-y-1 text-[12.5px] text-blue-800">
        {steps.map((step, idx) => (
          <li key={idx} className="flex items-center gap-2 text-[12.5px]">
            <span className="h-1.5 w-1.5 rounded-full bg-blue-500" />
            {formatPublishStepLabel(step)}
          </li>
        ))}
      </ul>
    </div>
  )
}

export function JobProductsSection({ products }: { products: PublishProductItem[] }) {
  return (
    <div className="rounded-xl border border-line bg-surface p-4">
      <div className="flex items-center justify-between gap-2">
        <span className="inline-flex items-center gap-1.5 text-[12.5px] font-semibold text-ink">
          <ShoppingBag className="h-3.5 w-3.5 text-ink-muted" />
          Sản phẩm gắn giỏ ({products.length})
        </span>
        {products.length > 0 && (
          <span className="text-[11.5px] text-ink-muted">
            Hiển thị trong giỏ Shopee Video
          </span>
        )}
      </div>

      {products.length === 0 ? (
        <div className="mt-2.5 rounded-lg border border-dashed border-line bg-surface-subtle/40 px-3.5 py-4 text-center text-[12.5px] text-ink-muted">
          Bài này không gắn sản phẩm giỏ hàng.
        </div>
      ) : (
        <div className="mt-3 divide-y divide-line-subtle rounded-lg border border-line-subtle">
          {products.map((prod, idx) => {
            const price = prod.price_vnd ?? 0
            const commRate = prod.comm_rate ?? 0
            const estComm = Math.round((price * commRate) / 100)
            const safeProdLink = safeExternalHttpUrl(prod.offer_link)
            return (
              <div
                key={`${prod.shop_id}:${prod.item_id}_${idx}`}
                className="flex items-center gap-3 p-3"
              >
                <div className="relative h-14 w-14 shrink-0 overflow-hidden rounded-lg border border-line">
                  <MediaThumb
                    src={prod.image_url || ''}
                    alt={prod.title || prod.item_id}
                    className="h-full w-full"
                  />
                  <span className="absolute left-0 top-0 rounded-br bg-black/70 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-white">
                    #{idx + 1}
                  </span>
                </div>
                <div className="min-w-0 flex-1">
                  <div className="line-clamp-2 text-[13px] font-semibold leading-snug text-ink">
                    {prod.custom_name || prod.title || `SP #${prod.item_id}`}
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-0.5 text-[11.5px] text-ink-muted">
                    {prod.shop_name && <span>{prod.shop_name}</span>}
                    {prod.item_id && (
                      <span className="font-mono text-ink-faint">ID #{prod.item_id}</span>
                    )}
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-3 font-mono text-[12px] tabular-nums">
                    {price > 0 && (
                      <span className="font-semibold text-ink">{fmtVndFull(price)}</span>
                    )}
                    {commRate > 0 && (
                      <span className="font-semibold text-emerald-700">
                        HH {commRate}%
                        {estComm > 0 ? ` (~${fmtVndFull(estComm)})` : ''}
                      </span>
                    )}
                  </div>
                </div>
                {safeProdLink && (
                  <button
                    type="button"
                    title="Mở sản phẩm trên Shopee"
                    onClick={() => window.open(safeProdLink, '_blank', 'noopener,noreferrer')}
                    className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-line text-ink-muted transition-colors hover:bg-surface-subtle hover:text-brand"
                  >
                    <ExternalLink className="h-3.5 w-3.5" />
                  </button>
                )}
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}

export function JobTransitionsSection({
  transitions,
}: {
  transitions: PublishJobTransitionItem[]
}) {
  if (transitions.length === 0) return null
  return (
    <div className="rounded-xl border border-line bg-surface p-4">
      <div className="flex items-center gap-1.5 text-[12.5px] font-semibold text-ink">
        <Clock className="h-3.5 w-3.5 text-ink-muted" />
        Lịch sử trạng thái ({transitions.length})
      </div>
      <div className="mt-2 divide-y divide-line-subtle">
        {transitions.map((tr) => (
          <div
            key={tr.id}
            className="flex flex-wrap items-center justify-between gap-2 py-2 text-[12px]"
          >
            <div className="min-w-0 flex-1">
              <span className="text-ink-muted">
                {tr.from_status ? publishStatusMeta(tr.from_status).label : 'Tạo mới'}
              </span>
              <span className="mx-1.5 text-ink-faint">→</span>
              <span className="font-semibold text-ink">
                {publishStatusMeta(tr.to_status).label}
              </span>
              {tr.checkpoint && (
                <span className="ml-2 rounded bg-surface-subtle px-1.5 py-0.5 text-[11px] text-ink-muted">
                  {formatPublishStepLabel(tr.checkpoint)}
                </span>
              )}
              {tr.note && <div className="mt-0.5 text-ink-muted">{tr.note}</div>}
            </div>
            <span className="font-mono text-[11.5px] text-ink-muted">
              {fmtShortDateTime(tr.created_at)}
            </span>
          </div>
        ))}
      </div>
    </div>
  )
}
