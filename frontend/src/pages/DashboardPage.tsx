import React, { useMemo } from 'react'
import {
  AlertTriangle,
  ArrowRight,
  CalendarClock,
  Clapperboard,
  Film,
  Gauge,
  Laptop,
  RefreshCw,
  ScrollText,
  Search,
  Share2,
  Sparkles,
  Users,
} from 'lucide-react'
import { ApiError } from '@/api/client'
import { useScheduleAllCampaigns } from '@/api/queries/publishing'
import { useDashboard } from '@/api/queries/system'
import { useAuth } from '@/shared/authContext'
import { cn, fmtDateOnly, fmtInt, fmtShortDateTime } from '@/shared/format'
import { normalizeQuota, type NavRoute, type SemanticTone } from '@/shared/types'
import {
  Button,
  EmptyState,
  KpiStrip,
  PageHeader,
  SectionPanel,
  StatusText,
} from '@/components/ui'

function routeForStepKey(key: string): NavRoute {
  switch (key) {
    case 'accounts':
      return 'accounts'
    case 'channels':
      return 'channels'
    case 'library':
    case 'videos':
      return 'library'
    case 'matching':
      return 'matching'
    case 'studio':
    case 'mix':
      return 'studio'
    case 'publishing':
    case 'publish':
    default:
      return 'publishing'
  }
}

function iconForStepKey(key: string): React.ReactNode {
  switch (key) {
    case 'accounts':
      return <Users className="h-4 w-4" />
    case 'channels':
      return <Share2 className="h-4 w-4" />
    case 'library':
    case 'videos':
      return <Film className="h-4 w-4" />
    case 'matching':
      return <Search className="h-4 w-4" />
    case 'studio':
    case 'mix':
      return <Clapperboard className="h-4 w-4" />
    default:
      return <CalendarClock className="h-4 w-4" />
  }
}

function levelTone(level: string): SemanticTone {
  switch (String(level || '').toUpperCase()) {
    case 'SUCCESS':
      return 'success'
    case 'WARNING':
      return 'warning'
    case 'ERROR':
      return 'danger'
    default:
      return 'info'
  }
}

export default function DashboardPage() {
  const { navigate, pushToast, quota: authQuota, openQuotaModal } = useAuth()
  const dashboardQuery = useDashboard()
  const scheduleAllMut = useScheduleAllCampaigns()
  const data = dashboardQuery.data

  const quota = useMemo(() => {
    const raw = data?.daily_quota ?? authQuota
    return raw ? normalizeQuota(raw as unknown as Parameters<typeof normalizeQuota>[0]) : null
  }, [data?.daily_quota, authQuota])

  const pipelineSteps = useMemo(() => {
    const rawSteps = data?.pipeline_steps ?? []
    if (rawSteps.length > 0) {
      return rawSteps.map((s) => ({
        step: String(s.step).padStart(2, '0'),
        key: s.key,
        label: s.label,
        value: `${fmtInt(s.ready)}/${fmtInt(s.total)}`,
        completed: Boolean(s.completed),
        route: routeForStepKey(s.key),
        icon: iconForStepKey(s.key),
      }))
    }
    return [
      {
        step: '01',
        key: 'channels',
        label: 'Kênh TikTok',
        value: `${fmtInt(data?.channels_total ?? 0)} kênh`,
        completed: (data?.channels_total ?? 0) > 0,
        route: 'channels' as NavRoute,
        icon: <Share2 className="h-4 w-4" />,
      },
      {
        step: '02',
        key: 'library',
        label: 'Thư viện video',
        value: `${fmtInt(data?.videos_downloaded ?? 0)}/${fmtInt(data?.videos_total ?? 0)}`,
        completed: (data?.videos_downloaded ?? 0) > 0,
        route: 'library' as NavRoute,
        icon: <Film className="h-4 w-4" />,
      },
      {
        step: '03',
        key: 'matching',
        label: 'Ghép sản phẩm',
        value: `${fmtInt(data?.matches_confirmed ?? 0)}/${fmtInt(data?.products_total ?? 0)}`,
        completed: (data?.matches_confirmed ?? 0) > 0,
        route: 'matching' as NavRoute,
        icon: <Search className="h-4 w-4" />,
      },
      {
        step: '04',
        key: 'studio',
        label: 'Video Mix Studio',
        value: `${fmtInt(data?.mixed_videos ?? 0)} video`,
        completed: (data?.mixed_videos ?? 0) > 0,
        route: 'studio' as NavRoute,
        icon: <Clapperboard className="h-4 w-4" />,
      },
      {
        step: '05',
        key: 'publishing',
        label: 'Đăng & Lịch',
        value: `${fmtInt(data?.scheduled_pending ?? 0)} chờ đăng`,
        completed: (data?.published_today ?? 0) > 0 || (data?.live_published ?? 0) > 0,
        route: 'publishing' as NavRoute,
        icon: <CalendarClock className="h-4 w-4" />,
      },
    ]
  }, [data])

  const accountsDigest = data?.accounts_digest ?? []
  const channelsDigest = data?.channels_digest ?? []
  const progressCards = data?.video_progress_cards ?? []
  const recentEvents = data?.recent_events ?? []

  const alerts = useMemo(() => {
    const list: {
      title: string
      detail: string
      actionLabel: string
      onClick: () => void
      tone: 'danger' | 'warning'
    }[] = []
    if (!data) return list
    if (data.accounts_expired > 0) {
      list.push({
        title: `${data.accounts_expired} tài khoản Shopee hết hạn Cookie`,
        detail: 'Cập nhật lại Cookie để không bị gián đoạn lịch đăng.',
        actionLabel: 'Xử lý tài khoản',
        onClick: () => navigate('accounts'),
        tone: 'danger',
      })
    }
    if (data.failed_jobs > 0) {
      list.push({
        title: `${data.failed_jobs} bài đăng bị lỗi`,
        detail: 'Kiểm tra nguyên nhân và hẹn lại giờ đăng trong Đăng & Lịch.',
        actionLabel: 'Xem bài lỗi',
        onClick: () => navigate('publishing'),
        tone: 'danger',
      })
    }
    if (data.matches_pending > 0) {
      list.push({
        title: `${data.matches_pending} sản phẩm TikTok đang chờ ghép Shopee`,
        detail: 'Hoàn tất ghép sản phẩm để tự động gắn giỏ hàng khi lên lịch.',
        actionLabel: 'Mở Ghép SP',
        onClick: () => navigate('matching'),
        tone: 'warning',
      })
    }
    return list
  }, [data, navigate])

  const handleScheduleAll = async () => {
    try {
      const res = await scheduleAllMut.mutateAsync({})
      pushToast(
        'success',
        `Đã rải lịch ${res.total_created} bài đăng từ ${res.campaigns_processed} chiến dịch.`
      )
    } catch (err) {
      pushToast('error', err instanceof ApiError ? err.message : String(err))
    }
  }

  const tiktokUsed = quota?.tiktokRequestsUsed ?? 0
  const shopeeUsed = quota?.shopeeRequestsUsed ?? 0
  const totalUnitsUsed = quota?.totalApiUnitsUsed ?? tiktokUsed + shopeeUsed
  const totalUnitsLimit = quota?.dailyApiUnitsLimit ?? 0
  const usagePct =
    totalUnitsLimit > 0 ? Math.min(100, Math.round((totalUnitsUsed / totalUnitsLimit) * 100)) : 0

  return (
    <div className="flex flex-col gap-5 pb-10">
      <PageHeader
        title="Tổng quan"
        subtitle="Theo dõi KPI vận hành, tiến độ 5 bước từ thu thập kênh đến đăng bài Shopee Video."
        actions={
          <>
            <Button
              variant="secondary"
              loading={dashboardQuery.isFetching}
              onClick={() => void dashboardQuery.refetch()}
            >
              <RefreshCw className="h-3.5 w-3.5" /> Làm mới
            </Button>
            <Button
              variant="primary"
              loading={scheduleAllMut.isPending}
              onClick={() => void handleScheduleAll()}
            >
              <Sparkles className="h-3.5 w-3.5" /> Rải lịch tất cả
            </Button>
          </>
        }
      />

      {/* KPI Strip */}
      <KpiStrip
        cols={5}
        items={[
          {
            label: 'Tài khoản Shopee',
            value: data ? `${data.accounts_live}/${data.accounts_total}` : '—',
            sub: data?.accounts_expired
              ? `${data.accounts_expired} hết hạn Cookie`
              : 'Phiên đăng nhập ổn định',
            tone: data?.accounts_expired ? 'warning' : 'success',
            onClick: () => navigate('accounts'),
          },
          {
            label: 'Kênh TikTok',
            value: data ? fmtInt(data.channels_total) : '—',
            sub: data ? `${fmtInt(data.videos_total)} video (${fmtInt(data.videos_downloaded)} đã tải)` : '',
            tone: 'neutral',
            onClick: () => navigate('channels'),
          },
          {
            label: 'Ghép sản phẩm',
            value: data ? `${fmtInt(data.matches_confirmed)}/${fmtInt(data.products_total)}` : '—',
            sub: data ? `${fmtInt(data.matches_pending)} sản phẩm chờ duyệt` : '',
            tone: data?.matches_pending ? 'warning' : 'info',
            onClick: () => navigate('matching'),
          },
          {
            label: 'Video đã Mix',
            value: data ? fmtInt(data.mixed_videos) : '—',
            sub: data ? `${fmtInt(data.presets_count)} preset · ${data.desktop_online_count} PC online` : '',
            tone: 'info',
            onClick: () => navigate('studio'),
          },
          {
            label: 'Đã đăng hôm nay',
            value: data ? fmtInt(data.published_today) : '—',
            sub: data
              ? `${fmtInt(data.scheduled_pending)} hẹn giờ · ${fmtInt(data.failed_jobs)} lỗi`
              : '',
            tone: data?.failed_jobs ? 'danger' : 'success',
            onClick: () => navigate('publishing'),
          },
        ]}
      />

      {/* 5-step Pipeline Progress Bar */}
      <SectionPanel
        title="Quy trình vận hành 5 bước"
        subtitle="Nhấp vào bất kỳ bước nào để chuyển nhanh tới màn hình xử lý tương ứng."
      >
        <div className="grid grid-cols-1 divide-y divide-line-subtle sm:grid-cols-2 lg:grid-cols-5 lg:divide-x lg:divide-y-0">
          {pipelineSteps.map((s) => (
            <button
              key={s.key}
              type="button"
              onClick={() => navigate(s.route)}
              className="group flex flex-col justify-between gap-3 px-4 py-4 text-left transition-colors hover:bg-surface-subtle/75"
            >
              <div className="flex items-center justify-between text-ink-muted">
                <span className="font-mono text-[11.5px] font-semibold text-ink-faint">
                  {s.step}
                </span>
                <span className="text-ink-muted transition-colors group-hover:text-brand">
                  {s.icon}
                </span>
              </div>
              <div>
                <div className="text-[12.5px] font-medium text-ink-secondary">{s.label}</div>
                <div className="mt-1 font-mono text-[19px] font-bold text-ink tabular-nums">
                  {s.value}
                </div>
                <div className="mt-1 flex items-center justify-between gap-1 text-[12px]">
                  <StatusText tone={s.completed ? 'success' : 'neutral'}>
                    {s.completed ? 'Đã sẵn sàng' : 'Cần bổ sung'}
                  </StatusText>
                  <ArrowRight className="h-3.5 w-3.5 shrink-0 text-brand opacity-0 transition-opacity group-hover:opacity-100" />
                </div>
              </div>
            </button>
          ))}
        </div>
      </SectionPanel>

      {/* Quota Summary Card (matching QuotaPlanModal 1:1) */}
      {quota && (
        <SectionPanel
          title="Hạn mức API & Gói dịch vụ"
          subtitle={`Gói hiện tại: ${quota.displayName} (${quota.planCode.toUpperCase()}) · Hết hạn: ${fmtDateOnly(quota.planExpiresAt)}`}
          actions={
            <Button size="sm" variant="secondary" onClick={openQuotaModal}>
              <Gauge className="h-3.5 w-3.5" /> Xem chi tiết gói
            </Button>
          }
        >
          <div className="flex flex-col gap-3 p-5">
            {quota.planExpired && (
              <div
                role="alert"
                className="flex items-start gap-2.5 rounded-xl border border-amber-200 bg-amber-50/80 px-4 py-3 text-[13px] text-amber-900"
              >
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
                <span>
                  Gói <strong>{quota.planCode.toUpperCase()}</strong> đã hết hạn. Hệ thống đang áp dụng giới hạn gói <strong>Dùng thử (FREE)</strong>.
                </span>
              </div>
            )}

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <div className="rounded-xl border border-line bg-surface-subtle/40 px-4 py-3">
                <div className="text-[12px] text-ink-muted">Tổng đơn vị API hôm nay</div>
                <div className="mt-1 font-mono text-[18px] font-bold text-ink">
                  {fmtInt(totalUnitsUsed)} / {fmtInt(totalUnitsLimit)}
                </div>
                <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-line">
                  <div
                    className={cn(
                      'h-full rounded-full transition-all',
                      usagePct >= 90 ? 'bg-red-500' : usagePct >= 70 ? 'bg-amber-500' : 'bg-brand'
                    )}
                    style={{ width: `${usagePct}%` }}
                  />
                </div>
              </div>

              <div className="rounded-xl border border-line bg-surface-subtle/40 px-4 py-3">
                <div className="text-[12px] text-ink-muted">Lượt gọi TikTok</div>
                <div className="mt-1 font-mono text-[18px] font-bold text-ink">
                  {fmtInt(tiktokUsed)}
                </div>
                <div className="mt-1 text-[11.5px] text-ink-muted">
                  Tối đa {fmtInt(quota.maxTiktokChannels)} kênh TikTok
                </div>
              </div>

              <div className="rounded-xl border border-line bg-surface-subtle/40 px-4 py-3">
                <div className="text-[12px] text-ink-muted">Lượt gọi Shopee</div>
                <div className="mt-1 font-mono text-[18px] font-bold text-ink">
                  {fmtInt(shopeeUsed)}
                </div>
                <div className="mt-1 text-[11.5px] text-ink-muted">
                  Tối đa {fmtInt(quota.dailyPublishPerAccount)} bài/ngày/tài khoản
                </div>
              </div>
            </div>
          </div>
        </SectionPanel>
      )}

      {/* Actionable Alerts */}
      {alerts.length > 0 && (
        <SectionPanel
          title="Cần xử lý ưu tiên"
          subtitle="Các điểm nghẽn có thể ảnh hưởng trực tiếp tới lịch đăng hôm nay."
        >
          <div className="divide-y divide-line-subtle">
            {alerts.map((al, i) => (
              <div key={i} className="flex flex-wrap items-center justify-between gap-3 px-5 py-3.5">
                <div className="flex min-w-0 items-start gap-3">
                  <AlertTriangle
                    className={cn(
                      'mt-0.5 h-4 w-4 shrink-0',
                      al.tone === 'danger' ? 'text-red-600' : 'text-amber-600'
                    )}
                  />
                  <div className="min-w-0">
                    <div className="text-[13.5px] font-semibold text-ink">{al.title}</div>
                    <p className="mt-0.5 text-[12.5px] text-ink-muted">{al.detail}</p>
                  </div>
                </div>
                <Button size="sm" variant="secondary" onClick={al.onClick}>
                  {al.actionLabel}
                </Button>
              </div>
            ))}
          </div>
        </SectionPanel>
      )}

      {/* Accounts & Channels Digest */}
      <div className="grid grid-cols-1 gap-5 xl:grid-cols-2">
        <SectionPanel
          title="Tài khoản Shopee"
          subtitle="Tiến độ đăng bài và trạng thái phiên hôm nay."
          actions={
            <Button size="sm" variant="ghost" onClick={() => navigate('accounts')}>
              Xem tất cả <ArrowRight className="h-3.5 w-3.5" />
            </Button>
          }
        >
          {accountsDigest.length === 0 ? (
            <EmptyState
              icon={<Users className="h-5 w-5" />}
              title="Chưa có tài khoản Shopee"
              detail="Thêm tài khoản Shopee để bắt đầu đăng video tự động."
            />
          ) : (
            <div className="divide-y divide-line-subtle">
              {accountsDigest.map((acc) => (
                <div key={acc.id} className="flex items-center justify-between gap-3 px-5 py-3">
                  <div className="min-w-0">
                    <div className="truncate text-[13px] font-semibold text-ink">{acc.name}</div>
                    <div className="font-mono text-[11.5px] text-ink-muted">
                      SPC_U: {acc.spc_u} · {acc.username || acc.nickname || '—'}
                    </div>
                  </div>
                  <div className="flex shrink-0 items-center gap-3 text-right">
                    <div className="font-mono text-[12px] text-ink-secondary">
                      {acc.published_today}/{acc.daily_quota} bài · {acc.scheduled_pending} chờ
                    </div>
                    <StatusText tone={acc.cookie_status === 'LIVE' ? 'success' : 'warning'}>
                      {acc.cookie_status}
                    </StatusText>
                  </div>
                </div>
              ))}
            </div>
          )}
        </SectionPanel>

        <SectionPanel
          title="Kênh TikTok nguồn"
          subtitle="Tổng hợp số video thu thập, đã tải về PC và sản phẩm gắn giỏ."
          actions={
            <Button size="sm" variant="ghost" onClick={() => navigate('channels')}>
              Xem tất cả <ArrowRight className="h-3.5 w-3.5" />
            </Button>
          }
        >
          {channelsDigest.length === 0 ? (
            <EmptyState
              icon={<Share2 className="h-5 w-5" />}
              title="Chưa có kênh TikTok"
              detail="Thêm kênh TikTok nguồn để thu thập video và sản phẩm."
            />
          ) : (
            <div className="divide-y divide-line-subtle">
              {channelsDigest.map((ch) => (
                <div key={ch.id} className="flex items-center justify-between gap-3 px-5 py-3">
                  <div className="min-w-0">
                    <div className="truncate text-[13px] font-semibold text-ink">
                      @{ch.handle}
                    </div>
                    <div className="truncate text-[12px] text-ink-muted">
                      {ch.display_name || 'Kênh TikTok'}
                    </div>
                  </div>
                  <div className="shrink-0 font-mono text-[12px] text-ink-secondary">
                    {fmtInt(ch.video_count)} video · {fmtInt(ch.downloaded_count)} MP4 ·{' '}
                    {fmtInt(ch.product_count)} SP
                  </div>
                </div>
              ))}
            </div>
          )}
        </SectionPanel>
      </div>

      {/* Video Progress Cards & Recent Events */}
      <div className="grid grid-cols-1 gap-5 xl:grid-cols-[1.2fr_1fr]">
        <SectionPanel
          title="Tiến độ bài đăng gần đây"
          subtitle="Các bài đăng vừa xử lý hoặc sắp đến giờ hẹn."
          actions={
            <Button size="sm" variant="ghost" onClick={() => navigate('publishing')}>
              Mở Đăng &amp; Lịch <ArrowRight className="h-3.5 w-3.5" />
            </Button>
          }
        >
          {progressCards.length === 0 ? (
            <EmptyState
              icon={<Laptop className="h-5 w-5" />}
              title="Chưa có bài đăng nào gần đây"
              detail="Tạo bài đăng mới hoặc chạy chiến dịch rải lịch để xem tiến độ tại đây."
            />
          ) : (
            <div className="divide-y divide-line-subtle">
              {progressCards.map((card) => (
                <div key={card.job_id} className="flex items-center justify-between gap-3 px-5 py-3">
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-[13px] font-medium text-ink">
                      {card.caption || `Video #${card.video_id}`}
                    </div>
                    <div className="mt-0.5 text-[12px] text-ink-muted">
                      {card.account_name} · {card.stage_label || card.status} ·{' '}
                      {fmtShortDateTime(card.scheduled_at || card.executed_at)}
                    </div>
                  </div>
                  <StatusText tone={card.tone}>{card.status}</StatusText>
                </div>
              ))}
            </div>
          )}
        </SectionPanel>

        <SectionPanel
          title="Nhật ký hoạt động mới nhất"
          subtitle="Các sự kiện vận hành mới nhất trong hệ thống."
          actions={
            <Button size="sm" variant="ghost" onClick={() => navigate('logs')}>
              Xem nhật ký <ArrowRight className="h-3.5 w-3.5" />
            </Button>
          }
        >
          {recentEvents.length === 0 ? (
            <EmptyState
              icon={<ScrollText className="h-5 w-5" />}
              title="Chưa có sự kiện nào"
              detail="Nhật ký vận hành sẽ tự động hiển thị tại đây khi hệ thống hoạt động."
            />
          ) : (
            <div className="divide-y divide-line-subtle">
              {recentEvents.map((ev) => (
                <div key={ev.id} className="flex items-start justify-between gap-3 px-5 py-3">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <StatusText tone={levelTone(ev.level)}>{ev.level}</StatusText>
                      <span className="text-[12px] font-medium text-ink-secondary">{ev.area}</span>
                      {ev.account_name && (
                        <span className="text-[11.5px] text-ink-muted">· {ev.account_name}</span>
                      )}
                    </div>
                    <div className="mt-0.5 text-[12.5px] text-ink">{ev.message}</div>
                  </div>
                  <span className="shrink-0 font-mono text-[11.5px] text-ink-muted">
                    {fmtShortDateTime(ev.created_at)}
                  </span>
                </div>
              ))}
            </div>
          )}
        </SectionPanel>
      </div>
    </div>
  )
}
