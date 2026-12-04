import React from 'react'
import { CalendarClock, Plus, Sparkles, Trash2 } from 'lucide-react'
import type { PublishCampaignResponse } from '@/api/queries/publishing'
import {
  Button,
  EmptyState,
  RowActionMenu,
  SectionPanel,
  StatusText,
  Switch,
} from '@/shared/ui'

export interface CampaignsTabProps {
  campaigns: PublishCampaignResponse[]
  onOpenModal: (camp?: PublishCampaignResponse) => void
  onToggleCampaign: (camp: PublishCampaignResponse, nextEnabled: boolean) => void
  onRequestDeleteCampaign: (camp: PublishCampaignResponse) => void
  onScheduleCampaign: (camp: PublishCampaignResponse) => void
}

export function CampaignsTab({
  campaigns,
  onOpenModal,
  onToggleCampaign,
  onRequestDeleteCampaign,
  onScheduleCampaign,
}: CampaignsTabProps) {
  if (campaigns.length === 0) {
    return (
      <SectionPanel>
        <EmptyState
          icon={<Sparkles className="h-5 w-5" />}
          title="Chưa có lịch tự động nào"
          detail="Tạo lịch tự động để hệ thống tự chọn video đã Mix và rải đều trong khung giờ mỗi ngày."
          action={
            <Button size="sm" variant="primary" onClick={() => onOpenModal()}>
              <Plus className="h-3.5 w-3.5" /> Tạo lịch tự động
            </Button>
          }
        />
      </SectionPanel>
    )
  }

  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
      {campaigns.map((camp) => {
        const pct = Math.min(
          100,
          Math.round((camp.published_today / Math.max(1, camp.daily_quota)) * 100)
        )
        return (
          <div
            key={camp.id}
            data-testid={`auto-schedule-card-${camp.id}`}
            className="flex flex-col justify-between gap-4 rounded-xl border border-line bg-surface p-5"
          >
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <div className="text-[15px] font-semibold text-ink">{camp.name}</div>
                <div className="mt-0.5 text-[12.5px] text-ink-muted">
                  Tài khoản:{' '}
                  <strong className="text-ink-secondary">
                    {camp.account_name || camp.account_id}
                  </strong>{' '}
                  · Khung giờ{' '}
                  <span className="font-mono">
                    {camp.start_time_hhmm}–{camp.end_time_hhmm}
                  </span>
                </div>
              </div>
              <Switch
                checked={camp.enabled}
                label={`Bật/Tắt lịch tự động ${camp.name}`}
                onChange={(next) => onToggleCampaign(camp, next)}
              />
            </div>

            <div className="flex flex-col gap-2 text-[12.5px] text-ink-secondary">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-ink-muted">Kênh nguồn:</span>
                {(camp.channel_handles ?? []).length > 0 ? (
                  (camp.channel_handles ?? []).map((h) => (
                    <span key={h} className="font-mono text-[12px] font-medium text-ink">
                      @{h}
                    </span>
                  ))
                ) : (
                  <span className="text-ink">Tất cả kênh</span>
                )}
                <span className="text-ink-faint">·</span>
                <span className="text-ink-muted">
                  Lệch ngẫu nhiên ±{camp.jitter_minutes} phút
                </span>
              </div>
              <div className="truncate text-[12px] text-ink-muted">
                Mẫu mô tả: <span className="text-ink-secondary">{camp.caption_template}</span>
              </div>
            </div>

            <div>
              <div className="mb-1.5 flex items-center justify-between text-[12px]">
                <span className="text-ink-muted">Hôm nay</span>
                <span className="font-mono font-semibold text-ink tabular-nums">
                  {camp.published_today}/{camp.daily_quota} đã đăng · {camp.scheduled_count}{' '}
                  chờ đăng
                </span>
              </div>
              <div className="h-2 w-full overflow-hidden rounded-full bg-surface-hover">
                <div
                  className="h-full rounded-full bg-brand transition-all"
                  style={{ width: `${pct}%` }}
                />
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line-subtle pt-3.5">
              <StatusText tone={camp.enabled ? 'success' : 'neutral'}>
                {camp.enabled ? 'Đang bật' : 'Tạm dừng'}
              </StatusText>
              <div className="flex items-center gap-1.5">
                <Button size="sm" variant="secondary" onClick={() => onOpenModal(camp)}>
                  Sửa
                </Button>
                <Button
                  size="icon-sm"
                  variant="ghost"
                  title="Xóa lịch tự động"
                  aria-label={`Xóa lịch tự động ${camp.name}`}
                  onClick={() => onRequestDeleteCampaign(camp)}
                >
                  <Trash2 className="h-3.5 w-3.5 text-red-600" />
                </Button>
                <RowActionMenu
                  items={[
                    {
                      label: 'Tạo thêm bài hôm nay',
                      icon: <CalendarClock className="h-3.5 w-3.5" />,
                      onClick: () => onScheduleCampaign(camp),
                    },
                  ]}
                />
              </div>
            </div>
          </div>
        )
      })}
    </div>
  )
}
