import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import {
  AlertTriangle,
  Ban,
  Check,
  Search,
  ShoppingBag,
  X,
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
} from '@/api/queries/matching'
import { useShellUI } from '@/apps/customer/shell/ShellUIProvider'
import { cn } from '@/shared/format'
import { Button, Checkbox, EmptyState, Input, SegmentedControl, Select } from '@/shared/ui'
import { CropBoxEditor, type ImageFrameMode } from './CropBoxEditor'
import { SearchCandidateCard } from './SearchCandidateCard'
import {
  MAX_SELECTED_SHOPEE,
  candidateKey,
  filterValidProductImages,
  toSaveItem,
  type CompareModalState,
} from './useMatchHelpers'

export type ModalSearchMode = 'hybrid' | 'image' | 'text'
export type { ImageFrameMode }
type CandidateSort = 'relevant' | 'commission' | 'sold'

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
  const { pushToast } = useShellUI()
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
      initialSel[candidateKey(m)] = m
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
    const key = candidateKey(cand)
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

        <div className="grid min-h-0 flex-1 grid-cols-1 overflow-y-auto lg:grid-cols-[348px_1fr] lg:overflow-hidden">
          <CropBoxEditor
            title={row.title}
            images={images}
            imageIndex={imageIndex}
            activeImageUrl={activeImageUrl}
            frameMode={frameMode}
            detectedBoxes={detectedBoxes}
            activeBoxIndex={activeBoxIndex}
            activeBox={activeBox}
            imgLoadError={imgLoadError}
            isStageLocked={isStageLocked}
            detectPending={detectMut.isPending}
            refreshMediaPending={refreshMediaMut.isPending}
            onImgLoad={() => setImgLoadError(false)}
            onImgError={() => setImgLoadError(true)}
            onSelectImageIndex={setImageIndex}
            onSelectCameraBox={handleSelectCameraBox}
            onSwitchFrameMode={handleSwitchFrameMode}
            onRefreshMedia={() => void handleRefreshMedia()}
          />

          <div className="flex min-h-0 min-w-0 flex-col bg-surface lg:overflow-hidden">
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
                    const key = candidateKey(cand)
                    const isSelected = Boolean(selectedMap[key])
                    return (
                      <SearchCandidateCard
                        key={key}
                        row={row}
                        cand={cand}
                        visibleCandidates={visibleCandidates}
                        isSelected={isSelected}
                        isDisabled={!isSelected && atLimit}
                        onToggleSelect={toggleSelectCandidate}
                        onOpenCompare={onOpenCompare}
                      />
                    )
                  })}
                </div>
              )}
            </div>
          </div>
        </div>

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

export const SearchModal = MatchingSearchModal
