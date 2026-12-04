import React from 'react'
import { AlertTriangle, Laptop, Share2, Store, Video } from 'lucide-react'
import { fmtInt, fmtShortDateTime, fmtVnd } from '@/shared/format'
import { SideSheet, StatusText } from '@/components/ui'
import { useAdminUserWorkspaceQuery } from '../api/adminQueries'

interface Props {
  userId: string | null
  onClose: () => void
}

function cookieTone(status: string): 'success' | 'danger' | 'warning' {
  if (status === 'LIVE') return 'success'
  if (status === 'EXPIRED') return 'danger'
  return 'warning'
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
        {wsQ.isLoading && (
          <div className="py-8 text-center text-ink-muted">Đang tải dữ liệu workspace...</div>
        )}
        {wsQ.isError && (
          <div className="rounded-lg border border-red-200 bg-red-50 p-3 text-red-700">
            Không thể tải workspace khách hàng.
          </div>
        )}
        {data && (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-surface-subtle/70 px-3.5 py-2.5">
              <div>
                <div className="font-semibold text-ink">
                  {data.user.name || data.user.email} · Gói {data.user.plan_display_name} ({data.user.plan_code})
                </div>
                <div className="text-[11.5px] text-ink-muted">
                  Hạn gói: {data.user.plan_expires_at ? fmtShortDateTime(data.user.plan_expires_at) : 'Vĩnh viễn'} ·
                  Tạo lúc {fmtShortDateTime(data.user.created_at)}
                </div>
              </div>
              <div className="flex items-center gap-2">
                {data.user.is_suspended ? (
                  <StatusText tone="danger">Đã tạm khóa</StatusText>
                ) : !data.user.email_verified ? (
                  <StatusText tone="warning">Chưa xác nhận email</StatusText>
                ) : (
                  <StatusText tone="success">Đang hoạt động</StatusText>
                )}
              </div>
            </div>

            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
              <div className="rounded-lg border border-line bg-surface-subtle p-3">
                <div className="text-[11px] text-ink-muted">Shopee / Kênh / Video</div>
                <div className="mt-0.5 text-[15px] font-bold">
                  {fmtInt(data.summary.shopee_accounts_count)} / {fmtInt(data.summary.tiktok_channels_count)} /{' '}
                  {fmtInt(data.summary.total_videos_count)}
                </div>
              </div>
              <div className="rounded-lg border border-line bg-surface-subtle p-3">
                <div className="text-[11px] text-ink-muted">Đơn & Clicks (30d)</div>
                <div className="mt-0.5 text-[15px] font-bold">
                  {fmtInt(data.summary.orders_30d)} đơn · {fmtInt(data.summary.clicks_30d)} click
                </div>
              </div>
              <div className="rounded-lg border border-line bg-surface-subtle p-3">
                <div className="text-[11px] text-ink-muted">GMV 30 ngày</div>
                <div className="mt-0.5 text-[15px] font-bold">{fmtVnd(data.summary.gmv_30d)}</div>
              </div>
              <div className="rounded-lg border border-line bg-surface-subtle p-3">
                <div className="text-[11px] text-ink-muted">Hoa hồng dự kiến / thực</div>
                <div className="mt-0.5 text-[14px] font-bold text-emerald-700">
                  {fmtVnd(data.summary.est_commission_30d)} / {fmtVnd(data.summary.net_commission_30d)}
                </div>
              </div>
            </div>

            <section className="flex flex-col gap-2">
              <h3 className="flex items-center gap-1.5 text-[13.5px] font-semibold">
                <Store className="h-4 w-4 text-brand" />
                Tài khoản Shopee ({data.shopee_accounts.length})
              </h3>
              {data.shopee_accounts.length === 0 ? (
                <div className="rounded-lg border border-line p-3 text-ink-muted">
                  Chưa có tài khoản Shopee nào.
                </div>
              ) : (
                <div className="flex flex-col gap-2.5">
                  {data.shopee_accounts.map((acc) => (
                    <div key={acc.id} className="rounded-lg border border-line bg-surface p-3">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="font-semibold">
                          {acc.name}{' '}
                          <span className="font-normal text-ink-muted">
                            (SPC_U: {acc.spc_u} · {acc.device_model || '—'})
                          </span>
                        </div>
                        <StatusText tone={cookieTone(acc.cookie_status)}>{acc.cookie_status}</StatusText>
                      </div>

                      <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-[11.5px] text-ink-muted">
                        <span>
                          Đăng hôm nay: {acc.published_today}/{acc.daily_quota}
                        </span>
                        <span>
                          Kênh: {fmtInt(acc.channel_video_count)} video · {fmtInt(acc.channel_total_views)} view
                        </span>
                        <span>
                          30d: {fmtInt(acc.orders_30d)} đơn · {fmtVnd(acc.gmv_30d)} GMV · HH{' '}
                          {fmtVnd(acc.est_commission_30d)}
                        </span>
                        <span>Thông báo chưa đọc: {fmtInt(acc.unread_notifications)}</span>
                        {acc.last_synced_at && <span>Đồng bộ: {fmtShortDateTime(acc.last_synced_at)}</span>}
                      </div>

                      <div className="mt-1.5 flex flex-wrap gap-1.5 text-[11px]">
                        <StatusText tone={acc.can_post_video === false ? 'danger' : 'success'}>
                          {acc.can_post_video === false ? 'Khóa đăng video' : 'Được đăng video'}
                        </StatusText>
                        <StatusText tone={acc.can_attach_cart === false ? 'warning' : 'success'}>
                          {acc.can_attach_cart === false ? 'Không gắn giỏ' : 'Được gắn giỏ'}
                        </StatusText>
                        {acc.can_live && <StatusText tone="info">Live OK</StatusText>}
                        {acc.payment_status && (
                          <span className="text-ink-muted">TT: {acc.payment_status}</span>
                        )}
                        {acc.tax_status && <span className="text-ink-muted">Thuế: {acc.tax_status}</span>}
                      </div>

                      {acc.affiliate_frozen_reason && (
                        <div className="mt-1.5 flex items-center gap-1 rounded bg-red-50 px-2 py-1 text-[11.5px] text-red-700">
                          <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                          <span>Đóng băng Affiliate: {acc.affiliate_frozen_reason}</span>
                        </div>
                      )}

                      {acc.recent_videos && acc.recent_videos.length > 0 && (
                        <div className="mt-2.5 border-t border-line pt-2">
                          <div className="mb-1 flex items-center gap-1 text-[11.5px] font-semibold text-ink-secondary">
                            <Video className="h-3.5 w-3.5 text-brand" />
                            Video gần đây ({acc.recent_videos.length})
                          </div>
                          <div className="flex flex-col gap-1">
                            {acc.recent_videos.map((rv) => (
                              <div
                                key={rv.post_id || rv.video_id}
                                className="flex items-center justify-between gap-2 rounded bg-surface-subtle px-2.5 py-1.5 text-[11.5px]"
                              >
                                <span className="truncate font-medium text-ink">
                                  {rv.caption || rv.video_id || rv.post_id}
                                </span>
                                <span className="shrink-0 text-ink-muted">
                                  {fmtInt(rv.views)} view · {fmtInt(rv.likes)} thích · {fmtInt(rv.products_count)} SP
                                </span>
                              </div>
                            ))}
                          </div>
                        </div>
                      )}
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
                <div className="rounded-lg border border-line p-3 text-ink-muted">
                  Chưa theo dõi kênh TikTok nào.
                </div>
              ) : (
                <div className="flex flex-col gap-1.5">
                  {data.tiktok_channels.map((ch) => (
                    <div
                      key={ch.id}
                      className="flex flex-col gap-1 rounded-lg border border-line px-3 py-2"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div>
                          <span className="font-semibold">@{ch.handle}</span>{' '}
                          <span className="text-ink-muted">
                            ({ch.display_name || '—'} · {fmtInt(ch.follower_count)} follower)
                          </span>
                        </div>
                        <div className="flex items-center gap-2 text-[11.5px] text-ink-muted">
                          <span>
                            {fmtInt(ch.video_count_saved)} lưu · {fmtInt(ch.downloaded_video_count)} tải ·{' '}
                            {fmtInt(ch.mixed_video_count)} mix
                          </span>
                          <StatusText
                            tone={
                              ch.crawl_status === 'COMPLETED'
                                ? 'success'
                                : ch.crawl_status === 'FAILED'
                                  ? 'danger'
                                  : 'neutral'
                            }
                          >
                            {ch.crawl_status || 'IDLE'}
                          </StatusText>
                        </div>
                      </div>
                      {ch.crawl_error && (
                        <div className="text-[11px] text-red-700">Lỗi quét: {ch.crawl_error}</div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </section>

            <section className="flex flex-col gap-2">
              <h3 className="flex items-center gap-1.5 text-[13.5px] font-semibold">
                <Laptop className="h-4 w-4 text-brand" />
                Desktop Companion ({data.desktop_devices.length})
              </h3>
              {data.desktop_devices.length === 0 ? (
                <div className="rounded-lg border border-line p-3 text-ink-muted">
                  Chưa ghép nối máy tính nào.
                </div>
              ) : (
                <div className="flex flex-col gap-1.5">
                  {data.desktop_devices.map((d) => (
                    <div
                      key={d.machine_id}
                      className="flex items-center justify-between rounded-lg border border-line px-3 py-2"
                    >
                      <div>
                        <span className="font-semibold">{d.hostname || d.machine_id}</span>{' '}
                        <span className="text-[11.5px] text-ink-muted">({d.os_label || d.app_version || '—'})</span>
                      </div>
                      <StatusText tone={d.is_online ? 'success' : 'neutral'}>
                        {d.is_online ? 'Trực tuyến' : 'Ngoại tuyến'}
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
