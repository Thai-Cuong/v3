import React from 'react'
import { Trash2 } from 'lucide-react'
import type { MixPresetItem } from '@/api/queries/studio'
import { Button, FormField, Input, Select, SideSheet, Switch } from '@/shared/ui'
import { clampFloat, type PresetParamsDraft } from './presetParams'

export interface PresetEditorSheetProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  editingPreset: MixPresetItem | null
  canDelete: boolean
  presetName: string
  onPresetNameChange: (v: string) => void
  presetDesc: string
  onPresetDescChange: (v: string) => void
  presetIsDefault: boolean
  onPresetIsDefaultChange: (v: boolean) => void
  draftParams: PresetParamsDraft
  setDraftParams: React.Dispatch<React.SetStateAction<PresetParamsDraft>>
  presetError: string
  saving: boolean
  deleting: boolean
  onSave: (e?: React.FormEvent) => void
  onRequestDelete: (preset: MixPresetItem) => void
}

export function PresetEditorSheet({
  open,
  onOpenChange,
  editingPreset,
  canDelete,
  presetName,
  onPresetNameChange,
  presetDesc,
  onPresetDescChange,
  presetIsDefault,
  onPresetIsDefaultChange,
  draftParams,
  setDraftParams,
  presetError,
  saving,
  deleting,
  onSave,
  onRequestDelete,
}: PresetEditorSheetProps) {
  return (
    <SideSheet
      open={open}
      onOpenChange={onOpenChange}
      title={editingPreset ? 'Sửa mẫu Mix' : 'Tạo mẫu Mix mới'}
      subtitle="Thiết lập thông số chống trùng, cắt video và chất lượng đầu ra."
      width="lg"
      footer={
        <div className="flex w-full items-center justify-between">
          <div>
            {editingPreset && canDelete && (
              <Button
                variant="danger"
                size="sm"
                loading={deleting}
                onClick={() => onRequestDelete(editingPreset)}
              >
                <Trash2 className="h-3.5 w-3.5" /> Xóa mẫu Mix
              </Button>
            )}
          </div>
          <div className="flex items-center gap-2">
            <Button variant="secondary" onClick={() => onOpenChange(false)}>
              Hủy
            </Button>
            <Button variant="primary" loading={saving} onClick={() => onSave()}>
              {editingPreset ? 'Lưu mẫu Mix' : 'Tạo mẫu Mix'}
            </Button>
          </div>
        </div>
      }
    >
      <form onSubmit={onSave} className="flex flex-col gap-6">
        {presetError && (
          <div className="rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-[12.5px] font-medium text-red-700">
            {presetError}
          </div>
        )}

        <div className="grid grid-cols-1 gap-4">
          <FormField label="Tên mẫu Mix" required>
            <Input
              value={presetName}
              onChange={(e) => onPresetNameChange(e.target.value)}
              placeholder="VD: Mix nhẹ 1.04x 1080p"
            />
          </FormField>
          <FormField label="Mô tả ngắn">
            <Input
              value={presetDesc}
              onChange={(e) => onPresetDescChange(e.target.value)}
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
                <div className="text-[13px] font-medium text-ink">Lật ngang video</div>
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
                onChange={onPresetIsDefaultChange}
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
  )
}
