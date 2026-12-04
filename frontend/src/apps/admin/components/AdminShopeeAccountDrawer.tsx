import React, { useEffect, useMemo, useState } from 'react'
import { CheckCircle2, Play, User, XCircle } from 'lucide-react'
import { cn, fmtCompact, fmtInt, fmtShortDateTime, fmtVndFull, parseSafeBoldSegments } from '@/shared/format'
import {
  Button,
  KeyValueGrid,
  MediaThumb,
  ShopeeVideoPreviewModal,
  SideSheet,
  StatusText,
  type ShopeeChannelVideoPreview,
} from '@/shared/ui'
import {
  useAdminShopeeAccountDetailQuery,
  type AdminShopeeAccountFullDetail,
} from '../api/adminQueries'

type DrawerTab = 'performance' | 'videos' | 'finance' | 'overview' | 'notifications'

const SHOPEE_COOKIE_KEYS = ['SPC_U', 'SPC_ST', 'SPC_F', 'SPC_CLIENTID', 'SPC_EC', 'csrftoken']

function statusLabelPaymentTax(status: string | undefined, isPayment: boolean): string {
  switch (status) {
    case 'APPROVED':
      return 'Đã duyệt'
    case 'PENDING':
      return 'Chờ duyệt'
    case 'REJECTED':
      return 'Từ chối'
    case 'UNSUBMITTED':
      return isPayment ? 'Chưa nộp hồ sơ' : 'Chưa nộp'
    default:
      return 'Chưa kiểm tra'
  }
}

function perfRangeLabel(range: string | undefined): string {
  switch (range) {
    case '2d':
    case 'yesterday':
      return '2 ngày gần nhất'
    case '7d':
      return '7 ngày gần nhất'
    default:
      return '30 ngày gần nhất'
  }
}

function cookieTone(status: string | undefined): 'success' | 'danger' | 'warning' {
  if (status === 'LIVE') return 'success'
  if (status === 'EXPIRED' || status === 'ERROR') return 'danger'
  return 'warning'
}

function cookieStatusVi(status: string | undefined): string {
  if (status === 'LIVE') return 'Đang hoạt động'
  if (status === 'EXPIRED') return 'Hết hạn'
  if (status === 'ERROR') return 'Lỗi cookie'
  if (status === 'NO_SPC_ST') return 'Thiếu SPC_ST'
  return 'Chưa kiểm tra'
}

interface ParsedMcnInvite {
  mcn_id: string
  mcn_name: string
  request_id: string
  fee_rate?: number
}

function parseMcnInvites(rawList: Record<string, unknown>[] | undefined): ParsedMcnInvite[] {
  if (!Array.isArray(rawList)) return []
  const out: ParsedMcnInvite[] = []
  for (const item of rawList) {
    if (!item || typeof item !== 'object') continue
    const basic = (item.mcnBasicInfo as Record<string, unknown> | undefined) ?? {}
    const detail = (item.invitationDetail as Record<string, unknown> | undefined) ?? {}
    const mcnId = String(item.mcn_id ?? basic.mcnId ?? '').trim()
    const requestId = String(item.request_id ?? detail.requestId ?? '').trim()
    if (!mcnId) continue
    out.push({
      mcn_id: mcnId,
      mcn_name: String(item.mcn_name ?? basic.mcnName ?? `MCN #${mcnId}`),
      request_id: requestId,
      fee_rate:
        typeof item.fee_rate === 'number'
          ? item.fee_rate
          : typeof detail.feeRate === 'number'
            ? detail.feeRate
            : undefined,
    })
  }
  return out
}

export function AdminShopeeAccountDrawer({
  target,
  onClose,
  onInspectWorkspace,
}: {
  target: { userId: string; accountId: string } | null
  onClose: () => void
  onInspectWorkspace?: (userId: string) => void
}) {
  const [tab, setTab] = useState<DrawerTab>('performance')
  const [previewVideo, setPreviewVideo] = useState<ShopeeChannelVideoPreview | null>(null)

  useEffect(() => {
    if (target) {
      setTab('performance')
      setPreviewVideo(null)
    }
  }, [target?.accountId, target?.userId, target])

  const detailQ = useAdminShopeeAccountDetailQuery(
    target?.userId ?? null,
    target?.accountId ?? null,
    Boolean(target)
  )
  const data = detailQ.data
  const acc: AdminShopeeAccountFullDetail | undefined = data?.account
  const owner = data?.owner

  const mcnInvites = useMemo(() => parseMcnInvites(acc?.mcn_pending), [acc?.mcn_pending])
  const videos = acc?.videos ?? []
  const notifications = acc?.notifications ?? []

  const tabOptions = useMemo(() => {
    const items: { id: DrawerTab; label: string; count?: number }[] = [
      { id: 'performance', label: 'Hiệu suất' },
      {
        id: 'videos',
        label: 'Video trên kênh',
        count: (acc?.channel_video_count || videos.length) || undefined,
      },
      { id: 'finance', label: 'Thuế & MCN', count: mcnInvites.length || undefined },
      { id: 'overview', label: 'Cookie & Proxy' },
      {
        id: 'notifications',
        label: 'Thông báo',
        count: acc?.unread_notifications || undefined,
      },
    ]
    return items
  }, [acc?.channel_video_count, acc?.unread_notifications, mcnInvites.length, videos.length])

  const ordersVal = acc?.orders_30d ?? 0
  const clicksVal = acc?.clicks_30d ?? 0
  const convRate = clicksVal > 0 ? ((ordersVal / clicksVal) * 100).toFixed(2) : '0.00'

  return (
    <>
      <SideSheet
        open={Boolean(target)}
        onOpenChange={(open) => {
          if (!open) onClose()
        }}
        width="xl"
        title={acc?.name || acc?.username || 'Chi tiết tài khoản Shopee'}
        subtitle={
          acc
            ? `@${acc.username || 'shopee'} · UID ${acc.spc_u}${acc.affiliate_id ? ` · Affiliate ID ${acc.affiliate_id}` : ''}${owner ? ` · Chủ: ${owner.email}` : ''}`
            : undefined
        }
        actions={
          owner && onInspectWorkspace ? (
            <Button
              size="sm"
              variant="secondary"
              data-testid="admin-account-drawer-open-owner"
              onClick={() => {
                onClose()
                onInspectWorkspace(owner.id)
              }}
            >
              <User className="h-3.5 w-3.5" />
              Hồ sơ chủ tài khoản
            </Button>
          ) : undefined
        }
      >
        <div data-testid="admin-shopee-account-drawer" className="flex flex-col gap-5">
          <div className="sticky -top-5 z-10 -mx-6 -mt-5 border-b border-line-subtle bg-surface px-6 py-3">
            <div
              role="tablist"
              className="inline-flex flex-wrap items-center gap-1 rounded-lg border border-line bg-surface-subtle p-1"
            >
              {tabOptions.map((opt) => {
                const active = tab === opt.id
                return (
                  <button
                    key={opt.id}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    data-testid={`admin-account-tab-${opt.id}`}
                    onClick={() => setTab(opt.id)}
                    className={cn(
                      'inline-flex h-7 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-md px-2.5 text-[12.5px] font-medium transition-colors',
                      active
                        ? 'bg-surface font-semibold text-ink shadow-[0_1px_2px_rgba(15,23,42,0.08)]'
                        : 'text-ink-muted hover:text-ink'
                    )}
                  >
                    <span>{opt.label}</span>
                    {opt.count !== undefined && opt.count > 0 && (
                      <span
                        className={cn(
                          'font-mono text-[11px] tabular-nums',
                          active ? 'font-semibold text-brand' : 'text-ink-faint'
                        )}
                      >
                        {opt.count}
                      </span>
                    )}
                  </button>
                )
              })}
            </div>
          </div>

          {detailQ.isPending ? (
            <div className="grid grid-cols-2 gap-3">
              {[1, 2, 3, 4, 5, 6].map((i) => (
                <div key={i} className="h-16 rounded-lg svs-skeleton" />
              ))}
            </div>
          ) : detailQ.isError || !acc ? (
            <div className="rounded-xl border border-red-200 bg-red-50 p-4 text-[13px] text-red-700">
              Không thể tải thông tin chi tiết tài khoản Shopee này.
            </div>
          ) : (
            <div className="flex flex-col gap-5">
              {tab === 'performance' && (
                <div className="flex flex-col gap-4" data-testid="admin-account-panel-performance">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[12px] text-ink-muted">
                    <span>
                      Thống kê <strong className="text-ink">{perfRangeLabel(acc.perf_range)}</strong> · Từ lần đồng bộ
                      cuối
                    </span>
                    <div className="flex flex-wrap items-center gap-3 font-mono tabular-nums">
                      <span>
                        Video kênh: <strong className="text-ink">{fmtInt(acc.channel_video_count)}</strong>
                      </span>
                      <span>
                        Tổng lượt xem: <strong className="text-ink">{fmtCompact(acc.channel_total_views)}</strong>
                      </span>
                      <span>
                        Tổng lượt thích: <strong className="text-ink">{fmtCompact(acc.channel_total_likes)}</strong>
                      </span>
                      {acc.last_synced_at && (
                        <span>Đồng bộ: {fmtShortDateTime(acc.last_synced_at)}</span>
                      )}
                    </div>
                  </div>
                  <KeyValueGrid
                    cols={3}
                    items={[
                      { label: 'Hoa hồng ước tính', value: fmtVndFull(acc.est_commission_30d), mono: true },
                      {
                        label: 'Hoa hồng thực nhận',
                        value: (
                          <span className="text-emerald-700">{fmtVndFull(acc.net_commission_30d)}</span>
                        ),
                        mono: true,
                      },
                      { label: 'Doanh số (GMV)', value: fmtVndFull(acc.gmv_30d), mono: true },
                      { label: 'Số đơn hàng', value: `${fmtInt(ordersVal)} đơn`, mono: true },
                      { label: 'Lượt bấm giỏ', value: `${fmtInt(clicksVal)} lượt`, mono: true },
                      { label: 'Tỷ lệ chuyển đổi', value: `${convRate}%`, mono: true },
                    ]}
                  />
                </div>
              )}

              {tab === 'videos' && (
                <div className="flex flex-col gap-3" data-testid="admin-account-panel-videos">
                  <div className="flex items-center justify-between text-[12px] text-ink-muted">
                    <span>
                      <strong className="text-ink">{videos.length}</strong> video gần nhất · Bấm vào video để xem
                    </span>
                    {acc.last_synced_at && <span>Cập nhật: {fmtShortDateTime(acc.last_synced_at)}</span>}
                  </div>
                  {videos.length === 0 ? (
                    <div className="rounded-xl border border-line-subtle bg-surface-subtle/50 py-10 text-center text-[13px] text-ink-muted">
                      Chưa có video nào trên kênh Shopee này.
                    </div>
                  ) : (
                    <div className="divide-y divide-line-subtle overflow-hidden rounded-xl border border-line">
                      {videos.map((v) => (
                        <div
                          key={v.post_id}
                          data-testid={`admin-account-video-row-${v.post_id}`}
                          onClick={() => setPreviewVideo(v)}
                          className="flex cursor-pointer items-center justify-between gap-3.5 bg-surface p-3.5 transition-colors hover:bg-surface-subtle/60"
                        >
                          <div className="flex min-w-0 items-center gap-3.5">
                            <div className="group relative h-16 w-12 shrink-0 overflow-hidden rounded-md">
                              <MediaThumb
                                src={v.cover_url}
                                alt={v.caption || v.post_id}
                                className="h-full w-full rounded-md"
                              />
                              <span className="pointer-events-none absolute inset-0 flex items-center justify-center bg-black/30 opacity-85 transition-opacity group-hover:opacity-100">
                                <Play className="h-4 w-4 fill-white text-white" />
                              </span>
                            </div>
                            <div className="min-w-0 flex-1">
                              <div className="line-clamp-2 text-[13px] font-medium text-ink">
                                {v.caption || `Video #${v.post_id}`}
                              </div>
                              <div className="mt-1 flex flex-wrap items-center gap-2 font-mono text-[11.5px] text-ink-muted tabular-nums">
                                <span>{fmtCompact(v.views)} lượt xem</span>
                                <span>·</span>
                                <span>{fmtCompact(v.likes)} lượt thích</span>
                                <span>·</span>
                                <span>{fmtInt(v.products_count)} SP</span>
                                {(v.posted_at || (v.create_time ?? 0) > 0) && (
                                  <>
                                    <span>·</span>
                                    <span>{fmtShortDateTime(v.posted_at || v.create_time)}</span>
                                  </>
                                )}
                              </div>
                            </div>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {tab === 'finance' && (
                <div className="flex flex-col gap-4" data-testid="admin-account-panel-finance">
                  {acc.affiliate_frozen_reason && (
                    <div className="rounded-xl border border-amber-200 bg-amber-50/80 px-4 py-3 text-[13px] text-amber-900">
                      <strong>Lưu ý hồ sơ Affiliate:</strong> {acc.affiliate_frozen_reason}
                    </div>
                  )}
                  <KeyValueGrid
                    items={[
                      { label: 'Thanh toán', value: statusLabelPaymentTax(acc.payment_status, true) },
                      { label: 'Thuế', value: statusLabelPaymentTax(acc.tax_status, false) },
                      {
                        label: 'Mã số thuế / CCCD',
                        value: acc.tax_code_tin || 'Chưa cập nhật',
                        mono: true,
                      },
                      {
                        label: 'Chủ tài khoản',
                        value: acc.bank_account_name || 'Chưa cập nhật',
                      },
                      {
                        label: 'MCN',
                        value:
                          acc.mcn_status === 'linked' && acc.mcn_name
                            ? acc.mcn_name
                            : 'Không liên kết',
                      },
                      {
                        label: 'Phí MCN',
                        value:
                          acc.mcn_status === 'linked'
                            ? `${acc.mcn_fee_rate ?? 0}%${acc.mcn_end_at ? ` · hết hạn ${acc.mcn_end_at}` : ''}`
                            : '0%',
                      },
                    ]}
                  />
                  {mcnInvites.length > 0 && (
                    <div className="rounded-xl border border-line bg-surface p-4">
                      <div className="text-[13px] font-semibold text-ink">
                        Lời mời liên kết MCN đang chờ ({mcnInvites.length})
                      </div>
                      <div className="mt-3 space-y-2">
                        {mcnInvites.map((inv) => (
                          <div
                            key={`${inv.mcn_id}_${inv.request_id}`}
                            className="flex items-center justify-between gap-2 rounded-lg border border-line bg-surface-subtle/60 px-3.5 py-2.5"
                          >
                            <div>
                              <div className="text-[13px] font-semibold text-ink">{inv.mcn_name}</div>
                              <div className="text-[11.5px] text-ink-muted">
                                Mã MCN: {inv.mcn_id}
                                {inv.fee_rate !== undefined ? ` · Phí chia sẻ ${inv.fee_rate}%` : ''}
                              </div>
                            </div>
                            <StatusText tone="warning">Chờ khách phản hồi</StatusText>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              )}

              {tab === 'overview' && (
                <div className="flex flex-col gap-4" data-testid="admin-account-panel-overview">
                  {acc.cookie_error && (
                    <div className="rounded-xl border border-red-200 bg-red-50/80 px-4 py-3 text-[13px] text-red-800">
                      {acc.cookie_error}
                    </div>
                  )}
                  <KeyValueGrid
                    items={[
                      {
                        label: 'Trạng thái Cookie',
                        value: (
                          <StatusText tone={cookieTone(acc.cookie_status)}>
                            {cookieStatusVi(acc.cookie_status)}
                          </StatusText>
                        ),
                      },
                      {
                        label: 'Đường truyền',
                        value: acc.egress_mode === 'proxy' ? `Proxy (${acc.proxy_status || 'Chưa kiểm tra'})` : 'Qua App máy tính',
                      },
                      {
                        label: 'IP gần nhất',
                        value: acc.proxy_ip
                          ? [acc.proxy_ip, acc.proxy_isp, acc.proxy_country].filter(Boolean).join(' · ')
                          : 'Chưa ghi nhận',
                        mono: true,
                      },
                      {
                        label: 'Quyền tài khoản',
                        value: (
                          <div className="flex flex-wrap items-center gap-3 text-[12.5px]">
                            <span
                              className={cn(
                                'font-medium',
                                acc.can_post_video ? 'text-emerald-700' : 'text-red-600'
                              )}
                            >
                              {acc.can_post_video ? '✓ Đăng video' : '✕ Đăng video'}
                            </span>
                            <span
                              className={cn(
                                'font-medium',
                                acc.can_attach_cart === true ? 'text-emerald-700' : 'text-red-600'
                              )}
                            >
                              {acc.can_attach_cart === true ? '✓ Giỏ hàng' : '✕ Giỏ hàng'}
                            </span>
                            {acc.can_live && <span className="font-medium text-sky-700">✓ Live</span>}
                          </div>
                        ),
                      },
                      {
                        label: 'Đã đăng hôm nay',
                        value: `${fmtInt(acc.published_today ?? 0)} / ${fmtInt(acc.daily_quota ?? 0)} bài`,
                        mono: true,
                      },
                      {
                        label: 'Thiết bị ký số',
                        value:
                          acc.device_model || acc.device_profile_name
                            ? `${acc.device_model || '—'} · ${acc.device_profile_name || '—'}`
                            : 'Chưa gắn thiết bị',
                        mono: true,
                      },
                      {
                        label: 'Email / SĐT (Shopee)',
                        value:
                          acc.email_masked || acc.phone_masked
                            ? `${acc.email_masked || '—'} · ${acc.phone_masked || '—'}`
                            : 'Chưa đồng bộ',
                        span: 2,
                      },
                    ]}
                  />
                  <div>
                    <div className="mb-2 text-[12.5px] font-medium text-ink-secondary">
                      Trạng thái các khóa Cookie
                    </div>
                    <div className="flex flex-wrap gap-3 text-[12.5px]">
                      {SHOPEE_COOKIE_KEYS.map((k) => {
                        const has = (acc.cookie_keys ?? []).includes(k)
                        return (
                          <span
                            key={k}
                            className={cn(
                              'inline-flex items-center gap-1 font-mono text-[12px]',
                              has
                                ? 'font-medium text-emerald-700'
                                : k === 'SPC_ST'
                                  ? 'font-semibold text-red-600'
                                  : 'text-ink-faint'
                            )}
                          >
                            {has ? (
                              <CheckCircle2 className="h-3.5 w-3.5" />
                            ) : (
                              <XCircle className="h-3.5 w-3.5" />
                            )}
                            {k}
                          </span>
                        )
                      })}
                    </div>
                  </div>
                  {acc.notes && (
                    <div className="rounded-lg border border-line bg-surface-subtle/60 px-3.5 py-2.5 text-[12.5px] text-ink-secondary">
                      <span className="font-semibold text-ink">Ghi chú: </span>
                      {acc.notes}
                    </div>
                  )}
                </div>
              )}

              {tab === 'notifications' && (
                <div className="flex flex-col gap-3" data-testid="admin-account-panel-notifications">
                  <div className="text-[12.5px] font-medium text-ink-muted">
                    {acc.unread_notifications ?? 0} thông báo chưa đọc · {notifications.length} thông báo đã đồng bộ
                  </div>
                  {notifications.length === 0 ? (
                    <p className="rounded-xl border border-line-subtle bg-surface-subtle/50 px-4 py-6 text-center text-[13px] text-ink-muted">
                      Không có thông báo từ Shopee cho tài khoản này.
                    </p>
                  ) : (
                    <div className="flex flex-col gap-2.5">
                      {notifications.map((n, idx) => (
                        <div
                          key={n.action_id || `${idx}`}
                          className={cn(
                            'rounded-xl border border-line p-4',
                            n.is_unread ? 'bg-brand-soft/25' : 'bg-surface'
                          )}
                        >
                          <div className="flex items-baseline justify-between gap-2">
                            <span className="text-[13.5px] font-semibold text-ink">
                              {(() => {
                                const segs = parseSafeBoldSegments(n.title)
                                if (segs.length === 0) return 'Thông báo Shopee'
                                return segs.map((seg, sIdx) =>
                                  seg.bold ? (
                                    <strong key={sIdx} className="font-bold text-ink">
                                      {seg.text}
                                    </strong>
                                  ) : (
                                    <React.Fragment key={sIdx}>{seg.text}</React.Fragment>
                                  )
                                )
                              })()}
                            </span>
                            {n.createtime ? (
                              <span className="shrink-0 font-mono text-[11.5px] text-ink-muted tabular-nums">
                                {fmtShortDateTime(n.createtime)}
                              </span>
                            ) : null}
                          </div>
                          {n.content && (
                            <p className="mt-1 text-[13px] leading-relaxed text-ink-secondary">
                              {parseSafeBoldSegments(n.content).map((seg, sIdx) =>
                                seg.bold ? (
                                  <strong key={sIdx} className="font-semibold text-ink">
                                    {seg.text}
                                  </strong>
                                ) : (
                                  <React.Fragment key={sIdx}>{seg.text}</React.Fragment>
                                )
                              )}
                            </p>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </div>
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
