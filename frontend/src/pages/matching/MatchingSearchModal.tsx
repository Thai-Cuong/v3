import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import {
  AlertTriangle,
  Ban,
  Camera,
  Check,
  ExternalLink,
  Image as ImageIcon,
  LoaderCircle,
  Maximize2,
  RefreshCw,
  Scan,
  Search,
  ShoppingBag,
  X,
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
import {
  Button,
  Checkbox,
  EmptyState,
  Input,
  SegmentedControl,
  Select,
} from '@/components/ui'
import { useStudio } from '@/shared/context'
import { cn, fmtCompact, fmtVndFull } from '@/shared/format'
import { safeExternalHttpUrl } from '@/shared/url'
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
    images: Array.isArray(item.images) ? item.images.slice(0, 8) : [],
    offer_link: item.offer_link || '',
    shop_name: item.shop_name || '',
    is_mall: Boolean(item.is_mall),
    confidence: Number(item.confidence <= 1 ? item.confidence : item.confidence / 100) || 1,
  }
}

export function MatchingSearchModal({
  row,
  defaultMode = 'hybrid',
  defaultLimit = 20,
  onClose,
  onRejectRow,
  onOpenCompare,
}: {
  row: MatchingTableRow | null
  defaultMode?: ModalSearchMode
  defaultLimit?: number
  onClose: () => void
  onRejectRow?: (row: MatchingTableRow) => void | Promise<void>
  onOpenCompare?: (state: CompareModalState) => void
}) {
  const { pushToast } = useStudio()
  const searchMut = useSearchMatchingProducts()
  const detectMut = useDetectImageBoxes()
  const saveMut = useSaveProductMatches()
  const refreshMediaMut = useRefreshProductMedia()

  const [mode, setMode] = useState<ModalSearchMode>(defaultMode)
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
  const [lastCached, setLastCached] = useState(false)
  const modeTouchedRef = useRef(false)

  // Preserve detected boxes per image URL across Full <-> Auto switches and Camera jumps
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
    modeTouchedRef.current = false
    setMode(defaultMode)
    setFrameMode('auto')
    setKeyword((row.title || row.anchor_keyword || '').trim())
    const initialImgs = filterValidProductImages(row.images, row.cover_url)
    const savedIdx = row.selected_image_index || 0
    const useSavedIdx =
      (row.confirmed_count || 0) > 0 && savedIdx >= 0 && savedIdx < initialImgs.length
    setImageIndex(useSavedIdx ? savedIdx : 0)
    setActiveBoxIndex(0)
    setLimitWarning('')
    setRefreshedImages(null)
    setImgLoadError(false)
    setHideZeroComm(false)
    setCandSort('relevant')
    setLastCached(false)

    const existing = Array.isArray(row.matches) ? row.matches : []
    setCandidates(existing)
    const initialSel: Record<string, MatchedShopeeItem> = {}
    for (const m of existing.filter((x) => x.status === 'CONFIRMED').slice(0, MAX_SELECTED_SHOPEE)) {
      initialSel[itemKey(m)] = m
    }
    setSelectedMap(initialSel)
  }, [row?.product_id, defaultMode])

  useEffect(() => {
    if (!row || modeTouchedRef.current) return
    setMode(defaultMode)
  }, [row, defaultMode])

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

  // Auto-detect bounding boxes when opening modal or switching TikTok image in 'auto' mode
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
          tiktok_product_id: row.product_id,
          product_id: row.product_id,
          mode: resolvedMode,
          keyword: keyword.trim(),
          image_index: imageIndex,
          crop_box: resolvedCrop,
          limit: defaultLimit,
        })
        const nextCands = Array.isArray(res?.candidates) ? res.candidates : []
        setCandidates(nextCands)
        setLastCached(Boolean(res?.cached))
        pushToast('info', `Đã tìm thấy ${nextCands.length} sản phẩm Shopee phù hợp.`)
      } catch (err) {
        pushToast('error', err instanceof Error ? err.message : String(err))
      }
    },
    [
      row,
      mode,
      frameMode,
      activeBox,
      keyword,
      activeImageUrl,
      imageIndex,
      defaultLimit,
      searchMut,
      pushToast,
    ]
  )

  const resolveImageCapableMode = (): ModalSearchMode => {
    if (mode === 'text') {
      const next: ModalSearchMode = defaultMode === 'image' ? 'image' : 'hybrid'
      setMode(next)
      return next
    }
    return mode
  }

  const handleSelectCameraBox = (boxIdx: number) => {
    if (isStageLocked) return
    const targetBox = detectedBoxes[boxIdx]
    if (!targetBox) return
    setActiveBoxIndex(boxIdx)
    setFrameMode('auto')
    const effMode = resolveImageCapableMode()
    void runSearch({
      modeOverride: effMode,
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
    const effMode = resolveImageCapableMode()
    if (nextMode === 'full') {
      void runSearch({ modeOverride: effMode, useFullImage: true })
    } else if (detectedBoxes.length > 0) {
      const box = detectedBoxes[activeBoxIndex] ?? detectedBoxes[0]
      if (box) {
        void runSearch({
          modeOverride: effMode,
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
          crop_box: activeBox
            ? { x: activeBox.x, y: activeBox.y, w: activeBox.w, h: activeBox.h }
            : null,
          selected_image_index: imageIndex,
        },
      })
      pushToast(
        'success',
        `Đã lưu ${res.confirmed_count} sản phẩm Shopee — tự động áp dụng cho ${row.video_count || 0} video.`
      )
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
    } else {
      base.sort((a, b) => (b.confidence || 0) - (a.confidence || 0))
    }
    return base
  }, [candidates, hideZeroComm, candSort])

  useEffect(() => {
    if (!row) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [row, onClose])

  if (!row) return null

  return createPortal(
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-ink/50 p-3 sm:p-5 backdrop-blur-[1px]"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Tìm sản phẩm Shopee"
        data-testid="matching-search-modal"
        className="relative z-10 flex h-[92vh] max-h-[92vh] w-full max-w-[1160px] flex-col overflow-hidden rounded-2xl border border-line bg-surface shadow-2xl"
      >
        {/* Modal Header (1:1 V2 :5178) */}
        <div className="flex shrink-0 items-start justify-between gap-4 border-b border-line px-5 py-3.5">
          <div className="min-w-0">
            <h2 className="text-[16px] font-bold tracking-[-0.015em] text-ink">
              Tìm sản phẩm Shopee
            </h2>
            <p className="mt-0.5 truncate text-[12.5px] text-ink-muted">
              {row.title} ·{' '}
              <span className="font-medium text-brand">
                Áp dụng cho {row.video_count || 0} video
              </span>
            </p>
          </div>
          <button
            type="button"
            aria-label="Đóng hộp thoại"
            onClick={onClose}
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-ink-muted transition-colors hover:bg-surface-subtle hover:text-ink"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Modal Main 2-Column Full-Bleed Split Body (348px_1fr — 1:1 V2 :5178) */}
        <div className="grid min-h-0 flex-1 grid-cols-1 overflow-y-auto lg:grid-cols-[348px_1fr] lg:overflow-hidden">
          {/* LEFT COLUMN: Auto-detect frame + Camera icons on image + Thumbnail Strip */}
          <div className="flex flex-col gap-3 border-b border-line bg-surface-subtle/40 p-4 lg:border-b-0 lg:border-r lg:overflow-y-auto">
            {/* Image Stage: ONLY 1 active frame + Camera icons for remaining detected boxes */}
            <div
              data-testid="matching-image-stage"
              data-locked={isStageLocked ? 'true' : 'false'}
              className={cn(
                'relative aspect-square w-full select-none overflow-hidden rounded-xl border border-line bg-slate-900 transition-opacity',
                isStageLocked && 'pointer-events-none opacity-60'
              )}
            >
              {activeImageUrl && !imgLoadError ? (
                <img
                  src={activeImageUrl}
                  alt={row.title}
                  referrerPolicy="no-referrer"
                  draggable={false}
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
                  className="pointer-events-none absolute border-2 border-[#EE4D2D] bg-[#EE4D2D]/10 shadow-[0_0_0_9999px_rgba(15,23,42,0.38)] transition-all duration-150"
                >
                  <span className="pointer-events-none absolute left-1.5 top-1.5 rounded bg-black/70 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-white tabular-nums">
                    {Math.round(activeBox.w * 100)}% × {Math.round(activeBox.h * 100)}%
                  </span>
                </div>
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
                      className="absolute z-10 flex h-9 w-9 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full border-2 border-[#EE4D2D] bg-white/95 text-[#EE4D2D] shadow-lg transition-transform hover:scale-110 disabled:pointer-events-none"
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
                    {detectMut.isPending ? 'Đang nhận diện sản phẩm...' : 'Đang tìm...'}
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

            {/* Horizontal Multi-Image Thumbnail Strip (up to 9 images) */}
            {images.length > 0 && (
              <div
                className={cn(
                  'flex gap-2 overflow-x-auto pb-1',
                  isStageLocked && 'pointer-events-none opacity-60'
                )}
              >
                {images.map((url, idx) => {
                  const active = idx === imageIndex
                  return (
                    <button
                      key={`${url}-${idx}`}
                      type="button"
                      disabled={isStageLocked}
                      onClick={() => setImageIndex(idx)}
                      className={cn(
                        'relative h-14 w-14 shrink-0 overflow-hidden rounded-lg border-2 transition-all',
                        active
                          ? 'border-brand ring-2 ring-brand/20'
                          : 'border-line opacity-80 hover:opacity-100'
                      )}
                    >
                      <img
                        src={url}
                        alt={`Ảnh ${idx + 1}`}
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

            {/* Exact 2 Frame Mode Buttons (Tự bắt khung & Full ảnh) + Làm mới ảnh */}
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div
                className={cn(
                  'inline-flex items-center gap-1.5',
                  isStageLocked && 'pointer-events-none opacity-60'
                )}
              >
                <Button
                  size="sm"
                  data-testid="frame-mode-auto"
                  variant={frameMode === 'auto' ? 'primary' : 'secondary'}
                  disabled={isStageLocked}
                  onClick={() => handleSwitchFrameMode('auto')}
                >
                  <Scan className="h-3.5 w-3.5" /> Tự chọn vùng
                </Button>
                <Button
                  size="sm"
                  data-testid="frame-mode-full"
                  variant={frameMode === 'full' ? 'primary' : 'secondary'}
                  disabled={isStageLocked}
                  onClick={() => handleSwitchFrameMode('full')}
                >
                  <Maximize2 className="h-3.5 w-3.5" /> Cả ảnh
                </Button>
              </div>

              <button
                type="button"
                data-testid="refresh-product-media-btn"
                disabled={refreshMediaMut.isPending || isStageLocked}
                onClick={() => void handleRefreshMedia()}
                className="inline-flex h-8 items-center gap-1 rounded-lg border border-line bg-surface px-2.5 text-[12px] font-medium text-ink-secondary transition-colors hover:border-brand/40 hover:text-brand disabled:opacity-50"
                title="Lấy lại ảnh sản phẩm từ video TikTok gốc"
              >
                <RefreshCw className={cn('h-3 w-3', refreshMediaMut.isPending && 'animate-spin')} />
                Làm mới ảnh
              </button>
            </div>

            <p className="text-[11.5px] leading-relaxed text-ink-muted">
              Bấm biểu tượng máy ảnh để tìm vật thể khác, hoặc chọn ảnh bên trên ({images.length} ảnh).
            </p>
          </div>

          {/* RIGHT COLUMN: Flush Search Bar, Filter/Sort Sub-bar, Spacious 3-Column Product Card Grid */}
          <div className="flex min-h-0 min-w-0 flex-col bg-surface lg:overflow-hidden">
            {/* Search Controls Bar */}
            <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-line-subtle px-5 py-3.5">
              <Select
                aria-label="Chế độ tìm kiếm"
                value={mode}
                onChange={(e) => {
                  modeTouchedRef.current = true
                  setMode(e.target.value as ModalSearchMode)
                }}
                className="w-40 shrink-0"
              >
                <option value="hybrid">Ảnh + Từ khóa</option>
                <option value="image">Chỉ ảnh</option>
                <option value="text">Chỉ từ khóa</option>
              </Select>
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
                placeholder="Nhập từ khóa tìm kiếm sản phẩm trên Shopee..."
                className="min-w-[200px] flex-1"
              />
              <Button
                variant="primary"
                loading={searchMut.isPending}
                disabled={isStageLocked}
                onClick={() => void runSearch()}
              >
                <Search className="h-3.5 w-3.5" /> Tìm trên Shopee
              </Button>
            </div>

            {/* Result Count + Hide 0% Commission + Wide Segmented Sort Sub-bar */}
            <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-line-subtle bg-surface-subtle/40 px-5 py-2.5">
              <div className="flex flex-wrap items-center gap-4 text-[12.5px]">
                <span className="font-mono font-semibold text-ink tabular-nums">
                  {visibleCandidates.length} sản phẩm
                </span>
                {lastCached && (
                  <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-[11px] font-medium text-emerald-700">
                    Đã lưu sẵn
                  </span>
                )}
                <label className="inline-flex cursor-pointer items-center gap-2 text-ink-secondary select-none">
                  <Checkbox checked={hideZeroComm} onChange={setHideZeroComm} />
                  <span>Ẩn HH 0%</span>
                </label>
              </div>

              <SegmentedControl
                value={candSort}
                onChange={setCandSort}
                options={[
                  { value: 'relevant', label: 'Liên quan nhất' },
                  { value: 'commission', label: 'Hoa hồng cao' },
                  { value: 'sold', label: 'Bán chạy' },
                ]}
              />
            </div>

            {/* 3-Column Visual Product Card Grid (1:1 V2 :5178) */}
            <div className="flex-1 overflow-y-auto p-4 sm:p-5">
              {visibleCandidates.length === 0 ? (
                <EmptyState
                  icon={<ShoppingBag className="h-5 w-5" />}
                  title="Không có sản phẩm gợi ý nào khớp bộ lọc"
                  detail={
                    hideZeroComm
                      ? 'Thử bỏ chọn "Ẩn HH 0%" hoặc bấm "Tìm trên Shopee" để tải thêm kết quả.'
                      : 'Bấm biểu tượng máy ảnh trên vật thể hoặc bấm "Tìm trên Shopee" để quét sản phẩm.'
                  }
                />
              ) : (
                <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 xl:grid-cols-3">
                  {visibleCandidates.map((cand) => {
                    const key = itemKey(cand)
                    const isSelected = Boolean(selectedMap[key])
                    const isDisabled = !isSelected && atLimit
                    const confPct = Math.round(
                      cand.confidence <= 1 ? cand.confidence * 100 : cand.confidence
                    )
                    const galleryCount =
                      Array.isArray(cand.images) && cand.images.length > 0 ? cand.images.length : 1
                    const safeShopeeLink = safeExternalHttpUrl(
                      cand.offer_link ||
                        (cand.shop_id && cand.item_id
                          ? `https://shopee.vn/product/${cand.shop_id}/${cand.item_id}`
                          : '')
                    )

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
                          'group flex cursor-pointer flex-col overflow-hidden rounded-xl border bg-surface transition-all',
                          isSelected
                            ? 'border-brand ring-2 ring-brand/20'
                            : isDisabled
                              ? 'cursor-not-allowed border-line opacity-65'
                              : 'border-line hover:border-line-strong'
                        )}
                      >
                        {/* Card Image */}
                        <div className="relative aspect-square w-full overflow-hidden bg-surface-subtle">
                          <img
                            src={cand.image_url}
                            alt={cand.title}
                            referrerPolicy="no-referrer"
                            className="h-full w-full object-cover transition-transform duration-200 group-hover:scale-[1.03]"
                          />

                          {/* Top-right Multi-Select Checkbox */}
                          <button
                            type="button"
                            aria-label="Chọn sản phẩm Shopee"
                            onClick={(e) => {
                              e.stopPropagation()
                              if (!isDisabled) toggleSelectCandidate(cand)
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

                          {/* Bottom-left Image Counter */}
                          <span className="absolute bottom-2 left-2 rounded bg-black/70 px-1.5 py-0.5 font-mono text-[10.5px] font-semibold text-white tabular-nums">
                            1/{galleryCount}
                          </span>

                          {/* Bottom-right Side-by-Side Comparison Trigger (1:1 V2 circular ZoomIn) */}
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

                        {/* Card Meta */}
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
                  })}
                </div>
              )}
            </div>
          </div>
        </div>

        {/* Modal Footer (1:1 V2 :5178) */}
        <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-t border-line bg-surface-subtle/50 px-5 py-3.5">
          <div className="flex flex-wrap items-center gap-4 text-[13px]">
            {onRejectRow && (
              <button
                type="button"
                onClick={async () => {
                  await onRejectRow(row)
                  onClose()
                }}
                className="inline-flex items-center gap-1.5 font-medium text-red-600 hover:text-red-700"
              >
                <Ban className="h-3.5 w-3.5" /> Bỏ qua
              </button>
            )}
            <span className="text-ink-secondary">
              Đã chọn{' '}
              <strong
                className={cn('font-mono tabular-nums', atLimit ? 'text-brand' : 'text-ink')}
              >
                {selectedList.length}/{MAX_SELECTED_SHOPEE}
              </strong>{' '}
              sản phẩm Shopee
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
              Đóng
            </Button>
            <Button
              variant="primary"
              loading={saveMut.isPending}
              onClick={() => void handleSaveMatches()}
            >
              <Check className="h-3.5 w-3.5" /> Lưu sản phẩm đã chọn
            </Button>
          </div>
        </div>
      </div>
    </div>,
    document.body
  )
}
