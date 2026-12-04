import React from 'react'
import { Download, Play } from 'lucide-react'
import type { StudioVideoItem } from '@/api/queries/studio'
import { cleanDisplayText, fmtDuration, fmtRelativeTime } from '@/shared/format'
import { buildLocalThumbUrl } from '@/shared/localPreview'
import type { VideoPreviewRequest } from '@/shared/types'
import { Button, MediaThumb, StatusText, type ColumnSpec } from '@/shared/ui'
import { isRemoteVideo } from './presetParams'

export function buildStudioColumns(params: {
  resolveDesktopForVideo: (deviceMachineId?: string | null) => {
    online: boolean
    previewToken: string
    previewAddr: string
  }
  openVideoPreview: (req: VideoPreviewRequest) => void
  onOpenABPreview: (v: StudioVideoItem) => void
  onDownloadVideo: (videoId: string) => void
  onMixVideos: (videoIds: string[]) => void
  downloading: boolean
  mixing: boolean
}): ColumnSpec<StudioVideoItem>[] {
  const {
    resolveDesktopForVideo,
    openVideoPreview,
    onOpenABPreview,
    onDownloadVideo,
    onMixVideos,
    downloading,
    mixing,
  } = params

  return [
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
                {cleanDisplayText(v.description) || '(Không có mô tả)'}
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
              {cleanDisplayText(v.first_product.shopee_title || v.first_product.title)}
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
              <div className="mt-0.5 text-[11.5px] text-ink-muted">Cần tải MP4 trước</div>
            </div>
          )
        }
        if (v.mix_status === 'MIXED') return <StatusText tone="success">Đã Mix</StatusText>
        if (v.mix_status === 'FAILED') return <StatusText tone="danger">Lỗi Mix</StatusText>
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
              onOpenABPreview(v)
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
          <div className="flex items-center justify-center" onClick={(e) => e.stopPropagation()}>
            {remote ? (
              <>
                <Button
                  size="sm"
                  variant="primary"
                  loading={downloading}
                  onClick={() => onDownloadVideo(v.video_id)}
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
                loading={mixing}
                onClick={() => onMixVideos([v.video_id])}
              >
                {v.mix_status === 'MIXED' ? 'Mix lại' : 'Mix ngay'}
              </Button>
            )}
          </div>
        )
      },
    },
  ]
}
