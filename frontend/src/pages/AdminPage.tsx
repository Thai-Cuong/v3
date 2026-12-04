import React, { useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  Eye,
  Film,
  Laptop,
  Plus,
  RotateCcw,
  Search,
  Share2,
  ShieldAlert,
  Store,
  Trash2,
  Unlock,
} from 'lucide-react'
import { ApiError } from '@/api/client'
import {
  useAdminPlansQuery,
  useAdminShopeeAccountsQuery,
  useAdminShopeeUidsQuery,
  useAdminUsageQuery,
  useAdminUsersQuery,
  useAdminUserWorkspaceQuery,
  useCreatePlanMutation,
  useDeletePlanMutation,
  useReleaseShopeeUidMutation,
  useUpdatePlanMutation,
  useUpdateUserPlanMutation,
  type AdminCustomLimitsPayload,
  type AdminGlobalShopeeAccountRow,
  type AdminShopeeUidRow,
  type AdminUsageSummaryRow,
  type AdminUserOverviewRow,
  type AdminUserShopeeAccountDetail,
  type PlanResponse,
} from '@/api/queries/admin'
import { useAuth } from '@/shared/authContext'
import { readLocationQuery } from '@/shared/router'
import {
  cn,
  fmtCompact,
  fmtDateOnly,
  fmtInt,
  fmtRelativeTime,
  fmtShortDateTime,
  fmtVnd,
  fmtVndFull,
  toDatetimeLocalValue,
} from '@/shared/format'
import {
  Button,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  FormField,
  Input,
  MediaThumb,
  PageHeader,
  Pagination,
  SectionPanel,
  SegmentedControl,
  Select,
  SideSheet,
  StatusText,
  Switch,
  type ColumnSpec,
} from '@/components/ui'

type AdminTab = 'users' | 'shopee-accounts' | 'usage' | 'plans' | 'uids'
type WorkspaceSubTab = 'shopee' | 'tiktok' | 'devices'
type PlanDurationMode = '30d' | 'permanent' | 'custom'
type UserDurationMode = 'keep' | '30d' | 'permanent' | 'custom' | 'plan_default'

function formatComplianceStatus(raw?: string | null): string {
  switch (String(raw || '').toUpperCase()) {
    case 'APPROVED':
    case 'VERIFIED':
    case 'PASSED':
      return 'Đã duyệt'
    case 'PENDING':
    case 'IN_REVIEW':
    case 'REVIEWING':
    case 'SUBMITTED':
      return 'Chờ duyệt'
    case 'REJECTED':
    case 'FAILED':
      return 'Từ chối'
    case 'UNSUBMITTED':
    case 'NOT_SUBMITTED':
    case 'NONE':
      return 'Chưa nộp'
    default:
      return 'Chưa kiểm tra'
  }
}

function formatUserExpirySummary(iso: string | null | undefined): string {
  if (!iso) return 'Vĩnh viễn'
  const expMs = new Date(iso).getTime()
  if (Number.isNaN(expMs)) return 'Vĩnh viễn'
  const diffMs = expMs - Date.now()
  if (diffMs <= 0) return `Đã hết hạn (${fmtDateOnly(iso)})`
  const days = Math.max(1, Math.ceil(diffMs / 86_400_000))
  return `Còn ${fmtInt(days)} ngày (${fmtDateOnly(iso)})`
}

const ACTION_LABELS: Record<string, string> = {
  'tiktok:tiktok.embed.channel_info': 'Quét thông tin kênh',
  'tiktok:tiktok.video.page_detail': 'Đọc chi tiết video',
  'tiktok:tiktok.creator.item_list': 'Quét danh sách video',
  'tiktok:tiktok.video.resolve_play_url': 'Lấy link tải MP4',
  'tiktok:crawl_channel': 'Quét kênh TikTok',
  'shopee:account_sync': 'Đồng bộ tài khoản',
  'shopee:performance_report': 'Đồng bộ hoa hồng',
  'shopee:product_search': 'Tìm sản phẩm Shopee',
  'shopee:image_search': 'Tìm kiếm bằng ảnh',
  'shopee:publish_video': 'Đăng video Shopee',
}

function formatUsageAction(provider: string, action: string, units: number): string {
  const key = `${provider}:${action}`
  const cleanLabel =
    ACTION_LABELS[key] ||
    action
      .replace(/^(tiktok|shopee)\./, '')
      .replace(/[._]/g, ' ')
      .trim()
  return `${cleanLabel} (${fmtInt(units)})`
}

type CustomLimitDraft = {
  max_shopee_accounts: string
  daily_publish_per_account: string
  daily_api_units_limit: string
  max_tiktok_channels: string
  max_desktop_devices: string
  max_new_channels_per_day: string
  tiktok_crawls_per_hour: string
}

const EMPTY_CUSTOM_LIMITS: CustomLimitDraft = {
  max_shopee_accounts: '',
  daily_publish_per_account: '',
  daily_api_units_limit: '',
  max_tiktok_channels: '',
  max_desktop_devices: '',
  max_new_channels_per_day: '',
  tiktok_crawls_per_hour: '',
}

function toCustomLimitDraft(raw?: Record<string, number> | null): CustomLimitDraft {
  const src = raw || {}
  const str = (k: keyof CustomLimitDraft) =>
    typeof src[k] === 'number' && src[k] > 0 ? String(src[k]) : ''
  return {
    max_shopee_accounts: str('max_shopee_accounts'),
    daily_publish_per_account: str('daily_publish_per_account'),
    daily_api_units_limit: str('daily_api_units_limit'),
    max_tiktok_channels: str('max_tiktok_channels'),
    max_desktop_devices: str('max_desktop_devices'),
    max_new_channels_per_day: str('max_new_channels_per_day'),
    tiktok_crawls_per_hour: str('tiktok_crawls_per_hour'),
  }
}

export default function AdminPage() {
  const { user, pushToast } = useAuth()
  const isAdmin = user?.role === 'admin'

  const [activeTab, setActiveTab] = useState<AdminTab>(() => {
    if (typeof window === 'undefined') return 'users'
    const qTab = readLocationQuery(window.location.search, window.location.hash).tab
    if (
      qTab === 'plans' ||
      qTab === 'users' ||
      qTab === 'shopee-accounts' ||
      qTab === 'usage' ||
      qTab === 'uids'
    ) {
      return qTab
    }
    return 'users'
  })

  useEffect(() => {
    if (typeof window === 'undefined') return
    const syncTabFromUrl = () => {
      const qTab = readLocationQuery(window.location.search, window.location.hash).tab
      if (
        qTab === 'plans' ||
        qTab === 'users' ||
        qTab === 'shopee-accounts' ||
        qTab === 'usage' ||
        qTab === 'uids'
      ) {
        setActiveTab(qTab)
      }
    }
    syncTabFromUrl()
    window.addEventListener('popstate', syncTabFromUrl)
    return () => window.removeEventListener('popstate', syncTabFromUrl)
  }, [])

  // Tab 1: Users + Drawer Chi tiết Khách hàng
  const ADMIN_PAGE_SIZE = 50
  const [userSearch, setUserSearch] = useState('')
  const [userPage, setUserPage] = useState(1)
  const [editingUser, setEditingUser] = useState<AdminUserOverviewRow | null>(null)
  const [editPlanCode, setEditPlanCode] = useState('free')
  const [editExpiresAt, setEditExpiresAt] = useState('')
  const [editClearExpiry, setEditClearExpiry] = useState(false)
  const [userDurationMode, setUserDurationMode] = useState<UserDurationMode>('keep')
  const [userCustomDays, setUserCustomDays] = useState(30)
  const [editSuspended, setEditSuspended] = useState(false)
  const [customLimitsOpen, setCustomLimitsOpen] = useState(false)
  const [customDraft, setCustomDraft] = useState<CustomLimitDraft>(EMPTY_CUSTOM_LIMITS)
  const [clearCustomLimits, setClearCustomLimits] = useState(false)

  const [workspaceUserId, setWorkspaceUserId] = useState<string | null>(null)
  const [workspaceSubTab, setWorkspaceSubTab] = useState<WorkspaceSubTab>('shopee')
  const [expandedAccountId, setExpandedAccountId] = useState<string | null>(null)

  // Tab 2: Global Shopee Accounts
  const [shopeeAccSearch, setShopeeAccSearch] = useState('')
  const [shopeeAccPage, setShopeeAccPage] = useState(1)

  // Tab 3: Usage
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')

  // Tab 4: Plans (Create + Edit + Delete + Duration + Fair-Use)
  const [planModalMode, setPlanModalMode] = useState<'create' | 'edit' | null>(null)
  const [editingPlan, setEditingPlan] = useState<PlanResponse | null>(null)
  const [deletingPlan, setDeletingPlan] = useState<PlanResponse | null>(null)
  const [planCode, setPlanCode] = useState('')
  const [planDisplayName, setPlanDisplayName] = useState('')
  const [planMaxAccounts, setPlanMaxAccounts] = useState(1)
  const [planDailyPublish, setPlanDailyPublish] = useState(2)
  const [planDailyApi, setPlanDailyApi] = useState(30)
  const [planMaxChannels, setPlanMaxChannels] = useState(3)
  const [planMaxDevices, setPlanMaxDevices] = useState(1)
  const [planPriceVnd, setPlanPriceVnd] = useState(0)
  const [planIsActive, setPlanIsActive] = useState(true)
  const [planDurationMode, setPlanDurationMode] = useState<PlanDurationMode>('30d')
  const [planDurationDays, setPlanDurationDays] = useState(30)
  const [planMaxNewChannelsDay, setPlanMaxNewChannelsDay] = useState(3)
  const [planCrawlCooldownSec, setPlanCrawlCooldownSec] = useState(180)
  const [planCrawlsPerHour, setPlanCrawlsPerHour] = useState(10)

  // Tab 5: UIDs
  const [uidSearch, setUidSearch] = useState('')
  const [uidPage, setUidPage] = useState(1)
  const [releasingUid, setReleasingUid] = useState<AdminShopeeUidRow | null>(null)

  const usersQuery = useAdminUsersQuery(
    { search: userSearch.trim() || undefined, limit: ADMIN_PAGE_SIZE, offset: (userPage - 1) * ADMIN_PAGE_SIZE },
    isAdmin && activeTab === 'users'
  )
  const shopeeAccountsQuery = useAdminShopeeAccountsQuery(
    { search: shopeeAccSearch.trim() || undefined, limit: ADMIN_PAGE_SIZE, offset: (shopeeAccPage - 1) * ADMIN_PAGE_SIZE },
    isAdmin && activeTab === 'shopee-accounts'
  )
  const workspaceQuery = useAdminUserWorkspaceQuery(workspaceUserId, isAdmin)
  const usageQuery = useAdminUsageQuery(
    { date_from: dateFrom || undefined, date_to: dateTo || undefined },
    isAdmin && activeTab === 'usage'
  )
  const plansQuery = useAdminPlansQuery(
    isAdmin && (activeTab === 'plans' || activeTab === 'users' || Boolean(editingUser) || Boolean(workspaceUserId))
  )
  const uidsQuery = useAdminShopeeUidsQuery(
    { search: uidSearch.trim() || undefined, limit: ADMIN_PAGE_SIZE, offset: (uidPage - 1) * ADMIN_PAGE_SIZE },
    isAdmin && activeTab === 'uids'
  )

  const updateUserPlanMutation = useUpdateUserPlanMutation()
  const createPlanMutation = useCreatePlanMutation()
  const updatePlanMutation = useUpdatePlanMutation()
  const deletePlanMutation = useDeletePlanMutation()
  const releaseUidMutation = useReleaseShopeeUidMutation()

  const dynamicPlans = plansQuery.data?.items ?? []
  const selectedPlanSpec = useMemo(
    () => dynamicPlans.find((p) => p.code === editPlanCode) ?? null,
    [dynamicPlans, editPlanCode]
  )

  const openEditUser = (row: AdminUserOverviewRow) => {
    setEditingUser(row)
    setEditPlanCode(row.plan_code || 'free')
    setEditExpiresAt(row.plan_expires_at ? toDatetimeLocalValue(row.plan_expires_at) : '')
    setEditClearExpiry(false)
    setUserDurationMode('keep')
    setUserCustomDays(30)
    setEditSuspended(Boolean(row.is_suspended))
    const existingCustom = row.custom_limits ?? {}
    setCustomDraft(toCustomLimitDraft(existingCustom))
    setCustomLimitsOpen(Object.keys(existingCustom).length > 0)
    setClearCustomLimits(false)
  }

  const handleResetCustomLimits = () => {
    setCustomDraft(EMPTY_CUSTOM_LIMITS)
    setClearCustomLimits(true)
  }

  const updateCustomField = (field: keyof CustomLimitDraft, val: string) => {
    setClearCustomLimits(false)
    setCustomDraft((prev) => ({ ...prev, [field]: val }))
  }

  const handleSaveUserPlan = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!editingUser) return
    try {
      const isPermanent = editClearExpiry || userDurationMode === 'permanent'
      const isoExpiry =
        !isPermanent && userDurationMode === 'keep' && editExpiresAt
          ? new Date(editExpiresAt).toISOString()
          : null

      let durationDaysToSend: number | undefined
      if (!isPermanent && userDurationMode === '30d') {
        durationDaysToSend = 30
      } else if (!isPermanent && userDurationMode === 'custom') {
        const parsedDays = Number(userCustomDays)
        if (!Number.isInteger(parsedDays) || parsedDays <= 0 || parsedDays > 3650) {
          pushToast('error', 'Số ngày sử dụng phải từ 1 đến 3.650 ngày.')
          return
        }
        durationDaysToSend = parsedDays
      }

      const customPayload: AdminCustomLimitsPayload = {}
      let hasAnyCustomVal = false
      const keys: (keyof CustomLimitDraft)[] = [
        'max_shopee_accounts',
        'daily_publish_per_account',
        'daily_api_units_limit',
        'max_tiktok_channels',
        'max_desktop_devices',
        'max_new_channels_per_day',
        'tiktok_crawls_per_hour',
      ]
      for (const k of keys) {
        const raw = customDraft[k].trim()
        if (raw) {
          const parsed = Number(raw)
          if (!Number.isInteger(parsed) || parsed <= 0) {
            pushToast('error', 'Các hạn mức tùy chỉnh phải là số nguyên dương lớn hơn 0.')
            return
          }
          customPayload[k] = parsed
          hasAnyCustomVal = true
        } else {
          customPayload[k] = null
        }
      }

      const hadExistingCustom = Object.keys(editingUser.custom_limits ?? {}).length > 0
      const shouldClear = clearCustomLimits || (!hasAnyCustomVal && hadExistingCustom)

      await updateUserPlanMutation.mutateAsync({
        userId: editingUser.id,
        body: {
          plan_code: editPlanCode,
          plan_expires_at: isoExpiry,
          clear_plan_expiry: isPermanent,
          is_suspended: editSuspended,
          clear_custom_limits: shouldClear,
          ...(durationDaysToSend !== undefined ? { duration_days: durationDaysToSend } : {}),
          ...(!isPermanent && userDurationMode === 'plan_default'
            ? { apply_plan_default_duration: true }
            : {}),
          ...(hasAnyCustomVal && !shouldClear ? { custom_limits: customPayload } : {}),
        },
      })
      pushToast('success', `Đã cập nhật tài khoản ${editingUser.email}`)
      setEditingUser(null)
    } catch (err) {
      pushToast('error', err instanceof ApiError ? err.message : 'Không thể cập nhật người dùng')
    }
  }

  const openCreatePlan = () => {
    setEditingPlan(null)
    setPlanModalMode('create')
    setPlanCode('')
    setPlanDisplayName('')
    setPlanMaxAccounts(5)
    setPlanDailyPublish(20)
    setPlanDailyApi(1500)
    setPlanMaxChannels(30)
    setPlanMaxDevices(3)
    setPlanPriceVnd(0)
    setPlanIsActive(true)
    setPlanDurationMode('30d')
    setPlanDurationDays(30)
    setPlanMaxNewChannelsDay(20)
    setPlanCrawlCooldownSec(120)
    setPlanCrawlsPerHour(40)
  }

  const openEditPlan = (plan: PlanResponse) => {
    setEditingPlan(plan)
    setPlanModalMode('edit')
    setPlanCode(plan.code)
    setPlanDisplayName(plan.display_name)
    setPlanMaxAccounts(plan.max_shopee_accounts)
    setPlanDailyPublish(plan.daily_publish_per_account)
    setPlanDailyApi(plan.daily_api_units_limit)
    setPlanMaxChannels(plan.max_tiktok_channels)
    setPlanMaxDevices(plan.max_desktop_devices)
    setPlanPriceVnd(plan.price_vnd_monthly)
    setPlanIsActive(plan.is_active)
    if (!plan.duration_days || plan.duration_days <= 0) {
      setPlanDurationMode('permanent')
      setPlanDurationDays(30)
    } else if (plan.duration_days === 30) {
      setPlanDurationMode('30d')
      setPlanDurationDays(30)
    } else {
      setPlanDurationMode('custom')
      setPlanDurationDays(plan.duration_days)
    }
    setPlanMaxNewChannelsDay(plan.max_new_channels_per_day ?? 3)
    setPlanCrawlCooldownSec(plan.tiktok_crawl_cooldown_sec ?? 180)
    setPlanCrawlsPerHour(plan.tiktok_crawls_per_hour ?? 10)
  }

  const closePlanModal = () => {
    setPlanModalMode(null)
    setEditingPlan(null)
  }

  const handleSavePlan = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!planModalMode) return

    let resolvedDuration: number | null = null
    if (planDurationMode === '30d') {
      resolvedDuration = 30
    } else if (planDurationMode === 'custom') {
      const parsed = Number(planDurationDays)
      if (!Number.isInteger(parsed) || parsed <= 0 || parsed > 3650) {
        pushToast('error', 'Thời hạn gói tùy chỉnh phải từ 1 đến 3.650 ngày.')
        return
      }
      resolvedDuration = parsed
    }

    try {
      if (planModalMode === 'create') {
        const cleanCode = planCode.trim().toLowerCase()
        if (!/^[a-z0-9][a-z0-9_-]{1,31}$/.test(cleanCode)) {
          pushToast('error', 'Mã gói phải từ 2–32 ký tự chữ thường, số, gạch ngang (-) hoặc gạch dưới (_).')
          return
        }
        await createPlanMutation.mutateAsync({
          code: cleanCode,
          display_name: planDisplayName.trim(),
          max_shopee_accounts: Number(planMaxAccounts),
          daily_publish_per_account: Number(planDailyPublish),
          daily_api_units_limit: Number(planDailyApi),
          max_tiktok_channels: Number(planMaxChannels),
          max_desktop_devices: Number(planMaxDevices),
          price_vnd_monthly: Number(planPriceVnd),
          is_active: planIsActive,
          duration_days: resolvedDuration,
          max_new_channels_per_day: Number(planMaxNewChannelsDay),
          tiktok_crawl_cooldown_sec: Number(planCrawlCooldownSec),
          tiktok_crawls_per_hour: Number(planCrawlsPerHour),
        })
        pushToast('success', `Đã tạo gói dịch vụ mới ${planDisplayName.trim()}`)
      } else if (editingPlan) {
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
            duration_days: resolvedDuration ?? 0,
            clear_duration: resolvedDuration === null,
            max_new_channels_per_day: Number(planMaxNewChannelsDay),
            tiktok_crawl_cooldown_sec: Number(planCrawlCooldownSec),
            tiktok_crawls_per_hour: Number(planCrawlsPerHour),
          },
        })
        pushToast('success', `Đã cập nhật gói dịch vụ ${planDisplayName.trim()}`)
      }
      closePlanModal()
    } catch (err) {
      pushToast('error', err instanceof ApiError ? err.message : 'Không thể lưu gói dịch vụ')
    }
  }

  const handleConfirmDeletePlan = async () => {
    if (!deletingPlan) return
    try {
      const res = await deletePlanMutation.mutateAsync(deletingPlan.code)
      pushToast('success', res.message || `Đã xóa gói ${deletingPlan.display_name}`)
      setDeletingPlan(null)
    } catch (err) {
      pushToast('error', err instanceof ApiError ? err.message : 'Không thể xóa gói dịch vụ')
    }
  }

  const handleConfirmReleaseUid = async () => {
    if (!releasingUid) return
    try {
      const res = await releaseUidMutation.mutateAsync(releasingUid.spc_u)
      pushToast('success', res.message || `Đã mở khóa mã Shopee ${releasingUid.spc_u}`)
      setReleasingUid(null)
    } catch (err) {
      pushToast('error', err instanceof ApiError ? err.message : 'Không thể mở khóa mã Shopee')
    }
  }

  const openUserWorkspace = (userId: string) => {
    setWorkspaceUserId(userId)
    setWorkspaceSubTab('shopee')
    setExpandedAccountId(null)
  }

  const userColumns = useMemo<ColumnSpec<AdminUserOverviewRow>[]>(
    () => [
      {
        id: 'user',
        header: 'Người dùng',
        width: '28%',
        sortValue: (row) => row.email,
        cell: (row) => (
          <div className="min-w-0">
            <div className="truncate font-semibold text-ink">{row.name || row.email}</div>
            <div className="truncate text-[12px] text-ink-muted">{row.email}</div>
          </div>
        ),
      },
      {
        id: 'plan',
        header: 'Gói dịch vụ',
        width: '19%',
        sortValue: (row) => row.plan_display_name || row.plan_code,
        cell: (row) => {
          const customCount = Object.keys(row.custom_limits ?? {}).length
          return (
            <div>
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="font-semibold text-ink">{row.plan_display_name || row.plan_code}</span>
                {customCount > 0 && (
                  <span
                    data-testid={`admin-user-custom-badge-${row.id}`}
                    title={`Đang tùy chỉnh ${customCount} giới hạn riêng`}
                    className="inline-flex items-center rounded border border-brand-border bg-brand-soft px-1.5 py-0.5 text-[10.5px] font-medium text-brand"
                  >
                    Giới hạn riêng
                  </span>
                )}
              </div>
              <div className="text-[11.5px] text-ink-muted">{formatUserExpirySummary(row.plan_expires_at)}</div>
            </div>
          )
        },
      },
      {
        id: 'accounts',
        header: 'Tài khoản Shopee',
        align: 'right',
        width: '12%',
        sortValue: (row) => row.shopee_accounts_count,
        cell: (row) => <span className="font-mono font-semibold text-ink tabular-nums">{fmtInt(row.shopee_accounts_count)}</span>,
      },
      {
        id: 'usage',
        header: 'TikTok / Shopee hôm nay',
        align: 'right',
        width: '16%',
        sortValue: (row) => row.tiktok_requests_used + row.shopee_requests_used,
        cell: (row) => (
          <div className="font-mono text-[12.5px] tabular-nums">
            <span className="font-semibold text-ink">{fmtInt(row.tiktok_requests_used)}</span>
            <span className="text-ink-faint"> / </span>
            <span className="font-semibold text-brand">{fmtInt(row.shopee_requests_used)}</span>
          </div>
        ),
      },
      {
        id: 'status',
        header: 'Trạng thái',
        width: '15%',
        cell: (row) => {
          const flags = row.abuse_flags ?? []
          const isSevere = flags.length >= 2 || flags.some((f) => f.toLowerCase().includes('replay'))
          return (
            <div className="flex flex-col items-start gap-1">
              {row.is_suspended ? (
                <StatusText tone="danger">Đang khóa</StatusText>
              ) : row.email_verified ? (
                <StatusText tone="success">Hoạt động</StatusText>
              ) : (
                <StatusText tone="warning">Chưa xác nhận</StatusText>
              )}
              {flags.length > 0 && (
                <span
                  data-testid={`admin-user-abuse-badge-${row.id}`}
                  title={flags.join(' • ')}
                  className={cn(
                    'inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10.5px] font-medium',
                    isSevere
                      ? 'border-red-200 bg-red-50 text-red-700'
                      : 'border-amber-200 bg-amber-50 text-amber-800'
                  )}
                >
                  <AlertTriangle className="h-3 w-3 shrink-0" />
                  <span>Bất thường</span>
                </span>
              )}
            </div>
          )
        },
      },
      {
        id: 'actions',
        header: 'Thao tác',
        align: 'right',
        width: '18%',
        cell: (row) => (
          <div className="inline-flex items-center justify-end gap-1.5" onClick={(e) => e.stopPropagation()}>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              data-testid={`admin-user-view-${row.id}`}
              onClick={() => openUserWorkspace(row.id)}
            >
              <Eye className="h-3.5 w-3.5" /> Chi tiết
            </Button>
            <Button
              type="button"
              size="sm"
              variant="secondary"
              data-testid={`admin-user-edit-${row.id}`}
              onClick={() => openEditUser(row)}
            >
              Sửa
            </Button>
          </div>
        ),
      },
    ],
    []
  )

  const shopeeAccountColumns = useMemo<ColumnSpec<AdminGlobalShopeeAccountRow>[]>(
    () => [
      {
        id: 'owner',
        header: 'Người dùng',
        width: '22%',
        sortValue: (r) => r.owner_email,
        cell: (r) => (
          <div className="min-w-0">
            <div className="truncate font-semibold text-ink">{r.owner_name || r.owner_email}</div>
            <div className="truncate text-[12px] text-ink-muted">
              {r.owner_email} · <span className="uppercase">{r.owner_plan_code}</span>
            </div>
          </div>
        ),
      },
      {
        id: 'account',
        header: 'Tài khoản Shopee',
        width: '22%',
        sortValue: (r) => r.name || r.username,
        cell: (r) => (
          <div className="min-w-0">
            <div className="truncate font-semibold text-ink">{r.name || r.nickname || `@${r.username}`}</div>
            <div className="truncate text-[12px] text-ink-muted">
              {r.username ? `@${r.username} · ` : ''}
              <span className="font-mono tabular-nums">UID {r.spc_u}</span>
            </div>
          </div>
        ),
      },
      {
        id: 'status_perms',
        header: 'Trạng thái & Quyền',
        width: '18%',
        cell: (r) => (
          <div className="space-y-0.5 text-[12px]">
            <div>
              {r.cookie_status === 'LIVE' ? (
                <StatusText tone="success">Hoạt động</StatusText>
              ) : r.cookie_status === 'EXPIRED' ? (
                <StatusText tone="danger">Hết hạn</StatusText>
              ) : (
                <StatusText tone="neutral">Chưa kiểm tra</StatusText>
              )}
            </div>
            <div className="text-[11.5px] text-ink-muted">
              <span className={r.can_post_video === false ? 'text-red-600' : 'text-emerald-700'}>
                {r.can_post_video === false ? '✕ Đăng video' : '✓ Đăng video'}
              </span>
              {' · '}
              <span className={r.can_attach_cart ? 'text-emerald-700 font-medium' : 'text-red-600'}>
                {r.can_attach_cart ? '✓ Giỏ hàng' : '✕ Giỏ hàng'}
              </span>
            </div>
          </div>
        ),
      },
      {
        id: 'channel',
        header: 'Kênh Shopee',
        align: 'right',
        width: '13%',
        sortValue: (r) => r.channel_total_views,
        cell: (r) => (
          <div className="font-mono text-[12px] tabular-nums">
            <div className="font-semibold text-ink">{fmtInt(r.channel_video_count)} video</div>
            <div className="text-[11.5px] text-ink-muted">{fmtCompact(r.channel_total_views)} xem</div>
          </div>
        ),
      },
      {
        id: 'orders_gmv',
        header: 'Đơn / GMV (30 ngày)',
        align: 'right',
        width: '12%',
        sortValue: (r) => r.orders_30d,
        cell: (r) => (
          <div className="font-mono text-[12px] tabular-nums">
            <div className="font-semibold text-ink">{fmtInt(r.orders_30d)} đơn</div>
            <div className="text-[11.5px] text-ink-muted">{fmtVnd(r.gmv_30d)}</div>
          </div>
        ),
      },
      {
        id: 'commission',
        header: 'Hoa hồng (30 ngày)',
        align: 'right',
        width: '13%',
        sortValue: (r) => r.net_commission_30d,
        cell: (r) => (
          <div className="font-mono text-[12px] tabular-nums">
            <div className="font-semibold text-emerald-700">{fmtVnd(r.net_commission_30d)}</div>
            <div className="text-[11.5px] text-ink-muted">Ước tính {fmtVnd(r.est_commission_30d)}</div>
          </div>
        ),
      },
    ],
    []
  )

  const usageColumns = useMemo<ColumnSpec<AdminUsageSummaryRow>[]>(
    () => [
      {
        id: 'date',
        header: 'Ngày',
        width: '13%',
        sortValue: (r) => r.usage_date,
        cell: (r) => <span className="font-mono text-[12.5px] text-ink tabular-nums">{r.usage_date}</span>,
      },
      {
        id: 'user',
        header: 'Người dùng',
        width: '24%',
        sortValue: (r) => r.email,
        cell: (r) => (
          <div className="min-w-0">
            <div className="truncate font-semibold text-ink">{r.email}</div>
            <div className="text-[11.5px] text-ink-muted">{r.plan_code.toUpperCase()}</div>
          </div>
        ),
      },
      {
        id: 'tiktok',
        header: 'Lượt TikTok',
        align: 'right',
        width: '12%',
        sortValue: (r) => r.tiktok_requests_used,
        cell: (r) => <span className="font-mono tabular-nums">{fmtInt(r.tiktok_requests_used)}</span>,
      },
      {
        id: 'shopee',
        header: 'Lượt Shopee',
        align: 'right',
        width: '12%',
        sortValue: (r) => r.shopee_requests_used,
        cell: (r) => <span className="font-mono font-semibold text-brand tabular-nums">{fmtInt(r.shopee_requests_used)}</span>,
      },
      {
        id: 'publish',
        header: 'Bài đã đăng',
        align: 'right',
        width: '12%',
        sortValue: (r) => r.publish_total_used,
        cell: (r) => <span className="font-mono font-semibold text-emerald-700 tabular-nums">{fmtInt(r.publish_total_used)}</span>,
      },
      {
        id: 'actions_summary',
        header: 'Hoạt động chính',
        width: '27%',
        cell: (r) => (
          <div className="truncate text-[12px] text-ink-secondary">
            {r.top_actions.length > 0
              ? r.top_actions
                  .slice(0, 3)
                  .map((a) => formatUsageAction(a.provider, a.action, a.units))
                  .join(' · ')
              : '—'}
          </div>
        ),
      },
    ],
    []
  )

  const planColumns = useMemo<ColumnSpec<PlanResponse>[]>(
    () => [
      {
        id: 'plan',
        header: 'Gói dịch vụ',
        width: '18%',
        cell: (row) => (
          <div>
            <div className="flex items-center gap-1.5">
              <span className="font-semibold text-ink">{row.display_name}</span>
              {row.code === 'free' && (
                <span className="inline-flex items-center rounded border border-line bg-surface-subtle px-1.5 py-0.5 text-[10.5px] font-medium text-ink-secondary">
                  Mặc định
                </span>
              )}
            </div>
            <div className="text-[11.5px] text-ink-muted">
              <span className="font-mono">{row.code}</span> · {fmtInt(row.users_count ?? 0)} người dùng ·{' '}
              {row.is_active ? 'Đang mở' : 'Tạm ngưng'}
            </div>
          </div>
        ),
      },
      {
        id: 'duration',
        header: 'Thời hạn',
        align: 'right',
        width: '10%',
        cell: (row) => (
          <span className="text-[12.5px] font-medium text-ink-secondary">
            {row.duration_days && row.duration_days > 0 ? `${fmtInt(row.duration_days)} ngày` : 'Vĩnh viễn'}
          </span>
        ),
      },
      {
        id: 'accounts',
        header: 'TK Shopee',
        align: 'right',
        width: '8%',
        cell: (row) => <span className="font-mono font-semibold text-ink tabular-nums">{fmtInt(row.max_shopee_accounts)}</span>,
      },
      {
        id: 'publish',
        header: 'Bài/ngày/TK',
        align: 'right',
        width: '9%',
        cell: (row) => <span className="font-mono tabular-nums">{fmtInt(row.daily_publish_per_account)}</span>,
      },
      {
        id: 'api',
        header: 'Truy vấn Shopee/ngày',
        align: 'right',
        width: '13%',
        cell: (row) => <span className="font-mono tabular-nums">{fmtInt(row.daily_api_units_limit)}</span>,
      },
      {
        id: 'channels',
        header: 'Kênh TikTok',
        align: 'right',
        width: '9%',
        cell: (row) => <span className="font-mono tabular-nums">{fmtInt(row.max_tiktok_channels)}</span>,
      },
      {
        id: 'new_channels_day',
        header: 'Kênh mới/ngày',
        align: 'right',
        width: '9%',
        cell: (row) => (
          <span
            className="font-mono tabular-nums"
            title={`Giãn cách quét ${row.tiktok_crawl_cooldown_sec ?? 180}s · Tối đa ${row.tiktok_crawls_per_hour ?? 10} lượt quét/giờ`}
          >
            {fmtInt(row.max_new_channels_per_day ?? 3)}
          </span>
        ),
      },
      {
        id: 'devices',
        header: 'Thiết bị',
        align: 'right',
        width: '8%',
        cell: (row) => <span className="font-mono tabular-nums">{fmtInt(row.max_desktop_devices)}</span>,
      },
      {
        id: 'price',
        header: 'Giá / tháng',
        align: 'right',
        width: '10%',
        cell: (row) => <span className="font-mono font-semibold text-ink tabular-nums">{fmtVndFull(row.price_vnd_monthly)}</span>,
      },
      {
        id: 'actions',
        header: 'Thao tác',
        align: 'right',
        width: '148px',
        cell: (row) => (
          <div className="inline-flex items-center justify-end gap-1.5">
            <Button
              type="button"
              size="sm"
              variant="secondary"
              data-testid={`admin-plan-edit-${row.code}`}
              onClick={() => openEditPlan(row)}
            >
              Chỉnh sửa
            </Button>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              disabled={row.code === 'free'}
              title={
                row.code === 'free'
                  ? 'Gói mặc định của hệ thống không thể xóa (bạn có thể chỉnh sửa mọi hạn mức)'
                  : `Xóa gói ${row.display_name}`
              }
              data-testid={`admin-plan-delete-${row.code}`}
              onClick={() => setDeletingPlan(row)}
              className="text-red-600 hover:bg-red-50 hover:text-red-700 disabled:text-ink-faint"
            >
              <Trash2 className="h-3.5 w-3.5" />
            </Button>
          </div>
        ),
      },
    ],
    []
  )

  const uidColumns = useMemo<ColumnSpec<AdminShopeeUidRow>[]>(
    () => [
      {
        id: 'spc_u',
        header: 'UID Shopee',
        width: '20%',
        sortValue: (row) => row.spc_u,
        cell: (row) => <span className="font-mono font-semibold text-ink tabular-nums">{row.spc_u}</span>,
      },
      {
        id: 'owner',
        header: 'Tài khoản sở hữu',
        width: '28%',
        cell: (row) => (
          <div className="min-w-0">
            {row.owner_email ? (
              <div className="truncate font-medium text-ink">{row.owner_email}</div>
            ) : (
              <StatusText tone="neutral">Đã gỡ liên kết</StatusText>
            )}
            {row.last_owner_email && !row.owner_email && (
              <div className="mt-0.5 truncate text-[11.5px] text-ink-muted">Chủ trước: {row.last_owner_email}</div>
            )}
          </div>
        ),
      },
      {
        id: 'profile',
        header: 'Thiết bị định danh',
        width: '22%',
        cell: (row) => (
          <div>
            <div className="font-medium text-ink">{row.hw_model || 'Thiết bị tiêu chuẩn'}</div>
            <div className="font-mono text-[11.5px] text-ink-muted">{row.device_profile_name}</div>
          </div>
        ),
      },
      {
        id: 'cooldown',
        header: 'Hết thời gian chờ',
        width: '18%',
        cell: (row) => (
          <span className="font-mono text-[12px] text-ink-secondary tabular-nums">
            {row.cooldown_until ? fmtShortDateTime(row.cooldown_until) : 'Sẵn sàng'}
          </span>
        ),
      },
      {
        id: 'actions',
        header: 'Thao tác',
        align: 'right',
        width: '12%',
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
          Khu vực này chỉ dành cho quản trị viên hệ thống.
        </p>
      </div>
    )
  }

  const tabs: { id: AdminTab; label: string; count?: number }[] = [
    { id: 'users', label: 'Người dùng', count: usersQuery.data?.total },
    { id: 'shopee-accounts', label: 'Tài khoản Shopee', count: shopeeAccountsQuery.data?.total },
    { id: 'usage', label: 'Lượt dùng' },
    { id: 'plans', label: 'Gói dịch vụ', count: plansQuery.data?.items.length },
    { id: 'uids', label: 'UID Shopee', count: uidsQuery.data?.total },
  ]

  return (
    <div className="flex flex-col gap-5 pb-10" data-testid="admin-page">
      <PageHeader
        title="Quản trị hệ thống"
        subtitle="Quản lý người dùng, gói dịch vụ, lượt dùng và UID Shopee."
        actions={
          <div
            role="tablist"
            className="inline-flex flex-wrap items-center gap-1 rounded-lg border border-line bg-surface-subtle p-1"
          >
            {tabs.map((tab) => {
              const active = activeTab === tab.id
              return (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  data-testid={`admin-tab-${tab.id}`}
                  onClick={() => setActiveTab(tab.id)}
                  className={cn(
                    'inline-flex h-7 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-md px-2.5 text-[12.5px] font-medium transition-colors',
                    active
                      ? 'bg-surface font-semibold text-ink shadow-[0_1px_2px_rgba(15,23,42,0.08)]'
                      : 'text-ink-muted hover:text-ink'
                  )}
                >
                  <span>{tab.label}</span>
                  {tab.count !== undefined && (
                    <span
                      className={cn(
                        'font-mono text-[11px] tabular-nums',
                        active ? 'font-semibold text-brand' : 'text-ink-faint'
                      )}
                    >
                      {tab.count}
                    </span>
                  )}
                </button>
              )
            })}
          </div>
        }
      />

      {/* Tab 1: Người dùng */}
      {activeTab === 'users' && (
        <SectionPanel
          toolbar={
            <div className="flex w-full flex-wrap items-center justify-between gap-2.5">
              <div className="relative min-w-[240px] max-w-md flex-1">
                <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-muted" />
                <Input
                  type="text"
                  data-testid="admin-users-search"
                  placeholder="Tìm kiếm theo email hoặc họ tên..."
                  className="pl-9"
                  value={userSearch}
                  onChange={(e) => {
                    setUserSearch(e.target.value)
                    setUserPage(1)
                  }}
                />
              </div>
              {userSearch && (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    setUserSearch('')
                    setUserPage(1)
                  }}
                >
                  <RotateCcw className="h-3.5 w-3.5" /> Đặt lại
                </Button>
              )}
            </div>
          }
          footer={
            (usersQuery.data?.total ?? 0) > ADMIN_PAGE_SIZE ? (
              <Pagination
                page={userPage}
                totalPages={Math.max(1, Math.ceil((usersQuery.data?.total ?? 0) / ADMIN_PAGE_SIZE))}
                totalItems={usersQuery.data?.total ?? 0}
                itemLabel="người dùng"
                onPageChange={setUserPage}
              />
            ) : undefined
          }
        >
          <DataTable
            columns={userColumns}
            data={usersQuery.data?.items ?? []}
            getRowId={(r) => r.id}
            loading={usersQuery.isPending}
            onRowClick={(r) => openUserWorkspace(r.id)}
            emptyTitle="Không tìm thấy người dùng phù hợp"
            emptyDetail="Thử tìm kiếm với từ khóa hoặc địa chỉ Email khác."
            minWidth="820px"
          />
        </SectionPanel>
      )}

      {/* Tab 2: Tài khoản Shopee toàn hệ thống */}
      {activeTab === 'shopee-accounts' && (
        <SectionPanel
          toolbar={
            <div className="flex w-full flex-wrap items-center justify-between gap-2.5">
              <div className="relative min-w-[260px] max-w-xl flex-1">
                <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-muted" />
                <Input
                  type="text"
                  data-testid="admin-shopee-accounts-search"
                  placeholder="Tìm theo email khách hàng, tên tài khoản, @username hoặc UID Shopee..."
                  className="pl-9"
                  value={shopeeAccSearch}
                  onChange={(e) => {
                    setShopeeAccSearch(e.target.value)
                    setShopeeAccPage(1)
                  }}
                />
              </div>
              {shopeeAccSearch && (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    setShopeeAccSearch('')
                    setShopeeAccPage(1)
                  }}
                >
                  <RotateCcw className="h-3.5 w-3.5" /> Đặt lại
                </Button>
              )}
            </div>
          }
          footer={
            (shopeeAccountsQuery.data?.total ?? 0) > ADMIN_PAGE_SIZE ? (
              <Pagination
                page={shopeeAccPage}
                totalPages={Math.max(1, Math.ceil((shopeeAccountsQuery.data?.total ?? 0) / ADMIN_PAGE_SIZE))}
                totalItems={shopeeAccountsQuery.data?.total ?? 0}
                itemLabel="tài khoản"
                onPageChange={setShopeeAccPage}
              />
            ) : undefined
          }
        >
          <DataTable
            columns={shopeeAccountColumns}
            data={shopeeAccountsQuery.data?.items ?? []}
            getRowId={(r) => r.id}
            loading={shopeeAccountsQuery.isPending}
            onRowClick={(r) => openUserWorkspace(r.owner_user_id)}
            emptyTitle="Chưa có tài khoản Shopee đang hoạt động"
            emptyDetail="Khi khách hàng liên kết tài khoản Shopee, thông tin quyền và hoa hồng 30 ngày sẽ hiển thị tại đây."
            minWidth="880px"
          />
        </SectionPanel>
      )}

      {/* Tab 2: Lượt sử dụng */}
      {activeTab === 'usage' && (
        <div data-testid="admin-usage-panel">
          <SectionPanel
            toolbar={
              <div className="flex w-full flex-wrap items-center justify-between gap-3">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-[12.5px] font-medium text-ink-muted">Khoảng ngày:</span>
                  <Input
                    type="date"
                    aria-label="Từ ngày"
                    data-testid="admin-usage-date-from"
                    className="w-40"
                    value={dateFrom}
                    onChange={(e) => setDateFrom(e.target.value)}
                  />
                  <span className="text-ink-faint">—</span>
                  <Input
                    type="date"
                    aria-label="Đến ngày"
                    data-testid="admin-usage-date-to"
                    className="w-40"
                    value={dateTo}
                    onChange={(e) => setDateTo(e.target.value)}
                  />
                  {(dateFrom || dateTo) && (
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => {
                        setDateFrom('')
                        setDateTo('')
                      }}
                    >
                      <RotateCcw className="h-3.5 w-3.5" /> Đặt lại
                    </Button>
                  )}
                </div>

                <div className="flex flex-wrap items-center gap-4 text-[12.5px] text-ink-muted">
                  <span>
                    TikTok:{' '}
                    <strong className="font-mono font-semibold text-ink tabular-nums">
                      {fmtInt(usageQuery.data?.total_tiktok_requests ?? 0)}
                    </strong>
                  </span>
                  <span>
                    Shopee:{' '}
                    <strong className="font-mono font-semibold text-brand tabular-nums">
                      {fmtInt(usageQuery.data?.total_shopee_requests ?? 0)}
                    </strong>
                  </span>
                  <span>
                    Bài đăng:{' '}
                    <strong className="font-mono font-semibold text-emerald-700 tabular-nums">
                      {fmtInt(usageQuery.data?.total_publish_used ?? 0)}
                    </strong>
                  </span>
                </div>
              </div>
            }
          >
            <DataTable
              columns={usageColumns}
              data={usageQuery.data?.items ?? []}
              getRowId={(r) => `${r.usage_date}_${r.user_id}`}
              loading={usageQuery.isPending}
              emptyTitle="Chưa có dữ liệu lượt sử dụng"
              emptyDetail="Chưa ghi nhận lượt gọi TikTok, Shopee hoặc bài đăng nào trong khoảng ngày đang chọn."
              minWidth="780px"
            />
          </SectionPanel>
        </div>
      )}

      {/* Tab 4: Gói dịch vụ */}
      {activeTab === 'plans' && (
        <SectionPanel
          toolbar={
            <div className="flex w-full flex-wrap items-center justify-between gap-2.5">
              <div className="text-[12.5px] text-ink-muted">
                Cài đặt giới hạn sử dụng và giới hạn quét TikTok theo từng gói.
              </div>
              <Button
                type="button"
                size="sm"
                variant="primary"
                data-testid="admin-plan-create-btn"
                onClick={openCreatePlan}
              >
                <Plus className="h-3.5 w-3.5" /> Tạo gói mới
              </Button>
            </div>
          }
        >
          <DataTable
            columns={planColumns}
            data={plansQuery.data?.items ?? []}
            getRowId={(r) => r.code}
            loading={plansQuery.isPending}
            emptyTitle="Chưa có cấu hình gói dịch vụ"
            minWidth="920px"
          />
        </SectionPanel>
      )}

      {/* Tab 4: Khóa UID Shopee */}
      {activeTab === 'uids' && (
        <SectionPanel
          toolbar={
            <div className="flex w-full flex-wrap items-center justify-between gap-2.5">
              <div className="relative min-w-[240px] max-w-md flex-1">
                <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-muted" />
                <Input
                  type="text"
                  data-testid="admin-uids-search"
                  placeholder="Tìm theo UID Shopee hoặc Email..."
                  className="pl-9"
                  value={uidSearch}
                  onChange={(e) => {
                    setUidSearch(e.target.value)
                    setUidPage(1)
                  }}
                />
              </div>
              {uidSearch && (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    setUidSearch('')
                    setUidPage(1)
                  }}
                >
                  <RotateCcw className="h-3.5 w-3.5" /> Đặt lại
                </Button>
              )}
            </div>
          }
          footer={
            (uidsQuery.data?.total ?? 0) > ADMIN_PAGE_SIZE ? (
              <Pagination
                page={uidPage}
                totalPages={Math.max(1, Math.ceil((uidsQuery.data?.total ?? 0) / ADMIN_PAGE_SIZE))}
                totalItems={uidsQuery.data?.total ?? 0}
                itemLabel="UID"
                onPageChange={setUidPage}
              />
            ) : undefined
          }
        >
          <DataTable
            columns={uidColumns}
            data={uidsQuery.data?.items ?? []}
            getRowId={(r) => r.spc_u}
            loading={uidsQuery.isPending}
            emptyTitle="Chưa có tài khoản Shopee nào được liên kết"
            emptyDetail="Khi người dùng thêm tài khoản Shopee, mã định danh sẽ được khóa bảo vệ chống trùng tại đây."
            minWidth="760px"
          />
        </SectionPanel>
      )}

      {/* Modal Thiết lập người dùng */}
      <Dialog
        open={Boolean(editingUser)}
        onOpenChange={(open) => {
          if (!open) setEditingUser(null)
        }}
        title={`Sửa tài khoản: ${editingUser?.email || ''}`}
        description="Cập nhật gói dịch vụ, thời hạn, giới hạn riêng hoặc khóa tài khoản."
        size="md"
      >
        <form onSubmit={handleSaveUserPlan} className="flex flex-col gap-3.5" data-testid="admin-user-modal">
          <FormField label="Gói dịch vụ">
            <Select
              data-testid="admin-user-plan-select"
              value={editPlanCode}
              onChange={(e) => setEditPlanCode(e.target.value)}
            >
              {dynamicPlans.length > 0 ? (
                dynamicPlans.map((p) => (
                  <option key={p.code} value={p.code}>
                    {p.display_name} ({p.code}){p.is_active ? '' : ' · Tạm ngưng'}
                  </option>
                ))
              ) : (
                <>
                  <option value="free">Gói Free</option>
                </>
              )}
            </Select>
          </FormField>

          <FormField
            label="Thời hạn sử dụng gói"
            hint={`Hiện tại: ${formatUserExpirySummary(editingUser?.plan_expires_at)}`}
          >
            <div className="flex flex-col gap-2.5">
              <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-4">
                {(
                  [
                    { id: '30d', label: '30 ngày' },
                    { id: 'permanent', label: 'Vĩnh viễn' },
                    { id: 'custom', label: 'Tùy chọn ngày' },
                    { id: 'plan_default', label: 'Theo gói' },
                  ] as const
                ).map((opt) => {
                  const active =
                    opt.id === 'permanent'
                      ? editClearExpiry || userDurationMode === 'permanent'
                      : !editClearExpiry && userDurationMode === opt.id
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      data-testid={`admin-user-duration-${opt.id}`}
                      onClick={() => {
                        if (opt.id === 'permanent') {
                          setEditClearExpiry(true)
                          setUserDurationMode('permanent')
                        } else {
                          setEditClearExpiry(false)
                          setUserDurationMode(opt.id)
                        }
                      }}
                      className={cn(
                        'rounded-lg border px-2.5 py-1.5 text-[12.5px] font-medium transition-colors',
                        active
                          ? 'border-brand bg-brand-soft text-brand'
                          : 'border-line bg-surface text-ink-secondary hover:bg-surface-hover'
                      )}
                    >
                      {opt.label}
                    </button>
                  )
                })}
              </div>

              {!editClearExpiry && userDurationMode === 'custom' && (
                <div className="flex items-center gap-2">
                  <Input
                    type="number"
                    min={1}
                    max={3650}
                    data-testid="admin-user-duration-days-input"
                    value={userCustomDays}
                    onChange={(e) => setUserCustomDays(Number(e.target.value))}
                    className="w-36"
                  />
                  <span className="text-[12.5px] text-ink-muted">ngày kể từ lúc lưu</span>
                </div>
              )}

              {!editClearExpiry && userDurationMode === 'keep' && (
                <Input
                  type="datetime-local"
                  data-testid="admin-user-expiry-input"
                  disabled={editClearExpiry}
                  value={editExpiresAt}
                  onChange={(e) => {
                    setUserDurationMode('keep')
                    setEditExpiresAt(e.target.value)
                  }}
                />
              )}
            </div>
          </FormField>

          <label className="flex items-center gap-2 text-[12.5px] text-ink-secondary">
            <input
              type="checkbox"
              data-testid="admin-user-clear-expiry"
              checked={editClearExpiry}
              onChange={(e) => {
                const checked = e.target.checked
                setEditClearExpiry(checked)
                setUserDurationMode(checked ? 'permanent' : 'keep')
              }}
              className="h-4 w-4 rounded border-line-strong accent-brand"
            />
            <span>Sử dụng vĩnh viễn (không giới hạn ngày hết hạn)</span>
          </label>

          {/* Mục thu gọn: Tùy chỉnh hạn mức riêng cho khách này */}
          <div className="rounded-lg border border-line bg-surface-subtle/40">
            <button
              type="button"
              data-testid="admin-user-custom-limits-toggle"
              onClick={() => setCustomLimitsOpen((v) => !v)}
              className="flex w-full items-center justify-between gap-2 px-3.5 py-2.5 text-left text-[12.5px] font-medium text-ink transition-colors hover:bg-surface-subtle"
            >
              <span className="inline-flex items-center gap-1.5">
                {customLimitsOpen ? (
                  <ChevronDown className="h-4 w-4 text-ink-muted" />
                ) : (
                  <ChevronRight className="h-4 w-4 text-ink-muted" />
                )}
                <span>Giới hạn riêng (tùy chọn)</span>
              </span>
              <span className="text-[11.5px] text-ink-muted">Để trống = dùng theo gói</span>
            </button>

            {customLimitsOpen && (
              <div
                data-testid="admin-user-custom-limits-panel"
                className="flex flex-col gap-3 border-t border-line px-3.5 py-3"
              >
                <div className="grid grid-cols-2 gap-2.5">
                  <FormField label="Tối đa TK Shopee">
                    <Input
                      type="number"
                      min={1}
                      data-testid="admin-user-custom-max-accounts"
                      placeholder={
                        selectedPlanSpec ? `Mặc định: ${selectedPlanSpec.max_shopee_accounts}` : 'Theo gói'
                      }
                      value={customDraft.max_shopee_accounts}
                      onChange={(e) => updateCustomField('max_shopee_accounts', e.target.value)}
                    />
                  </FormField>
                  <FormField label="Bài đăng / ngày / TK">
                    <Input
                      type="number"
                      min={1}
                      data-testid="admin-user-custom-daily-publish"
                      placeholder={
                        selectedPlanSpec
                          ? `Mặc định: ${selectedPlanSpec.daily_publish_per_account}`
                          : 'Theo gói'
                      }
                      value={customDraft.daily_publish_per_account}
                      onChange={(e) => updateCustomField('daily_publish_per_account', e.target.value)}
                    />
                  </FormField>
                  <FormField label="Lượt gọi Shopee / ngày">
                    <Input
                      type="number"
                      min={1}
                      data-testid="admin-user-custom-daily-api"
                      placeholder={
                        selectedPlanSpec
                          ? `Mặc định: ${selectedPlanSpec.daily_api_units_limit}`
                          : 'Theo gói'
                      }
                      value={customDraft.daily_api_units_limit}
                      onChange={(e) => updateCustomField('daily_api_units_limit', e.target.value)}
                    />
                  </FormField>
                  <FormField label="Tối đa kênh TikTok">
                    <Input
                      type="number"
                      min={1}
                      data-testid="admin-user-custom-max-channels"
                      placeholder={
                        selectedPlanSpec ? `Mặc định: ${selectedPlanSpec.max_tiktok_channels}` : 'Theo gói'
                      }
                      value={customDraft.max_tiktok_channels}
                      onChange={(e) => updateCustomField('max_tiktok_channels', e.target.value)}
                    />
                  </FormField>
                  <FormField label="Tối đa máy tính PC">
                    <Input
                      type="number"
                      min={1}
                      data-testid="admin-user-custom-max-devices"
                      placeholder={
                        selectedPlanSpec ? `Mặc định: ${selectedPlanSpec.max_desktop_devices}` : 'Theo gói'
                      }
                      value={customDraft.max_desktop_devices}
                      onChange={(e) => updateCustomField('max_desktop_devices', e.target.value)}
                    />
                  </FormField>
                  <FormField label="Kênh mới / ngày">
                    <Input
                      type="number"
                      min={1}
                      data-testid="admin-user-custom-new-channels-day"
                      placeholder={
                        selectedPlanSpec
                          ? `Mặc định: ${selectedPlanSpec.max_new_channels_per_day ?? 3}`
                          : 'Theo gói'
                      }
                      value={customDraft.max_new_channels_per_day}
                      onChange={(e) => updateCustomField('max_new_channels_per_day', e.target.value)}
                    />
                  </FormField>
                  <FormField label="Lượt quét TikTok / giờ">
                    <Input
                      type="number"
                      min={1}
                      data-testid="admin-user-custom-crawls-hour"
                      placeholder={
                        selectedPlanSpec
                          ? `Mặc định: ${selectedPlanSpec.tiktok_crawls_per_hour ?? 10}`
                          : 'Theo gói'
                      }
                      value={customDraft.tiktok_crawls_per_hour}
                      onChange={(e) => updateCustomField('tiktok_crawls_per_hour', e.target.value)}
                    />
                  </FormField>
                </div>

                <div className="flex items-center justify-between pt-1">
                  <span className="text-[11.5px] text-ink-muted">
                    Ghi đè giới hạn gói hiện tại; tự về gói Dùng thử khi hết hạn.
                  </span>
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    data-testid="admin-user-reset-custom-limits"
                    onClick={handleResetCustomLimits}
                  >
                    <RotateCcw className="h-3.5 w-3.5" /> Đặt lại về mặc định gói
                  </Button>
                </div>
              </div>
            )}
          </div>

          <div className="flex items-center justify-between rounded-lg border border-line px-3.5 py-2.5">
            <div>
              <div className="text-[13px] font-medium text-ink">Tạm khóa tài khoản</div>
              <div className="text-[11.5px] text-ink-muted">Đăng xuất ngay mọi phiên làm việc đang mở</div>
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

      {/* Modal Tạo / Chỉnh sửa gói dịch vụ */}
      <Dialog
        open={Boolean(planModalMode)}
        onOpenChange={(open) => {
          if (!open) closePlanModal()
        }}
        title={
          planModalMode === 'create'
            ? 'Tạo gói dịch vụ mới'
            : `Chỉnh sửa ${editingPlan?.display_name || 'gói dịch vụ'}`
        }
        size="md"
      >
        <form onSubmit={handleSavePlan} className="flex flex-col gap-4" data-testid="admin-plan-modal">
          {/* Nhóm 1: Thông số gói */}
          <div className="flex flex-col gap-3">
            <div className="text-[12px] font-semibold tracking-wide text-ink-muted uppercase">
              Thông số gói
            </div>

            <div className={cn('grid gap-3', planModalMode === 'create' ? 'grid-cols-2' : 'grid-cols-1')}>
              {planModalMode === 'create' && (
                <FormField label="Mã gói" required hint="Chỉ chữ thường, số, -, _">
                  <Input
                    type="text"
                    required
                    placeholder="vd: vip4"
                    data-testid="admin-plan-code"
                    value={planCode}
                    onChange={(e) => setPlanCode(e.target.value)}
                  />
                </FormField>
              )}
              <FormField label="Tên hiển thị" required>
                <Input
                  type="text"
                  required
                  placeholder="vd: VIP 4 Agency"
                  data-testid="admin-plan-display-name"
                  value={planDisplayName}
                  onChange={(e) => setPlanDisplayName(e.target.value)}
                />
              </FormField>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <FormField label="Tối đa tài khoản Shopee">
                <Input
                  type="number"
                  min={1}
                  data-testid="admin-plan-max-accounts"
                  value={planMaxAccounts}
                  onChange={(e) => setPlanMaxAccounts(Number(e.target.value))}
                />
              </FormField>
              <FormField label="Bài đăng / ngày / tài khoản">
                <Input
                  type="number"
                  min={1}
                  data-testid="admin-plan-daily-publish"
                  value={planDailyPublish}
                  onChange={(e) => setPlanDailyPublish(Number(e.target.value))}
                />
              </FormField>
              <FormField label="Lượt gọi Shopee / ngày">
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

            <FormField
              label="Thời hạn sử dụng mặc định"
              hint="Áp dụng tự động khi tài khoản mới đăng ký hoặc khi gán gói theo mặc định."
            >
              <div className="flex flex-col gap-2.5">
                <div className="grid grid-cols-3 gap-2">
                  {(
                    [
                      { id: '30d', label: '30 ngày' },
                      { id: 'permanent', label: 'Vĩnh viễn' },
                      { id: 'custom', label: 'Tùy chọn số ngày' },
                    ] as const
                  ).map((opt) => (
                    <button
                      key={opt.id}
                      type="button"
                      data-testid={`admin-plan-duration-${opt.id}`}
                      onClick={() => setPlanDurationMode(opt.id)}
                      className={cn(
                        'rounded-lg border px-3 py-1.5 text-[12.5px] font-medium transition-colors',
                        planDurationMode === opt.id
                          ? 'border-brand bg-brand-soft text-brand'
                          : 'border-line bg-surface text-ink-secondary hover:bg-surface-hover'
                      )}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
                {planDurationMode === 'custom' && (
                  <div className="flex items-center gap-2">
                    <Input
                      type="number"
                      min={1}
                      max={3650}
                      data-testid="admin-plan-duration-days"
                      value={planDurationDays}
                      onChange={(e) => setPlanDurationDays(Number(e.target.value))}
                      className="w-36"
                    />
                    <span className="text-[12.5px] text-ink-muted">ngày sử dụng</span>
                  </div>
                )}
              </div>
            </FormField>

            <div className="flex items-center justify-between rounded-lg border border-line px-3.5 py-2.5">
              <span className="text-[13px] font-medium text-ink">Cho phép đăng ký gói này</span>
              <Switch checked={planIsActive} onChange={setPlanIsActive} label="Kích hoạt gói" />
            </div>
          </div>

          {/* Nhóm 2: Bảo vệ chống lạm dụng TikTok */}
          <div className="flex flex-col gap-3 rounded-lg border border-line bg-surface-subtle/40 p-3.5">
            <div className="text-[12px] font-semibold tracking-wide text-ink-muted uppercase">
              Giới hạn quét TikTok
            </div>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <FormField label="Kênh mới / ngày">
                <Input
                  type="number"
                  min={1}
                  data-testid="admin-plan-max-new-channels"
                  value={planMaxNewChannelsDay}
                  onChange={(e) => setPlanMaxNewChannelsDay(Number(e.target.value))}
                />
              </FormField>
              <FormField label="Nghỉ giữa 2 lần quét (giây)">
                <Input
                  type="number"
                  min={0}
                  data-testid="admin-plan-crawl-cooldown"
                  value={planCrawlCooldownSec}
                  onChange={(e) => setPlanCrawlCooldownSec(Number(e.target.value))}
                />
              </FormField>
              <FormField label="Lượt quét / giờ">
                <Input
                  type="number"
                  min={1}
                  data-testid="admin-plan-crawls-per-hour"
                  value={planCrawlsPerHour}
                  onChange={(e) => setPlanCrawlsPerHour(Number(e.target.value))}
                />
              </FormField>
            </div>
          </div>

          <div className="mt-1 flex justify-end gap-2">
            <Button type="button" variant="secondary" onClick={closePlanModal}>
              Hủy
            </Button>
            <Button
              type="submit"
              variant="primary"
              loading={createPlanMutation.isPending || updatePlanMutation.isPending}
              data-testid="admin-plan-save"
            >
              {planModalMode === 'create' ? 'Tạo gói mới' : 'Lưu thay đổi'}
            </Button>
          </div>
        </form>
      </Dialog>

      <ConfirmDialog
        open={Boolean(deletingPlan)}
        onOpenChange={(open) => {
          if (!open) setDeletingPlan(null)
        }}
        title={`Xóa gói dịch vụ ${deletingPlan?.display_name || ''}?`}
        description={
          (deletingPlan?.users_count ?? 0) > 0
            ? `Hiện có ${fmtInt(deletingPlan?.users_count)} tài khoản đang dùng gói này. Sau khi xóa, các tài khoản đó sẽ tự động chuyển về gói Free (giữ nguyên toàn bộ dữ liệu).`
            : 'Gói dịch vụ này chưa có người dùng nào và sẽ được xóa khỏi hệ thống.'
        }
        confirmLabel="Xóa gói dịch vụ"
        danger
        loading={deletePlanMutation.isPending}
        onConfirm={handleConfirmDeletePlan}
      />

      {/* Drawer Chi tiết Khách hàng (3 tab con: Tài khoản & Kênh Shopee, Kênh TikTok, Thiết bị & Gói) */}
      <SideSheet
        open={Boolean(workspaceUserId)}
        onOpenChange={(open) => {
          if (!open) setWorkspaceUserId(null)
        }}
        title={
          workspaceQuery.data
            ? `Chi tiết khách hàng — ${workspaceQuery.data.user.name || workspaceQuery.data.user.email}`
            : 'Chi tiết khách hàng'
        }
        subtitle={
          workspaceQuery.data
            ? `${workspaceQuery.data.user.email} · ${workspaceQuery.data.user.plan_display_name}`
            : 'Đang tải...'
        }
        width="xl"
      >
        <div className="flex flex-col gap-5" data-testid="admin-user-workspace-drawer">
          <div className="sticky top-0 z-10 -mx-6 -mt-5 border-b border-line bg-surface px-6 py-3">
            <SegmentedControl<WorkspaceSubTab>
              value={workspaceSubTab}
              onChange={setWorkspaceSubTab}
              options={[
                {
                  value: 'shopee',
                  label: 'Tài khoản Shopee',
                  count: workspaceQuery.data?.summary.shopee_accounts_count,
                },
                {
                  value: 'tiktok',
                  label: 'Kênh TikTok',
                  count: workspaceQuery.data?.summary.tiktok_channels_count,
                },
                {
                  value: 'devices',
                  label: 'Gói & Máy tính',
                  count: workspaceQuery.data?.desktop_devices.length,
                },
              ]}
            />
          </div>

          {workspaceQuery.isPending ? (
            <div className="py-12 text-center text-[13px] text-ink-muted">
              Đang tải thông tin khách hàng...
            </div>
          ) : !workspaceQuery.data ? (
            <EmptyState
              icon={<Store className="h-5 w-5" />}
              title="Không thể tải dữ liệu khách hàng"
              detail="Vui lòng đóng và mở lại để thử lại."
            />
          ) : workspaceSubTab === 'shopee' ? (
            <div className="flex flex-col gap-4" data-testid="admin-ws-shopee-panel">
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <div className="rounded-xl border border-line bg-surface-subtle/50 p-3.5">
                  <div className="text-[11.5px] font-medium text-ink-muted">Hoa hồng thực nhận (30 ngày)</div>
                  <div className="mt-1 font-mono text-[16px] font-semibold text-emerald-700 tabular-nums">
                    {fmtVndFull(workspaceQuery.data.summary.net_commission_30d)}
                  </div>
                </div>
                <div className="rounded-xl border border-line bg-surface-subtle/50 p-3.5">
                  <div className="text-[11.5px] font-medium text-ink-muted">Doanh số GMV (30 ngày)</div>
                  <div className="mt-1 font-mono text-[16px] font-semibold text-ink tabular-nums">
                    {fmtVndFull(workspaceQuery.data.summary.gmv_30d)}
                  </div>
                </div>
                <div className="rounded-xl border border-line bg-surface-subtle/50 p-3.5">
                  <div className="text-[11.5px] font-medium text-ink-muted">Đơn / Click (30 ngày)</div>
                  <div className="mt-1 font-mono text-[16px] font-semibold text-ink tabular-nums">
                    {fmtInt(workspaceQuery.data.summary.orders_30d)} / {fmtCompact(workspaceQuery.data.summary.clicks_30d)}
                  </div>
                </div>
                <div className="rounded-xl border border-line bg-surface-subtle/50 p-3.5">
                  <div className="text-[11.5px] font-medium text-ink-muted">Hoa hồng ước tính</div>
                  <div className="mt-1 font-mono text-[16px] font-semibold text-brand tabular-nums">
                    {fmtVndFull(workspaceQuery.data.summary.est_commission_30d)}
                  </div>
                </div>
              </div>

              {workspaceQuery.data.shopee_accounts.length === 0 ? (
                <EmptyState
                  icon={<Store className="h-5 w-5" />}
                  title="Khách hàng chưa thêm tài khoản Shopee nào"
                  detail="Danh sách tài khoản Shopee và video trên kênh sẽ hiển thị tại đây."
                />
              ) : (
                <div className="flex flex-col gap-3">
                  {workspaceQuery.data.shopee_accounts.map((acc: AdminUserShopeeAccountDetail) => {
                    const isExpanded =
                      expandedAccountId === acc.id ||
                      (expandedAccountId === null &&
                        workspaceQuery.data?.shopee_accounts[0]?.id === acc.id)
                    return (
                      <div
                        key={acc.id}
                        className="overflow-hidden rounded-xl border border-line bg-surface"
                        data-testid={`admin-ws-account-${acc.spc_u}`}
                      >
                        <div
                          onClick={() => setExpandedAccountId(isExpanded ? '__none__' : acc.id)}
                          className="flex cursor-pointer flex-wrap items-center justify-between gap-3 px-4 py-3.5 transition-colors hover:bg-surface-subtle/60"
                        >
                          <div className="min-w-0">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="font-semibold text-ink">
                                {acc.name || acc.nickname || `@${acc.username}`}
                              </span>
                              {acc.cookie_status === 'LIVE' ? (
                                <StatusText tone="success">Hoạt động</StatusText>
                              ) : acc.cookie_status === 'EXPIRED' ? (
                                <StatusText tone="danger">Hết hạn</StatusText>
                              ) : (
                                <StatusText tone="neutral">Chưa kiểm tra</StatusText>
                              )}
                            </div>
                            <div className="mt-0.5 text-[12px] text-ink-muted">
                              {acc.username ? `@${acc.username} · ` : ''}
                              <span className="font-mono tabular-nums">UID {acc.spc_u}</span>
                              {acc.affiliate_id ? ` · Aff ${acc.affiliate_id}` : ''}
                              {' · '}
                              <span>{acc.egress_mode === 'proxy' ? 'Proxy' : 'No proxy'}</span>
                            </div>
                          </div>

                          <div className="flex items-center gap-5 text-right font-mono text-[12px] tabular-nums">
                            <div>
                              <div className="font-semibold text-ink">
                                {fmtInt(acc.channel_video_count)} video · {fmtCompact(acc.channel_total_views)} xem
                              </div>
                              <div className="text-[11.5px] text-ink-muted">
                                Hôm nay {acc.published_today}/{acc.daily_quota} bài
                              </div>
                            </div>
                            <div>
                              <div className="font-semibold text-emerald-700">
                                {fmtVndFull(acc.net_commission_30d)}
                              </div>
                              <div className="text-[11.5px] text-ink-muted">
                                {fmtInt(acc.orders_30d)} đơn · GMV {fmtVnd(acc.gmv_30d)}
                              </div>
                            </div>
                          </div>
                        </div>

                        {isExpanded && (
                          <div className="border-t border-line bg-surface-subtle/35 px-4 py-3.5">
                            <div className="grid grid-cols-2 gap-2.5 text-[12px] sm:grid-cols-4">
                              <div>
                                <span className="text-ink-muted">Quyền:</span>
                                <div className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 font-medium">
                                  <span className={acc.can_post_video === false ? 'text-red-600' : 'text-emerald-700'}>
                                    {acc.can_post_video === false ? '✕ Đăng video' : '✓ Đăng video'}
                                  </span>
                                  <span className={acc.can_attach_cart ? 'text-emerald-700' : 'text-red-600'}>
                                    {acc.can_attach_cart ? '✓ Giỏ hàng' : '✕ Giỏ hàng'}
                                  </span>
                                  <span className={acc.can_live ? 'text-emerald-700' : 'text-ink-muted'}>
                                    {acc.can_live ? '✓ Live' : '✕ Live'}
                                  </span>
                                </div>
                              </div>
                              <div>
                                <span className="text-ink-muted">Thanh toán / Thuế:</span>
                                <div className="mt-0.5 font-medium text-ink">
                                  {formatComplianceStatus(acc.payment_status)} ·{' '}
                                  {formatComplianceStatus(acc.tax_status)}
                                </div>
                              </div>
                              <div>
                                <span className="text-ink-muted">Thiết bị định danh:</span>
                                <div className="mt-0.5 font-medium text-ink">
                                  {acc.device_model || 'Thiết bị tiêu chuẩn'}
                                </div>
                              </div>
                              <div>
                                <span className="text-ink-muted">Đồng bộ gần nhất:</span>
                                <div className="mt-0.5 font-medium text-ink">
                                  {acc.last_synced_at ? fmtRelativeTime(acc.last_synced_at) : 'Chưa đồng bộ'}
                                </div>
                              </div>
                            </div>

                            {acc.affiliate_frozen_reason && (
                              <div className="mt-2.5 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12px] text-red-700">
                                Cảnh báo khóa Affiliate: {acc.affiliate_frozen_reason}
                              </div>
                            )}

                            <div className="mt-3.5">
                              <div className="mb-2 flex items-center justify-between text-[12px] font-semibold text-ink-secondary">
                                <span className="inline-flex items-center gap-1.5">
                                  <Film className="h-3.5 w-3.5 text-ink-muted" />
                                  Video mới nhất trên kênh Shopee ({acc.recent_videos.length})
                                </span>
                                <span className="font-mono text-[11.5px] font-normal text-ink-muted">
                                  Lượt thích: {fmtCompact(acc.channel_total_likes)}
                                </span>
                              </div>

                              {acc.recent_videos.length === 0 ? (
                                <div className="rounded-lg border border-line bg-surface px-3 py-4 text-center text-[12px] text-ink-muted">
                                  Chưa có dữ liệu video đồng bộ từ kênh Shopee này.
                                </div>
                              ) : (
                                <div className="divide-y divide-line overflow-hidden rounded-lg border border-line bg-surface">
                                  {acc.recent_videos.map((v) => (
                                    <div
                                      key={v.post_id}
                                      className="flex items-center justify-between gap-3 px-3 py-2 text-[12px]"
                                    >
                                      <div className="flex min-w-0 items-center gap-2.5">
                                        <MediaThumb
                                          src={v.cover_url}
                                          alt={v.caption || v.post_id}
                                          className="h-10 w-8 shrink-0 rounded"
                                        />
                                        <div className="min-w-0">
                                          <div className="truncate font-medium text-ink">
                                            {v.caption || `Video #${v.post_id}`}
                                          </div>
                                          <div className="text-[11px] text-ink-muted">
                                            {v.products_count} SP gắn giỏ ·{' '}
                                            {v.posted_at ? fmtShortDateTime(v.posted_at) : '—'}
                                          </div>
                                        </div>
                                      </div>
                                      <div className="shrink-0 text-right font-mono text-[11.5px] tabular-nums text-ink-secondary">
                                        <div>{fmtCompact(v.views)} xem</div>
                                        <div className="text-ink-muted">{fmtCompact(v.likes)} lượt thích</div>
                                      </div>
                                    </div>
                                  ))}
                                </div>
                              )}
                            </div>
                          </div>
                        )}
                      </div>
                    )
                  })}
                </div>
              )}
            </div>
          ) : workspaceSubTab === 'tiktok' ? (
            <div className="flex flex-col gap-3" data-testid="admin-ws-tiktok-panel">
              <div className="text-[12.5px] text-ink-muted">
                Tổng kho video đã thu thập của khách:{' '}
                <strong className="font-mono font-semibold text-ink">
                  {fmtInt(workspaceQuery.data.summary.total_videos_count)}
                </strong>{' '}
                video trên{' '}
                <strong className="font-mono font-semibold text-ink">
                  {fmtInt(workspaceQuery.data.summary.tiktok_channels_count)}
                </strong>{' '}
                kênh TikTok nguồn.
              </div>
              {workspaceQuery.data.tiktok_channels.length === 0 ? (
                <EmptyState
                  icon={<Share2 className="h-5 w-5" />}
                  title="Khách hàng chưa theo dõi kênh TikTok nào"
                  detail="Các kênh TikTok nguồn khách đang quét sẽ xuất hiện tại đây."
                />
              ) : (
                <div className="divide-y divide-line overflow-hidden rounded-xl border border-line bg-surface">
                  {workspaceQuery.data.tiktok_channels.map((ch) => (
                    <div
                      key={ch.id}
                      className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-[12.5px]"
                    >
                      <div className="min-w-0">
                        <div className="font-semibold text-ink">
                          {ch.display_name || `@${ch.handle}`}
                        </div>
                        <div className="text-[12px] text-ink-muted">
                          @{ch.handle} · {fmtCompact(ch.follower_count)} follower
                        </div>
                      </div>
                      <div className="flex items-center gap-5 text-right font-mono text-[12px] tabular-nums">
                        <div>
                          <div className="font-semibold text-ink">
                            {fmtInt(ch.video_count_saved)} thu thập
                          </div>
                          <div className="text-[11.5px] text-ink-muted">
                            {fmtInt(ch.downloaded_video_count)} tải · {fmtInt(ch.mixed_video_count)} Mix
                          </div>
                        </div>
                        <div>
                          {ch.crawl_status === 'COMPLETED' ? (
                            <StatusText tone="success">Đã đồng bộ</StatusText>
                          ) : ch.crawl_status === 'FAILED' ? (
                            <StatusText tone="danger">Lỗi quét</StatusText>
                          ) : (
                            <StatusText tone="neutral">Chưa quét</StatusText>
                          )}
                          <div className="text-[11px] text-ink-muted">
                            {ch.last_crawled_at ? fmtRelativeTime(ch.last_crawled_at) : '—'}
                          </div>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          ) : (
            <div className="flex flex-col gap-4" data-testid="admin-ws-devices-panel">
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-line bg-surface-subtle/50 p-4">
                <div>
                  <div className="text-[12px] text-ink-muted">Gói dịch vụ hiện tại</div>
                  <div className="mt-0.5 text-[15px] font-semibold text-ink">
                    {workspaceQuery.data.user.plan_display_name} ({workspaceQuery.data.user.plan_code.toUpperCase()})
                  </div>
                  <div className="mt-0.5 text-[12px] text-ink-muted">
                    Thời hạn: {fmtDateOnly(workspaceQuery.data.user.plan_expires_at)} · Trạng thái:{' '}
                    {workspaceQuery.data.user.is_suspended ? 'Đang khóa' : 'Hoạt động'}
                  </div>
                </div>
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => {
                    const u = workspaceQuery.data!.user
                    openEditUser({
                      id: u.id,
                      email: u.email,
                      name: u.name,
                      role: u.role,
                      email_verified: u.email_verified,
                      plan_code: u.plan_code,
                      plan_display_name: u.plan_display_name,
                      plan_expires_at: u.plan_expires_at ?? null,
                      is_suspended: u.is_suspended,
                      created_at: u.created_at,
                      shopee_accounts_count: workspaceQuery.data!.summary.shopee_accounts_count,
                      tiktok_requests_used: 0,
                      shopee_requests_used: 0,
                      shopee_signs_used: 0,
                      publish_total_used: 0,
                      daily_api_units_limit: 0,
                      custom_limits: u.custom_limits ?? {},
                      abuse_flags: [],
                    })
                  }}
                >
                  Sửa gói &amp; khóa
                </Button>
              </div>

              {workspaceQuery.data.desktop_devices.length === 0 ? (
                <EmptyState
                  icon={<Laptop className="h-5 w-5" />}
                  title="Chưa kết nối App máy tính"
                  detail="Khi khách hàng kết nối ShopeeVideo.exe, máy tính sẽ hiển thị tại đây."
                />
              ) : (
                <div className="divide-y divide-line overflow-hidden rounded-xl border border-line bg-surface">
                  {workspaceQuery.data.desktop_devices.map((dev) => (
                    <div
                      key={dev.machine_id}
                      className="flex items-center justify-between gap-3 px-4 py-3 text-[12.5px]"
                    >
                      <div>
                        <div className="font-semibold text-ink">{dev.hostname || dev.machine_id}</div>
                        <div className="text-[11.5px] text-ink-muted">
                          {dev.os_label || 'Windows'} · v{dev.app_version || '3.0.0'}
                        </div>
                      </div>
                      <div className="text-right">
                        {dev.is_online ? (
                          <StatusText tone="success">Đã kết nối</StatusText>
                        ) : (
                          <StatusText tone="neutral">Mất kết nối</StatusText>
                        )}
                        <div className="text-[11px] text-ink-muted">
                          {dev.last_seen_at ? fmtRelativeTime(dev.last_seen_at) : '—'}
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      </SideSheet>

      {/* Hộp thoại xác nhận mở khóa UID */}
      <ConfirmDialog
        open={Boolean(releasingUid)}
        onOpenChange={(open) => {
          if (!open) setReleasingUid(null)
        }}
        title={`Mở khóa UID Shopee ${releasingUid?.spc_u || ''}?`}
        description="Hệ thống sẽ gỡ liên kết chủ cũ, hủy lịch đăng đang chờ của tài khoản này và cho phép tài khoản khác liên kết lại ngay lập tức."
        confirmLabel="Xác nhận mở khóa"
        danger
        loading={releaseUidMutation.isPending}
        onConfirm={() => void handleConfirmReleaseUid()}
      />
    </div>
  )
}
