import React, { useCallback, useEffect, useRef, useState } from 'react'
import { ChevronLeft, ChevronRight, RotateCcw, Sliders, Trash2 } from 'lucide-react'
import type { MixPresetItem } from '@/api/queries/studio'
import { cn } from '@/shared/format'
import { Button, SectionPanel } from '@/shared/ui'
import { parsePresetParams } from './presetParams'

export function PresetRibbon({
  presets,
  activePreset,
  onSelectPreset,
  onEditPreset,
  onRequestDeletePreset,
  onRequestResetDefaults,
}: {
  presets: MixPresetItem[]
  activePreset: MixPresetItem | null
  onSelectPreset: (presetId: string) => void
  onEditPreset: (preset: MixPresetItem) => void
  onRequestDeletePreset: (preset: MixPresetItem) => void
  onRequestResetDefaults: () => void
}) {
  const presetScrollRef = useRef<HTMLDivElement>(null)
  const [presetScroll, setPresetScroll] = useState({ canLeft: false, canRight: false })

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

  return (
    <SectionPanel
      title={`Mẫu Mix đang chọn (${presets.length})`}
      subtitle="Các lệnh Mix bên dưới sẽ áp dụng mẫu này."
      actions={
        <>
          <Button size="sm" variant="ghost" onClick={onRequestResetDefaults}>
            <RotateCcw className="h-3.5 w-3.5" /> Khôi phục mặc định
          </Button>
          <Button
            size="sm"
            variant="secondary"
            disabled={!activePreset}
            onClick={() => activePreset && onEditPreset(activePreset)}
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
            <Button size="sm" variant="secondary" onClick={onRequestResetDefaults}>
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
                    onClick={() => onSelectPreset(p.id)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault()
                        onSelectPreset(p.id)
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
                            onRequestDeletePreset(p)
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
  )
}
