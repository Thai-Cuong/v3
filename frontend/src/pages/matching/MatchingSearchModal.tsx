import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  Camera,
  Check,
  Image as ImageIcon,
  LoaderCircle,
  Maximize2,
  Percent,
  RefreshCw,
  Scan,
  Search,
  Sparkles,
  Star,
  Type,
  ZoomIn,
} from 'lucide-react'
import {
  useDetectImageBoxes,
  useRefreshProductMedia,
  useSaveProductMatches,
  useSearchMatchingProducts,
  type CropBoxSchema,
  type DetectedBoundingBox,
  type MatchedShopeeItem,
  type MatchingTableRow,
  type SaveMatchShopeeItem,
} from '@/api/queries/matching'
import { Button, Dialog, Input, MediaThumb, SegmentedControl, Select } from '@/components/ui'
import { useStudio } from '@/shared/context'
import { cn, fmtCompact, fmtVndFull } from '@/shared/format'
import { MAX_SELECTED_SHOPEE, type CompareModalState } from './MatchingCompareModal'

export type ModalSearchMode = 'hybrid' | 'image' | 'text'
export type ImageFrameMode = 'auto' | 'full'
type CandidateSort = 'relevant' | 'commission' | 'sold'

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
  return out.slice(0, 9)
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
  onOpenCompare,
}: {
  row: MatchingTableRow | null
  onClose: () => void
  onOpenCompare?: (state: CompareModalState) => void
}) {
  const { pushToast } = useStudio()
  const searchMut = useSearchMatchingProducts()
  const detectMut = useDetectImageBoxes()
  const saveMut = useSaveProductMatches()
  const refreshMediaMut = useRefreshProductMedia()

  const [mode, setMode] = useState<ModalSearchMode>('image')
  const [frameMode, setFrameMode] = useState<ImageFrameMode>('auto')
  const [keyword, setKeyword] = useState('')
  const [imageIndex, setImageIndex] = useState(0)
  const [detectedBoxes, setDetectedBoxes] = useState<DetectedBoundingBox[]>([])
  const [activeBoxIndex, setActiveBoxIndex] = useState(0)
  const [candidates, setCandidates] = useState<MatchedShopeeItem[]>([])
  const [selectedMap, setSelectedMap] = useState<Record<string, MatchedShopeeItem>>({})
  const [limitWarning, setLimitWarning] = useState('')
  const [refreshedImages, setRefreshedImages] = useState<string[] | null>(null)
  const [imgLoadError, setImgLoadError] = useState(false)
  const [hideZeroComm, setHideZeroComm] = useState(false)
  const [candSort, setCandSort] = useState<CandidateSort>('relevant')

  // Cache detected boxes per image URL so switching Full <-> Auto or switching Camera boxes keeps them intact
  const boxesCacheRef = useRef<Record<string, DetectedBoundingBox[]>>({})
  const detectMutRef = useRef(detectMut.mutateAsync)
  detectMutRef.current = detectMut.mutateAsync

  const images = useMemo(() => {
    if (!row) return []
    if (refreshedImages !== null) return refreshedImages
    return filterValidProductImages(row.images, row.cover_url)
  }, [row, refreshedImages])

  useEffect(() => {
    if (!row) return
    setMode('image')
    setFrameMode('auto')
    setKeyword(row.anchor_keyword || row.title || '')
    setImageIndex(row.selected_image_index || 0)
    setActiveBoxIndex(0)
    setLimitWarning('')
    setRefreshedImages(null)
    setImgLoadError(false)
    setHideZeroComm(false)
    setCandSort('relevant')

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
  const activeBox =
    frameMode === 'auto' && detectedBoxes.length > 0
      ? detectedBoxes[activeBoxIndex] ?? detectedBoxes[0]
      : null
  const isStageLocked = searchMut.isPending || detectMut.isPending

  useEffect(() => {
    setImgLoadError(false)
  }, [activeImageUrl, row?.product_id])

  // Automatically detect bounding boxes when opening modal or changing TikTok image in 'auto' mode
  useEffect(() => {
    if (!row || !activeImageUrl || frameMode !== 'auto') return
    const cached = boxesCacheRef.current[activeImageUrl]
    if (cached) {
      setDetectedBoxes(cached)
      setActiveBoxIndex((idx) => (idx < cached.length ? idx : 0))
      return
    }
    let cancelled = false
    void detectMutRef
      .current({
        image_url: activeImageUrl,
        tiktok_product_id: row.product_id,
        image_index: imageIndex,
      })
      .then((res) => {
        if (cancelled) return
        const boxes = Array.isArray(res?.boxes) ? res.boxes : []
        boxesCacheRef.current[activeImageUrl] = boxes
        setDetectedBoxes(boxes)
        setActiveBoxIndex(0)
      })
      .catch(() => {
        if (cancelled) return
        setDetectedBoxes([])
        setActiveBoxIndex(0)
      })
    return () => {
      cancelled = true
    }
  }, [row, activeImageUrl, imageIndex, frameMode])

  const runSearch = useCallback(
    async (opts?: {
      modeOverride?: ModalSearchMode
      cropOverride?: CropBoxSchema | null
      useFullImage?: boolean
    }) => {
      if (!row) return
      const resolvedMode = opts?.modeOverride ?? mode
      const resolvedCrop: CropBoxSchema | null = opts?.useFullImage
        ? null
        : opts?.cropOverride !== undefined
          ? opts.cropOverride
          : frameMode === 'auto' && activeBox
            ? { x: activeBox.x, y: activeBox.y, w: activeBox.w, h: activeBox.h }
            : null

      try {
        const res = await searchMut.mutateAsync({
          product_id: row.product_id,
          mode: resolvedMode,
          keyword: keyword.trim(),
          image_url: activeImageUrl,
          image_index: imageIndex,
          crop_box: resolvedCrop,
          limit: 20,
        })
        setCandidates(Array.isArray(res?.candidates) ? res.candidates : [])
        pushToast('info', `Tìm thấy ${res?.candidates?.length ?? 0} sản phẩm Shopee.`)
      } catch (err) {
        pushToast('error', err instanceof Error ? err.message : String(err))
      }
    },
    [row, mode, frameMode, activeBox, keyword, activeImageUrl, imageIndex, searchMut, pushToast]
  )

  const handleSelectCameraBox = (boxIdx: number) => {
    if (isStageLocked) return
    const targetBox = detectedBoxes[boxIdx]
    if (!targetBox) return
    setActiveBoxIndex(boxIdx)
    setFrameMode('auto')
    setMode('image')
    void runSearch({
      modeOverride: 'image',
      cropOverride: {
        x: targetBox.x,
        y: targetBox.y,
        w: targetBox.w,
        h: targetBox.h,
      },
    })
  }

  const handleSwitchFrameMode = (nextMode: ImageFrameMode) => {
    if (isStageLocked || nextMode === frameMode) return
    setFrameMode(nextMode)
    if (nextMode === 'full') {
      void runSearch({ modeOverride: 'image', useFullImage: true })
    } else if (detectedBoxes.length > 0) {
      const box = detectedBoxes[activeBoxIndex] ?? detectedBoxes[0]
      if (box) {
        void runSearch({
          modeOverride: 'image',
          cropOverride: { x: box.x, y: box.y, w: box.w, h: box.h },
        })
      }
    }
  }

  const handleRefreshMedia = async () => {
    if (!row || isStageLocked) return
    try {
      const res = await refreshMediaMut.mutateAsync(row.product_id)
      const nextImages = filterValidProductImages(res?.images, res?.cover_url)
      boxesCacheRef.current = {}
      setRefreshedImages(nextImages)
      setImageIndex(0)
      setDetectedBoxes([])
      setActiveBoxIndex(0)
      setImgLoadError(false)
      if (nextImages.length > 0) {
        pushToast('success', `Đã làm mới ${nextImages.length} ảnh sản phẩm từ video gốc.`)
      } else {
        pushToast('warning', 'Không tìm thấy ảnh sản phẩm mới từ video gốc.')
      }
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
          crop_box: activeBox ? { x: activeBox.x, y: activeBox.y, w: activeBox.w, h: activeBox.h } : null,
          selected_image_index: imageIndex,
        },
      })
      pushToast('success', `Đã lưu ${res.confirmed_count} sản phẩm Shopee.`)
      onClose()
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : String(err))
    }
  }

  const visibleCandidates = useMemo(() => {
    const base = hideZeroComm ? candidates.filter((c) => (c.comm_rate || 0) > 0) : [...candidates]
    if (candSort === 'commission') {
      base.sort((a, b) => (b.comm_rate || 0) - (a.comm_rate || 0))
    } else if (candSort === 'sold') {
      base.sort((a, b) => (b.sold_count || 0) - (a.sold_count || 0))
    }
    return base
  }, [candidates, hideZeroComm, candSort])

  return (
    <Dialog
      open={Boolean(row)}
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      title="Tìm & Ghép sản phẩm Shopee"
      description={row ? `Sản phẩm TikTok: ${row.title}` : undefined}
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
        <div
          className="grid grid-cols-1 gap-5 lg:grid-cols-[310px_1fr]"
          data-testid="matching-search-modal"
        >
          {/* Left: Auto-detect frame + Camera icons on image & Search controls */}
          <div className="flex flex-col gap-3">
            <div className="flex items-center justify-between gap-2">
              <div
                className={cn(
                  'inline-flex rounded-lg border border-line bg-surface-subtle p-0.5',
                  isStageLocked && 'pointer-events-none opacity-60'
                )}
              >
                <button
                  type="button"
                  data-testid="frame-mode-auto"
                  disabled={isStageLocked}
                  onClick={() => handleSwitchFrameMode('auto')}
                  className={cn(
                    'inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[12px] font-semibold transition-colors',
                    frameMode === 'auto'
                      ? 'bg-surface text-brand shadow-sm'
                      : 'text-ink-secondary hover:text-ink'
                  )}
                >
                  <Scan className="h-3.5 w-3.5" />
                  Tự bắt khung
                </button>
                <button
                  type="button"
                  data-testid="frame-mode-full"
                  disabled={isStageLocked}
                  onClick={() => handleSwitchFrameMode('full')}
                  className={cn(
                    'inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[12px] font-semibold transition-colors',
                    frameMode === 'full'
                      ? 'bg-surface text-brand shadow-sm'
                      : 'text-ink-secondary hover:text-ink'
                  )}
                >
                  <Maximize2 className="h-3.5 w-3.5" />
                  Full ảnh
                </button>
              </div>

              <button
                type="button"
                data-testid="refresh-product-media-btn"
                disabled={refreshMediaMut.isPending || isStageLocked}
                onClick={() => void handleRefreshMedia()}
                className="inline-flex items-center gap-1 rounded-md border border-line bg-surface px-2 py-1 text-[11.5px] font-medium text-ink-secondary transition-colors hover:border-brand/40 hover:text-brand disabled:opacity-50"
                title="Lấy lại ảnh sản phẩm từ video TikTok gốc"
              >
                <RefreshCw className={cn('h-3 w-3', refreshMediaMut.isPending && 'animate-spin')} />
                Làm mới ảnh
              </button>
            </div>

            {/* Image Stage: ONLY 1 active frame + Camera icons for remaining detected boxes */}
            <div
              data-testid="matching-image-stage"
              data-locked={isStageLocked ? 'true' : 'false'}
              className={cn(
                'relative aspect-square w-full select-none overflow-hidden rounded-xl border border-line bg-slate-950 transition-opacity',
                isStageLocked && 'pointer-events-none opacity-60'
              )}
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

              {/* Active selection box (ONLY 1 active rectangle at a time in Auto mode) */}
              {frameMode === 'auto' && activeBox && (
                <div
                  data-testid="active-detected-box"
                  data-box-index={activeBoxIndex}
                  style={{
                    left: `${activeBox.x * 100}%`,
                    top: `${activeBox.y * 100}%`,
                    width: `${activeBox.w * 100}%`,
                    height: `${activeBox.h * 100}%`,
                  }}
                  className="pointer-events-none absolute border-2 border-[#E04322] bg-[#E04322]/10 shadow-[0_0_0_9999px_rgba(15,23,42,0.35)] transition-all duration-150"
                />
              )}

              {/* Remaining detected boxes rendered as circular Camera icons directly on the image */}
              {frameMode === 'auto' &&
                detectedBoxes.map((box, idx) => {
                  if (idx === activeBoxIndex) return null
                  const cx = (box.x + box.w / 2) * 100
                  const cy = (box.y + box.h / 2) * 100
                  return (
                    <button
                      key={`cam_${idx}_${box.x}_${box.y}`}
                      type="button"
                      disabled={isStageLocked}
                      data-testid={`box-camera-btn-${idx}`}
                      title="Tìm vật thể này"
                      aria-label={`Tìm vật thể ${idx + 1}`}
                      onClick={() => handleSelectCameraBox(idx)}
                      style={{
                        left: `${cx}%`,
                        top: `${cy}%`,
                      }}
                      className="absolute z-10 flex h-9 w-9 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full border-2 border-[#E04322] bg-white/95 text-[#E04322] shadow-lg transition-transform hover:scale-110 disabled:pointer-events-none"
                    >
                      <Camera className="h-4 w-4" />
                    </button>
                  )
                })}

              {/* Loading badge when searching or detecting */}
              {isStageLocked && (
                <div
                  data-testid="stage-loading-badge"
                  className="absolute inset-x-0 bottom-3 z-20 flex justify-center"
                >
                  <span className="inline-flex items-center gap-1.5 rounded-full bg-slate-900/85 px-3 py-1 text-[11.5px] font-medium text-white shadow">
                    <LoaderCircle className="h-3.5 w-3.5 animate-spin text-brand" />
                    {detectMut.isPending ? 'Đang bắt khung vật thể...' : 'Đang tìm sản phẩm...'}
                  </span>
                </div>
              )}
            </div>

            {(imgLoadError || images.length === 0) && (
              <div
                role="alert"
                data-testid="product-image-error-hint"
                className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50/80 px-2.5 py-2 text-[11.5px] leading-snug text-amber-900"
              >
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" />
                <span>
                  Ảnh sản phẩm không tải được — bấm <strong>«Làm mới ảnh»</strong> để lấy lại từ
                  video gốc.
                </span>
              </div>
            )}

            {/* TikTok source image thumbnail strip (up to 9 images) */}
            {images.length > 1 && (
              <div
                className={cn(
                  'flex flex-wrap gap-1.5',
                  isStageLocked && 'pointer-events-none opacity-60'
                )}
              >
                {images.map((url, idx) => (
                  <button
                    key={url + idx}
                    type="button"
                    disabled={isStageLocked}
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
                  { value: 'image', label: 'Ảnh' },
                  { value: 'hybrid', label: 'Kết hợp' },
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
                    void runSearch()
                  }
                }}
                placeholder="Nhập tên / từ khóa sản phẩm Shopee..."
              />

              <Button
                variant="primary"
                loading={searchMut.isPending}
                disabled={isStageLocked}
                onClick={() => void runSearch()}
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

          {/* Right: Candidates Grid + AI Studio Filters */}
          <div className="flex flex-col gap-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-[13px] font-semibold text-ink">
                Kết quả tìm thấy ({visibleCandidates.length})
              </span>
              <div className="flex flex-wrap items-center gap-2.5">
                <label className="inline-flex cursor-pointer items-center gap-1.5 text-[12px] font-medium text-ink-secondary">
                  <input
                    type="checkbox"
                    checked={hideZeroComm}
                    onChange={(e) => setHideZeroComm(e.target.checked)}
                    className="h-3.5 w-3.5 rounded border-line text-brand focus:ring-brand"
                  />
                  <span>Ẩn HH 0%</span>
                </label>
                <Select
                  aria-label="Sắp xếp kết quả"
                  className="h-8 w-[145px] text-[12px]"
                  value={candSort}
                  onChange={(e) => setCandSort(e.target.value as CandidateSort)}
                >
                  <option value="relevant">Liên quan nhất</option>
                  <option value="commission">Hoa hồng cao</option>
                  <option value="sold">Bán chạy</option>
                </Select>
              </div>
            </div>

            {visibleCandidates.length === 0 ? (
              <div className="flex flex-1 flex-col items-center justify-center rounded-xl border border-dashed border-line py-12 text-center">
                <Search className="mb-2 h-6 w-6 text-ink-faint" />
                <div className="text-[13.5px] font-semibold text-ink">Chưa có kết quả phù hợp</div>
                <p className="mt-1 max-w-sm text-[12.5px] text-ink-muted">
                  Chọn biểu tượng máy ảnh trên vật thể hoặc nhập từ khóa rồi bấm{' '}
                  <strong>Tìm trên Shopee</strong>.
                </p>
              </div>
            ) : (
              <div className="grid max-h-[500px] grid-cols-1 gap-2.5 overflow-y-auto pr-1 sm:grid-cols-2 xl:grid-cols-3">
                {visibleCandidates.map((cand) => {
                  const key = itemKey(cand)
                  const isSelected = Boolean(selectedMap[key])
                  const isDisabled = !isSelected && atLimit
                  return (
                    <div
                      key={key}
                      role="button"
                      tabIndex={0}
                      aria-disabled={isDisabled}
                      aria-pressed={isSelected}
                      data-testid={`candidate-${String(cand.item_id)}`}
                      onClick={() => !isDisabled && toggleSelectCandidate(cand)}
                      onKeyDown={(e) => {
                        if ((e.key === 'Enter' || e.key === ' ') && !isDisabled) {
                          e.preventDefault()
                          toggleSelectCandidate(cand)
                        }
                      }}
                      className={cn(
                        'relative flex cursor-pointer flex-col gap-2 rounded-xl border p-2.5 text-left transition-all',
                        isSelected
                          ? 'border-brand bg-brand-soft/35 ring-1 ring-brand/30'
                          : 'border-line bg-surface hover:border-line-strong',
                        isDisabled && 'cursor-not-allowed opacity-50'
                      )}
                    >
                      <div className="relative aspect-square w-full overflow-hidden rounded-lg border border-line bg-surface-subtle">
                        <MediaThumb
                          src={cand.image_url}
                          alt={cand.title}
                          className="h-full w-full"
                        />
                        {isSelected && (
                          <span className="absolute left-1.5 top-1.5 flex h-5 w-5 items-center justify-center rounded-full bg-brand text-white shadow">
                            <Check className="h-3 w-3" />
                          </span>
                        )}
                        {onOpenCompare && (
                          <button
                            type="button"
                            data-testid={`candidate-compare-${String(cand.item_id)}`}
                            onClick={(e) => {
                              e.stopPropagation()
                              onOpenCompare({
                                row,
                                candidate: cand,
                                candidates: visibleCandidates,
                              })
                            }}
                            className="absolute right-1.5 top-1.5 inline-flex items-center gap-1 rounded-md border border-line bg-white/95 px-2 py-0.5 text-[11px] font-semibold text-ink shadow-sm hover:border-brand hover:text-brand"
                          >
                            <ZoomIn className="h-3 w-3" />
                            Soi
                          </button>
                        )}
                      </div>

                      <div className="min-w-0 flex-1">
                        <div className="line-clamp-2 text-[12px] font-medium leading-snug text-ink">
                          {cand.title}
                        </div>
                        <div className="mt-1 flex flex-wrap items-center justify-between gap-1 text-[12px]">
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
                            {cand.rating_star.toFixed(1)} · Bán {fmtCompact(cand.sold_count)}
                          </span>
                        </div>
                      </div>
                    </div>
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
