import React from 'react'
import { EyeOff, RefreshCw, Sparkles, Trash2 } from 'lucide-react'
import type { SystemDiagnosticsResponse } from '@/api/queries/system'
import { fmtBytes, fmtInt } from '@/shared/format'
import { Button, KeyValueGrid, StatusText, Switch } from '@/shared/ui'
import { ENCODER_BADGE_LABELS } from './SettingsFormSections'

export function HardwareRecommendCard({
  diag,
  refreshing,
  onRedetect,
  onApplyRecommendation,
  onOpenDesktopModal,
}: {
  diag?: SystemDiagnosticsResponse
  refreshing: boolean
  onRedetect: () => void
  onApplyRecommendation: () => void
  onOpenDesktopModal: () => void
}) {
  const hw = diag?.hardware ?? null
  const hwRec = hw?.recommended ?? null

  return (
    <div
      data-testid="hardware-recommend-card"
      className="border-b border-line-subtle bg-surface-subtle/45 px-5 py-4"
    >
      {hw && hwRec ? (
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="min-w-0">
              <div className="flex items-center gap-2 text-[13px] font-semibold text-ink">
                <Sparkles className="h-4 w-4 text-brand" />
                <span>Gợi ý tự động từ ShopeeVideo.exe</span>
              </div>
              <p className="mt-1 text-[12.5px] text-ink-secondary">{hwRec.reason}</p>
            </div>
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                variant="secondary"
                data-testid="hardware-redetect-btn"
                loading={refreshing}
                onClick={onRedetect}
              >
                <RefreshCw className="h-3.5 w-3.5" /> Dò lại
              </Button>
              <Button
                size="sm"
                variant="primary"
                data-testid="apply-hardware-recommend-btn"
                onClick={onApplyRecommendation}
              >
                <Sparkles className="h-3.5 w-3.5" /> Áp dụng gợi ý
              </Button>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-2 text-[12px] sm:grid-cols-3">
            <div className="rounded-lg border border-line-subtle bg-surface px-3 py-2">
              <div className="text-ink-muted">CPU &amp; RAM</div>
              <div className="mt-0.5 truncate font-medium text-ink" title={hw.cpu_model || ''}>
                {hw.cpu_cores || 0} luồng · {hw.ram_gb ? `${hw.ram_gb} GB RAM` : '—'}
              </div>
            </div>
            <div className="rounded-lg border border-line-subtle bg-surface px-3 py-2">
              <div className="text-ink-muted">Card đồ họa (VGA)</div>
              <div className="mt-0.5 truncate font-medium text-ink" title={hw.gpu_name || ''}>
                {hw.gpu_name || 'Chưa phát hiện VGA rời'}
              </div>
            </div>
            <div className="rounded-lg border border-line-subtle bg-surface px-3 py-2">
              <div className="text-ink-muted">Bộ mã hóa hỗ trợ</div>
              <div className="mt-0.5 truncate font-mono text-[11.5px] font-medium text-ink">
                {(hw.available_encoders ?? []).length > 0
                  ? (hw.available_encoders ?? [])
                      .map((e) => ENCODER_BADGE_LABELS[e] || e)
                      .join(' · ')
                  : 'CPU x264'}
              </div>
            </div>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="text-[12.5px] text-ink-muted">
            {diag?.desktop_online
              ? 'App máy tính phiên bản cũ chưa hỗ trợ dò cấu hình VGA. Hãy cập nhật ShopeeVideo.exe mới nhất để nhận gợi ý tự động.'
              : 'Mở ShopeeVideo.exe trên máy tính để tự động dò CPU / VGA và gợi ý cấu hình Mix nhanh nhất.'}
          </div>
          <Button size="sm" variant="secondary" onClick={onOpenDesktopModal}>
            App máy tính
          </Button>
        </div>
      )}
    </div>
  )
}

export function DiagnosticsPanel({
  diag,
  refreshing,
  cleanupPending,
  privacyMode,
  secretOpen,
  onRecheck,
  onOpenDesktopModal,
  onRequestCleanup,
  onPrivacyChange,
  onCloseSecret,
}: {
  diag?: SystemDiagnosticsResponse
  refreshing: boolean
  cleanupPending: boolean
  privacyMode: boolean
  secretOpen: boolean
  onRecheck: () => void
  onOpenDesktopModal: () => void
  onRequestCleanup: () => void
  onPrivacyChange: (next: boolean) => void
  onCloseSecret: () => void
}) {
  return (
    <>
      <div
        data-testid="system-storage-diagnostics"
        className="border-t border-line-subtle"
      >
        <div className="flex flex-wrap items-center justify-between gap-3 bg-surface-subtle/50 px-5 py-3">
          <div>
            <div className="text-[13px] font-semibold text-ink">
              Trạng thái máy tính &amp; Bộ nhớ
            </div>
            <p className="text-[12px] text-ink-muted">
              Kiểm tra kết nối ShopeeVideo.exe, dung lượng video và dọn file tạm.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              variant="secondary"
              data-testid="system-recheck-btn"
              loading={refreshing}
              onClick={onRecheck}
            >
              <RefreshCw className="h-3.5 w-3.5" /> Kiểm tra lại
            </Button>
            <Button size="sm" variant="secondary" onClick={onOpenDesktopModal}>
              App máy tính
            </Button>
            <Button
              size="sm"
              variant="danger"
              loading={cleanupPending}
              onClick={onRequestCleanup}
            >
              <Trash2 className="h-3.5 w-3.5" /> Dọn bộ nhớ
            </Button>
          </div>
        </div>

        <div className="p-5">
          <KeyValueGrid
            cols={3}
            items={[
              {
                label: 'App máy tính',
                value: (
                  <StatusText tone={diag?.desktop_online ? 'success' : 'warning'}>
                    {diag?.desktop_online
                      ? `Đã kết nối (${diag.desktop_online_count ?? 1} máy)`
                      : 'Mất kết nối'}
                  </StatusText>
                ),
              },
              {
                label: 'Thư mục lưu',
                value: diag?.storage?.data_dir || 'Chưa kết nối',
                mono: true,
              },
              {
                label: 'Máy chủ',
                value: (
                  <StatusText
                    tone={
                      diag?.postgres_ok && diag?.redis_queue_ok && diag?.signer_ok
                        ? 'success'
                        : 'warning'
                    }
                  >
                    {diag?.postgres_ok && diag?.redis_queue_ok && diag?.signer_ok
                      ? 'Hoạt động ổn định'
                      : 'Đang kiểm tra'}
                  </StatusText>
                ),
              },
              {
                label: 'Video gốc',
                value: fmtBytes(diag?.storage?.media_bytes ?? 0),
                mono: true,
              },
              {
                label: 'Video đã Mix',
                value: fmtBytes(diag?.storage?.renders_bytes ?? 0),
                mono: true,
              },
              {
                label: 'File tạm / Nhật ký',
                value: `${fmtInt(diag?.storage?.orphan_parts_count ?? 0)} file · ${fmtInt(diag?.storage?.events_count ?? 0)} dòng`,
                mono: true,
              },
            ]}
          />
        </div>
      </div>

      {secretOpen && (
        <div
          data-testid="settings-privacy-panel"
          className="border-t border-line-subtle bg-brand-soft/15"
        >
          <div className="flex flex-wrap items-center justify-between gap-4 px-5 py-4">
            <div className="min-w-0">
              <div className="flex items-center gap-2 text-[13.5px] font-semibold text-ink">
                <EyeOff className="h-4 w-4 text-brand" />
                <span>Chế độ ẩn doanh thu</span>
              </div>
              <p className="mt-0.5 text-[12.5px] text-ink-muted">
                Ẩn toàn bộ cột/thẻ hoa hồng, doanh số, đơn hàng và tab video trên kênh tài khoản Shopee (bấm 3 lần vào Bản lưu hoặc Ctrl + Shift + H để bật/tắt nhanh).
              </p>
            </div>
            <div className="flex items-center gap-3">
              <Switch
                checked={privacyMode}
                label="Ẩn hoa hồng, đơn hàng và video trên kênh"
                onChange={onPrivacyChange}
              />
              <Button size="sm" variant="ghost" onClick={onCloseSecret}>
                Thu gọn
              </Button>
            </div>
          </div>
        </div>
      )}
    </>
  )
}
