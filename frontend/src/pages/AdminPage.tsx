import React, { useMemo, useState } from 'react'
import {
  Activity,
  BarChart3,
  CreditCard,
  Fingerprint,
  Search,
  ShieldAlert,
  Unlock,
  Users,
} from 'lucide-react'
import { ApiError } from '@/api/client'
import {
  useAdminPlansQuery,
  useAdminShopeeUidsQuery,
  useAdminUsageQuery,
  useAdminUsersQuery,
  useReleaseShopeeUidMutation,
  useUpdatePlanMutation,
  useUpdateUserPlanMutation,
  type AdminShopeeUidRow,
  type AdminUserOverviewRow,
  type PlanResponse,
} from '@/api/queries/admin'
import { useAuth } from '@/shared/authContext'
import { cn, fmtDateOnly, fmtInt, fmtShortDateTime, fmtVndFull, toDatetimeLocalValue } from '@/shared/format'
import {
  Button,
  ConfirmDialog,
  DataTable,
  Dialog,
  FormField,
  Input,
  PageHeader,
  SectionPanel,
  Select,
  StatusText,
  Switch,
  type ColumnSpec,
} from '@/components/ui'

type AdminTab = 'users' | 'usage' | 'plans' | 'uids'

export default function AdminPage() {
  const { user, pushToast } = useAuth()
  const isAdmin = user?.role === 'admin'

  const [activeTab, setActiveTab] = useState<AdminTab>('users')

  // Tab 1: Users state
  const [userSearch, setUserSearch] = useState('')
  const [editingUser, setEditingUser] = useState<AdminUserOverviewRow | null>(null)
  const [editPlanCode, setEditPlanCode] = useState('free')
  const [editExpiresAt, setEditExpiresAt] = useState('')
  const [editClearExpiry, setEditClearExpiry] = useState(false)
  const [editSuspended, setEditSuspended] = useState(false)

  // Tab 2: Usage state
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')

  // Tab 3: Plans state
  const [editingPlan, setEditingPlan] = useState<PlanResponse | null>(null)
  const [planDisplayName, setPlanDisplayName] = useState('')
  const [planMaxAccounts, setPlanMaxAccounts] = useState(1)
  const [planDailyPublish, setPlanDailyPublish] = useState(2)
  const [planDailyApi, setPlanDailyApi] = useState(30)
  const [planMaxChannels, setPlanMaxChannels] = useState(3)
  const [planMaxDevices, setPlanMaxDevices] = useState(1)
  const [planPriceVnd, setPlanPriceVnd] = useState(0)
  const [planIsActive, setPlanIsActive] = useState(true)

  // Tab 4: UIDs state
  const [uidSearch, setUidSearch] = useState('')
  const [releasingUid, setReleasingUid] = useState<AdminShopeeUidRow | null>(null)

  const usersQuery = useAdminUsersQuery(
    { search: userSearch.trim() || undefined, limit: 50, offset: 0 },
    isAdmin && activeTab === 'users'
  )
  const usageQuery = useAdminUsageQuery(
    { date_from: dateFrom || undefined, date_to: dateTo || undefined },
    isAdmin && activeTab === 'usage'
  )
  const plansQuery = useAdminPlansQuery(isAdmin && activeTab === 'plans')
  const uidsQuery = useAdminShopeeUidsQuery(
    { search: uidSearch.trim() || undefined, limit: 50, offset: 0 },
    isAdmin && activeTab === 'uids'
  )

  const updateUserPlanMutation = useUpdateUserPlanMutation()
  const updatePlanMutation = useUpdatePlanMutation()
  const releaseUidMutation = useReleaseShopeeUidMutation()

  const openEditUser = (row: AdminUserOverviewRow) => {
    setEditingUser(row)
    setEditPlanCode(row.plan_code || 'free')
    setEditExpiresAt(row.plan_expires_at ? toDatetimeLocalValue(row.plan_expires_at) : '')
    setEditClearExpiry(false)
    setEditSuspended(Boolean(row.is_suspended))
  }

  const handleSaveUserPlan = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!editingUser) return
    try {
      const isoExpiry =
        !editClearExpiry && editExpiresAt
          ? new Date(editExpiresAt).toISOString()
          : null
      await updateUserPlanMutation.mutateAsync({
        userId: editingUser.id,
        body: {
          plan_code: editPlanCode,
          plan_expires_at: isoExpiry,
          clear_plan_expiry: editClearExpiry,
          is_suspended: editSuspended,
        },
      })
      pushToast('success', `Đã cập nhật tài khoản ${editingUser.email}`)
      setEditingUser(null)
    } catch (err) {
      pushToast('error', err instanceof ApiError ? err.message : 'Không thể cập nhật người dùng')
    }
  }

  const openEditPlan = (plan: PlanResponse) => {
    setEditingPlan(plan)
    setPlanDisplayName(plan.display_name)
    setPlanMaxAccounts(plan.max_shopee_accounts)
    setPlanDailyPublish(plan.daily_publish_per_account)
    setPlanDailyApi(plan.daily_api_units_limit)
    setPlanMaxChannels(plan.max_tiktok_channels)
    setPlanMaxDevices(plan.max_desktop_devices)
    setPlanPriceVnd(plan.price_vnd_monthly)
    setPlanIsActive(plan.is_active)
  }

  const handleSavePlan = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!editingPlan) return
    try {
      await updatePlanMutation.mutateAsync({
        code: editingPlan.code,
        body: {
          display_name: planDisplayName.trim(),
          max_shopee_accounts: Number(planMaxAccounts),
          daily_publish_per_account: Number(planDailyPublish),
          daily_api_units_limit: Number(planDailyApi),
          max_tiktok_channels: Number(planMaxChannels),
          max_desktop_devices: Number(planMaxDevices),
          price_vnd_monthly: Number(planPriceVnd),
          is_active: planIsActive,
        },
      })
      pushToast('success', `Đã cập nhật gói ${editingPlan.code}`)
      setEditingPlan(null)
    } catch (err) {
      pushToast('error', err instanceof ApiError ? err.message : 'Không thể cập nhật gói cước')
    }
  }

  const handleConfirmReleaseUid = async () => {
    if (!releasingUid) return
    try {
      const res = await releaseUidMutation.mutateAsync(releasingUid.spc_u)
      pushToast('success', res.message || `Đã mở khóa UID ${releasingUid.spc_u}`)
      setReleasingUid(null)
    } catch (err) {
      pushToast('error', err instanceof ApiError ? err.message : 'Không thể mở khóa UID')
    }
  }

  const userColumns = useMemo<ColumnSpec<AdminUserOverviewRow>[]>(
    () => [
      {
        id: 'user',
        header: 'Người dùng',
        cell: (row) => (
          <div className="min-w-0">
            <div className="truncate font-semibold text-ink">{row.name || row.email}</div>
            <div className="truncate font-mono text-[11.5px] text-ink-muted">{row.email}</div>
          </div>
        ),
      },
      {
        id: 'plan',
        header: 'Gói & Hạn VIP',
        cell: (row) => (
          <div>
            <div className="font-semibold text-ink">{row.plan_display_name || row.plan_code}</div>
            <div className="text-[11.5px] text-ink-muted">{fmtDateOnly(row.plan_expires_at)}</div>
          </div>
        ),
      },
      {
        id: 'accounts',
        header: 'Acc Shopee',
        align: 'right',
        cell: (row) => <span className="font-mono tabular-nums">{fmtInt(row.shopee_accounts_count)}</span>,
      },
      {
        id: 'usage',
        header: 'TikTok / Shopee / Ký',
        align: 'right',
        cell: (row) => (
          <div className="font-mono text-[12px] tabular-nums">
            <span>{fmtInt(row.tiktok_requests_used)}</span>
            <span className="text-ink-faint"> / </span>
            <span>{fmtInt(row.shopee_requests_used)}</span>
            <span className="text-ink-faint"> / </span>
            <span className="text-ink-muted">{fmtInt(row.shopee_signs_used)}</span>
          </div>
        ),
      },
      {
        id: 'status',
        header: 'Trạng thái',
        cell: (row) =>
          row.is_suspended ? (
            <StatusText tone="danger">Đang khóa</StatusText>
          ) : row.email_verified ? (
            <StatusText tone="success">Hoạt động</StatusText>
          ) : (
            <StatusText tone="warning">Chưa xác nhận</StatusText>
          ),
      },
      {
        id: 'actions',
        header: 'Thao tác',
        align: 'right',
        cell: (row) => (
          <Button
            type="button"
            size="sm"
            variant="secondary"
            data-testid={`admin-user-edit-${row.id}`}
            onClick={() => openEditUser(row)}
          >
            Quản lý gói / Khóa
          </Button>
        ),
      },
    ],
    []
  )

  const planColumns = useMemo<ColumnSpec<PlanResponse>[]>(
    () => [
      {
        id: 'plan',
        header: 'Gói cước',
        cell: (row) => (
          <div>
            <div className="font-semibold text-ink">{row.display_name}</div>
            <div className="font-mono text-[11.5px] text-ink-muted">{row.code}</div>
          </div>
        ),
      },
      {
        id: 'accounts',
        header: 'Acc Shopee',
        align: 'right',
        cell: (row) => <span className="font-mono tabular-nums">{fmtInt(row.max_shopee_accounts)}</span>,
      },
      {
        id: 'publish',
        header: 'Bài/ngày/acc',
        align: 'right',
        cell: (row) => <span className="font-mono tabular-nums">{fmtInt(row.daily_publish_per_account)}</span>,
      },
      {
        id: 'api',
        header: 'Lượt gọi/ngày',
        align: 'right',
        cell: (row) => <span className="font-mono tabular-nums">{fmtInt(row.daily_api_units_limit)}</span>,
      },
      {
        id: 'channels',
        header: 'Kênh TikTok',
        align: 'right',
        cell: (row) => <span className="font-mono tabular-nums">{fmtInt(row.max_tiktok_channels)}</span>,
      },
      {
        id: 'devices',
        header: 'PC',
        align: 'right',
        cell: (row) => <span className="font-mono tabular-nums">{fmtInt(row.max_desktop_devices)}</span>,
      },
      {
        id: 'price',
        header: 'Giá / tháng',
        align: 'right',
        cell: (row) => <span className="font-mono tabular-nums">{fmtVndFull(row.price_vnd_monthly)}</span>,
      },
      {
        id: 'actions',
        header: 'Thao tác',
        align: 'right',
        cell: (row) => (
          <Button
            type="button"
            size="sm"
            variant="secondary"
            data-testid={`admin-plan-edit-${row.code}`}
            onClick={() => openEditPlan(row)}
          >
            Chỉnh sửa
          </Button>
        ),
      },
    ],
    []
  )

  const uidColumns = useMemo<ColumnSpec<AdminShopeeUidRow>[]>(
    () => [
      {
        id: 'spc_u',
        header: 'UID Shopee (SPC_U)',
        cell: (row) => <span className="font-mono font-semibold text-ink">{row.spc_u}</span>,
      },
      {
        id: 'owner',
        header: 'Email sở hữu',
        cell: (row) => (
          <div className="min-w-0">
            <div className="truncate text-ink">{row.owner_email || 'Đã gỡ liên kết'}</div>
            {row.last_owner_email && !row.owner_email && (
              <div className="truncate text-[11.5px] text-ink-muted">Chủ cũ: {row.last_owner_email}</div>
            )}
          </div>
        ),
      },
      {
        id: 'profile',
        header: 'Device Profile 76B',
        cell: (row) => (
          <div>
            <div className="font-mono text-[12px] text-ink">{row.device_profile_name}</div>
            <div className="text-[11.5px] text-ink-muted">{row.hw_model}</div>
          </div>
        ),
      },
      {
        id: 'cooldown',
        header: 'Cooldown 24h',
        cell: (row) => (
          <span className="font-mono text-[12px] text-ink-secondary">
            {row.cooldown_until ? fmtShortDateTime(row.cooldown_until) : '—'}
          </span>
        ),
      },
      {
        id: 'actions',
        header: 'Thao tác',
        align: 'right',
        cell: (row) => (
          <Button
            type="button"
            size="sm"
            variant="danger"
            data-testid={`admin-uid-release-${row.spc_u}`}
            onClick={() => setReleasingUid(row)}
          >
            <Unlock className="h-3.5 w-3.5" />
            <span>Mở khóa</span>
          </Button>
        ),
      },
    ],
    []
  )

  if (!isAdmin) {
    return (
      <div
        data-testid="admin-access-denied"
        className="flex flex-col items-center justify-center gap-3 rounded-xl border border-amber-200 bg-amber-50/70 px-6 py-12 text-center"
      >
        <ShieldAlert className="h-8 w-8 text-amber-700" />
        <h1 className="text-[16px] font-semibold text-amber-950">Không đủ quyền truy cập trang Quản trị</h1>
        <p className="max-w-md text-[13px] text-amber-800">
          Khu vực này chỉ dành cho tài khoản quản trị viên hệ thống (role = admin).
        </p>
      </div>
    )
  }

  const tabs: { id: AdminTab; label: string; icon: typeof Users }[] = [
    { id: 'users', label: 'Người dùng', icon: Users },
    { id: 'usage', label: 'Thống kê lượt dùng', icon: BarChart3 },
    { id: 'plans', label: 'Quản lý Gói cước', icon: CreditCard },
    { id: 'uids', label: 'UID Shopee', icon: Fingerprint },
  ]

  return (
    <div className="flex flex-col gap-4" data-testid="admin-page">
      <PageHeader
        title="Quản trị"
        subtitle="Quản lý người dùng, gói VIP, thống kê lượt gọi TikTok/Shopee và khóa duy nhất UID Shopee."
      />

      {/* 4 Admin Tabs */}
      <div className="flex flex-wrap items-center gap-1.5 border-b border-line pb-2">
        {tabs.map((tab) => {
          const Icon = tab.icon
          const active = activeTab === tab.id
          return (
            <button
              key={tab.id}
              type="button"
              data-testid={`admin-tab-${tab.id}`}
              onClick={() => setActiveTab(tab.id)}
              className={cn(
                'inline-flex items-center gap-2 rounded-lg px-3.5 py-2 text-[13px] font-medium transition-colors',
                active
                  ? 'bg-brand-soft font-semibold text-brand'
                  : 'text-ink-secondary hover:bg-surface-subtle hover:text-ink'
              )}
            >
              <Icon className="h-4 w-4" />
              <span>{tab.label}</span>
            </button>
          )
        })}
      </div>

      {/* Tab 1: Users */}
      {activeTab === 'users' && (
        <SectionPanel
          title="Danh sách người dùng"
          subtitle={`Tổng ${fmtInt(usersQuery.data?.total ?? 0)} tài khoản trong hệ thống`}
          toolbar={
            <div className="relative w-full max-w-sm">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-faint" />
              <Input
                type="text"
                data-testid="admin-users-search"
                placeholder="Tìm theo email hoặc tên..."
                className="pl-9"
                value={userSearch}
                onChange={(e) => setUserSearch(e.target.value)}
              />
            </div>
          }
        >
          <DataTable
            columns={userColumns}
            data={usersQuery.data?.items ?? []}
            getRowId={(r) => r.id}
            loading={usersQuery.isPending}
            emptyTitle="Chưa có người dùng phù hợp"
          />
        </SectionPanel>
      )}

      {/* Tab 2: Usage */}
      {activeTab === 'usage' && (
        <div className="flex flex-col gap-4" data-testid="admin-usage-panel">
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <div className="rounded-xl border border-line bg-surface p-4">
              <div className="text-[12px] text-ink-muted">Tổng lượt TikTok</div>
              <div className="mt-1 font-mono text-[20px] font-bold text-ink tabular-nums">
                {fmtInt(usageQuery.data?.total_tiktok_requests ?? 0)}
              </div>
            </div>
            <div className="rounded-xl border border-line bg-surface p-4">
              <div className="text-[12px] text-ink-muted">Tổng lượt Shopee</div>
              <div className="mt-1 font-mono text-[20px] font-bold text-brand tabular-nums">
                {fmtInt(usageQuery.data?.total_shopee_requests ?? 0)}
              </div>
            </div>
            <div className="rounded-xl border border-line bg-surface p-4">
              <div className="text-[12px] text-ink-muted">Tổng lần ký Qiling</div>
              <div className="mt-1 font-mono text-[20px] font-bold text-ink tabular-nums">
                {fmtInt(usageQuery.data?.total_shopee_signs ?? 0)}
              </div>
            </div>
            <div className="rounded-xl border border-line bg-surface p-4">
              <div className="text-[12px] text-ink-muted">Tổng bài đã đăng</div>
              <div className="mt-1 font-mono text-[20px] font-bold text-emerald-700 tabular-nums">
                {fmtInt(usageQuery.data?.total_publish_used ?? 0)}
              </div>
            </div>
          </div>

          <SectionPanel
            title="Chi tiết tiêu thụ theo ngày & người dùng"
            toolbar={
              <div className="flex flex-wrap items-center gap-2">
                <Input
                  type="date"
                  aria-label="Từ ngày"
                  data-testid="admin-usage-date-from"
                  className="w-40"
                  value={dateFrom}
                  onChange={(e) => setDateFrom(e.target.value)}
                />
                <Input
                  type="date"
                  aria-label="Đến ngày"
                  data-testid="admin-usage-date-to"
                  className="w-40"
                  value={dateTo}
                  onChange={(e) => setDateTo(e.target.value)}
                />
              </div>
            }
          >
            <div className="overflow-x-auto">
              <table className="w-full text-left text-[13px]">
                <thead className="border-b border-line bg-surface-subtle/60 text-[12px] text-ink-muted">
                  <tr>
                    <th className="px-4 py-2.5 font-semibold">Ngày</th>
                    <th className="px-4 py-2.5 font-semibold">Người dùng</th>
                    <th className="px-4 py-2.5 text-right font-semibold">TikTok</th>
                    <th className="px-4 py-2.5 text-right font-semibold">Shopee</th>
                    <th className="px-4 py-2.5 text-right font-semibold">Ký Qiling</th>
                    <th className="px-4 py-2.5 text-right font-semibold">Đăng bài</th>
                    <th className="px-4 py-2.5 font-semibold">Top hành động</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line-subtle">
                  {(usageQuery.data?.items ?? []).map((row) => (
                    <tr key={`${row.usage_date}_${row.user_id}`}>
                      <td className="px-4 py-2.5 font-mono text-[12px]">{row.usage_date}</td>
                      <td className="px-4 py-2.5">
                        <div className="font-medium text-ink">{row.email}</div>
                        <div className="text-[11.5px] text-ink-muted">{row.plan_code}</div>
                      </td>
                      <td className="px-4 py-2.5 text-right font-mono tabular-nums">
                        {fmtInt(row.tiktok_requests_used)}
                      </td>
                      <td className="px-4 py-2.5 text-right font-mono tabular-nums">
                        {fmtInt(row.shopee_requests_used)}
                      </td>
                      <td className="px-4 py-2.5 text-right font-mono tabular-nums">
                        {fmtInt(row.shopee_signs_used)}
                      </td>
                      <td className="px-4 py-2.5 text-right font-mono tabular-nums">
                        {fmtInt(row.publish_total_used)}
                      </td>
                      <td className="px-4 py-2.5 text-[12px] text-ink-secondary">
                        {row.top_actions.length > 0
                          ? row.top_actions
                              .slice(0, 3)
                              .map((a) => `${a.provider}:${a.action} (${a.units})`)
                              .join(', ')
                          : '—'}
                      </td>
                    </tr>
                  ))}
                  {!usageQuery.isPending && (usageQuery.data?.items ?? []).length === 0 && (
                    <tr>
                      <td colSpan={7} className="px-4 py-8 text-center text-[13px] text-ink-muted">
                        <Activity className="mx-auto mb-2 h-5 w-5 text-ink-faint" />
                        Chưa có dữ liệu tiêu thụ trong khoảng thời gian đã chọn.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </SectionPanel>
        </div>
      )}

      {/* Tab 3: Plans */}
      {activeTab === 'plans' && (
        <SectionPanel
          title="Cấu hình 4 gói dịch vụ"
          subtitle="Điều chỉnh linh hoạt giới hạn tài khoản, lượt đăng/ngày/acc và lượt gọi TikTok + Shopee."
        >
          <DataTable
            columns={planColumns}
            data={plansQuery.data?.items ?? []}
            getRowId={(r) => r.code}
            loading={plansQuery.isPending}
            emptyTitle="Chưa có dữ liệu gói cước"
          />
        </SectionPanel>
      )}

      {/* Tab 4: Shopee UIDs */}
      {activeTab === 'uids' && (
        <SectionPanel
          title="Sổ khóa duy nhất UID Shopee (SPC_U)"
          subtitle={`Tổng ${fmtInt(uidsQuery.data?.total ?? 0)} UID đã đăng ký thiết bị 3-Layer 76B`}
          toolbar={
            <div className="relative w-full max-w-sm">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-faint" />
              <Input
                type="text"
                data-testid="admin-uids-search"
                placeholder="Tra cứu theo SPC_U hoặc email..."
                className="pl-9"
                value={uidSearch}
                onChange={(e) => setUidSearch(e.target.value)}
              />
            </div>
          }
        >
          <DataTable
            columns={uidColumns}
            data={uidsQuery.data?.items ?? []}
            getRowId={(r) => r.spc_u}
            loading={uidsQuery.isPending}
            emptyTitle="Chưa có UID Shopee nào được liên kết"
          />
        </SectionPanel>
      )}

      {/* Edit User Plan & Suspend Modal */}
      <Dialog
        open={Boolean(editingUser)}
        onOpenChange={(open) => {
          if (!open) setEditingUser(null)
        }}
        title={`Cập nhật gói & trạng thái: ${editingUser?.email || ''}`}
        description="Khi bật khóa tài khoản, mọi phiên đăng nhập và kết nối WebSocket của người dùng sẽ bị thu hồi ngay lập tức."
        size="sm"
      >
        <form onSubmit={handleSaveUserPlan} className="flex flex-col gap-3.5" data-testid="admin-user-modal">
          <FormField label="Gói dịch vụ">
            <Select
              data-testid="admin-user-plan-select"
              value={editPlanCode}
              onChange={(e) => setEditPlanCode(e.target.value)}
            >
              <option value="free">Dùng thử (free)</option>
              <option value="vip1">VIP 1 (vip1)</option>
              <option value="vip2">VIP 2 (vip2)</option>
              <option value="vip3">VIP 3 (vip3)</option>
            </Select>
          </FormField>

          <FormField label="Hạn sử dụng VIP (plan_expires_at)">
            <Input
              type="datetime-local"
              data-testid="admin-user-expiry-input"
              disabled={editClearExpiry}
              value={editExpiresAt}
              onChange={(e) => setEditExpiresAt(e.target.value)}
            />
          </FormField>

          <label className="flex items-center gap-2 text-[12.5px] text-ink-secondary">
            <input
              type="checkbox"
              data-testid="admin-user-clear-expiry"
              checked={editClearExpiry}
              onChange={(e) => setEditClearExpiry(e.target.checked)}
              className="h-4 w-4 accent-brand"
            />
            <span>Xóa hạn VIP (không giới hạn thời gian)</span>
          </label>

          <div className="flex items-center justify-between rounded-lg border border-line px-3 py-2.5">
            <div>
              <div className="text-[13px] font-medium text-ink">Tạm khóa tài khoản (is_suspended)</div>
              <div className="text-[11.5px] text-ink-muted">Thu hồi ngay session và ngắt kết nối WS</div>
            </div>
            <Switch
              checked={editSuspended}
              onChange={setEditSuspended}
              label="Tạm khóa tài khoản"
            />
          </div>

          <div className="mt-2 flex justify-end gap-2">
            <Button type="button" variant="secondary" onClick={() => setEditingUser(null)}>
              Hủy
            </Button>
            <Button
              type="submit"
              variant="primary"
              loading={updateUserPlanMutation.isPending}
              data-testid="admin-user-save"
            >
              Lưu thay đổi
            </Button>
          </div>
        </form>
      </Dialog>

      {/* Edit Plan Limits Modal */}
      <Dialog
        open={Boolean(editingPlan)}
        onOpenChange={(open) => {
          if (!open) setEditingPlan(null)
        }}
        title={`Chỉnh sửa gói ${editingPlan?.code || ''}`}
        size="md"
      >
        <form onSubmit={handleSavePlan} className="flex flex-col gap-3.5" data-testid="admin-plan-modal">
          <FormField label="Tên hiển thị" required>
            <Input
              type="text"
              required
              data-testid="admin-plan-display-name"
              value={planDisplayName}
              onChange={(e) => setPlanDisplayName(e.target.value)}
            />
          </FormField>

          <div className="grid grid-cols-2 gap-3">
            <FormField label="Tối đa acc Shopee">
              <Input
                type="number"
                min={1}
                data-testid="admin-plan-max-accounts"
                value={planMaxAccounts}
                onChange={(e) => setPlanMaxAccounts(Number(e.target.value))}
              />
            </FormField>
            <FormField label="Bài đăng / ngày / acc">
              <Input
                type="number"
                min={1}
                data-testid="admin-plan-daily-publish"
                value={planDailyPublish}
                onChange={(e) => setPlanDailyPublish(Number(e.target.value))}
              />
            </FormField>
            <FormField label="Giới hạn lượt gọi / ngày">
              <Input
                type="number"
                min={1}
                data-testid="admin-plan-daily-api"
                value={planDailyApi}
                onChange={(e) => setPlanDailyApi(Number(e.target.value))}
              />
            </FormField>
            <FormField label="Tối đa kênh TikTok">
              <Input
                type="number"
                min={1}
                data-testid="admin-plan-max-channels"
                value={planMaxChannels}
                onChange={(e) => setPlanMaxChannels(Number(e.target.value))}
              />
            </FormField>
            <FormField label="Tối đa máy tính PC">
              <Input
                type="number"
                min={1}
                data-testid="admin-plan-max-devices"
                value={planMaxDevices}
                onChange={(e) => setPlanMaxDevices(Number(e.target.value))}
              />
            </FormField>
            <FormField label="Giá tháng (VND)">
              <Input
                type="number"
                min={0}
                data-testid="admin-plan-price"
                value={planPriceVnd}
                onChange={(e) => setPlanPriceVnd(Number(e.target.value))}
              />
            </FormField>
          </div>

          <div className="flex items-center justify-between rounded-lg border border-line px-3 py-2">
            <span className="text-[13px] font-medium text-ink">Kích hoạt gói</span>
            <Switch checked={planIsActive} onChange={setPlanIsActive} label="Kích hoạt gói" />
          </div>

          <div className="mt-2 flex justify-end gap-2">
            <Button type="button" variant="secondary" onClick={() => setEditingPlan(null)}>
              Hủy
            </Button>
            <Button
              type="submit"
              variant="primary"
              loading={updatePlanMutation.isPending}
              data-testid="admin-plan-save"
            >
              Lưu gói cước
            </Button>
          </div>
        </form>
      </Dialog>

      {/* Confirm Release UID Dialog */}
      <ConfirmDialog
        open={Boolean(releasingUid)}
        onOpenChange={(open) => {
          if (!open) setReleasingUid(null)
        }}
        title={`Mở khóa UID Shopee ${releasingUid?.spc_u || ''}?`}
        description="Hệ thống sẽ gỡ liên kết chủ cũ, hủy lịch đăng đang chờ của tài khoản này và giữ nguyên Device Profile 76B để tái sử dụng."
        confirmLabel="Xác nhận mở khóa"
        danger
        loading={releaseUidMutation.isPending}
        onConfirm={() => void handleConfirmReleaseUid()}
      />
    </div>
  )
}
