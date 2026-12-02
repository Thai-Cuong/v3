import React, { useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  Clapperboard,
  Download,
  Edit3,
  Eye,
  Film,
  Plus,
  RotateCcw,
  Search,
  Sliders,
  Sparkles,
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
  Textarea,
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
  fps: number
  crf: number
}

const DEFAULT_PRESET_PARAMS: PresetParamsDraft = {
  speed: 1.03,
  audio_pitch: 1.02,
  crop_zoom: 3,
  width: 1080,
  height: 1920,
  flip_h: false,
  brightness: 0.02,
  contrast: 1.05,
  saturation: 1.05,
  trim_start: 0,
  trim_end: 0,
  sharpen: 0.0,
  mute: false,
  android_clean: true,
  fps: 30,
  crf: 22,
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
    fps: Number(r.fps ?? DEFAULT_PRESET_PARAMS.fps),
    crf: Number(r.crf ?? DEFAULT_PRESET_PARAMS.crf),
  }
}

function isRemoteVideo(v: StudioVideoItem): boolean {
  return v.local_status === 'REMOTE' || v.mix_status === 'NOT_DOWNLOADED'
}

function formatStudioError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.code === 'ASSET_NOT_DOWNLOADED' || (err.status === 409 && err.code.includes('DOWNLOAD'))) {
      return 'Video chưa được tải về máy tính. Vui lòng tải MP4 trước khi Mix.'
    }
    if (err.status === 409 || err.code === 'CONFLICT') {
      return `Tên preset đã tồn tại. Vui lòng chọn tên khác. ${err.message}`
    }
    if (err.code === 'DESKTOP_OFFLINE' || err.status === 503) {
      return 'Ứng dụng máy tính ShopeeVideo đang ngoại tuyến. Hãy mở ứng dụng để Mix video.'
    }
    return err.message || `Thao tác thất bại (HTTP ${err.status})`
  }
  return err instanceof Error ? err.message : String(err)
}

export default function StudioPage() {
  const {
    pushToast,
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
  const [search, setSearch] = useState(initialQuery.q || '')
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [activePresetId, setActivePresetId] = useState('')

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

  // A/B Local Preview Modal
  const [abVideo, setAbVideo] = useState<StudioVideoItem | null>(null)
  const [abFailed, setAbFailed] = useState<{ orig?: boolean; mixed?: boolean }>({})

  const desktopDevicesQuery = useDesktopDevices(true)
  const videosQuery = useStudioVideos({
    page,
    page_size: STUDIO_PAGE_SIZE,
    mix_status: filter,
    search,
  })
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

  // Resolve online desktop preview session (prefer online PC matching video's device_machine_id)
  const desktopDevices = desktopDevicesQuery.data?.items ?? []
  const resolveDesktopForVideo = (deviceMachineId?: string | null) => {
    if (deviceMachineId) {
      const exact = desktopDevices.find((d) => d.online && d.machine_id === deviceMachineId)
      if (exact) {
        return {
          online: true,
          previewToken: exact.preview_token || ctxToken || '',
          previewAddr: exact.preview_addr || ctxAddr || 'http://127.0.0.1:17890',
        }
      }
    }
    const fallback = desktopDevices.find((d) => d.online) ?? null
    return {
      online: Boolean(fallback?.online) || ctxDesktopOnline,
      previewToken: fallback?.preview_token || ctxToken || '',
      previewAddr: fallback?.preview_addr || ctxAddr || 'http://127.0.0.1:17890',
    }
  }

  const allCount =
    typeof counts.ALL === 'number'
      ? counts.ALL
      : (counts.NOT_DOWNLOADED ?? 0) +
        (counts.UNMIXED ?? 0) +
        (counts.MIXED ?? 0) +
        (counts.FAILED ?? 0)

  useEffect(() => {
    if (presets.length === 0) return
    if (!activePresetId || !presets.some((p) => p.id === activePresetId)) {
      const def = presets.find((p) => p.is_default) ?? presets[0]
      setActivePresetId(def.id)
    }
  }, [presets, activePresetId])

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
      setPresetError('Vui lòng nhập tên preset.')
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
        pushToast('success', `Đã cập nhật preset "${presetName.trim()}".`)
      } else {
        const created = await createPresetMut.mutateAsync({
          name: presetName.trim(),
          description: presetDesc.trim(),
          is_default: presetIsDefault,
          params: payloadParams,
        })
        setActivePresetId(created.id)
        pushToast('success', `Đã tạo preset "${created.name}".`)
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
      pushToast('success', `Đã xóa preset "${deletePresetTarget.name}".`)
      setDeletePresetTarget(null)
    } catch (err) {
      pushToast('error', formatStudioError(err))
    }
  }

  const handleResetDefaults = async () => {
    try {
      await resetPresetsMut.mutateAsync()
      pushToast('success', 'Đã khôi phục bộ Preset mặc định.')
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
          : `Đã đưa video ${videoId} vào hàng đợi tải MP4 về PC.`
      )
    } catch (err) {
      pushToast('error', formatStudioError(err))
    }
  }

  const handleMixVideos = async (videoIds: string[]) => {
    if (!activePresetId) {
      pushToast('warning', 'Vui lòng chọn hoặc tạo 1 Preset trước khi Mix.')
      return
    }
    const targets = videos.filter((v) => videoIds.includes(v.video_id))
    if (targets.some((v) => isRemoteVideo(v))) {
      pushToast('warning', 'Cần tải MP4 về PC trước khi Mix')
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
      pushToast('warning', 'Cần tải MP4 về PC trước khi Mix')
      return
    }
    if (!activePresetId) {
      pushToast('warning', 'Vui lòng chọn 1 Preset để thử.')
      return
    }
    try {
      const res = await testPresetMut.mutateAsync({
        video_id: v.video_id,
        preset_id: activePresetId,
      })
      pushToast('success', `Thử Preset xong (${res.status}) — mở xem trước A/B để đối chiếu.`)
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
      width: '34%',
      cell: (v) => {
        const pc = resolveDesktopForVideo(v.device_machine_id)
        const thumbSrc =
          !isRemoteVideo(v) && v.asset_id && pc.online && pc.previewToken
            ? buildLocalThumbUrl(v.asset_id, pc.previewToken, pc.previewAddr)
            : v.cover_url
        return (
          <div className="flex min-w-0 items-center gap-3">
            <MediaThumb
              src={thumbSrc}
              alt={v.description || v.video_id}
              className="h-14 w-10 shrink-0 rounded-lg border border-line"
            />
            <div className="min-w-0">
              <div className="line-clamp-2 text-[13px] font-medium leading-snug text-ink">
                {v.description || '(Không có mô tả)'}
              </div>
              <div className="mt-0.5 flex items-center gap-2 font-mono text-[11px] text-ink-muted">
                <span>{v.video_id}</span>
                <span>· {fmtDuration(v.duration_sec)}</span>
              </div>
            </div>
          </div>
        )
      },
    },
    {
      id: 'mix_status',
      header: 'Trạng thái Mix',
      width: '18%',
      cell: (v) => {
        if (isRemoteVideo(v)) {
          return (
            <div>
              <StatusText tone="warning">Chưa tải MP4</StatusText>
              <div className="mt-0.5 text-[11px] text-amber-700">
                Cần tải MP4 về PC trước khi Mix
              </div>
            </div>
          )
        }
        if (v.mix_status === 'MIXED') {
          return (
            <div>
              <StatusText tone="success">Đã Mix</StatusText>
              {v.last_preset_name && (
                <div className="mt-0.5 truncate text-[11px] text-ink-muted">
                  Preset: {v.last_preset_name}
                </div>
              )}
            </div>
          )
        }
        if (v.mix_status === 'FAILED') {
          return <StatusText tone="danger">Lỗi Mix</StatusText>
        }
        return <StatusText tone="info">Chưa Mix (Sẵn sàng)</StatusText>
      },
    },
    {
      id: 'assets',
      header: 'Tệp video trên máy',
      width: '20%',
      cell: (v) => (
        <div className="font-mono text-[11px] text-ink-muted">
          <div className="truncate">Video gốc: {v.asset_id ? 'Đã tải' : 'Chưa tải'}</div>
          <div className="truncate text-ink-secondary">
            Video đã Mix: {v.latest_render_asset_id ? 'Sẵn sàng' : 'Chưa có'}
          </div>
        </div>
      ),
    },
    {
      id: 'updated',
      header: 'Cập nhật',
      width: '10%',
      cell: (v) => <span className="text-[12px] text-ink-muted">{fmtRelativeTime(v.updated_at)}</span>,
    },
    {
      id: 'actions',
      header: 'Thao tác',
      width: '18%',
      align: 'right',
      cell: (v) => {
        const remote = isRemoteVideo(v)
        return (
          <div className="flex items-center justify-end gap-1.5" onClick={(e) => e.stopPropagation()}>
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
                <Button
                  size="sm"
                  variant="secondary"
                  disabled
                  title="Cần tải MP4 về PC trước khi Mix"
                  data-testid={`mix-disabled-${v.video_id}`}
                >
                  <Clapperboard className="h-3.5 w-3.5" /> Mix
                </Button>
              </>
            ) : (
              <>
                <Button
                  size="sm"
                  variant="primary"
                  loading={applyMixBulkMut.isPending}
                  onClick={() => void handleMixVideos([v.video_id])}
                >
                  <Clapperboard className="h-3.5 w-3.5" /> Mix
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  loading={testPresetMut.isPending}
                  onClick={() => void handleTestPreset(v)}
                >
                  <Sparkles className="h-3.5 w-3.5" /> Thử
                </Button>
                <Button
                  size="icon-sm"
                  variant="ghost"
                  title="So sánh Video gốc và Video đã Mix"
                  onClick={() => {
                    setAbVideo(v)
                    setAbFailed({})
                  }}
                >
                  <Eye className="h-4 w-4" />
                </Button>
              </>
            )}
          </div>
        )
      },
    },
  ]

  const abPc = resolveDesktopForVideo(abVideo?.device_machine_id)
  const abOrigUrl =
    abVideo && abVideo.asset_id && abPc.online && abPc.previewToken && !abFailed.orig
      ? buildLocalMediaUrl(abVideo.asset_id, abPc.previewToken, abPc.previewAddr)
      : ''
  const abMixUrl =
    abVideo &&
    abVideo.latest_render_asset_id &&
    abPc.online &&
    abPc.previewToken &&
    !abFailed.mixed
      ? buildLocalMediaUrl(abVideo.latest_render_asset_id, abPc.previewToken, abPc.previewAddr)
      : ''

  return (
    <div className="mx-auto flex w-full max-w-[1440px] flex-col gap-5">
      <PageHeader
        title="Video Mix Studio"
        count={total}
        subtitle="Biến đổi chống trùng video trực tiếp trên máy tính và so sánh Video gốc với Video đã Mix."
        actions={
          <>
            <Button variant="secondary" onClick={() => setResetDefaultsOpen(true)}>
              <RotateCcw className="h-4 w-4" /> Khôi phục mặc định
            </Button>
            <Button variant="primary" onClick={openCreatePreset}>
              <Plus className="h-4 w-4" /> Tạo Preset mới
            </Button>
          </>
        }
      />

      <DesktopNoticeBanner contextText="Cần mở ứng dụng máy tính ShopeeVideo để chạy Mix video và xem trước Video gốc / Video đã Mix." />

      {/* Preset Manager Strip */}
      <SectionPanel
        title="Bộ Preset Mix video"
        subtitle="Chọn preset đang kích hoạt để áp dụng Mix hàng loạt hoặc Thử Preset."
      >
        <div className="flex gap-3 overflow-x-auto p-4">
          {presets.length === 0 ? (
            <div className="flex w-full items-center justify-between rounded-lg border border-dashed border-line px-4 py-3 text-[13px] text-ink-muted">
              <span>Chưa có Preset nào. Hãy tạo mới hoặc khôi phục bộ Preset mặc định.</span>
              <Button size="sm" variant="secondary" onClick={() => setResetDefaultsOpen(true)}>
                Khôi phục mặc định
              </Button>
            </div>
          ) : (
            presets.map((p) => {
              const active = p.id === activePresetId
              const params = parsePresetParams(p.params)
              return (
                <div
                  key={p.id}
                  onClick={() => setActivePresetId(p.id)}
                  className={cn(
                    'flex w-[250px] shrink-0 cursor-pointer flex-col justify-between gap-2 rounded-xl border p-3.5 transition-all',
                    active
                      ? 'border-brand bg-brand-soft/30 ring-1 ring-brand/25'
                      : 'border-line bg-surface hover:border-line-strong'
                  )}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex items-center gap-1.5">
                        <span className="truncate text-[13.5px] font-semibold text-ink">
                          {p.name}
                        </span>
                        {p.is_default && (
                          <span className="rounded bg-brand/10 px-1.5 py-0.5 text-[10px] font-semibold text-brand">
                            Mặc định
                          </span>
                        )}
                      </div>
                      <p className="mt-0.5 line-clamp-1 text-[11.5px] text-ink-muted">
                        {p.description || 'Bộ thông số Mix video chuẩn Shopee'}
                      </p>
                    </div>
                    <div className="flex shrink-0 items-center gap-0.5" onClick={(e) => e.stopPropagation()}>
                      <Button
                        size="icon-sm"
                        variant="ghost"
                        title="Sửa Preset"
                        onClick={() => openEditPreset(p)}
                      >
                        <Edit3 className="h-3.5 w-3.5" />
                      </Button>
                      <Button
                        size="icon-sm"
                        variant="ghost"
                        title="Xóa Preset"
                        onClick={() => setDeletePresetTarget(p)}
                      >
                        <Trash2 className="h-3.5 w-3.5 text-red-600" />
                      </Button>
                    </div>
                  </div>
                  <div className="flex flex-wrap gap-1 font-mono text-[10.5px] text-ink-secondary">
                    <span className="rounded bg-surface-subtle px-1.5 py-0.5">
                      {params.speed}x
                    </span>
                    <span className="rounded bg-surface-subtle px-1.5 py-0.5">
                      zoom {params.crop_zoom}%
                    </span>
                    <span className="rounded bg-surface-subtle px-1.5 py-0.5">
                      {params.width}x{params.height}
                    </span>
                    {params.trim_start > 0 && (
                      <span className="rounded bg-surface-subtle px-1.5 py-0.5">
                        đầu -{params.trim_start}s
                      </span>
                    )}
                    {params.trim_end > 0 && (
                      <span className="rounded bg-surface-subtle px-1.5 py-0.5">
                        đuôi -{params.trim_end}s
                      </span>
                    )}
                    {params.sharpen > 0 && (
                      <span className="rounded bg-surface-subtle px-1.5 py-0.5">
                        nét {params.sharpen.toFixed(1)}
                      </span>
                    )}
                    {params.mute && (
                      <span className="rounded bg-amber-50 px-1.5 py-0.5 text-amber-800">
                        Tắt tiếng
                      </span>
                    )}
                  </div>
                </div>
              )
            })
          )}
        </div>
      </SectionPanel>

      {/* Studio Video Table */}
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
                title={selectedHasRemote ? 'Cần tải MP4 về PC trước khi Mix' : undefined}
                loading={applyMixBulkMut.isPending}
                onClick={() => void handleMixVideos(selectedIds)}
              >
                <Clapperboard className="h-3.5 w-3.5" /> Mix hàng loạt
              </Button>
              {selectedHasRemote && (
                <span className="inline-flex items-center gap-1 text-[12px] font-medium text-amber-800">
                  <AlertTriangle className="h-3.5 w-3.5" /> Cần tải MP4 về PC trước khi Mix
                </span>
              )}
            </SelectionToolbar>
          ) : undefined
        }
        toolbar={
          <div className="flex w-full flex-wrap items-center justify-between gap-2.5">
            <SegmentedControl
              value={filter}
              onChange={(next) => {
                setFilter(next)
                setPage(1)
              }}
              options={[
                { value: 'ALL', label: 'Tất cả', count: allCount },
                { value: 'NOT_DOWNLOADED', label: 'Chưa tải MP4', count: counts.NOT_DOWNLOADED },
                { value: 'UNMIXED', label: 'Chưa Mix', count: counts.UNMIXED },
                { value: 'MIXED', label: 'Đã Mix', count: counts.MIXED },
                { value: 'FAILED', label: 'Lỗi', count: counts.FAILED },
              ]}
            />

            <div className="flex items-center gap-2">
              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-faint" />
                <Input
                  value={search}
                  onChange={(e) => {
                    setSearch(e.target.value)
                    setPage(1)
                  }}
                  placeholder="Tìm mã video, mô tả..."
                  className="w-[220px] pl-8"
                />
              </div>
              {hasActiveFilters && (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    setFilter('ALL')
                    setSearch('')
                    setPage(1)
                  }}
                >
                  <RotateCcw className="h-3.5 w-3.5" /> Đặt lại
                </Button>
              )}
            </div>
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
          minWidth="860px"
          emptyTitle={hasActiveFilters ? 'Không có video nào khớp bộ lọc' : 'Chưa có video trong Studio'}
          emptyDetail="Hãy tải MP4 từ Thư viện video trước khi áp dụng bộ lọc Mix."
          emptyIcon={<Film className="h-5 w-5" />}
        />
      </SectionPanel>

      {/* Preset Editor SideSheet */}
      <SideSheet
        open={editorOpen}
        onOpenChange={setEditorOpen}
        title={editingPreset ? `Chỉnh sửa Preset: ${editingPreset.name}` : 'Tạo Preset Mix video'}
        subtitle="Cấu hình thông số xử lý hình ảnh, cắt đầu/đuôi, độ nét và âm thanh chuẩn Shopee Video."
        width="lg"
        footer={
          <>
            <Button variant="secondary" onClick={() => setEditorOpen(false)}>
              Hủy
            </Button>
            <Button
              variant="primary"
              loading={createPresetMut.isPending || updatePresetMut.isPending}
              onClick={() => void handleSavePreset()}
            >
              <Sliders className="h-4 w-4" /> {editingPreset ? 'Lưu Preset' : 'Tạo Preset'}
            </Button>
          </>
        }
      >
        <form onSubmit={handleSavePreset} className="flex flex-col gap-4">
          {presetError && (
            <div className="rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-[12.5px] font-medium text-red-700">
              {presetError}
            </div>
          )}

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <FormField label="Tên Preset" required>
              <Input
                value={presetName}
                onChange={(e) => setPresetName(e.target.value)}
                placeholder="VD: Mix Nhẹ 1.03x chuẩn Shopee"
              />
            </FormField>
            <FormField label="Độ phân giải đầu ra">
              <Select
                value={`${draftParams.width}x${draftParams.height}`}
                onChange={(e) => {
                  const [w, h] = e.target.value.split('x').map(Number)
                  setDraftParams((p) => ({ ...p, width: w || 1080, height: h || 1920 }))
                }}
              >
                <option value="1080x1920">1080 × 1920 (Full HD 9:16)</option>
                <option value="720x1280">720 × 1280 (HD 9:16)</option>
              </Select>
            </FormField>
          </div>

          <FormField label="Mô tả">
            <Textarea
              rows={2}
              value={presetDesc}
              onChange={(e) => setPresetDesc(e.target.value)}
              placeholder="Mô tả mục đích sử dụng preset..."
            />
          </FormField>

          {/* 4 Practical FFmpeg Controls (W7-3) */}
          <div className="grid grid-cols-1 gap-3 rounded-xl border border-brand-border/50 bg-brand-soft/15 p-3.5 sm:grid-cols-2">
            <FormField label="Cắt đầu (giây)" hint="Bỏ đoạn mở đầu thừa (0 – 30 giây)">
              <Input
                type="number"
                data-testid="studio-trim-start"
                aria-label="Cắt đầu (giây)"
                step="0.5"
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
            <FormField label="Cắt đuôi (giây)" hint="Bỏ đoạn kết thúc / logo cuối (0 – 30 giây)">
              <Input
                type="number"
                data-testid="studio-trim-end"
                aria-label="Cắt đuôi (giây)"
                step="0.5"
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
            <FormField
              label={`Tăng độ nét (${draftParams.sharpen.toFixed(1)})`}
              hint="Mức 0.0 (tắt) → 1.5 (rõ nét tối đa)"
            >
              <div className="flex items-center gap-3 pt-1">
                <input
                  type="range"
                  data-testid="studio-sharpen"
                  aria-label="Tăng độ nét"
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
                <span className="w-9 text-right font-mono text-[12.5px] font-semibold text-ink tabular-nums">
                  {draftParams.sharpen.toFixed(1)}
                </span>
              </div>
            </FormField>
            <div className="flex items-center justify-between rounded-lg border border-line bg-surface px-3 py-2">
              <div>
                <div className="text-[13px] font-semibold text-ink">Tắt tiếng gốc</div>
                <div className="text-[11.5px] text-ink-muted">Xóa toàn bộ âm thanh gốc của video</div>
              </div>
              <Switch
                checked={draftParams.mute}
                onChange={(v) => setDraftParams((p) => ({ ...p, mute: v }))}
                label="Tắt tiếng gốc"
              />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
            <FormField label="Tốc độ phát">
              <Input
                type="number"
                step="0.01"
                min="0.8"
                max="1.5"
                value={draftParams.speed}
                onChange={(e) => setDraftParams((p) => ({ ...p, speed: Number(e.target.value) }))}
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
                  setDraftParams((p) => ({ ...p, audio_pitch: Number(e.target.value) }))
                }
              />
            </FormField>
            <FormField label="Phóng to / Cắt viền (%)">
              <Input
                type="number"
                step="1"
                min="0"
                max="20"
                value={draftParams.crop_zoom}
                onChange={(e) =>
                  setDraftParams((p) => ({ ...p, crop_zoom: Number(e.target.value) }))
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
                  setDraftParams((p) => ({ ...p, brightness: Number(e.target.value) }))
                }
              />
            </FormField>
            <FormField label="Tương phản">
              <Input
                type="number"
                step="0.01"
                min="0.7"
                max="1.5"
                value={draftParams.contrast}
                onChange={(e) =>
                  setDraftParams((p) => ({ ...p, contrast: Number(e.target.value) }))
                }
              />
            </FormField>
            <FormField label="Bão hòa màu">
              <Input
                type="number"
                step="0.01"
                min="0.5"
                max="1.8"
                value={draftParams.saturation}
                onChange={(e) =>
                  setDraftParams((p) => ({ ...p, saturation: Number(e.target.value) }))
                }
              />
            </FormField>
          </div>

          <div className="flex flex-col gap-2.5 rounded-xl border border-line bg-surface-subtle/50 p-3.5">
            <label className="flex cursor-pointer items-center justify-between text-[13px]">
              <span>Lật ngang khung hình</span>
              <Switch
                checked={draftParams.flip_h}
                onChange={(v) => setDraftParams((p) => ({ ...p, flip_h: v }))}
                label="Lật ngang"
              />
            </label>
            <label className="flex cursor-pointer items-center justify-between text-[13px]">
              <span>Xóa thông tin tệp gốc &amp; chuẩn hóa luồng MP4</span>
              <Switch
                checked={draftParams.android_clean}
                onChange={(v) => setDraftParams((p) => ({ ...p, android_clean: v }))}
                label="Chuẩn hóa luồng MP4"
              />
            </label>
            <label className="flex cursor-pointer items-center justify-between text-[13px]">
              <span>Đặt làm Preset mặc định</span>
              <Switch
                checked={presetIsDefault}
                onChange={setPresetIsDefault}
                label="Preset mặc định"
              />
            </label>
          </div>
        </form>
      </SideSheet>

      {/* A/B Local Preview Modal */}
      <Dialog
        open={Boolean(abVideo)}
        onOpenChange={(open) => {
          if (!open) setAbVideo(null)
        }}
        title="So sánh Video gốc & Video đã Mix"
        description={
          abVideo
            ? `Đối chiếu trực tiếp Video gốc và Video đã Mix cho #${abVideo.video_id} từ máy tính.`
            : undefined
        }
        size="xl"
        footer={
          <Button variant="secondary" onClick={() => setAbVideo(null)}>
            Đóng
          </Button>
        }
      >
        {abVideo && (
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            {/* Video A: Original */}
            <div className="flex flex-col gap-2">
              <div className="flex items-center justify-between text-[12.5px] font-semibold text-ink">
                <span>A · Video gốc</span>
                <span className="text-[11.5px] font-normal text-ink-muted">
                  {abVideo.asset_id ? 'Đã tải trên máy' : 'Chưa tải'}
                </span>
              </div>
              <div className="relative flex aspect-[9/16] max-h-[480px] w-full items-center justify-center overflow-hidden rounded-xl border border-line bg-slate-950">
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
                  <div className="px-4 text-center text-[12.5px] text-white/80">
                    {!abPc.online || !abPc.previewToken
                      ? 'Ứng dụng máy tính đang ngoại tuyến — hãy mở ShopeeVideo để xem trước.'
                      : 'Chưa có tệp Video gốc trên máy.'}
                  </div>
                )}
              </div>
            </div>

            {/* Video B: Mixed */}
            <div className="flex flex-col gap-2">
              <div className="flex items-center justify-between text-[12.5px] font-semibold text-brand">
                <span>B · Video đã Mix ({abVideo.last_preset_name || 'Mặc định'})</span>
                <span className="text-[11.5px] font-normal text-ink-muted">
                  {abVideo.latest_render_asset_id ? 'Sẵn sàng' : 'Chưa Mix'}
                </span>
              </div>
              <div className="relative flex aspect-[9/16] max-h-[480px] w-full items-center justify-center overflow-hidden rounded-xl border border-brand-border bg-slate-950">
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
                  <div className="px-4 text-center text-[12.5px] text-white/80">
                    {!abPc.online || !abPc.previewToken
                      ? 'Ứng dụng máy tính đang ngoại tuyến.'
                      : 'Video này chưa có bản Mix. Hãy bấm Mix hoặc Thử Preset trước.'}
                  </div>
                )}
              </div>
            </div>
          </div>
        )}
      </Dialog>

      <ConfirmDialog
        open={Boolean(deletePresetTarget)}
        onOpenChange={(open) => {
          if (!open) setDeletePresetTarget(null)
        }}
        title="Xóa Preset?"
        description={`Xóa preset "${deletePresetTarget?.name ?? ''}"? Các video đã Mix trước đó vẫn giữ nguyên tệp.`}
        confirmLabel="Xóa Preset"
        danger
        loading={deletePresetMut.isPending}
        onConfirm={handleDeletePreset}
      />

      <ConfirmDialog
        open={resetDefaultsOpen}
        onOpenChange={setResetDefaultsOpen}
        title="Khôi phục bộ Preset mặc định?"
        description="Tạo lại các preset Mix video chuẩn mặc định của hệ thống."
        confirmLabel="Khôi phục"
        danger={false}
        loading={resetPresetsMut.isPending}
        onConfirm={handleResetDefaults}
      />
    </div>
  )
}
