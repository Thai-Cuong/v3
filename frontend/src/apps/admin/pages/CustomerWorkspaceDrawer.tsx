import React, { useEffect, useState } from 'react'
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  ChevronRight,
  Laptop,
  Play,
  Share2,
  Store,
  TrendingUp,
} from 'lucide-react'
import { cn, fmtInt, fmtShortDateTime, fmtVnd } from '@/shared/format'
import {
  Button,
  ShopeeVideoPreviewModal,
  SideSheet,
  StatusText,
  type ShopeeChannelVideoPreview,
} from '@/shared/ui'
import { useAdminUserWorkspaceQuery } from '../api/adminQueries'

interface Props {
  userId: string | null
  onClose: () => void
  onViewShopeeAccounts?: (userId: string, email: string) => void
  onInspectShopeeAccount?: (userId: string, accountId: string) => void
}

function cookieTone(status: string): 'success' | 'danger' | 'warning' {
  if (status === 'LIVE') return 'success'
  if (status === 'EXPIRED' || status === 'ERROR') return 'danger'
  return 'warning'
}

function cookieStatusVi(status: string): string {
  if (status === 'LIVE') return 'Đang hoạt động'
  if (status === 'EXPIRED') return 'Hết hạn'
  if (status === 'ERROR') return 'Lỗi cookie'
  if (status === 'NO_SPC_ST') return 'Thiếu SPC_ST'
  return 'Chưa kiểm tra'
}

function crawlStatusVi(status: string | undefined): string {
  if (status === 'COMPLETED') return 'Hoàn tất'
  if (status === 'FAILED') return 'Lỗi quét'
  if (status === 'RUNNING') return 'Đang quét'
  return 'Chờ quét'
}

function UsageBar({
  label,
  used,
  limit,
  suffix = '',
}: {
  label: string
  used: number
  limit: number
  suffix?: string
}) {
  const pct = limit > 0 ? Math.min(100, Math.round((used / limit) * 100)) : 0
  const barTone = pct >= 90 ? 'bg-red-500' : pct >= 70 ? 'bg-amber-500' : 'bg-brand'
  return (
    <div className="rounded-lg border border-line bg-surface p-2.5">
      <div className="flex items-baseline justify-between gap-2 text-[11.5px]">
        <span className="text-ink-muted">{label}</span>
        <span className="font-mono font-semibold text-ink tabular-nums">
          {fmtInt(used)}
          {limit > 0 ? ` / ${fmtInt(limit)}` : ''}
          {suffix ? ` ${suffix}` : ''}
        </span>
      </div>
      {limit > 0 && (
        <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-surface-subtle">
          <div className={cn('h-full rounded-full transition-all', barTone)} style={{ width: `${pct}%` }} />
        </div>
      )}
    </div>
  )
}

export function CustomerWorkspaceDrawer({
  userId,
  onClose,
  onViewShopeeAccounts,
  onInspectShopeeAccount,
}: Props) {
  const wsQ = useAdminUserWorkspaceQuery(userId, Boolean(userId))
  const data = wsQ.data
  const [previewVideo, setPreviewVideo] = useState<ShopeeChannelVideoPreview | null>(null)

  useEffect(() => {
    setPreviewVideo(null)
  }, [userId])

  const onlineDesktopCount = (data?.desktop_devices ?? []).filter((d) => d.is_online).length
  const liveShopeeCount = (data?.shopee_accounts ?? []).filter((a) => a.cookie_status === 'LIVE').length

  return (
    <>
      <SideSheet
        open={Boolean(userId)}
        onOpenChange={(open) => !open && onClose()}
        title={data ? data.user.email : 'Hồ sơ khách hàng'}
        subtitle={
          data
            ? `${data.user.name || data.user.email} · Gói ${data.user.plan_display_name} (${data.user.plan_code})`
            : 'Đang tải hồ sơ khách hàng...'
        }
        actions={
          data && onViewShopeeAccounts ? (
            <Button
              size="sm"
              variant="primary"
              data-testid="admin-workspace-view-shopee-accounts"
              onClick={() => onViewShopeeAccounts(data.user.id, data.user.email)}
            >
              <Store className="h-3.5 w-3.5" />
              Tài khoản Shopee
              <ArrowRight className="h-3.5 w-3.5" />
            </Button>
          ) : undefined
        }
        width="xl"
      >
        <div data-testid="admin-workspace-drawer" className="flex flex-col gap-5 text-[12.5px]">
          {wsQ.isLoading && (
            <div className="flex flex-col gap-3 py-4">
              <div className="h-14 rounded-xl svs-skeleton" />
              <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
                {[1, 2, 3, 4].map((i) => (
                  <div key={i} className="h-16 rounded-xl svs-skeleton" />
                ))}
              </div>
              <div className="h-28 rounded-xl svs-skeleton" />
            </div>
          )}

          {wsQ.isError && (
            <div className="rounded-xl border border-red-200 bg-red-50 p-3.5 text-red-700">
              Không thể tải hồ sơ khách hàng.
            </div>
          )}

          {data && (
            <>
              {/* 1. Hồ sơ & Trạng thái gói */}
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-line bg-surface-subtle/70 px-4 py-3">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-[14px] font-bold text-ink">{data.user.name || data.user.email}</span>
                    <span className="rounded-md border border-brand-border bg-brand-soft px-2 py-0.5 text-[11px] font-semibold text-brand">
                      {data.user.plan_display_name}
                    </span>
                    {Object.keys(data.user.custom_limits ?? {}).length > 0 && (
                      <span className="rounded-md border border-indigo-200 bg-indigo-50 px-1.5 py-0.5 text-[10.5px] font-semibold text-indigo-700">
                        Giới hạn riêng
                      </span>
                    )}
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[11.5px] text-ink-muted">
                    <span>
                      Hạn gói:{' '}
                      <strong className="font-medium text-ink">
                        {data.user.plan_expires_at ? fmtShortDateTime(data.user.plan_expires_at) : 'Vĩnh viễn'}
                      </strong>
                    </span>
                    <span>·</span>
                    <span>Tham gia: {fmtShortDateTime(data.user.created_at)}</span>
                    {data.user.suspended_reason && (
                      <>
                        <span>·</span>
                        <span className="text-red-700">Lý do khóa: {data.user.suspended_reason}</span>
                      </>
                    )}
                  </div>
                </div>
                <div>
                  {data.user.is_suspended ? (
                    <StatusText tone="danger">Đã tạm khóa</StatusText>
                  ) : !data.user.email_verified ? (
                    <StatusText tone="warning">Chưa xác thực email</StatusText>
                  ) : (
                    <StatusText tone="success">Đang hoạt động</StatusText>
                  )}
                </div>
              </div>

              {/* 2. Thu nhập & Hiệu suất 30 ngày */}
              <section className="flex flex-col gap-2">
                <h3 className="flex items-center gap-1.5 text-[12px] font-semibold uppercase tracking-wide text-ink-muted">
                  <TrendingUp className="h-3.5 w-3.5 text-brand" />
                  Thu nhập &amp; Hiệu suất (30 ngày)
                </h3>
                <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
                  <div className="rounded-xl border border-line bg-surface p-3">
                    <div className="text-[11px] text-ink-muted">Doanh số (GMV)</div>
                    <div className="mt-1 font-mono text-[15px] font-bold text-ink tabular-nums">
                      {fmtVnd(data.summary.gmv_30d)}
                    </div>
                  </div>
                  <div className="rounded-xl border border-line bg-surface p-3">
                    <div className="text-[11px] text-ink-muted">Hoa hồng dự kiến</div>
                    <div className="mt-1 font-mono text-[15px] font-bold text-emerald-700 tabular-nums">
                      {fmtVnd(data.summary.est_commission_30d)}
                    </div>
                  </div>
                  <div className="rounded-xl border border-line bg-surface p-3">
                    <div className="text-[11px] text-ink-muted">Hoa hồng thực nhận</div>
                    <div className="mt-1 font-mono text-[15px] font-bold text-emerald-700 tabular-nums">
                      {fmtVnd(data.summary.net_commission_30d)}
                    </div>
                  </div>
                  <div className="rounded-xl border border-line bg-surface p-3">
                    <div className="text-[11px] text-ink-muted">Đơn hàng / Click</div>
                    <div className="mt-1 font-mono text-[14px] font-bold text-ink tabular-nums">
                      {fmtInt(data.summary.orders_30d)} đơn · {fmtInt(data.summary.clicks_30d)} click
                    </div>
                  </div>
                </div>
              </section>

              {/* 3. Mức sử dụng & Hạn mức */}
              <section className="flex flex-col gap-2" data-testid="admin-workspace-usage-section">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="flex items-center gap-1.5 text-[12px] font-semibold uppercase tracking-wide text-ink-muted">
                    <Activity className="h-3.5 w-3.5 text-brand" />
                    Mức sử dụng &amp; Hạn mức
                  </h3>
                  {data.usage && (
                    <span className="font-mono text-[11px] text-ink-muted">
                      Hôm nay ({data.usage.usage_date}): TikTok {fmtInt(data.usage.tiktok_requests_used)} · Ký số{' '}
                      {fmtInt(data.usage.shopee_signs_used)} · Bài đăng {fmtInt(data.usage.publish_total_used)}
                    </span>
                  )}
                </div>
                <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
                  <UsageBar
                    label="Tài khoản Shopee"
                    used={data.summary.shopee_accounts_count}
                    limit={data.usage?.max_shopee_accounts ?? 0}
                  />
                  <UsageBar
                    label="Kênh TikTok"
                    used={data.summary.tiktok_channels_count}
                    limit={data.usage?.max_tiktok_channels ?? 0}
                  />
                  <UsageBar
                    label="API Shopee hôm nay"
                    used={data.usage?.shopee_requests_used ?? 0}
                    limit={data.usage?.daily_api_units_limit ?? 0}
                  />
                  <UsageBar
                    label="Máy tính"
                    used={data.desktop_devices.length}
                    limit={data.usage?.max_desktop_devices ?? 0}
                  />
                </div>
              </section>

              {/* 4. Tổng quan Tài khoản Shopee */}
              <section className="flex flex-col gap-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="flex items-center gap-1.5 text-[12px] font-semibold uppercase tracking-wide text-ink-muted">
                    <Store className="h-3.5 w-3.5 text-brand" />
                    Tài khoản Shopee ({data.shopee_accounts.length} · {liveShopeeCount} hoạt động)
                  </h3>
                </div>

                {data.shopee_accounts.length === 0 ? (
                  <div className="rounded-xl border border-line bg-surface p-3.5 text-ink-muted">
                    Chưa có tài khoản Shopee nào.
                  </div>
                ) : (
                  <div className="divide-y divide-line overflow-hidden rounded-xl border border-line bg-surface">
                    {data.shopee_accounts.map((acc) => (
                      <div
                        key={acc.id}
                        data-testid={`admin-workspace-shopee-row-${acc.id}`}
                        onClick={() => onInspectShopeeAccount?.(data.user.id, acc.id)}
                        className={cn(
                          'flex flex-col gap-2 p-3 transition-colors',
                          onInspectShopeeAccount && 'cursor-pointer hover:bg-surface-subtle/70'
                        )}
                      >
                        <div className="flex items-center justify-between gap-3">
                          <div className="min-w-0">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="font-semibold text-ink">{acc.name}</span>
                              <span className="font-mono text-[11.5px] text-ink-muted">
                                SPC_U: {acc.spc_u}
                              </span>
                              <StatusText tone={cookieTone(acc.cookie_status)}>
                                {cookieStatusVi(acc.cookie_status)}
                              </StatusText>
                            </div>
                            <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[11.5px] text-ink-muted">
                              <span>
                                Hôm nay: <strong className="font-medium text-ink">{acc.published_today}/{acc.daily_quota}</strong> bài
                              </span>
                              <span>·</span>
                              <span>
                                30d: <strong className="font-medium text-ink">{fmtInt(acc.orders_30d)}</strong> đơn ·{' '}
                                <strong className="font-medium text-ink">{fmtVnd(acc.gmv_30d)}</strong> · HH{' '}
                                <strong className="font-medium text-emerald-700">{fmtVnd(acc.est_commission_30d)}</strong>
                              </span>
                              <span>·</span>
                              <span>{fmtInt(acc.channel_video_count)} video</span>
                            </div>
                          </div>
                          {onInspectShopeeAccount && (
                            <ChevronRight className="h-4 w-4 shrink-0 text-ink-muted" />
                          )}
                        </div>

                        {acc.affiliate_frozen_reason && (
                          <div className="flex items-center gap-1.5 rounded-lg bg-red-50 px-2.5 py-1 text-[11.5px] text-red-700">
                            <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                            <span>Đóng băng Affiliate: {acc.affiliate_frozen_reason}</span>
                          </div>
                        )}

                        {acc.recent_videos && acc.recent_videos.length > 0 && (
                          <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
                            {acc.recent_videos.slice(0, 2).map((rv) => (
                              <button
                                key={rv.post_id || rv.video_id}
                                type="button"
                                onClick={(e) => {
                                  e.stopPropagation()
                                  setPreviewVideo(rv)
                                }}
                                className="inline-flex max-w-full items-center gap-1.5 rounded-md border border-line bg-surface-subtle px-2 py-1 text-[11px] text-ink-secondary transition-colors hover:border-brand-border hover:text-ink"
                              >
                                <Play className="h-3 w-3 shrink-0 text-brand" />
                                <span className="max-w-[220px] truncate font-medium">
                                  {rv.caption || rv.video_id || rv.post_id}
                                </span>
                                <span className="shrink-0 font-mono text-ink-muted">
                                  ({fmtInt(rv.views)} view)
                                </span>
                              </button>
                            ))}
                            {acc.recent_videos.length > 2 && (
                              <span className="text-[11px] text-ink-muted">
                                +{acc.recent_videos.length - 2} video khác
                              </span>
                            )}
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </section>

              {/* 5. Tổng quan Kênh TikTok */}
              <section className="flex flex-col gap-2">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="flex items-center gap-1.5 text-[12px] font-semibold uppercase tracking-wide text-ink-muted">
                    <Share2 className="h-3.5 w-3.5 text-brand" />
                    Kênh TikTok ({data.tiktok_channels.length} kênh · {fmtInt(data.summary.total_videos_count)} video kho)
                  </h3>
                </div>
                {data.tiktok_channels.length === 0 ? (
                  <div className="rounded-xl border border-line bg-surface p-3.5 text-ink-muted">
                    Chưa theo dõi kênh TikTok nào.
                  </div>
                ) : (
                  <div className="divide-y divide-line overflow-hidden rounded-xl border border-line bg-surface">
                    {data.tiktok_channels.map((ch) => (
                      <div key={ch.id} className="flex flex-col gap-1 px-3.5 py-2.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="min-w-0">
                            <span className="font-semibold text-ink">@{ch.handle}</span>{' '}
                            <span className="text-[11.5px] text-ink-muted">
                              {ch.display_name ? `${ch.display_name} · ` : ''}
                              {fmtInt(ch.follower_count)} follower
                            </span>
                          </div>
                          <div className="flex items-center gap-2.5 text-[11.5px] text-ink-muted">
                            <span className="font-mono tabular-nums">
                              {fmtInt(ch.video_count_saved)} video · {fmtInt(ch.downloaded_video_count)} đã tải ·{' '}
                              {fmtInt(ch.mixed_video_count)} đã xử lý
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
                              {crawlStatusVi(ch.crawl_status)}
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

              {/* 6. App máy tính */}
              <section className="flex flex-col gap-2">
                <h3 className="flex items-center gap-1.5 text-[12px] font-semibold uppercase tracking-wide text-ink-muted">
                  <Laptop className="h-3.5 w-3.5 text-brand" />
                  App máy tính ({onlineDesktopCount}/{data.desktop_devices.length} trực tuyến)
                </h3>
                {data.desktop_devices.length === 0 ? (
                  <div className="rounded-xl border border-line bg-surface p-3 text-ink-muted">
                    Chưa ghép nối máy tính nào.
                  </div>
                ) : (
                  <div className="flex flex-wrap gap-2">
                    {data.desktop_devices.map((d) => (
                      <div
                        key={d.machine_id}
                        className="inline-flex items-center gap-2 rounded-lg border border-line bg-surface px-3 py-1.5 text-[12px]"
                      >
                        <span className="font-semibold text-ink">{d.hostname || d.machine_id}</span>
                        <span className="text-[11px] text-ink-muted">({d.os_label || d.app_version || '—'})</span>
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

      <ShopeeVideoPreviewModal
        video={previewVideo}
        open={Boolean(previewVideo)}
        onOpenChange={(open) => {
          if (!open) setPreviewVideo(null)
        }}
      />
    </>
  )
}
