import React, { useMemo } from 'react'
import {
  AlertTriangle,
  ArrowRight,
  CalendarClock,
  Clapperboard,
  Film,
  Play,
  RefreshCw,
  Search,
  Share2,
  Sparkles,
} from 'lucide-react'
import { ApiError } from '@/shared/api/httpClient'
import { useAccounts } from '@/api/queries/accounts'
import { useScheduleAllCampaigns } from '@/api/queries/publishing'
import { useDashboard } from '@/api/queries/system'
import { useCustomerAuth } from '@/apps/customer/shell/CustomerAuthProvider'
import { DesktopNoticeBanner } from '@/apps/customer/shell/DesktopNoticeBanner'
import { useShellUI } from '@/apps/customer/shell/ShellUIProvider'
import { cn, fmtInt, fmtRelativeTime, fmtShortDateTime, fmtVnd } from '@/shared/format'
import { normalizeQuota, type NavRoute } from '@/shared/types'
import {
  Button,
  KpiStrip,
  MediaThumb,
  PageHeader,
  SectionPanel,
  StatusText,
} from '@/shared/ui'

export default function DashboardPage() {
  const { quota: authQuota } = useCustomerAuth()
  const { navigate, pushToast, openVideoPreview, openQuotaModal, privacyMode } = useShellUI()
  const dashboardQuery = useDashboard()
  const accountsQuery = useAccounts(!privacyMode)
  const scheduleAllMut = useScheduleAllCampaigns()

  const data = dashboardQuery.data
  const loading = dashboardQuery.isPending

  const quota = useMemo(() => {
    const raw = data?.daily_quota ?? authQuota
    return raw ? normalizeQuota(raw as unknown as Parameters<typeof normalizeQuota>[0]) : null
  }, [data?.daily_quota, authQuota])

  const accountCommissionMap = useMemo(() => {
    const map = new Map<string, number>()
    for (const acc of accountsQuery.data?.items ?? []) {
      map.set(acc.id, acc.net_commission_30d || 0)
    }
    return map
  }, [accountsQuery.data?.items])

  const totalCommission30d = useMemo(() => {
    return (accountsQuery.data?.items ?? []).reduce(
      (sum, acc) => sum + (acc.net_commission_30d || 0),
      0
    )
  }, [accountsQuery.data?.items])

  const totalDailyPublishLimit = useMemo(() => {
    const digestSum = (data?.accounts_digest ?? []).reduce(
      (sum, acc) => sum + (acc.daily_quota || 0),
      0
    )
    if (digestSum > 0) return digestSum
    const perAcc = quota?.dailyPublishPerAccount ?? 2
    const accCount = Math.max(1, data?.accounts_total ?? quota?.maxShopeeAccounts ?? 1)
    return perAcc * accCount
  }, [data?.accounts_digest, data?.accounts_total, quota])

  const handleGenerateAll = async () => {
    try {
      const res = await scheduleAllMut.mutateAsync({})
      pushToast(
        'success',
        `Đã lên lịch thêm ${fmtInt(res.total_created)} bài đăng từ ${fmtInt(res.campaigns_processed)} lịch tự động đang bật.`
      )
      await dashboardQuery.refetch()
    } catch (err) {
      pushToast('error', err instanceof ApiError ? err.message : String(err))
    }
  }

  const pipelineSteps: {
    step: string
    label: string
    value: string
    sub: string
    route: NavRoute
    icon: React.ReactNode
  }[] = data
    ? [
        {
          step: '01',
          label: 'Kênh TikTok',
          value: `${fmtInt(data.channels_total)} kênh`,
          sub: `${fmtInt(data.videos_total)} video đã quét`,
          route: 'channels',
          icon: <Share2 className="h-4 w-4" />,
        },
        {
          step: '02',
          label: 'Thư viện video',
          value: `${fmtInt(data.videos_downloaded)}/${fmtInt(data.videos_total)}`,
          sub: 'Đã tải về máy',
          route: 'library',
          icon: <Film className="h-4 w-4" />,
        },
        {
          step: '03',
          label: 'Ghép sản phẩm',
          value: `${fmtInt(data.matches_confirmed)}/${fmtInt(data.products_total)}`,
          sub: data.matches_pending > 0 ? `${fmtInt(data.matches_pending)} SP chờ duyệt` : 'Đã ghép đủ',
          route: 'matching',
          icon: <Search className="h-4 w-4" />,
        },
        {
          step: '04',
          label: 'Mix video',
          value: `${fmtInt(data.mixed_videos)} video`,
          sub: `${fmtInt(data.presets_count)} mẫu Mix`,
          route: 'studio',
          icon: <Clapperboard className="h-4 w-4" />,
        },
        {
          step: '05',
          label: 'Lịch đăng',
          value: `${fmtInt(data.scheduled_pending)} chờ đăng`,
          sub: `${fmtInt(data.campaigns_active)} lịch tự động đang bật`,
          route: 'publishing',
          icon: <CalendarClock className="h-4 w-4" />,
        },
      ]
    : []

  const alerts: {
    title: string
    detail: string
    actionLabel: string
    onClick: () => void
    tone: 'danger' | 'warning'
  }[] = []

  if (data) {
    if (authQuota?.plan_expired || data.daily_quota?.plan_expired) {
      alerts.push({
        title: 'Gói dịch vụ đã hết hạn',
        detail: 'Mở Gói dịch vụ để xem chi tiết hoặc liên hệ hỗ trợ gia hạn.',
        actionLabel: 'Xem gói',
        onClick: openQuotaModal,
        tone: 'warning',
      })
    }
    if (data.accounts_expired > 0) {
      alerts.push({
        title: `${fmtInt(data.accounts_expired)} tài khoản hết hạn Cookie`,
        detail: 'Cập nhật lại Cookie để không bị gián đoạn lịch đăng.',
        actionLabel: 'Cập nhật',
        onClick: () => navigate('accounts', { status: 'EXPIRED' }),
        tone: 'danger',
      })
    }
    if (data.failed_jobs > 0) {
      alerts.push({
        title: `${fmtInt(data.failed_jobs)} bài đăng bị lỗi`,
        detail: 'Xem nguyên nhân và thử đăng lại trong mục Lịch đăng.',
        actionLabel: 'Xem lỗi',
        onClick: () => navigate('publishing', { status: 'FAILED' }),
        tone: 'danger',
      })
    }
    if (data.matches_pending > 0) {
      alerts.push({
        title: `${fmtInt(data.matches_pending)} sản phẩm chờ ghép`,
        detail: 'Ghép sản phẩm Shopee để tự động gắn giỏ hàng khi đăng.',
        actionLabel: 'Ghép ngay',
        onClick: () => navigate('matching', { status: 'REVIEW' }),
        tone: 'warning',
      })
    }
  }

  const recentJobs = data?.video_progress_cards ?? []
  const accountsDigest = data?.accounts_digest ?? []
  const latestEvent = data?.recent_events?.[0]

  return (
    <div className="flex flex-col gap-5 pb-10">
      <PageHeader
        title="Tổng quan"
        subtitle="Tình hình tài khoản, video và lịch đăng hôm nay."
        actions={
          <>
            <Button
              variant="secondary"
              loading={dashboardQuery.isFetching}
              onClick={() => void Promise.all([dashboardQuery.refetch(), !privacyMode ? accountsQuery.refetch() : Promise.resolve()])}
            >
              <RefreshCw className="h-3.5 w-3.5" /> Làm mới
            </Button>
            <Button
              variant="primary"
              loading={scheduleAllMut.isPending}
              onClick={() => void handleGenerateAll()}
            >
              <Sparkles className="h-3.5 w-3.5" /> Chạy lịch tự động
            </Button>
          </>
        }
      />

      <DesktopNoticeBanner contextText="Vẫn xem được số liệu và lịch đăng, nhưng cần mở App máy tính để tải và Mix video." />

      <KpiStrip
        cols={privacyMode ? 3 : 4}
        items={[
          {
            label: 'Tài khoản Shopee',
            value: data ? `${fmtInt(data.accounts_live)}/${fmtInt(data.accounts_total)}` : '—',
            sub:
              data && data.accounts_total === 0
                ? 'Chưa kết nối tài khoản'
                : data?.accounts_expired
                  ? `${fmtInt(data.accounts_expired)} tài khoản hết hạn Cookie`
                  : 'Tất cả đang hoạt động',
            tone:
              data && data.accounts_total === 0
                ? 'neutral'
                : data?.accounts_expired
                  ? 'warning'
                  : 'success',
            onClick: () => navigate('accounts'),
          },
          {
            label: 'Đã đăng hôm nay',
            value: data ? `${fmtInt(data.published_today)}/${fmtInt(totalDailyPublishLimit)}` : '—',
            sub: data ? `${fmtInt(data.scheduled_pending)} bài chờ đăng` : '',
            tone: 'neutral',
            onClick: () => navigate('publishing'),
          },
          ...(!privacyMode
            ? [
                {
                  label: 'Hoa hồng 30 ngày',
                  value: data ? fmtVnd(totalCommission30d) : '—',
                  sub: data ? `Từ ${fmtInt(data.accounts_total)} tài khoản` : '',
                  tone: 'success' as const,
                  onClick: () => navigate('accounts'),
                },
              ]
            : []),
          {
            label: 'Video đã Mix',
            value: data ? fmtInt(data.mixed_videos) : '—',
            sub: data ? `${fmtInt(data.matches_confirmed)} sản phẩm đã ghép` : '',
            tone: 'info',
            onClick: () => navigate('studio'),
          },
        ]}
      />

      {/* Pipeline Funnel Strip */}
      <SectionPanel title="Tiến độ xử lý">
        <div className="grid grid-cols-1 divide-y divide-line-subtle sm:grid-cols-2 lg:grid-cols-5 lg:divide-x lg:divide-y-0">
          {loading && pipelineSteps.length === 0
            ? Array.from({ length: 5 }).map((_, i) => (
                <div key={i} className="flex flex-col justify-between gap-3 px-4 py-4">
                  <div className="flex items-center justify-between">
                    <div className="h-3.5 w-6 rounded svs-skeleton" />
                    <div className="h-4 w-4 rounded svs-skeleton" />
                  </div>
                  <div className="space-y-2">
                    <div className="h-3.5 w-28 rounded svs-skeleton" />
                    <div className="h-6 w-20 rounded svs-skeleton" />
                    <div className="h-3 w-32 rounded svs-skeleton" />
                  </div>
                </div>
              ))
            : pipelineSteps.map((s) => (
                <button
                  key={s.step}
                  type="button"
                  onClick={() => navigate(s.route)}
                  className="group flex flex-col justify-between gap-3 px-4 py-4 text-left transition-colors hover:bg-surface-subtle/75"
                >
                  <div className="flex items-center justify-between text-ink-muted">
                    <span className="font-mono text-[11.5px] font-semibold text-ink-faint">{s.step}</span>
                    <span className="text-ink-muted transition-colors group-hover:text-brand">{s.icon}</span>
                  </div>
                  <div>
                    <div className="text-[12.5px] font-medium text-ink-secondary">{s.label}</div>
                    <div className="mt-1 font-mono text-[19px] font-bold text-ink tabular-nums">{s.value}</div>
                    <div className="mt-1 flex items-center justify-between gap-1 text-[12px] text-ink-muted">
                      <span className="truncate">{s.sub}</span>
                      <ArrowRight className="h-3.5 w-3.5 shrink-0 text-brand opacity-0 transition-opacity group-hover:opacity-100" />
                    </div>
                  </div>
                </button>
              ))}
        </div>
      </SectionPanel>

      {/* Actionable Alerts */}
      {alerts.length > 0 && (
        <SectionPanel title="Cần xử lý">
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

      {/* Two-column operational detail */}
      <div className="grid grid-cols-1 gap-5 xl:grid-cols-[1.35fr_1fr]">
        {/* Publishing Queue Feed */}
        <SectionPanel
          title="Bài đăng gần đây"
          actions={
            <Button size="sm" variant="ghost" onClick={() => navigate('publishing')}>
              Xem tất cả <ArrowRight className="h-3.5 w-3.5" />
            </Button>
          }
        >
          {recentJobs.length === 0 ? (
            <div className="px-5 py-10 text-center text-[13px] text-ink-muted">
              Chưa có bài đăng nào gần đây. Tạo lịch đăng mới trong mục Lịch đăng.
            </div>
          ) : (
            <div className="divide-y divide-line-subtle">
              {recentJobs.map((job) => (
                <div key={job.job_id} className="flex items-center gap-3.5 px-5 py-3 hover:bg-surface-subtle/60">
                  <button
                    type="button"
                    onClick={() =>
                      openVideoPreview({
                        videoId: job.video_id,
                        caption: job.caption || `Video #${job.video_id}`,
                        handle: job.channel_handle || 'tiktok',
                        thumbnailUrl: job.thumbnail_url,
                        durationSeconds: 20,
                      })
                    }
                    className="group relative h-14 w-10 shrink-0 overflow-hidden rounded-md border border-line"
                  >
                    <MediaThumb src={job.thumbnail_url} alt={job.video_id} className="h-full w-full" />
                    <span className="absolute inset-0 flex items-center justify-center bg-black/35 opacity-0 transition-opacity group-hover:opacity-100">
                      <Play className="h-3.5 w-3.5 text-white" />
                    </span>
                  </button>

                  <div className="min-w-0 flex-1">
                    <div className="truncate text-[13px] font-semibold text-ink">
                      {job.caption || `Video #${job.video_id}`}
                    </div>
                    <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[12px] text-ink-muted">
                      <span className="font-medium text-ink-secondary">{job.account_name || 'Tài khoản Shopee'}</span>
                      {job.channel_handle && (
                        <>
                          <span>·</span>
                          <span>@{job.channel_handle}</span>
                        </>
                      )}
                      {(job.scheduled_at || job.executed_at) && (
                        <>
                          <span>·</span>
                          <span className="font-mono tabular-nums">
                            {fmtShortDateTime(job.scheduled_at || job.executed_at)}
                          </span>
                        </>
                      )}
                    </div>
                  </div>

                  <div className="shrink-0 text-right">
                    {job.status === 'PUBLISHED' ? (
                      <StatusText tone="success">Đã đăng</StatusText>
                    ) : job.status === 'FAILED' ? (
                      <StatusText tone="danger">Lỗi</StatusText>
                    ) : job.status === 'OUTCOME_UNKNOWN' ? (
                      <StatusText tone="warning">Chưa rõ kết quả</StatusText>
                    ) : job.status === 'DRYRUN_OK' ? (
                      <StatusText tone="info">Chạy thử OK</StatusText>
                    ) : job.status === 'RUNNING' ? (
                      <StatusText tone="info">Đang đăng</StatusText>
                    ) : (
                      <StatusText tone="warning">Chờ đăng</StatusText>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </SectionPanel>

        {/* Accounts Quota & Health Digest */}
        <SectionPanel
          title="Tiến độ đăng hôm nay"
          actions={
            <Button size="sm" variant="ghost" onClick={() => navigate('accounts')}>
              Xem tất cả <ArrowRight className="h-3.5 w-3.5" />
            </Button>
          }
        >
          {accountsDigest.length === 0 ? (
            <div className="px-5 py-10 text-center text-[13px] text-ink-muted">
              Chưa có tài khoản Shopee nào. Thêm tài khoản để theo dõi tiến độ đăng hôm nay.
            </div>
          ) : (
            <div className="divide-y divide-line-subtle">
              {accountsDigest.map((acc) => {
                const pct = Math.min(100, Math.round((acc.published_today / Math.max(1, acc.daily_quota)) * 100))
                const comm30 = accountCommissionMap.get(acc.id) ?? 0
                return (
                  <div
                    key={acc.id}
                    onClick={() => navigate('accounts')}
                    className="flex cursor-pointer flex-col gap-2 px-5 py-3.5 transition-colors hover:bg-surface-subtle/60"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="min-w-0">
                        <div className="truncate text-[13.5px] font-semibold text-ink">
                          {acc.name || acc.nickname || acc.username || 'Tài khoản Shopee'}
                        </div>
                        <div className="text-[12px] text-ink-muted">
                          @{acc.username || 'shopee'}
                          {!privacyMode && (
                            <>
                              {' '}· Hoa hồng 30 ngày:{' '}
                              <span className="font-mono font-medium text-ink-secondary tabular-nums">
                                {fmtVnd(comm30)}
                              </span>
                            </>
                          )}
                        </div>
                      </div>
                      <StatusText tone={acc.cookie_status === 'LIVE' ? 'success' : 'danger'}>
                        {acc.cookie_status === 'LIVE' ? 'Hoạt động' : 'Hết hạn'}
                      </StatusText>
                    </div>
                    <div className="flex items-center gap-3">
                      <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-surface-hover">
                        <div
                          className={cn(
                            'h-full rounded-full',
                            acc.cookie_status !== 'LIVE' ? 'bg-slate-300' : 'bg-brand'
                          )}
                          style={{ width: `${pct}%` }}
                        />
                      </div>
                      <span className="font-mono text-[11.5px] text-ink-muted tabular-nums">
                        {fmtInt(acc.published_today)}/{fmtInt(acc.daily_quota)} bài
                      </span>
                    </div>
                  </div>
                )
              })}
            </div>
          )}

          <div className="border-t border-line bg-surface-subtle/40 px-5 py-3">
            <div className="flex items-center justify-between text-[12px] text-ink-muted">
              <span>Hoạt động gần nhất</span>
              <button
                type="button"
                onClick={() => navigate('logs')}
                className="font-medium text-brand hover:underline"
              >
                Xem nhật ký
              </button>
            </div>
            {latestEvent && (
              <div className="mt-1.5 flex items-center justify-between gap-2 text-[12.5px]">
                <span className="truncate text-ink-secondary">{latestEvent.message}</span>
                <span className="shrink-0 font-mono text-[11px] text-ink-faint">
                  {fmtRelativeTime(latestEvent.created_at)}
                </span>
              </div>
            )}
          </div>
        </SectionPanel>
      </div>
    </div>
  )
}
