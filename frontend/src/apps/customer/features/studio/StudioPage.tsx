import React, { useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  CalendarClock,
  Clapperboard,
  Film,
  Plus,
  RotateCcw,
  Search,
} from 'lucide-react'
import { useDesktopDevices } from '@/api/queries/desktop'
import { useCreateDownloads } from '@/api/queries/library'
import {
  useApplyMixBulk,
  useCreateStudioPreset,
  useDeleteStudioPreset,
  useResetDefaultPresets,
  useStudioPresets,
  useStudioVideos,
  useUpdateStudioPreset,
  type MixPresetItem,
  type StudioVideoItem,
} from '@/api/queries/studio'
import { useCustomerAuth } from '@/apps/customer/shell/CustomerAuthProvider'
import { DesktopNoticeBanner } from '@/apps/customer/shell/DesktopNoticeBanner'
import { useShellUI } from '@/apps/customer/shell/ShellUIProvider'
import { readLocationQuery } from '@/shared/router'
import {
  Button,
  ConfirmDialog,
  DataTable,
  Input,
  PageHeader,
  Pagination,
  SectionPanel,
  Select,
  SelectionToolbar,
} from '@/shared/ui'
import { ABPreviewModal } from './ABPreviewModal'
import { PresetEditorSheet } from './PresetEditorSheet'
import { PresetRibbon } from './PresetRibbon'
import { buildStudioColumns } from './studioColumns'
import {
  DEFAULT_PRESET_PARAMS,
  clampFloat,
  formatStudioError,
  isRemoteVideo,
  parsePresetParams,
  type PresetParamsDraft,
} from './presetParams'

type MixFilter = 'ALL' | 'NOT_DOWNLOADED' | 'UNMIXED' | 'MIXED' | 'FAILED'
const STUDIO_PAGE_SIZE = 20

export default function StudioPage() {
  const {
    desktopOnline: ctxDesktopOnline,
    previewToken: ctxToken,
    previewAddr: ctxAddr,
  } = useCustomerAuth()
  const { pushToast, navigate, openVideoPreview } = useShellUI()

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

  const [editorOpen, setEditorOpen] = useState(false)
  const [editingPreset, setEditingPreset] = useState<MixPresetItem | null>(null)
  const [presetName, setPresetName] = useState('')
  const [presetDesc, setPresetDesc] = useState('')
  const [presetIsDefault, setPresetIsDefault] = useState(false)
  const [draftParams, setDraftParams] = useState<PresetParamsDraft>(DEFAULT_PRESET_PARAMS)
  const [presetError, setPresetError] = useState('')
  const [deletePresetTarget, setDeletePresetTarget] = useState<MixPresetItem | null>(null)
  const [resetDefaultsOpen, setResetDefaultsOpen] = useState(false)

  const [abVideo, setAbVideo] = useState<StudioVideoItem | null>(null)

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

  const videos = videosQuery.data?.items ?? []
  const total = videosQuery.data?.total ?? 0
  const totalPages = Math.max(1, videosQuery.data?.total_pages ?? 1)
  const counts = videosQuery.data?.counts ?? {}
  const presets = presetsQuery.data?.items ?? []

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

  const hasActiveFilters = filter !== 'ALL' || search.trim() !== ''

  const columns = buildStudioColumns({
    resolveDesktopForVideo,
    openVideoPreview,
    onOpenABPreview: (v) => setAbVideo(v),
    onDownloadVideo: (id) => void handleDownloadVideo(id),
    onMixVideos: (ids) => void handleMixVideos(ids),
    downloading: createDownloadsMut.isPending,
    mixing: applyMixBulkMut.isPending,
  })

  const activePresetParams = useMemo(
    () => parsePresetParams(activePreset?.params),
    [activePreset?.params]
  )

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
              title="Chỉ tính các video đã tải MP4 về máy và chưa Mix xong trên trang này"
              onClick={() => void handleMixVideos(unmixedAndFailedOnPage)}
            >
              <Clapperboard className="h-3.5 w-3.5" /> Mix video đã tải (
              {unmixedAndFailedOnPage.length})
            </Button>
          </>
        }
      />

      <DesktopNoticeBanner contextText="Cần mở App máy tính để Mix video bằng CPU/GPU máy bạn." />

      <PresetRibbon
        presets={presets}
        activePreset={activePreset}
        onSelectPreset={setActivePresetId}
        onEditPreset={openEditPreset}
        onRequestDeletePreset={setDeletePresetTarget}
        onRequestResetDefaults={() => setResetDefaultsOpen(true)}
      />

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
          onRowClick={(v) => setAbVideo(v)}
          minWidth="740px"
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

      <PresetEditorSheet
        open={editorOpen}
        onOpenChange={setEditorOpen}
        editingPreset={editingPreset}
        canDelete={presets.length > 1}
        presetName={presetName}
        onPresetNameChange={setPresetName}
        presetDesc={presetDesc}
        onPresetDescChange={setPresetDesc}
        presetIsDefault={presetIsDefault}
        onPresetIsDefaultChange={setPresetIsDefault}
        draftParams={draftParams}
        setDraftParams={setDraftParams}
        presetError={presetError}
        saving={createPresetMut.isPending || updatePresetMut.isPending}
        deleting={deletePresetMut.isPending}
        onSave={(e) => void handleSavePreset(e)}
        onRequestDelete={setDeletePresetTarget}
      />

      <ABPreviewModal
        video={abVideo}
        activePreset={activePreset}
        activePresetId={activePresetId}
        activePresetParams={activePresetParams}
        desktopState={resolveDesktopForVideo(abVideo?.device_machine_id)}
        mixingPending={applyMixBulkMut.isPending}
        onClose={() => setAbVideo(null)}
        onMixVideo={(id) => handleMixVideos([id])}
      />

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
