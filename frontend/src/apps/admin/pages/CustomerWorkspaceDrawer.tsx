import React from 'react'
import { Laptop, Share2, Store } from 'lucide-react'
import { fmtShortDateTime, fmtInt } from '@/shared/format'
import { SideSheet, StatusText } from '@/components/ui'
import { useAdminUserWorkspaceQuery } from '../api/adminQueries'

interface Props {
  userId: string | null
  onClose: () => void
}

export function CustomerWorkspaceDrawer({ userId, onClose }: Props) {
  const wsQ = useAdminUserWorkspaceQuery(userId, Boolean(userId))
  const data = wsQ.data

  return (
    <SideSheet
      open={Boolean(userId)}
      onOpenChange={(open) => !open && onClose()}
      title={data ? `Workspace: ${data.user.email}` : 'Chi tiết Workspace khách hàng'}
      subtitle="Đọc tổng hợp trực tiếp qua SQL SECURITY DEFINER (không mạo danh tenant)."
      width="xl"
    >
      <div data-testid="admin-workspace-drawer" className="flex flex-col gap-5 text-[12.5px]">
        {wsQ.isLoading && <div className="py-8 text-center text-ink-muted">Đang tải dữ liệu workspace...</div>}
        {wsQ.isError && (
          <div className="rounded-lg border border-red-200 bg-red-50 p-3 text-red-700">
            Không thể tải workspace khách hàng.
          </div>
        )}
        {data && (
          <>
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <div className="rounded-lg border border-line bg-surface-subtle p-3">
                <div className="text-[11px] text-ink-muted">Shopee Accounts</div>
                <div className="text-[18px] font-bold">{fmtInt(data.summary.shopee_accounts_count)}</div>
              </div>
              <div className="rounded-lg border border-line bg-surface-subtle p-3">
                <div className="text-[11px] text-ink-muted">Kênh TikTok</div>
                <div className="text-[18px] font-bold">{fmtInt(data.summary.tiktok_channels_count)}</div>
              </div>
              <div className="rounded-lg border border-line bg-surface-subtle p-3">
                <div className="text-[11px] text-ink-muted">Tổng Video lưu</div>
                <div className="text-[18px] font-bold">{fmtInt(data.summary.total_videos_count)}</div>
              </div>
              <div className="rounded-lg border border-line bg-surface-subtle p-3">
                <div className="text-[11px] text-ink-muted">Đơn hàng 30d</div>
                <div className="text-[18px] font-bold">{fmtInt(data.summary.orders_30d)}</div>
              </div>
            </div>

            <section className="flex flex-col gap-2">
              <h3 className="flex items-center gap-1.5 text-[13.5px] font-semibold">
                <Store className="h-4 w-4 text-brand" />
                Tài khoản Shopee ({data.shopee_accounts.length})
              </h3>
              {data.shopee_accounts.length === 0 ? (
                <div className="rounded-lg border border-line p-3 text-ink-muted">Chưa có tài khoản Shopee nào.</div>
              ) : (
                <div className="flex flex-col gap-2">
                  {data.shopee_accounts.map((acc) => (
                    <div key={acc.id} className="rounded-lg border border-line bg-surface p-3">
                      <div className="flex items-center justify-between gap-2">
                        <div className="font-semibold">
                          {acc.name} <span className="font-normal text-ink-muted">(SPC_U: {acc.spc_u})</span>
                        </div>
                        <StatusText tone={acc.cookie_status === 'LIVE' ? 'success' : 'warning'}>
                          {acc.cookie_status}
                        </StatusText>
                      </div>
                      <div className="mt-1 text-[11.5px] text-ink-muted">
                        Đăng hôm nay: {acc.published_today}/{acc.daily_quota} · Kênh: {fmtInt(acc.channel_video_count)}{' '}
                        video · Đơn 30d: {fmtInt(acc.orders_30d)} · Thiết bị: {acc.device_model || '—'}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </section>

            <section className="flex flex-col gap-2">
              <h3 className="flex items-center gap-1.5 text-[13.5px] font-semibold">
                <Share2 className="h-4 w-4 text-brand" />
                Kênh TikTok ({data.tiktok_channels.length})
              </h3>
              {data.tiktok_channels.length === 0 ? (
                <div className="rounded-lg border border-line p-3 text-ink-muted">Chưa theo dõi kênh TikTok nào.</div>
              ) : (
                <div className="flex flex-col gap-1.5">
                  {data.tiktok_channels.map((ch) => (
                    <div
                      key={ch.id}
                      className="flex items-center justify-between rounded-lg border border-line px-3 py-2"
                    >
                      <div>
                        <span className="font-semibold">@{ch.handle}</span>{' '}
                        <span className="text-ink-muted">({ch.display_name || '—'})</span>
                      </div>
                      <div className="text-[11.5px] text-ink-muted">
                        {fmtInt(ch.video_count_saved)} lưu · {fmtInt(ch.downloaded_video_count)} tải ·{' '}
                        {fmtInt(ch.mixed_video_count)} mix
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </section>

            <section className="flex flex-col gap-2">
              <h3 className="flex items-center gap-1.5 text-[13.5px] font-semibold">
                <Laptop className="h-4 w-4 text-brand" />
                Thiết bị máy tính ({data.desktop_devices.length})
              </h3>
              {data.desktop_devices.length === 0 ? (
                <div className="rounded-lg border border-line p-3 text-ink-muted">Chưa ghép nối máy tính nào.</div>
              ) : (
                <div className="flex flex-col gap-1.5">
                  {data.desktop_devices.map((d) => (
                    <div
                      key={d.machine_id}
                      className="flex items-center justify-between rounded-lg border border-line px-3 py-2"
                    >
                      <div>
                        <span className="font-semibold">{d.hostname || d.machine_id}</span>{' '}
                        <span className="text-ink-muted">
                          ({d.os_label || 'Windows'} · v{d.app_version || '3.0.0'})
                        </span>
                      </div>
                      <StatusText tone={d.is_online ? 'success' : 'neutral'}>
                        {d.is_online ? 'Trực tuyến' : `Offline · ${fmtShortDateTime(d.last_seen_at)}`}
                      </StatusText>
                    </div>
                  ))}
                </div>
              )}
            </section>
          </>
        )}
      </div>
    </SideSheet>
  )
}
