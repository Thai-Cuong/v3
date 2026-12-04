import React, { useRef, useState } from 'react'
import {
  Clapperboard,
  Heart,
  MessageCircle,
  MoveHorizontal,
  Share2,
  ShoppingBag,
  Smartphone,
} from 'lucide-react'
import type { MixPresetItem, StudioVideoItem } from '@/api/queries/studio'
import { cn, fmtDuration } from '@/shared/format'
import { buildLocalMediaUrl } from '@/shared/localPreview'
import { Button, Dialog, MediaThumb, SegmentedControl } from '@/shared/ui'
import {
  cssFilterFromParams,
  isRemoteVideo,
  type PresetParamsDraft,
} from './presetParams'

function ShopeeSafeZoneOverlay({ video }: { video: StudioVideoItem }) {
  const handle = video.channel_handle ? video.channel_handle.replace(/^@/, '') : 'tiktok'
  return (
    <div className="pointer-events-none absolute inset-0 z-20 flex flex-col justify-between p-2.5 text-white">
      <div className="flex items-center justify-between border-b border-dashed border-white/35 pb-1.5 text-[10px] font-medium text-white/80">
        <span>9:41</span>
        <span className="rounded bg-black/45 px-1.5 py-0.5 text-[9.5px]">Thanh trên Shopee</span>
        <span>5G</span>
      </div>

      <div className="flex items-end justify-between gap-2">
        <div className="min-w-0 flex-1 space-y-1.5 pr-1">
          <div className="flex items-center gap-1.5 rounded-lg border border-amber-300/60 bg-[#EE4D2D]/90 px-2 py-1.5 shadow">
            <ShoppingBag className="h-3.5 w-3.5 shrink-0 text-white" />
            <div className="min-w-0">
              <div className="truncate text-[10px] font-bold leading-tight">
                {video.first_product?.shopee_title ||
                  video.first_product?.title ||
                  'Sản phẩm giỏ hàng Shopee'}
              </div>
              <div className="text-[9px] text-white/85">
                Giỏ hàng Shopee (tránh đè chữ)
              </div>
            </div>
          </div>
          <div className="rounded border border-dashed border-white/35 bg-black/45 px-2 py-1">
            <div className="truncate text-[10px] font-semibold">@{handle}</div>
            <div className="line-clamp-1 text-[9.5px] text-white/80">
              {video.description || video.video_id}
            </div>
          </div>
        </div>

        <div className="flex shrink-0 flex-col items-center gap-2.5 rounded-lg border border-dashed border-white/35 bg-black/35 px-1.5 py-2 text-[9px]">
          <div className="flex flex-col items-center">
            <Heart className="h-4 w-4" />
            <span>11.2K</span>
          </div>
          <div className="flex flex-col items-center">
            <MessageCircle className="h-4 w-4" />
            <span>428</span>
          </div>
          <div className="flex flex-col items-center">
            <Share2 className="h-4 w-4" />
            <span>312</span>
          </div>
        </div>
      </div>
    </div>
  )
}

export interface ABPreviewModalProps {
  video: StudioVideoItem | null
  activePreset: MixPresetItem | null
  activePresetId: string
  activePresetParams: PresetParamsDraft
  desktopState: { online: boolean; previewToken: string; previewAddr: string }
  mixingPending: boolean
  onClose: () => void
  onMixVideo: (videoId: string) => void | Promise<void>
}

export function ABPreviewModal({
  video,
  activePreset,
  activePresetId,
  activePresetParams,
  desktopState,
  mixingPending,
  onClose,
  onMixVideo,
}: ABPreviewModalProps) {
  const [abFailed, setAbFailed] = useState<{ orig?: boolean; mixed?: boolean }>({})
  const [abMode, setAbMode] = useState<'slider' | 'side_by_side'>('slider')
  const [splitPct, setSplitPct] = useState(50)
  const [showSafeZone, setShowSafeZone] = useState(true)
  const sliderStageRef = useRef<HTMLDivElement>(null)
  const draggingSplitRef = useRef(false)

  React.useEffect(() => {
    if (video) {
      setAbFailed({})
      setSplitPct(50)
    }
  }, [video?.video_id, video?.latest_render_asset_id])

  const abOrigUrl =
    video && video.asset_id && desktopState.online && desktopState.previewToken && !abFailed.orig
      ? buildLocalMediaUrl(
          video.asset_id,
          desktopState.previewToken,
          desktopState.previewAddr || undefined
        )
      : ''
  const abMixUrl =
    video &&
    video.latest_render_asset_id &&
    desktopState.online &&
    desktopState.previewToken &&
    !abFailed.mixed
      ? buildLocalMediaUrl(
          video.latest_render_asset_id,
          desktopState.previewToken,
          desktopState.previewAddr || undefined
        )
      : ''

  const updateSplitFromClientX = (clientX: number) => {
    const el = sliderStageRef.current
    if (!el) return
    const rect = el.getBoundingClientRect()
    if (rect.width <= 0) return
    const pct = ((clientX - rect.left) / rect.width) * 100
    setSplitPct(Math.max(5, Math.min(95, pct)))
  }

  return (
    <Dialog
      open={Boolean(video)}
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      title="So sánh Trước / Sau"
      description={
        activePreset
          ? `Mẫu "${activePreset.name}" (${activePresetParams.width}×${activePresetParams.height} · ${activePresetParams.speed}x · Zoom ${activePresetParams.crop_zoom}% · ${activePresetParams.flip_h ? 'Lật ngang' : 'Giữ hướng'}).`
          : undefined
      }
      size="lg"
      footer={
        video && (
          <>
            <Button variant="secondary" onClick={onClose}>
              Đóng
            </Button>
            {!isRemoteVideo(video) && activePresetId && (
              <Button
                variant="primary"
                loading={mixingPending}
                onClick={async () => {
                  const id = video.video_id
                  onClose()
                  await onMixVideo(id)
                }}
              >
                <Clapperboard className="h-3.5 w-3.5" /> Mix video này
              </Button>
            )}
          </>
        )
      }
    >
      {video && (
        <div className="flex flex-col gap-4">
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-line-subtle bg-surface-subtle/50 px-3.5 py-2.5">
            <SegmentedControl
              value={abMode}
              onChange={setAbMode}
              options={[
                { value: 'slider', label: 'Kéo so sánh' },
                { value: 'side_by_side', label: 'Xem 2 bên' },
              ]}
            />
            <button
              type="button"
              onClick={() => setShowSafeZone((v) => !v)}
              className={cn(
                'inline-flex h-8 items-center gap-1.5 rounded-lg border px-3 text-[12.5px] font-medium transition-colors',
                showSafeZone
                  ? 'border-brand bg-brand-soft/60 font-semibold text-brand'
                  : 'border-line bg-surface text-ink-secondary hover:bg-surface-subtle'
              )}
            >
              <Smartphone className="h-3.5 w-3.5" />
              Khung giao diện Shopee: {showSafeZone ? 'Bật' : 'Tắt'}
            </button>
          </div>

          {!desktopState.online || !desktopState.previewToken ? (
            <div className="rounded-xl border border-amber-200 bg-amber-50/80 px-4 py-3 text-[12.5px] text-amber-900">
              App máy tính đang mất kết nối — mở ShopeeVideo.exe để phát trực tiếp file MP4.
            </div>
          ) : null}

          {abMode === 'slider' ? (
            <div className="flex flex-col items-center gap-3">
              <div
                ref={sliderStageRef}
                onPointerDown={(e) => {
                  draggingSplitRef.current = true
                  ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)
                  updateSplitFromClientX(e.clientX)
                }}
                onPointerMove={(e) => {
                  if (draggingSplitRef.current) updateSplitFromClientX(e.clientX)
                }}
                onPointerUp={() => {
                  draggingSplitRef.current = false
                }}
                onPointerCancel={() => {
                  draggingSplitRef.current = false
                }}
                className="relative aspect-[9/16] h-[470px] max-w-full cursor-ew-resize select-none overflow-hidden rounded-2xl border border-line bg-slate-950 touch-none"
              >
                {abOrigUrl ? (
                  <video
                    data-testid="ab-video-original"
                    src={abOrigUrl}
                    poster={video.cover_url || undefined}
                    muted
                    loop
                    playsInline
                    onError={() => setAbFailed((p) => ({ ...p, orig: true }))}
                    className="h-full w-full object-cover"
                  />
                ) : (
                  <img
                    src={video.cover_url}
                    alt="Video gốc TikTok"
                    draggable={false}
                    referrerPolicy="no-referrer"
                    className="h-full w-full object-cover"
                  />
                )}

                <div
                  className="absolute inset-0 overflow-hidden"
                  style={{ clipPath: `inset(0 0 0 ${splitPct}%)` }}
                >
                  {abMixUrl ? (
                    <video
                      data-testid="ab-video-mixed"
                      src={abMixUrl}
                      poster={video.cover_url || undefined}
                      muted
                      loop
                      playsInline
                      onError={() => setAbFailed((p) => ({ ...p, mixed: true }))}
                      className="h-full w-full object-cover"
                    />
                  ) : (
                    <img
                      src={video.cover_url}
                      alt="Sau Video Mix"
                      draggable={false}
                      referrerPolicy="no-referrer"
                      className="h-full w-full object-cover"
                      style={{
                        filter: cssFilterFromParams(activePresetParams),
                        transform: `${activePresetParams.flip_h ? 'scaleX(-1) ' : ''}scale(${1 + activePresetParams.crop_zoom / 100})`,
                      }}
                    />
                  )}
                </div>

                <span className="pointer-events-none absolute left-2.5 top-10 z-10 rounded bg-black/65 px-2 py-0.5 text-[11px] font-semibold text-white">
                  Bản gốc ({fmtDuration(video.duration_sec)})
                </span>
                <span className="pointer-events-none absolute right-2.5 top-10 z-10 rounded bg-brand/90 px-2 py-0.5 text-[11px] font-semibold text-white">
                  Sau Mix (
                  {fmtDuration(
                    Math.max(
                      1,
                      (video.duration_sec -
                        activePresetParams.trim_start -
                        activePresetParams.trim_end) /
                        Math.max(0.5, activePresetParams.speed)
                    )
                  )}
                  )
                </span>

                {showSafeZone && <ShopeeSafeZoneOverlay video={video} />}

                <div
                  className="pointer-events-none absolute inset-y-0 z-30 w-0.5 bg-white shadow-[0_0_8px_rgba(0,0,0,0.65)]"
                  style={{ left: `${splitPct}%` }}
                >
                  <div className="absolute left-1/2 top-1/2 flex h-8 w-8 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full border-2 border-white bg-brand text-white shadow-md">
                    <MoveHorizontal className="h-4 w-4" />
                  </div>
                </div>
              </div>
              <p className="text-[12px] text-ink-muted">
                Kéo thanh trượt trái / phải để soi khác biệt màu sắc, độ phóng to, hướng khung hình và kiểm tra vùng thẻ giỏ hàng Shopee.
              </p>
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-6 sm:grid-cols-2">
              <div className="flex flex-col gap-2">
                <div className="flex items-center justify-between text-[12.5px]">
                  <span className="font-semibold text-ink">Video gốc</span>
                  <span className="font-mono text-ink-muted">{fmtDuration(video.duration_sec)}</span>
                </div>
                <div className="relative aspect-[9/16] max-h-[430px] w-full overflow-hidden rounded-xl border border-line bg-slate-950">
                  {abOrigUrl ? (
                    <video
                      data-testid="ab-video-original"
                      src={abOrigUrl}
                      poster={video.cover_url || undefined}
                      controls
                      playsInline
                      onError={() => setAbFailed((p) => ({ ...p, orig: true }))}
                      className="h-full w-full object-contain"
                    />
                  ) : (
                    <MediaThumb src={video.cover_url} alt="Original" className="h-full w-full" />
                  )}
                </div>
              </div>

              <div className="flex flex-col gap-2">
                <div className="flex items-center justify-between text-[12.5px]">
                  <span className="font-semibold text-brand">Sau khi Mix</span>
                  <span className="font-mono text-ink-muted">
                    {fmtDuration(
                      Math.max(
                        1,
                        (video.duration_sec -
                          activePresetParams.trim_start -
                          activePresetParams.trim_end) /
                          Math.max(0.5, activePresetParams.speed)
                      )
                    )}
                  </span>
                </div>
                <div className="relative aspect-[9/16] max-h-[430px] w-full overflow-hidden rounded-xl border border-brand/50 bg-slate-950">
                  {abMixUrl ? (
                    <video
                      data-testid="ab-video-mixed"
                      src={abMixUrl}
                      poster={video.cover_url || undefined}
                      controls
                      playsInline
                      onError={() => setAbFailed((p) => ({ ...p, mixed: true }))}
                      className="h-full w-full object-contain"
                    />
                  ) : (
                    <img
                      src={video.cover_url}
                      alt="Mixed Preview"
                      referrerPolicy="no-referrer"
                      className="h-full w-full object-cover transition-all"
                      style={{
                        filter: cssFilterFromParams(activePresetParams),
                        transform: `${activePresetParams.flip_h ? 'scaleX(-1) ' : ''}scale(${1 + activePresetParams.crop_zoom / 100})`,
                      }}
                    />
                  )}
                  {showSafeZone && <ShopeeSafeZoneOverlay video={video} />}
                </div>
              </div>
            </div>
          )}
        </div>
      )}
    </Dialog>
  )
}
