import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  CalendarClock,
  ChevronLeft,
  ChevronRight,
  Clapperboard,
  Download,
  Film,
  Heart,
  MessageCircle,
  MoveHorizontal,
  Play,
  Plus,
  RotateCcw,
  Search,
  Share2,
  ShoppingBag,
  Sliders,
  Smartphone,
  Trash2,
} from 'lucide-react'
import { ApiError } from '@/api/client'
import { useDesktopDevices } from '@/api/queries/desktop'
import { useCreateDownloads } from '@/api/queries/library'
import {
  useApplyMixBulk,
  useCreateStudioPreset,
  useDeleteStudioPreset,
  useResetDefaultPresets,
  useStudioPresets,
  useStudioVideos,
  useTestMixPreset,
  useUpdateStudioPreset,
  type MixPresetItem,
  type StudioVideoItem,
} from '@/api/queries/studio'
import {
  Button,
  ConfirmDialog,
  DataTable,
  DesktopNoticeBanner,
  Dialog,
  FormField,
  Input,
  MediaThumb,
  PageHeader,
  Pagination,
  SectionPanel,
  SegmentedControl,
  Select,
  SelectionToolbar,
  SideSheet,
  StatusText,
  Switch,
  type ColumnSpec,
} from '@/components/ui'
import { useStudio } from '@/shared/context'
import { cn, fmtDuration, fmtRelativeTime } from '@/shared/format'
import { buildLocalMediaUrl, buildLocalThumbUrl } from '@/shared/localPreview'
import { readLocationQuery } from '@/shared/router'

type MixFilter = 'ALL' | 'NOT_DOWNLOADED' | 'UNMIXED' | 'MIXED' | 'FAILED'
const STUDIO_PAGE_SIZE = 20

interface PresetParamsDraft {
  speed: number
  audio_pitch: number
  crop_zoom: number
  width: number
  height: number
  flip_h: boolean
  brightness: number
  contrast: number
  saturation: number
  trim_start: number
  trim_end: number
  sharpen: number
  mute: boolean
  android_clean: boolean
}

const DEFAULT_PRESET_PARAMS: PresetParamsDraft = {
  speed: 1.04,
  audio_pitch: 1.02,
  crop_zoom: 3,
  width: 1080,
  height: 1920,
  flip_h: false,
  brightness: 0.02,
  contrast: 1.05,
  saturation: 1.06,
  trim_start: 0.0,
  trim_end: 0.0,
  sharpen: 0.3,
  mute: false,
  android_clean: true,
}

function clampFloat(val: number, min: number, max: number, fallback: number): number {
  if (!Number.isFinite(val)) return fallback
  return Math.max(min, Math.min(max, Number(val.toFixed(2))))
}

function parsePresetParams(raw?: Record<string, unknown>): PresetParamsDraft {
  const r = raw ?? {}
  const androidClean =
    r.android_clean !== undefined
      ? Boolean(r.android_clean)
      : r.strip_metadata !== undefined
        ? Boolean(r.strip_metadata)
        : true
  const rawSharpen =
    typeof r.sharpen === 'number'
      ? r.sharpen
      : typeof r.sharpen === 'string'
        ? parseFloat(r.sharpen)
        : DEFAULT_PRESET_PARAMS.sharpen
  return {
    speed: Number(r.speed ?? DEFAULT_PRESET_PARAMS.speed),
    audio_pitch: Number(r.audio_pitch ?? DEFAULT_PRESET_PARAMS.audio_pitch),
    crop_zoom: Number(r.crop_zoom ?? DEFAULT_PRESET_PARAMS.crop_zoom),
    width: Number(r.width ?? DEFAULT_PRESET_PARAMS.width),
    height: Number(r.height ?? DEFAULT_PRESET_PARAMS.height),
    flip_h: Boolean(r.flip_h ?? DEFAULT_PRESET_PARAMS.flip_h),
    brightness: Number(r.brightness ?? DEFAULT_PRESET_PARAMS.brightness),
    contrast: Number(r.contrast ?? DEFAULT_PRESET_PARAMS.contrast),
    saturation: Number(r.saturation ?? DEFAULT_PRESET_PARAMS.saturation),
    trim_start: clampFloat(Number(r.trim_start ?? r.start ?? 0), 0, 30, 0),
    trim_end: clampFloat(Number(r.trim_end ?? 0), 0, 30, 0),
    sharpen: clampFloat(rawSharpen, 0, 1.5, 0.0),
    mute: Boolean(r.mute ?? r.mute_audio ?? false),
    android_clean: androidClean,
  }
}

function isRemoteVideo(v: StudioVideoItem): boolean {
  return v.local_status === 'REMOTE' || v.mix_status === 'NOT_DOWNLOADED'
}

function ShopeeSafeZoneOverlay({ video }: { video: StudioVideoItem }) {
  const handle = video.channel_handle ? video.channel_handle.replace(/^@/, '') : 'tiktok'
  return (
    <div className="pointer-events-none absolute inset-0 z-20 flex flex-col justify-between p-2.5 text-white">
      {/* Top Safe Boundary */}
      <div className="flex items-center justify-between border-b border-dashed border-white/35 pb-1.5 text-[10px] font-medium text-white/80">
        <span>9:41</span>
        <span className="rounded bg-black/45 px-1.5 py-0.5 text-[9.5px]">Thanh trên Shopee</span>
        <span>5G</span>
      </div>

      {/* Bottom & Right Safe Zones */}
      <div className="flex items-end justify-between gap-2">
        {/* Bottom-left: Shopee Orange Cart Card + Caption */}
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

        {/* Right-side Interaction Buttons Column */}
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

function formatStudioError(err: unknown): string {
  if (err instanceof ApiError) {
    if (
      err.code === 'ASSET_NOT_DOWNLOADED' ||
      (err.status === 409 && err.code.includes('DOWNLOAD'))
    ) {
      return 'Video chưa được tải về máy tính. Vui lòng tải MP4 trước khi Mix.'
    }
    if (err.status === 409 || err.code === 'CONFLICT') {
      return `Tên mẫu Mix đã tồn tại. Vui lòng chọn tên khác. ${err.message}`
    }
    if (err.code === 'DESKTOP_OFFLINE' || err.status === 503) {
      return 'App máy tính đang mất kết nối. Hãy mở ShopeeVideo.exe để Mix video.'
    }
    return err.message || `Thao tác thất bại (HTTP ${err.status})`
  }
  return err instanceof Error ? err.message : String(err)
}

export default function StudioPage() {
  const {
    pushToast,
    navigate,
    openVideoPreview,
    desktopOnline: ctxDesktopOnline,
    previewToken: ctxToken,
    previewAddr: ctxAddr,
  } = useStudio()

  const initialQuery = useMemo(
    () => readLocationQuery(window.location.search, window.location.hash),
    []
  )

  const [page, setPage] = useState(1)
  const [filter, setFilter] = useState<MixFilter>('ALL')
  const [search, setSearch] = useState(
    initialQuery.q || initialQuery.query || initialQuery.video || ''
  )
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [activePresetId, setActivePresetId] = useState('')

  // Horizontal Preset Ribbon Scroll
  const presetScrollRef = useRef<HTMLDivElement>(null)
  const [presetScroll, setPresetScroll] = useState({ canLeft: false, canRight: false })

  // Preset editor SideSheet
  const [editorOpen, setEditorOpen] = useState(false)
  const [editingPreset, setEditingPreset] = useState<MixPresetItem | null>(null)
  const [presetName, setPresetName] = useState('')
  const [presetDesc, setPresetDesc] = useState('')
  const [presetIsDefault, setPresetIsDefault] = useState(false)
  const [draftParams, setDraftParams] = useState<PresetParamsDraft>(DEFAULT_PRESET_PARAMS)
  const [presetError, setPresetError] = useState('')
  const [deletePresetTarget, setDeletePresetTarget] = useState<MixPresetItem | null>(null)
  const [resetDefaultsOpen, setResetDefaultsOpen] = useState(false)

  // A/B Preview Modal (1:1 V2 Before/After Draggable Slider + Shopee Safe Zone + Local MP4 playback)
  const [abVideo, setAbVideo] = useState<StudioVideoItem | null>(null)
  const [abFailed, setAbFailed] = useState<{ orig?: boolean; mixed?: boolean }>({})
  const [abMode, setAbMode] = useState<'slider' | 'side_by_side'>('slider')
  const [splitPct, setSplitPct] = useState(50)
  const [showSafeZone, setShowSafeZone] = useState(true)
  const sliderStageRef = useRef<HTMLDivElement>(null)
  const draggingSplitRef = useRef(false)

  const desktopDevicesQuery = useDesktopDevices(true)
  const videosQuery = useStudioVideos({
    page,
    page_size: STUDIO_PAGE_SIZE,
    mix_status: filter,
    search,
  })
  useEffect(() => {
    setSelectedIds([])
  }, [page, filter, search])
  const presetsQuery = useStudioPresets(true)

  const createDownloadsMut = useCreateDownloads()
  const createPresetMut = useCreateStudioPreset()
  const updatePresetMut = useUpdateStudioPreset()
  const deletePresetMut = useDeleteStudioPreset()
  const resetPresetsMut = useResetDefaultPresets()
  const applyMixBulkMut = useApplyMixBulk()
  const testPresetMut = useTestMixPreset()

  const videos = videosQuery.data?.items ?? []
  const total = videosQuery.data?.total ?? 0
  const totalPages = Math.max(1, videosQuery.data?.total_pages ?? 1)
  const counts = videosQuery.data?.counts ?? {}
  const presets = presetsQuery.data?.items ?? []

  const syncPresetScroll = useCallback(() => {
    const el = presetScrollRef.current
    if (!el) return
    setPresetScroll({
      canLeft: el.scrollLeft > 4,
      canRight: el.scrollLeft + el.clientWidth < el.scrollWidth - 4,
    })
  }, [])

  const scrollPresets = useCallback((dir: -1 | 1) => {
    const el = presetScrollRef.current
    if (!el) return
    const step = Math.max(280, Math.round(el.clientWidth * 0.7))
    el.scrollBy({ left: dir * step, behavior: 'smooth' })
  }, [])

  useEffect(() => {
    const raf = window.requestAnimationFrame(syncPresetScroll)
    window.addEventListener('resize', syncPresetScroll)
    return () => {
      window.cancelAnimationFrame(raf)
      window.removeEventListener('resize', syncPresetScroll)
    }
  }, [presets.length, syncPresetScroll])

  // Resolve online desktop preview session
  const desktopDevices = desktopDevicesQuery.data?.items ?? []
  const resolveDesktopForVideo = (deviceMachineId?: string | null) => {
    if (deviceMachineId) {
      const exact = desktopDevices.find((d) => d.online && d.machine_id === deviceMachineId)
      if (exact) {
        return {
          online: true,
          previewToken: exact.preview_token || ctxToken || '',
          previewAddr: exact.preview_addr || ctxAddr || '',
        }
      }
      if (desktopDevices.length > 0) {
        return { online: false, previewToken: '', previewAddr: '' }
      }
    }
    const fallback = desktopDevices.find((d) => d.online) ?? null
    return {
      online: Boolean(fallback?.online) || ctxDesktopOnline,
      previewToken: fallback?.preview_token || ctxToken || '',
      previewAddr: fallback?.preview_addr || ctxAddr || '',
    }
  }

  const allCount =
    typeof counts.ALL === 'number'
      ? counts.ALL
      : (counts.NOT_DOWNLOADED ?? 0) +
        (counts.UNMIXED ?? 0) +
        (counts.MIXED ?? 0) +
        (counts.FAILED ?? 0)

  const unmixedAndFailedOnPage = useMemo(
    () =>
      videos
        .filter((v) => !isRemoteVideo(v) && (v.mix_status === 'UNMIXED' || v.mix_status === 'FAILED'))
        .map((v) => v.video_id),
    [videos]
  )

  useEffect(() => {
    if (presets.length === 0) return
    if (!activePresetId || !presets.some((p) => p.id === activePresetId)) {
      const def = presets.find((p) => p.is_default) ?? presets[0]
      setActivePresetId(def.id)
    }
  }, [presets, activePresetId])

  const activePreset = useMemo(
    () => presets.find((p) => p.id === activePresetId) ?? presets[0] ?? null,
    [presets, activePresetId]
  )

  const selectedVideos = useMemo(
    () => videos.filter((v) => selectedIds.includes(v.video_id)),
    [videos, selectedIds]
  )
  const selectedHasRemote = useMemo(
    () => selectedVideos.some((v) => isRemoteVideo(v)),
    [selectedVideos]
  )

  const openCreatePreset = () => {
    setEditingPreset(null)
    setPresetName('')
    setPresetDesc('')
    setPresetIsDefault(false)
    setDraftParams(DEFAULT_PRESET_PARAMS)
    setPresetError('')
    setEditorOpen(true)
  }

  const openEditPreset = (p: MixPresetItem) => {
    setEditingPreset(p)
    setPresetName(p.name)
    setPresetDesc(p.description || '')
    setPresetIsDefault(Boolean(p.is_default))
    setDraftParams(parsePresetParams(p.params))
    setPresetError('')
    setEditorOpen(true)
  }

  const handleSavePreset = async (e?: React.FormEvent) => {
    if (e) e.preventDefault()
    setPresetError('')
    if (!presetName.trim()) {
      setPresetError('Vui lòng nhập tên mẫu Mix.')
      return
    }
    const payloadParams: Record<string, unknown> = {
      ...(editingPreset?.params ?? {}),
      ...draftParams,
      trim_start: clampFloat(draftParams.trim_start, 0, 30, 0),
      trim_end: clampFloat(draftParams.trim_end, 0, 30, 0),
      sharpen: clampFloat(draftParams.sharpen, 0, 1.5, 0.0),
      mute: Boolean(draftParams.mute),
      mute_audio: Boolean(draftParams.mute),
    }
    delete payloadParams.strip_metadata
    delete payloadParams.text
    delete payloadParams.text_overlay
    delete payloadParams.text_position
    try {
      if (editingPreset) {
        await updatePresetMut.mutateAsync({
          presetId: editingPreset.id,
          body: {
            name: presetName.trim(),
            description: presetDesc.trim(),
            is_default: presetIsDefault,
            params: payloadParams,
          },
        })
        pushToast('success', `Đã cập nhật mẫu Mix "${presetName.trim()}".`)
      } else {
        const created = await createPresetMut.mutateAsync({
          name: presetName.trim(),
          description: presetDesc.trim(),
          is_default: presetIsDefault,
          params: payloadParams,
        })
        setActivePresetId(created.id)
        pushToast('success', `Đã tạo mẫu Mix "${created.name}".`)
      }
      setEditorOpen(false)
    } catch (err) {
      const msg = formatStudioError(err)
      setPresetError(msg)
      pushToast('error', msg)
    }
  }

  const handleDeletePreset = async () => {
    if (!deletePresetTarget) return
    try {
      await deletePresetMut.mutateAsync(deletePresetTarget.id)
      pushToast('success', `Đã xóa mẫu Mix "${deletePresetTarget.name}".`)
      if (editingPreset?.id === deletePresetTarget.id) {
        setEditorOpen(false)
      }
      setDeletePresetTarget(null)
    } catch (err) {
      pushToast('error', formatStudioError(err))
    }
  }

  const handleResetDefaults = async () => {
    try {
      await resetPresetsMut.mutateAsync()
      pushToast('success', 'Đã khôi phục các mẫu Mix mặc định.')
      setResetDefaultsOpen(false)
    } catch (err) {
      pushToast('error', formatStudioError(err))
    }
  }

  const handleDownloadVideo = async (videoId: string) => {
    try {
      const res = await createDownloadsMut.mutateAsync({
        video_id: videoId,
        refresh_url: false,
      })
      pushToast(
        res.failed > 0 ? 'warning' : 'success',
        res.failed > 0
          ? `Tải MP4 gặp lỗi cho video ${videoId}.`
          : `Đã đưa video ${videoId} vào hàng đợi tải MP4 về máy tính.`
      )
    } catch (err) {
      pushToast('error', formatStudioError(err))
    }
  }

  const handleMixVideos = async (videoIds: string[]) => {
    if (!activePresetId) {
      pushToast('warning', 'Vui lòng chọn hoặc tạo 1 mẫu Mix trước khi Mix.')
      return
    }
    const targets = videos.filter((v) => videoIds.includes(v.video_id))
    if (targets.some((v) => isRemoteVideo(v))) {
      pushToast('warning', 'Cần tải MP4 về máy tính trước khi Mix.')
      return
    }
    try {
      const res = await applyMixBulkMut.mutateAsync({
        preset_id: activePresetId,
        video_ids: videoIds,
      })
      pushToast(
        res.failed > 0 ? 'warning' : 'success',
        `Mix hoàn tất: ${res.completed} thành công, ${res.failed} lỗi.`
      )
      setSelectedIds([])
    } catch (err) {
      pushToast('error', formatStudioError(err))
    }
  }

  const handleTestPreset = async (v: StudioVideoItem) => {
    if (isRemoteVideo(v)) {
      pushToast('warning', 'Cần tải MP4 về máy tính trước khi Mix.')
      return
    }
    if (!activePresetId) {
      pushToast('warning', 'Vui lòng chọn 1 mẫu Mix để thử.')
      return
    }
    try {
      const res = await testPresetMut.mutateAsync({
        video_id: v.video_id,
        preset_id: activePresetId,
      })
      pushToast('success', 'Đã thử mẫu Mix — mở so sánh Trước / Sau.')
      setAbVideo({
        ...v,
        latest_render_asset_id: res.output_asset_id || v.latest_render_asset_id,
        mix_status: 'MIXED',
      })
      setAbFailed({})
    } catch (err) {
      pushToast('error', formatStudioError(err))
    }
  }

  const hasActiveFilters = filter !== 'ALL' || search.trim() !== ''

  const columns: ColumnSpec<StudioVideoItem>[] = [
    {
      id: 'video',
      header: 'Video nguồn',
      width: '32%',
      cell: (v) => {
        const pc = resolveDesktopForVideo(v.device_machine_id)
        const thumbSrc =
          !isRemoteVideo(v) && v.asset_id && pc.online && pc.previewToken
            ? buildLocalThumbUrl(v.asset_id, pc.previewToken, pc.previewAddr || undefined)
            : v.cover_url
        const handleLabel = v.channel_handle
          ? `@${v.channel_handle.replace(/^@/, '')}`
          : v.video_id
        return (
          <div className="flex min-w-0 items-center gap-3">
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation()
                openVideoPreview({
                  videoId: v.video_id,
                  handle: v.channel_handle || 'tiktok',
                  caption: v.description || '',
                  thumbnailUrl: v.cover_url || '',
                  durationSeconds: v.duration_sec || 0,
                  presetName: v.last_preset_name || undefined,
                  localAssetId: !isRemoteVideo(v)
                    ? v.latest_render_asset_id || v.asset_id
                    : undefined,
                  deviceMachineId: v.device_machine_id || undefined,
                })
              }}
              className="group relative h-16 w-11 shrink-0 overflow-hidden rounded-md border border-line bg-slate-900"
              title="Xem trước video"
            >
              <MediaThumb
                src={thumbSrc}
                alt={v.description || v.video_id}
                className="h-full w-full"
              />
              <span className="absolute inset-0 flex items-center justify-center bg-black/35 opacity-0 transition-opacity group-hover:opacity-100">
                <Play className="h-3.5 w-3.5 text-white" />
              </span>
            </button>
            <div className="min-w-0" title={`ID: ${v.video_id}`}>
              <div className="line-clamp-2 text-[13px] font-semibold text-ink">
                {v.description || '(Không có mô tả)'}
              </div>
              <div className="mt-1 truncate text-[11.5px] text-ink-muted">
                {handleLabel} ·{' '}
                <span className="font-mono tabular-nums">{fmtDuration(v.duration_sec)}</span>
              </div>
            </div>
          </div>
        )
      },
    },
    {
      id: 'product',
      header: 'Giỏ hàng',
      width: '23%',
      cell: (v) =>
        v.first_product ? (
          <div className="min-w-0">
            <div className="truncate text-[12.5px] font-medium text-ink">
              {v.first_product.shopee_title || v.first_product.title}
            </div>
            <div className="mt-0.5">
              <StatusText
                tone={
                  v.first_product.match_status === 'CONFIRMED'
                    ? 'success'
                    : v.first_product.match_status === 'REVIEW'
                      ? 'info'
                      : 'warning'
                }
                className="text-[11.5px]"
              >
                {v.first_product.match_status === 'CONFIRMED'
                  ? 'Đã ghép'
                  : v.first_product.match_status === 'REVIEW'
                    ? 'Chờ duyệt'
                    : 'Chưa ghép'}
              </StatusText>
            </div>
          </div>
        ) : (
          <span className="text-[12px] text-ink-faint">Không có giỏ</span>
        ),
    },
    {
      id: 'status',
      header: 'Trạng thái',
      width: '16%',
      sortValue: (v) => v.mix_status,
      cell: (v) => {
        if (isRemoteVideo(v)) {
          return (
            <div className="min-w-0">
              <StatusText tone="warning">Chưa tải</StatusText>
              <div className="mt-0.5 text-[11.5px] text-ink-muted">
                Cần tải MP4 trước
              </div>
            </div>
          )
        }
        if (v.mix_status === 'MIXED') {
          return <StatusText tone="success">Đã Mix</StatusText>
        }
        if (v.mix_status === 'FAILED') {
          return <StatusText tone="danger">Lỗi Mix</StatusText>
        }
        return <StatusText tone="neutral">Chưa Mix</StatusText>
      },
    },
    {
      id: 'output',
      header: 'Bản Mix',
      width: '20%',
      cell: (v) =>
        v.mix_status === 'MIXED' || v.latest_render_asset_id ? (
          <button
            type="button"
            title="So sánh Trước / Sau"
            onClick={(e) => {
              e.stopPropagation()
              setSplitPct(50)
              setAbVideo(v)
              setAbFailed({})
            }}
            className="min-w-0 text-left text-[12px] hover:opacity-85"
          >
            <div className="truncate font-medium text-ink-secondary">
              {v.last_preset_name || 'Mẫu Mix mặc định'}
            </div>
            <div className="truncate font-mono text-[11.5px] text-ink-muted tabular-nums">
              Đã Mix · {fmtRelativeTime(v.updated_at)}
            </div>
          </button>
        ) : (
          <span className="text-[12px] text-ink-faint">—</span>
        ),
    },
    {
      id: 'actions',
      header: 'Thao tác',
      align: 'center',
      width: '108px',
      cell: (v) => {
        const remote = isRemoteVideo(v)
        return (
          <div
            className="flex items-center justify-center"
            onClick={(e) => e.stopPropagation()}
          >
            {remote ? (
              <>
                <Button
                  size="sm"
                  variant="primary"
                  loading={createDownloadsMut.isPending}
                  onClick={() => void handleDownloadVideo(v.video_id)}
                >
                  <Download className="h-3.5 w-3.5" /> Tải MP4
                </Button>
                <button
                  type="button"
                  disabled
                  title="Cần tải MP4 về máy tính trước khi Mix"
                  data-testid={`mix-disabled-${v.video_id}`}
                  className="sr-only"
                >
                  Mix
                </button>
              </>
            ) : (
              <Button
                size="sm"
                variant={v.mix_status === 'MIXED' ? 'secondary' : 'primary'}
                loading={applyMixBulkMut.isPending}
                onClick={() => void handleMixVideos([v.video_id])}
              >
                {v.mix_status === 'MIXED' ? 'Mix lại' : 'Mix ngay'}
              </Button>
            )}
          </div>
        )
      },
    },
  ]

  const abPc = resolveDesktopForVideo(abVideo?.device_machine_id)
  const abOrigUrl =
    abVideo && abVideo.asset_id && abPc.online && abPc.previewToken && !abFailed.orig
      ? buildLocalMediaUrl(abVideo.asset_id, abPc.previewToken, abPc.previewAddr || undefined)
      : ''
  const abMixUrl =
    abVideo &&
    abVideo.latest_render_asset_id &&
    abPc.online &&
    abPc.previewToken &&
    !abFailed.mixed
      ? buildLocalMediaUrl(
          abVideo.latest_render_asset_id,
          abPc.previewToken,
          abPc.previewAddr || undefined
        )
      : ''

  const activePresetParams = useMemo(
    () => parsePresetParams(activePreset?.params),
    [activePreset?.params]
  )
  const cssFilterFromParams = (p: PresetParamsDraft) =>
    `brightness(${1 + p.brightness}) contrast(${p.contrast}) saturate(${p.saturation})`
  const updateSplitFromClientX = (clientX: number) => {
    const el = sliderStageRef.current
    if (!el) return
    const rect = el.getBoundingClientRect()
    if (rect.width <= 0) return
    const pct = ((clientX - rect.left) / rect.width) * 100
    setSplitPct(Math.max(5, Math.min(95, pct)))
  }

  return (
    <div className="flex flex-col gap-5 pb-10">
      <PageHeader
        title="Mix video"
        count={total}
        subtitle="Mix video chống trùng hàng loạt và xem trước kết quả."
        actions={
          <>
            <Button variant="secondary" onClick={openCreatePreset}>
              <Plus className="h-3.5 w-3.5" /> Tạo mẫu Mix
            </Button>
            <Button
              variant="primary"
              loading={applyMixBulkMut.isPending}
              disabled={unmixedAndFailedOnPage.length === 0 || !activePresetId}
              onClick={() => void handleMixVideos(unmixedAndFailedOnPage)}
            >
              <Clapperboard className="h-3.5 w-3.5" /> Mix tất cả chưa xong ({unmixedAndFailedOnPage.length})
            </Button>
          </>
        }
      />

      <DesktopNoticeBanner contextText="Cần mở App máy tính để Mix video bằng CPU/GPU máy bạn." />

      {/* Active Preset Control Ribbon */}
      <SectionPanel
        title={`Mẫu Mix đang chọn (${presets.length})`}
        subtitle="Các lệnh Mix bên dưới sẽ áp dụng mẫu này."
        actions={
          <>
            <Button size="sm" variant="ghost" onClick={() => setResetDefaultsOpen(true)}>
              <RotateCcw className="h-3.5 w-3.5" /> Khôi phục mặc định
            </Button>
            <Button
              size="sm"
              variant="secondary"
              disabled={!activePreset}
              onClick={() => activePreset && openEditPreset(activePreset)}
            >
              <Sliders className="h-3.5 w-3.5" /> Sửa mẫu Mix
            </Button>
          </>
        }
      >
        <div className="px-5 py-4">
          {presets.length === 0 ? (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-dashed border-line px-4 py-3 text-[13px] text-ink-muted">
              <span>Chưa có mẫu Mix nào. Hãy tạo mới hoặc khôi phục mẫu mặc định.</span>
              <Button size="sm" variant="secondary" onClick={() => setResetDefaultsOpen(true)}>
                Khôi phục mặc định
              </Button>
            </div>
          ) : (
            <div className="flex items-center gap-2.5">
              <button
                type="button"
                aria-label="Xem preset trước"
                disabled={!presetScroll.canLeft}
                onClick={() => scrollPresets(-1)}
                className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-line bg-surface text-ink-secondary shadow-xs transition-colors hover:bg-surface-hover hover:text-ink disabled:pointer-events-none disabled:opacity-30"
              >
                <ChevronLeft className="h-4 w-4" />
              </button>

              <div
                ref={presetScrollRef}
                onScroll={syncPresetScroll}
                className="flex min-w-0 flex-1 flex-nowrap gap-3 overflow-x-auto scroll-smooth [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
              >
                {presets.map((p) => {
                  const active = p.id === activePreset?.id
                  const params = parsePresetParams(p.params)
                  return (
                    <div
                      key={p.id}
                      role="button"
                      tabIndex={0}
                      onClick={() => setActivePresetId(p.id)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault()
                          setActivePresetId(p.id)
                        }
                      }}
                      className={cn(
                        'flex w-[270px] shrink-0 cursor-pointer flex-col justify-between gap-2 rounded-xl border p-3.5 text-left transition-all md:w-[calc((100%-24px)/3)] md:min-w-[260px]',
                        active
                          ? 'border-brand bg-brand-soft/35'
                          : 'border-line bg-surface hover:border-line-strong'
                      )}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="flex min-w-0 items-center gap-1.5">
                          <span className="truncate text-[13.5px] font-semibold text-ink">
                            {p.name}
                          </span>
                          {p.is_default && (
                            <span className="shrink-0 rounded bg-surface-subtle px-1.5 py-0.5 text-[10px] font-medium text-ink-secondary">
                              Mặc định
                            </span>
                          )}
                        </div>
                        <div className="flex shrink-0 items-center gap-1.5">
                          {active && (
                            <span className="text-[11.5px] font-semibold text-brand">Đang chọn</span>
                          )}
                          <button
                            type="button"
                            title="Xóa mẫu Mix"
                            aria-label={`Xóa ${p.name}`}
                            onClick={(e) => {
                              e.stopPropagation()
                              setDeletePresetTarget(p)
                            }}
                            className="rounded p-1 text-ink-faint transition-colors hover:bg-red-50 hover:text-red-600"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      </div>

                      <p className="line-clamp-2 text-[12px] leading-snug text-ink-muted">
                        {p.description || 'Cấu hình xử lý video chống trùng chuẩn Shopee Video.'}
                      </p>

                      <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 pt-1 font-mono text-[11px] text-ink-secondary tabular-nums">
                        <span>
                          {params.width}×{params.height}
                        </span>
                        <span>·</span>
                        <span>{params.speed}x</span>
                        <span>·</span>
                        <span>Zoom {params.crop_zoom}%</span>
                        <span>·</span>
                        <span>{params.flip_h ? 'Lật ngang' : 'Giữ hướng'}</span>
                        {params.sharpen > 0 && (
                          <>
                            <span>·</span>
                            <span>Nét {params.sharpen.toFixed(1)}</span>
                          </>
                        )}
                        {params.mute && (
                          <>
                            <span>·</span>
                            <span className="text-amber-700">Tắt tiếng</span>
                          </>
                        )}
                      </div>
                    </div>
                  )
                })}
              </div>

              <button
                type="button"
                aria-label="Xem preset tiếp theo"
                disabled={!presetScroll.canRight}
                onClick={() => scrollPresets(1)}
                className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-line bg-surface text-ink-secondary shadow-xs transition-colors hover:bg-surface-hover hover:text-ink disabled:pointer-events-none disabled:opacity-30"
              >
                <ChevronRight className="h-4 w-4" />
              </button>
            </div>
          )}
        </div>
      </SectionPanel>

      {/* Batch Production Table */}
      <SectionPanel
        selectionBar={
          selectedIds.length > 0 ? (
            <SelectionToolbar
              count={selectedIds.length}
              label="video"
              onClear={() => setSelectedIds([])}
            >
              <Button
                size="sm"
                variant="primary"
                disabled={selectedHasRemote || !activePresetId}
                title={selectedHasRemote ? 'Cần tải MP4 về máy tính trước khi Mix' : undefined}
                loading={applyMixBulkMut.isPending}
                onClick={() => void handleMixVideos(selectedIds)}
              >
                <Clapperboard className="h-3.5 w-3.5" /> Mix {selectedIds.length} video với &ldquo;
                {activePreset?.name || 'Mẫu Mix'}&rdquo;
              </Button>
              <Button size="sm" variant="secondary" onClick={() => navigate('publishing')}>
                <CalendarClock className="h-3.5 w-3.5" /> Sang Lịch đăng
              </Button>
              {selectedHasRemote && (
                <span className="inline-flex items-center gap-1 text-[12px] font-medium text-amber-800">
                  <AlertTriangle className="h-3.5 w-3.5" /> Cần tải MP4 về máy tính trước khi Mix
                </span>
              )}
            </SelectionToolbar>
          ) : undefined
        }
        toolbar={
          <div className="flex w-full flex-wrap items-center gap-2 lg:flex-nowrap">
            <div className="relative min-w-[200px] flex-1">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-muted" />
              <Input
                value={search}
                onChange={(e) => {
                  setSearch(e.target.value)
                  setPage(1)
                }}
                placeholder="Tìm mô tả, Video ID, kênh..."
                className="pl-9"
              />
            </div>

            <Select
              aria-label="Lọc trạng thái Mix"
              value={filter}
              onChange={(e) => {
                setFilter(e.target.value as MixFilter)
                setPage(1)
              }}
              className="w-40 shrink-0"
            >
              <option value="ALL">Tất cả ({allCount})</option>
              <option value="NOT_DOWNLOADED">Chưa tải ({counts.NOT_DOWNLOADED ?? 0})</option>
              <option value="UNMIXED">Chưa Mix ({counts.UNMIXED ?? 0})</option>
              <option value="MIXED">Đã Mix ({counts.MIXED ?? 0})</option>
              <option value="FAILED">Lỗi Mix ({counts.FAILED ?? 0})</option>
            </Select>

            <Button
              variant="secondary"
              disabled={!hasActiveFilters}
              onClick={() => {
                setFilter('ALL')
                setSearch('')
                setPage(1)
              }}
              className="shrink-0"
            >
              <RotateCcw className="h-3.5 w-3.5" /> Đặt lại
            </Button>
          </div>
        }
        footer={
          <Pagination
            page={page}
            totalPages={totalPages}
            totalItems={total}
            itemLabel="video"
            onPageChange={setPage}
          />
        }
      >
        <DataTable
          columns={columns}
          data={videos}
          getRowId={(v) => v.video_id}
          loading={videosQuery.isLoading}
          selectable
          selectedIds={selectedIds}
          onSelectedChange={setSelectedIds}
          onRowClick={(v) => {
            setAbVideo(v)
            setAbFailed({})
          }}
          minWidth="900px"
          emptyIcon={<Film className="h-5 w-5" />}
          emptyTitle={
            hasActiveFilters
              ? 'Không có video nào khớp bộ lọc'
              : 'Chưa có video nào trong danh sách xử lý'
          }
          emptyDetail="Hãy tải MP4 từ Thư viện video trước khi Mix video."
          emptyAction={
            <Button size="sm" variant="primary" onClick={() => navigate('library')}>
              Mở Thư viện video
            </Button>
          }
        />
      </SectionPanel>

      {/* Grouped Preset Editor Side Sheet (V2 structure + 4 practical FFmpeg controls, 0 Text Overlay) */}
      <SideSheet
        open={editorOpen}
        onOpenChange={setEditorOpen}
        title={editingPreset ? 'Sửa mẫu Mix' : 'Tạo mẫu Mix mới'}
        subtitle="Thiết lập thông số chống trùng, cắt video và chất lượng đầu ra."
        width="lg"
        footer={
          <div className="flex w-full items-center justify-between">
            <div>
              {editingPreset && presets.length > 1 && (
                <Button
                  variant="danger"
                  size="sm"
                  loading={deletePresetMut.isPending}
                  onClick={() => setDeletePresetTarget(editingPreset)}
                >
                  <Trash2 className="h-3.5 w-3.5" /> Xóa mẫu Mix
                </Button>
              )}
            </div>
            <div className="flex items-center gap-2">
              <Button variant="secondary" onClick={() => setEditorOpen(false)}>
                Hủy
              </Button>
              <Button
                variant="primary"
                loading={createPresetMut.isPending || updatePresetMut.isPending}
                onClick={() => void handleSavePreset()}
              >
                {editingPreset ? 'Lưu mẫu Mix' : 'Tạo mẫu Mix'}
              </Button>
            </div>
          </div>
        }
      >
        <form onSubmit={handleSavePreset} className="flex flex-col gap-6">
          {presetError && (
            <div className="rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-[12.5px] font-medium text-red-700">
              {presetError}
            </div>
          )}

          <div className="grid grid-cols-1 gap-4">
            <FormField label="Tên mẫu Mix" required>
              <Input
                value={presetName}
                onChange={(e) => setPresetName(e.target.value)}
                placeholder="VD: Mix nhẹ 1.04x 1080p"
              />
            </FormField>
            <FormField label="Mô tả ngắn">
              <Input
                value={presetDesc}
                onChange={(e) => setPresetDesc(e.target.value)}
                placeholder="Ghi chú ngắn về mẫu Mix này..."
              />
            </FormField>
          </div>

          <div className="border-t border-line pt-5">
            <h3 className="mb-3 text-[13.5px] font-semibold text-ink">
              1. Chống trùng &amp; Cắt video
            </h3>
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <FormField label={`Tốc độ (${draftParams.speed}x)`}>
                <Input
                  type="number"
                  step="0.01"
                  min="0.8"
                  max="1.5"
                  value={draftParams.speed}
                  onChange={(e) =>
                    setDraftParams((p) => ({ ...p, speed: Number(e.target.value) || 1 }))
                  }
                />
              </FormField>
              <FormField label={`Phóng to viền (${draftParams.crop_zoom}%)`}>
                <Input
                  type="number"
                  step="0.5"
                  min="0"
                  max="20"
                  value={draftParams.crop_zoom}
                  onChange={(e) =>
                    setDraftParams((p) => ({ ...p, crop_zoom: Number(e.target.value) || 0 }))
                  }
                />
              </FormField>
              <FormField label="Cắt đầu (giây)" hint="Bỏ đoạn đầu (0 – 30 giây)">
                <Input
                  type="number"
                  data-testid="studio-trim-start"
                  aria-label="Cắt đầu (giây)"
                  step="0.1"
                  min="0"
                  max="30"
                  value={draftParams.trim_start}
                  onChange={(e) =>
                    setDraftParams((p) => ({
                      ...p,
                      trim_start: clampFloat(Number(e.target.value), 0, 30, 0),
                    }))
                  }
                />
              </FormField>
              <FormField label="Cắt cuối (giây)" hint="Bỏ đoạn cuối / logo (0 – 30 giây)">
                <Input
                  type="number"
                  data-testid="studio-trim-end"
                  aria-label="Cắt cuối (giây)"
                  step="0.1"
                  min="0"
                  max="30"
                  value={draftParams.trim_end}
                  onChange={(e) =>
                    setDraftParams((p) => ({
                      ...p,
                      trim_end: clampFloat(Number(e.target.value), 0, 30, 0),
                    }))
                  }
                />
              </FormField>
            </div>

            <div className="mt-4 flex flex-col gap-3 rounded-xl border border-line-subtle bg-surface-subtle/50 p-3.5">
              <div className="flex items-center justify-between gap-3">
                <div>
                  <div className="text-[13px] font-medium text-ink">
                    Lật ngang video
                  </div>
                  <div className="text-[12px] text-ink-muted">
                    Nên tắt nếu video có nhiều chữ hoặc tên thương hiệu.
                  </div>
                </div>
                <Switch
                  checked={draftParams.flip_h}
                  onChange={(v) => setDraftParams((p) => ({ ...p, flip_h: v }))}
                  label="Lật ngang video"
                />
              </div>
              <div className="flex items-center justify-between gap-3 border-t border-line-subtle pt-3">
                <div>
                  <div className="text-[13px] font-medium text-ink">Tắt tiếng gốc</div>
                  <div className="text-[12px] text-ink-muted">
                    Xóa âm thanh gốc khi Mix video.
                  </div>
                </div>
                <Switch
                  checked={draftParams.mute}
                  onChange={(v) => setDraftParams((p) => ({ ...p, mute: v }))}
                  label="Tắt tiếng gốc"
                />
              </div>
              <div className="flex items-center justify-between gap-3 border-t border-line-subtle pt-3">
                <div>
                  <div className="text-[13px] font-medium text-ink">Xóa metadata gốc</div>
                  <div className="text-[12px] text-ink-muted">
                    Xóa thông tin file TikTok trước khi đăng Shopee.
                  </div>
                </div>
                <Switch
                  checked={draftParams.android_clean}
                  onChange={(v) => setDraftParams((p) => ({ ...p, android_clean: v }))}
                  label="Xóa metadata gốc"
                />
              </div>
              <div className="flex items-center justify-between gap-3 border-t border-line-subtle pt-3">
                <div>
                  <div className="text-[13px] font-medium text-ink">Đặt làm mặc định</div>
                  <div className="text-[12px] text-ink-muted">
                    Tự chọn mẫu này khi Mix tự động và Mix hàng loạt.
                  </div>
                </div>
                <Switch
                  checked={presetIsDefault}
                  onChange={setPresetIsDefault}
                  label="Mẫu Mix mặc định"
                />
              </div>
            </div>
          </div>

          <div className="border-t border-line pt-5">
            <h3 className="mb-3 text-[13.5px] font-semibold text-ink">
              2. Màu sắc &amp; Chất lượng
            </h3>
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
              <FormField label="Độ phân giải">
                <Select
                  value={`${draftParams.width}x${draftParams.height}`}
                  onChange={(e) => {
                    const [w, h] = e.target.value.split('x').map(Number)
                    setDraftParams((p) => ({ ...p, width: w || 1080, height: h || 1920 }))
                  }}
                >
                  <option value="1080x1920">1080×1920 (FHD)</option>
                  <option value="720x1280">720×1280 (HD)</option>
                </Select>
              </FormField>
              <FormField label="Tương phản">
                <Input
                  type="number"
                  step="0.02"
                  min="0.8"
                  max="1.4"
                  value={draftParams.contrast}
                  onChange={(e) =>
                    setDraftParams((p) => ({ ...p, contrast: Number(e.target.value) || 1 }))
                  }
                />
              </FormField>
              <FormField label="Độ đậm màu">
                <Input
                  type="number"
                  step="0.02"
                  min="0.8"
                  max="1.5"
                  value={draftParams.saturation}
                  onChange={(e) =>
                    setDraftParams((p) => ({ ...p, saturation: Number(e.target.value) || 1 }))
                  }
                />
              </FormField>
              <FormField label="Độ sáng">
                <Input
                  type="number"
                  step="0.01"
                  min="-0.3"
                  max="0.3"
                  value={draftParams.brightness}
                  onChange={(e) =>
                    setDraftParams((p) => ({ ...p, brightness: Number(e.target.value) || 0 }))
                  }
                />
              </FormField>
              <FormField label="Cao độ âm thanh">
                <Input
                  type="number"
                  step="0.01"
                  min="0.8"
                  max="1.3"
                  value={draftParams.audio_pitch}
                  onChange={(e) =>
                    setDraftParams((p) => ({ ...p, audio_pitch: Number(e.target.value) || 1 }))
                  }
                />
              </FormField>
              <FormField label={`Độ nét (${draftParams.sharpen.toFixed(1)})`}>
                <div className="flex items-center gap-2.5 pt-1.5">
                  <input
                    type="range"
                    data-testid="studio-sharpen"
                    aria-label="Độ nét"
                    min={0}
                    max={1.5}
                    step={0.1}
                    value={draftParams.sharpen}
                    onChange={(e) =>
                      setDraftParams((p) => ({
                        ...p,
                        sharpen: clampFloat(parseFloat(e.target.value), 0, 1.5, 0),
                      }))
                    }
                    className="h-2 flex-1 cursor-pointer accent-brand"
                  />
                  <span className="w-8 text-right font-mono text-[12px] font-semibold text-ink tabular-nums">
                    {draftParams.sharpen.toFixed(1)}
                  </span>
                </div>
              </FormField>
            </div>
          </div>
        </form>
      </SideSheet>

      {/* A/B BEFORE-AFTER SLIDER + SHOPEE SAFE ZONE PREVIEW DIALOG (1:1 V2 size="lg" + Local MP4 playback) */}
      <Dialog
        open={Boolean(abVideo)}
        onOpenChange={(open) => {
          if (!open) setAbVideo(null)
        }}
        title="So sánh Trước / Sau"
        description={
          activePreset
            ? `Mẫu "${activePreset.name}" (${activePresetParams.width}×${activePresetParams.height} · ${activePresetParams.speed}x · Zoom ${activePresetParams.crop_zoom}% · ${activePresetParams.flip_h ? 'Lật ngang' : 'Giữ hướng'}).`
            : undefined
        }
        size="lg"
        footer={
          abVideo && (
            <>
              <Button variant="secondary" onClick={() => setAbVideo(null)}>
                Đóng
              </Button>
              {!isRemoteVideo(abVideo) && activePresetId && (
                <Button
                  variant="primary"
                  loading={applyMixBulkMut.isPending}
                  onClick={async () => {
                    const id = abVideo.video_id
                    setAbVideo(null)
                    await handleMixVideos([id])
                  }}
                >
                  <Clapperboard className="h-3.5 w-3.5" /> Mix video này
                </Button>
              )}
            </>
          )
        }
      >
        {abVideo && (
          <div className="flex flex-col gap-4">
            {/* Preview Controls Bar */}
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

            {!abPc.online || !abPc.previewToken ? (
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
                  {/* Base Layer: Original A */}
                  {abOrigUrl ? (
                    <video
                      data-testid="ab-video-original"
                      src={abOrigUrl}
                      poster={abVideo.cover_url || undefined}
                      muted
                      loop
                      playsInline
                      onError={() => setAbFailed((p) => ({ ...p, orig: true }))}
                      className="h-full w-full object-cover"
                    />
                  ) : (
                    <img
                      src={abVideo.cover_url}
                      alt="Video gốc TikTok"
                      draggable={false}
                      referrerPolicy="no-referrer"
                      className="h-full w-full object-cover"
                    />
                  )}

                  {/* Clipped Layer: Mixed B (right side of divider) */}
                  <div
                    className="absolute inset-0 overflow-hidden"
                    style={{ clipPath: `inset(0 0 0 ${splitPct}%)` }}
                  >
                    {abMixUrl ? (
                      <video
                        data-testid="ab-video-mixed"
                        src={abMixUrl}
                        poster={abVideo.cover_url || undefined}
                        muted
                        loop
                        playsInline
                        onError={() => setAbFailed((p) => ({ ...p, mixed: true }))}
                        className="h-full w-full object-cover"
                      />
                    ) : (
                      <img
                        src={abVideo.cover_url}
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

                  {/* Corner Labels */}
                  <span className="pointer-events-none absolute left-2.5 top-10 z-10 rounded bg-black/65 px-2 py-0.5 text-[11px] font-semibold text-white">
                    Bản gốc ({fmtDuration(abVideo.duration_sec)})
                  </span>
                  <span className="pointer-events-none absolute right-2.5 top-10 z-10 rounded bg-brand/90 px-2 py-0.5 text-[11px] font-semibold text-white">
                    Sau Mix (
                    {fmtDuration(
                      Math.max(
                        1,
                        (abVideo.duration_sec -
                          activePresetParams.trim_start -
                          activePresetParams.trim_end) /
                          Math.max(0.5, activePresetParams.speed)
                      )
                    )}
                    )
                  </span>

                  {/* Safe Zone Overlay */}
                  {showSafeZone && <ShopeeSafeZoneOverlay video={abVideo} />}

                  {/* Draggable Divider Line & Handle */}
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
                {/* Original Frame */}
                <div className="flex flex-col gap-2">
                  <div className="flex items-center justify-between text-[12.5px]">
                    <span className="font-semibold text-ink">Video gốc</span>
                    <span className="font-mono text-ink-muted">
                      {fmtDuration(abVideo.duration_sec)}
                    </span>
                  </div>
                  <div className="relative aspect-[9/16] max-h-[430px] w-full overflow-hidden rounded-xl border border-line bg-slate-950">
                    {abOrigUrl ? (
                      <video
                        data-testid="ab-video-original"
                        src={abOrigUrl}
                        poster={abVideo.cover_url || undefined}
                        controls
                        playsInline
                        onError={() => setAbFailed((p) => ({ ...p, orig: true }))}
                        className="h-full w-full object-contain"
                      />
                    ) : (
                      <MediaThumb src={abVideo.cover_url} alt="Original" className="h-full w-full" />
                    )}
                  </div>
                </div>

                {/* Mixed Preview Frame */}
                <div className="flex flex-col gap-2">
                  <div className="flex items-center justify-between text-[12.5px]">
                    <span className="font-semibold text-brand">Sau khi Mix</span>
                    <span className="font-mono text-ink-muted">
                      {fmtDuration(
                        Math.max(
                          1,
                          (abVideo.duration_sec -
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
                        poster={abVideo.cover_url || undefined}
                        controls
                        playsInline
                        onError={() => setAbFailed((p) => ({ ...p, mixed: true }))}
                        className="h-full w-full object-contain"
                      />
                    ) : (
                      <img
                        src={abVideo.cover_url}
                        alt="Mixed Preview"
                        referrerPolicy="no-referrer"
                        className="h-full w-full object-cover transition-all"
                        style={{
                          filter: cssFilterFromParams(activePresetParams),
                          transform: `${activePresetParams.flip_h ? 'scaleX(-1) ' : ''}scale(${1 + activePresetParams.crop_zoom / 100})`,
                        }}
                      />
                    )}
                    {showSafeZone && <ShopeeSafeZoneOverlay video={abVideo} />}
                  </div>
                </div>
              </div>
            )}
          </div>
        )}
      </Dialog>

      <ConfirmDialog
        open={Boolean(deletePresetTarget)}
        onOpenChange={(open) => {
          if (!open) setDeletePresetTarget(null)
        }}
        title="Xóa mẫu Mix?"
        description={`Xóa mẫu Mix "${deletePresetTarget?.name ?? ''}"? Các video đã Mix trước đó vẫn được giữ nguyên.`}
        confirmLabel="Xóa mẫu Mix"
        danger
        loading={deletePresetMut.isPending}
        onConfirm={handleDeletePreset}
      />

      <ConfirmDialog
        open={resetDefaultsOpen}
        onOpenChange={setResetDefaultsOpen}
        title="Khôi phục mẫu Mix mặc định?"
        description="Tạo lại các mẫu Mix mặc định của phần mềm."
        confirmLabel="Khôi phục"
        danger={false}
        loading={resetPresetsMut.isPending}
        onConfirm={handleResetDefaults}
      />
    </div>
  )
}
