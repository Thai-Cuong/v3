import React from 'react'
import {
  AlertTriangle,
  Camera,
  Image as ImageIcon,
  LoaderCircle,
  Maximize2,
  RefreshCw,
  Scan,
} from 'lucide-react'
import type { DetectedBoundingBox } from '@/api/queries/matching'
import { cn } from '@/shared/format'
import { Button } from '@/shared/ui'

export type ImageFrameMode = 'auto' | 'full'

export interface CropBoxEditorProps {
  title: string
  images: string[]
  imageIndex: number
  activeImageUrl: string
  frameMode: ImageFrameMode
  detectedBoxes: DetectedBoundingBox[]
  activeBoxIndex: number
  activeBox: DetectedBoundingBox | null
  imgLoadError: boolean
  isStageLocked: boolean
  detectPending: boolean
  refreshMediaPending: boolean
  onImgLoad: () => void
  onImgError: () => void
  onSelectImageIndex: (idx: number) => void
  onSelectCameraBox: (boxIdx: number) => void
  onSwitchFrameMode: (mode: ImageFrameMode) => void
  onRefreshMedia: () => void
}

export function CropBoxEditor({
  title,
  images,
  imageIndex,
  activeImageUrl,
  frameMode,
  detectedBoxes,
  activeBoxIndex,
  activeBox,
  imgLoadError,
  isStageLocked,
  detectPending,
  refreshMediaPending,
  onImgLoad,
  onImgError,
  onSelectImageIndex,
  onSelectCameraBox,
  onSwitchFrameMode,
  onRefreshMedia,
}: CropBoxEditorProps) {
  return (
    <div className="flex flex-col gap-3 border-b border-line bg-surface-subtle/40 p-4 lg:border-b-0 lg:border-r lg:overflow-y-auto">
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
            alt={title}
            referrerPolicy="no-referrer"
            draggable={false}
            onLoad={onImgLoad}
            onError={onImgError}
            className="pointer-events-none h-full w-full bg-slate-900 object-contain"
          />
        ) : (
          <div className="flex h-full w-full flex-col items-center justify-center gap-2 bg-surface-subtle p-4 text-center text-ink-faint">
            <ImageIcon className="h-7 w-7" />
            <span className="text-[11.5px] text-ink-muted">Chưa tải được ảnh sản phẩm</span>
          </div>
        )}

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
                onClick={() => onSelectCameraBox(idx)}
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

        {isStageLocked && (
          <div
            data-testid="stage-loading-badge"
            className="absolute inset-x-0 bottom-3 z-20 flex justify-center"
          >
            <span className="inline-flex items-center gap-1.5 rounded-full bg-slate-900/85 px-3 py-1 text-[11.5px] font-medium text-white shadow">
              <LoaderCircle className="h-3.5 w-3.5 animate-spin text-brand" />
              {detectPending ? 'Đang nhận diện sản phẩm...' : 'Đang tìm...'}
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
                onClick={() => onSelectImageIndex(idx)}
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
            onClick={() => onSwitchFrameMode('auto')}
          >
            <Scan className="h-3.5 w-3.5" /> Tự chọn vùng
          </Button>
          <Button
            size="sm"
            data-testid="frame-mode-full"
            variant={frameMode === 'full' ? 'primary' : 'secondary'}
            disabled={isStageLocked}
            onClick={() => onSwitchFrameMode('full')}
          >
            <Maximize2 className="h-3.5 w-3.5" /> Cả ảnh
          </Button>
        </div>

        <button
          type="button"
          data-testid="refresh-product-media-btn"
          disabled={refreshMediaPending || isStageLocked}
          onClick={onRefreshMedia}
          className="inline-flex h-8 items-center gap-1 rounded-lg border border-line bg-surface px-2.5 text-[12px] font-medium text-ink-secondary transition-colors hover:border-brand/40 hover:text-brand disabled:opacity-50"
          title="Lấy lại ảnh sản phẩm từ video TikTok gốc"
        >
          <RefreshCw className={cn('h-3 w-3', refreshMediaPending && 'animate-spin')} />
          Làm mới ảnh
        </button>
      </div>

      <p className="text-[11.5px] leading-relaxed text-ink-muted">
        Bấm biểu tượng máy ảnh để tìm vật thể khác, hoặc chọn ảnh bên trên ({images.length} ảnh).
      </p>
    </div>
  )
}
