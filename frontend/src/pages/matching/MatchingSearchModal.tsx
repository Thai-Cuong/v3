import React, { useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  Check,
  Crop,
  Database,
  Image as ImageIcon,
  Percent,
  RefreshCw,
  RotateCcw,
  Search,
  Sparkles,
  Star,
  Type,
} from 'lucide-react'
import {
  useRefreshProductMedia,
  useSaveProductMatches,
  useSearchMatchingProducts,
  type CropBoxSchema,
  type MatchedShopeeItem,
  type MatchingTableRow,
  type SaveMatchShopeeItem,
} from '@/api/queries/matching'
import { Button, Dialog, Input, MediaThumb, SegmentedControl, StatusText } from '@/components/ui'
import { useStudio } from '@/shared/context'
import { cn, fmtCompact, fmtVndFull } from '@/shared/format'
import { MAX_SELECTED_SHOPEE } from './MatchingCompareModal'

export type ModalSearchMode = 'hybrid' | 'image' | 'text'

const DEFAULT_CROP: CropBoxSchema = { x: 0, y: 0, w: 1, h: 1 }
const PLACEHOLDER_SHOP_ICON_SUBSTR = '6805474799129724943shopify.png'

function filterValidProductImages(rawImages: unknown, coverUrl?: string | null): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  const pushValid = (u: unknown) => {
    if (typeof u !== 'string') return
    const trimmed = u.trim()
    if (!trimmed || trimmed.includes(PLACEHOLDER_SHOP_ICON_SUBSTR) || seen.has(trimmed)) return
    seen.add(trimmed)
    out.push(trimmed)
  }
  if (Array.isArray(rawImages)) {
    for (const item of rawImages) pushValid(item)
  }
  if (out.length === 0) {
    pushValid(coverUrl)
  }
  return out
}

function clamp01(n: number): number {
  if (!Number.isFinite(n)) return 0
  return Math.max(0, Math.min(1, Number(n.toFixed(4))))
}

function parseCropBox(raw: Record<string, unknown> | null | undefined): CropBoxSchema {
  if (!raw) return DEFAULT_CROP
  const x = clamp01(Number(raw.x ?? 0))
  const y = clamp01(Number(raw.y ?? 0))
  const w = Math.max(0.05, clamp01(Number(raw.w ?? 1)))
  const h = Math.max(0.05, clamp01(Number(raw.h ?? 1)))
  return { x, y, w: Math.min(w, 1 - x), h: Math.min(h, 1 - y) }
}

function itemKey(item: { item_id: string; shop_id: string }): string {
  return `${String(item.shop_id)}:${String(item.item_id)}`
}

function toSaveItem(item: MatchedShopeeItem): SaveMatchShopeeItem {
  return {
    item_id: String(item.item_id),
    shop_id: String(item.shop_id),
    title: item.title || '',
    price_vnd: Number(item.price_vnd || 0),
    comm_rate: Number(item.comm_rate || 0),
    sold_count: Number(item.sold_count || 0),
    rating_star: Number(item.rating_star || 0),
    image_url: item.image_url || '',
    offer_link: item.offer_link || '',
    shop_name: item.shop_name || '',
    is_mall: Boolean(item.is_mall),
    confidence: Number(item.confidence || 1),
  }
}

export function MatchingSearchModal({
  row,
  onClose,
}: {
  row: MatchingTableRow | null
  onClose: () => void
}) {
  const { pushToast } = useStudio()
  const searchMut = useSearchMatchingProducts()
  const saveMut = useSaveProductMatches()
  const refreshMediaMut = useRefreshProductMedia()

  const [mode, setMode] = useState<ModalSearchMode>('hybrid')
  const [keyword, setKeyword] = useState('')
  const [imageIndex, setImageIndex] = useState(0)
  const [cropBox, setCropBox] = useState<CropBoxSchema>(DEFAULT_CROP)
  const [candidates, setCandidates] = useState<MatchedShopeeItem[]>([])
  const [cacheHit, setCacheHit] = useState(false)
  const [selectedMap, setSelectedMap] = useState<Record<string, MatchedShopeeItem>>({})
  const [limitWarning, setLimitWarning] = useState('')
  const [refreshedImages, setRefreshedImages] = useState<string[] | null>(null)
  const [imgLoadError, setImgLoadError] = useState(false)

  // Interactive crop drag state
  const imgStageRef = useRef<HTMLDivElement>(null)
  const [dragOrigin, setDragOrigin] = useState<{ x: number; y: number } | null>(null)

  const images = useMemo(() => {
    if (!row) return []
    if (refreshedImages !== null) return refreshedImages
    return filterValidProductImages(row.images, row.cover_url)
  }, [row, refreshedImages])

  useEffect(() => {
    if (!row) return
    setMode('hybrid')
    setKeyword(row.anchor_keyword || row.title || '')
    setImageIndex(row.selected_image_index || 0)
    setCropBox(parseCropBox(row.crop_box))
    setCacheHit(false)
    setLimitWarning('')
    setRefreshedImages(null)
    setImgLoadError(false)

    const existing = Array.isArray(row.matches) ? row.matches : []
    setCandidates(existing)
    const initialSel: Record<string, MatchedShopeeItem> = {}
    for (const m of existing.filter((x) => x.status === 'CONFIRMED').slice(0, MAX_SELECTED_SHOPEE)) {
      initialSel[itemKey(m)] = m
    }
    setSelectedMap(initialSel)
  }, [row])

  const selectedList = useMemo(() => Object.values(selectedMap), [selectedMap])
  const atLimit = selectedList.length >= MAX_SELECTED_SHOPEE
  const activeImageUrl = images[imageIndex] || images[0] || ''
  const isCustomCrop = cropBox.x > 0 || cropBox.y > 0 || cropBox.w < 1 || cropBox.h < 1

  useEffect(() => {
    setImgLoadError(false)
  }, [activeImageUrl, row?.product_id])

  const handleRefreshMedia = async () => {
    if (!row) return
    try {
      const res = await refreshMediaMut.mutateAsync(row.product_id)
      const nextImages = filterValidProductImages(res?.images, res?.cover_url)
      setRefreshedImages(nextImages)
      setImageIndex(0)
      setImgLoadError(false)
      setCropBox(DEFAULT_CROP)
      if (nextImages.length > 0) {
        pushToast('success', `Đã làm mới ${nextImages.length} ảnh sản phẩm từ video gốc.`)
      } else {
        pushToast('warning', 'Không tìm thấy ảnh sản phẩm mới từ video gốc.')
      }
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : String(err))
    }
  }

  const getRelativePoint = (clientX: number, clientY: number) => {
    const el = imgStageRef.current
    if (!el) return { x: 0, y: 0 }
    const rect = el.getBoundingClientRect()
    if (rect.width <= 0 || rect.height <= 0) return { x: 0, y: 0 }
    return {
      x: clamp01((clientX - rect.left) / rect.width),
      y: clamp01((clientY - rect.top) / rect.height),
    }
  }

  const handleStageMouseDown = (e: React.MouseEvent<HTMLDivElement>) => {
    e.preventDefault()
    const pt = getRelativePoint(e.clientX, e.clientY)
    setDragOrigin(pt)
    setCropBox({ x: pt.x, y: pt.y, w: 0.05, h: 0.05 })
  }

  const handleStageMouseMove = (e: React.MouseEvent<HTMLDivElement>) => {
    if (!dragOrigin) return
    const pt = getRelativePoint(e.clientX, e.clientY)
    const x = Math.min(dragOrigin.x, pt.x)
    const y = Math.min(dragOrigin.y, pt.y)
    const w = Math.max(0.05, Math.abs(pt.x - dragOrigin.x))
    const h = Math.max(0.05, Math.abs(pt.y - dragOrigin.y))
    setCropBox({
      x: clamp01(x),
      y: clamp01(y),
      w: clamp01(Math.min(w, 1 - x)),
      h: clamp01(Math.min(h, 1 - y)),
    })
  }

  const handleStageMouseUp = () => {
    if (dragOrigin) {
      setDragOrigin(null)
    }
  }

  const handleSearch = async () => {
    if (!row) return
    try {
      const res = await searchMut.mutateAsync({
        product_id: row.product_id,
        mode,
        keyword: keyword.trim(),
        image_url: activeImageUrl,
        image_index: imageIndex,
        crop_box: isCustomCrop ? cropBox : null,
        limit: 20,
      })
      setCandidates(Array.isArray(res?.candidates) ? res.candidates : [])
      setCacheHit(Boolean(res?.cached))
      pushToast(
        'info',
        res?.cached
          ? `Tìm thấy ${res.candidates?.length ?? 0} sản phẩm từ redis-cache (0 quota).`
          : `Tìm thấy ${res.candidates?.length ?? 0} sản phẩm Shopee.`
      )
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : String(err))
    }
  }

  const toggleSelectCandidate = (cand: MatchedShopeeItem) => {
    const key = itemKey(cand)
    if (selectedMap[key]) {
      setSelectedMap((prev) => {
        const next = { ...prev }
        delete next[key]
        return next
      })
      setLimitWarning('')
      return
    }
    if (Object.keys(selectedMap).length >= MAX_SELECTED_SHOPEE) {
      const msg = 'Tối đa 5 sản phẩm Shopee cho mỗi sản phẩm TikTok'
      setLimitWarning(msg)
      pushToast('warning', msg)
      return
    }
    setLimitWarning('')
    setSelectedMap((prev) => ({ ...prev, [key]: cand }))
  }

  const handleSaveMatches = async () => {
    if (!row) return
    if (selectedList.length > MAX_SELECTED_SHOPEE) {
      setLimitWarning('Tối đa 5 sản phẩm Shopee cho mỗi sản phẩm TikTok')
      return
    }
    try {
      const res = await saveMut.mutateAsync({
        productId: row.product_id,
        body: {
          items: selectedList.map(toSaveItem),
          crop_box: isCustomCrop ? cropBox : null,
          selected_image_index: imageIndex,
        },
      })
      pushToast(
        'success',
        `Đã lưu ${res.confirmed_count} sản phẩm Shopee cho sản phẩm TikTok ${row.product_id}.`
      )
      onClose()
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : String(err))
    }
  }

  return (
    <Dialog
      open={Boolean(row)}
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      title="Tìm & Ghép sản phẩm Shopee"
      description={
        row ? `Sản phẩm TikTok: ${row.title} (ID: ${String(row.product_id)})` : undefined
      }
      size="xl"
      footer={
        <div className="flex w-full flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2 text-[12.5px]">
            <span className="font-semibold text-ink">
              Đã chọn:{' '}
              <span className={cn('font-mono tabular-nums', atLimit ? 'text-brand' : 'text-ink')}>
                {selectedList.length}/{MAX_SELECTED_SHOPEE}
              </span>{' '}
              SP Shopee
            </span>
            {(atLimit || Boolean(limitWarning)) && (
              <span
                role="alert"
                data-testid="max-5-warning"
                className="inline-flex items-center gap-1 rounded-md border border-amber-200 bg-amber-50 px-2 py-0.5 text-[12px] font-medium text-amber-800"
              >
                <AlertTriangle className="h-3.5 w-3.5" />{' '}
                {limitWarning || 'Tối đa 5 sản phẩm Shopee cho mỗi sản phẩm TikTok'}
              </span>
            )}
          </div>
          <div className="flex items-center gap-2">
            <Button variant="secondary" onClick={onClose}>
              Hủy
            </Button>
            <Button
              variant="primary"
              loading={saveMut.isPending}
              onClick={() => void handleSaveMatches()}
            >
              <Check className="h-4 w-4" /> Lưu ghép ({selectedList.length}/{MAX_SELECTED_SHOPEE})
            </Button>
          </div>
        </div>
      }
    >
      {row && (
        <div className="grid grid-cols-1 gap-5 lg:grid-cols-[310px_1fr]">
          {/* Left: Interactive Crop Box & Search Controls */}
          <div className="flex flex-col gap-3">
            <div className="flex items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1.5 text-[12.5px] font-semibold text-ink">
                <Crop className="h-3.5 w-3.5 text-brand" /> Khoanh vùng ảnh tìm kiếm
              </span>
              <div className="flex items-center gap-2">
                {isCustomCrop && (
                  <button
                    type="button"
                    onClick={() => setCropBox(DEFAULT_CROP)}
                    className="inline-flex items-center gap-1 text-[11.5px] font-medium text-brand hover:underline"
                  >
                    <RotateCcw className="h-3 w-3" /> Toàn ảnh
                  </button>
                )}
                <button
                  type="button"
                  data-testid="refresh-product-media-btn"
                  disabled={refreshMediaMut.isPending}
                  onClick={() => void handleRefreshMedia()}
                  className="inline-flex items-center gap-1 rounded-md border border-line bg-surface px-2 py-0.5 text-[11.5px] font-medium text-ink-secondary transition-colors hover:border-brand/40 hover:text-brand disabled:opacity-50"
                  title="Lấy lại ảnh sản phẩm từ video TikTok gốc"
                >
                  <RefreshCw className={cn('h-3 w-3', refreshMediaMut.isPending && 'animate-spin')} />
                  Làm mới ảnh
                </button>
              </div>
            </div>

            <div
              ref={imgStageRef}
              data-testid="crop-image-stage"
              onMouseDown={handleStageMouseDown}
              onMouseMove={handleStageMouseMove}
              onMouseUp={handleStageMouseUp}
              onMouseLeave={handleStageMouseUp}
              className="relative aspect-square w-full cursor-crosshair select-none overflow-hidden rounded-xl border border-line bg-slate-950"
            >
              {activeImageUrl && !imgLoadError ? (
                <img
                  src={activeImageUrl}
                  alt={row.title}
                  referrerPolicy="no-referrer"
                  onLoad={() => setImgLoadError(false)}
                  onError={() => setImgLoadError(true)}
                  className="pointer-events-none h-full w-full bg-slate-900 object-contain"
                />
              ) : (
                <div className="flex h-full w-full flex-col items-center justify-center gap-2 bg-surface-subtle p-4 text-center text-ink-faint">
                  <ImageIcon className="h-7 w-7" />
                  <span className="text-[11.5px] text-ink-muted">Chưa tải được ảnh sản phẩm</span>
                </div>
              )}
              <div
                data-testid="crop-box-overlay"
                style={{
                  left: `${cropBox.x * 100}%`,
                  top: `${cropBox.y * 100}%`,
                  width: `${cropBox.w * 100}%`,
                  height: `${cropBox.h * 100}%`,
                }}
                className="pointer-events-none absolute border-2 border-brand bg-brand/15 shadow-[0_0_0_9999px_rgba(15,23,42,0.35)]"
              />
            </div>

            {(imgLoadError || images.length === 0) && (
              <div
                role="alert"
                data-testid="product-image-error-hint"
                className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50/80 px-2.5 py-2 text-[11.5px] leading-snug text-amber-900"
              >
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" />
                <span>
                  Ảnh sản phẩm không tải được (chủ shop có thể đã đổi ảnh) — bấm{' '}
                  <strong>«Làm mới ảnh»</strong> để lấy lại từ video gốc.
                </span>
              </div>
            )}

            <div className="flex items-center justify-between font-mono text-[11px] text-ink-muted">
              <span>
                x:{cropBox.x.toFixed(2)} y:{cropBox.y.toFixed(2)}
              </span>
              <span>
                w:{cropBox.w.toFixed(2)} h:{cropBox.h.toFixed(2)}
              </span>
            </div>

            {images.length > 1 && (
              <div className="flex flex-wrap gap-1.5">
                {images.map((url, idx) => (
                  <button
                    key={url + idx}
                    type="button"
                    onClick={() => setImageIndex(idx)}
                    className={cn(
                      'h-11 w-11 overflow-hidden rounded-lg border-2',
                      idx === imageIndex ? 'border-brand' : 'border-line'
                    )}
                  >
                    <MediaThumb src={url} alt={`Ảnh ${idx + 1}`} className="h-full w-full" />
                  </button>
                ))}
              </div>
            )}

            <div className="flex flex-col gap-2.5 rounded-xl border border-line bg-surface-subtle/50 p-3">
              <SegmentedControl
                value={mode}
                onChange={setMode}
                options={[
                  { value: 'hybrid', label: 'Hybrid' },
                  { value: 'image', label: 'Ảnh' },
                  { value: 'text', label: 'Từ khóa' },
                ]}
              />

              <Input
                aria-label="Từ khóa tìm sản phẩm Shopee"
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    e.preventDefault()
                    void handleSearch()
                  }
                }}
                placeholder="Nhập tên / từ khóa sản phẩm Shopee..."
              />

              <Button
                variant="primary"
                loading={searchMut.isPending}
                onClick={() => void handleSearch()}
              >
                {mode === 'image' ? (
                  <ImageIcon className="h-4 w-4" />
                ) : mode === 'text' ? (
                  <Type className="h-4 w-4" />
                ) : (
                  <Sparkles className="h-4 w-4" />
                )}
                Tìm trên Shopee
              </Button>
            </div>
          </div>

          {/* Right: Candidates Grid */}
          <div className="flex flex-col gap-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <span className="text-[13px] font-semibold text-ink">
                  Kết quả ứng viên ({candidates.length})
                </span>
                {cacheHit && (
                  <span
                    data-testid="redis-cache-badge"
                    className="inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-700"
                  >
                    <Database className="h-3 w-3" /> redis-cache · 0 quota
                  </span>
                )}
              </div>
              <span className="text-[12px] text-ink-muted">
                Chọn tối đa {MAX_SELECTED_SHOPEE} SP Shopee (ID 64-bit giữ nguyên dạng chuỗi)
              </span>
            </div>

            {candidates.length === 0 ? (
              <div className="flex flex-1 flex-col items-center justify-center rounded-xl border border-dashed border-line py-12 text-center">
                <Search className="mb-2 h-6 w-6 text-ink-faint" />
                <div className="text-[13.5px] font-semibold text-ink">Chưa có kết quả tìm kiếm</div>
                <p className="mt-1 max-w-sm text-[12.5px] text-ink-muted">
                  Khoanh vùng ảnh sản phẩm hoặc chỉnh từ khóa rồi bấm <strong>Tìm trên Shopee</strong>.
                </p>
              </div>
            ) : (
              <div className="grid max-h-[480px] grid-cols-1 gap-2.5 overflow-y-auto pr-1 sm:grid-cols-2">
                {candidates.map((cand) => {
                  const key = itemKey(cand)
                  const isSelected = Boolean(selectedMap[key])
                  const isDisabled = !isSelected && atLimit
                  const confPct = Math.round(
                    cand.confidence <= 1 ? cand.confidence * 100 : cand.confidence
                  )
                  return (
                    <button
                      key={key}
                      type="button"
                      aria-disabled={isDisabled}
                      aria-pressed={isSelected}
                      data-testid={`candidate-${String(cand.item_id)}`}
                      onClick={() => toggleSelectCandidate(cand)}
                      className={cn(
                        'flex items-start gap-3 rounded-xl border p-2.5 text-left transition-all',
                        isSelected
                          ? 'border-brand bg-brand-soft/35 ring-1 ring-brand/30'
                          : 'border-line bg-surface hover:border-line-strong',
                        isDisabled && 'cursor-not-allowed opacity-50'
                      )}
                    >
                      <MediaThumb
                        src={cand.image_url}
                        alt={cand.title}
                        className="h-16 w-16 shrink-0 rounded-lg border border-line"
                      />
                      <div className="min-w-0 flex-1">
                        <div className="line-clamp-2 text-[12.5px] font-medium leading-snug text-ink">
                          {cand.title}
                        </div>
                        <div className="mt-1 flex flex-wrap items-center gap-2 text-[12px]">
                          <span className="font-mono font-bold text-brand tabular-nums">
                            {fmtVndFull(cand.price_vnd)}
                          </span>
                          <span className="inline-flex items-center gap-0.5 font-mono text-[11.5px] font-semibold text-emerald-700">
                            <Percent className="h-3 w-3" />
                            {cand.comm_rate.toFixed(1)}%
                          </span>
                        </div>
                        <div className="mt-1 flex items-center justify-between text-[11px] text-ink-muted">
                          <span className="inline-flex items-center gap-1">
                            <Star className="h-3 w-3 fill-amber-400 text-amber-400" />
                            {cand.rating_star.toFixed(1)} · {fmtCompact(cand.sold_count)}
                          </span>
                          <StatusText tone={isSelected ? 'success' : 'neutral'} showIcon={false}>
                            {isSelected ? 'Đã chọn' : `${confPct}%`}
                          </StatusText>
                        </div>
                        <div className="mt-0.5 truncate font-mono text-[10.5px] text-ink-faint">
                          #{String(cand.item_id)}
                        </div>
                      </div>
                    </button>
                  )
                })}
              </div>
            )}
          </div>
        </div>
      )}
    </Dialog>
  )
}
