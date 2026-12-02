import React, { useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import {
  CheckCircle2,
  Edit3,
  Eye,
  Plus,
  RefreshCw,
  Search,
  ShieldCheck,
  Trash2,
  Upload,
  XCircle,
} from 'lucide-react'
import {
  ACCOUNTS_QUERY_KEYS,
  useAccounts,
  useBulkCheckAccounts,
  useBulkDeleteAccounts,
  useCheckLiveAccount,
  useDeleteAccount,
  useSyncAccount,
  useUpdateAccount,
  type ShopeeAccountRow,
} from '@/api/queries/accounts'
import { useAuth } from '@/shared/authContext'
import { cn, fmtInt, fmtVnd } from '@/shared/format'
import { readLocationQuery } from '@/shared/router'
import { normalizeQuota } from '@/shared/types'
import {
  Button,
  ConfirmDialog,
  DataTable,
  Input,
  KpiStrip,
  PageHeader,
  RowActionMenu,
  SectionPanel,
  SegmentedControl,
  Select,
  SelectionToolbar,
  StatusText,
  Switch,
  type ColumnSpec,
} from '@/components/ui'
import AccountDetailDrawer from './accounts/AccountDetailDrawer'
import AccountFormModal, { formatAccountApiError } from './accounts/AccountFormModal'

type AccountFilter = 'ALL' | 'LIVE' | 'EXPIRED' | 'NO_CART'

function cookieBadge(status: ShopeeAccountRow['cookie_status']) {
  switch (status) {
    case 'LIVE':
      return { label: 'Sống', tone: 'success' as const }
    case 'EXPIRED':
      return { label: 'Hết hạn', tone: 'danger' as const }
    case 'NO_SPC_ST':
      return { label: 'Thiếu SPC_ST', tone: 'danger' as const }
    case 'ERROR':
      return { label: 'Lỗi', tone: 'danger' as const }
    case 'UNVERIFIED':
      return { label: 'Chưa kiểm tra', tone: 'warning' as const }
    default:
      return { label: 'Chưa kiểm tra', tone: 'neutral' as const }
  }
}

export default function AccountsPage() {
  const qc = useQueryClient()
  const { pushToast, quota, privacyMode } = useAuth()
  const normQuota = normalizeQuota(quota)

  const accountsQuery = useAccounts(true)
  const updateAccountMutation = useUpdateAccount()
  const deleteAccountMutation = useDeleteAccount()
  const bulkDeleteMutation = useBulkDeleteAccounts()
  const checkLiveMutation = useCheckLiveAccount()
  const syncMutation = useSyncAccount()
  const bulkCheckMutation = useBulkCheckAccounts()

  const [filter, setFilter] = useState<AccountFilter>('ALL')
  const [egressFilter, setEgressFilter] = useState<'ALL' | 'pc_tunnel' | 'proxy'>('ALL')
  const [search, setSearch] = useState(
    () => readLocationQuery(window.location.search, window.location.hash).q || ''
  )
  const [selectedIds, setSelectedIds] = useState<string[]>([])

  // Modals & Detail Drawer
  const [formOpen, setFormOpen] = useState(false)
  const [formInitialMode, setFormInitialMode] = useState<'single' | 'bulk'>('single')
  const [editing, setEditing] = useState<ShopeeAccountRow | null>(null)
  const [detailId, setDetailId] = useState<string | null>(null)
  const [deleteTargets, setDeleteTargets] = useState<ShopeeAccountRow[] | null>(null)

  const accounts = accountsQuery.data?.items ?? []

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    return accounts.filter((a) => {
      if (filter === 'LIVE' && a.cookie_status !== 'LIVE') return false
      if (filter === 'EXPIRED' && a.cookie_status !== 'EXPIRED' && a.cookie_status !== 'NO_SPC_ST') {
        return false
      }
      if (filter === 'NO_CART' && a.can_attach_cart !== false) return false
      if (egressFilter !== 'ALL' && a.egress_mode !== egressFilter) return false
      if (
        q &&
        !`${a.name} ${a.username} ${a.spc_u} ${a.group_name} ${a.affiliate_id}`
          .toLowerCase()
          .includes(q)
      ) {
        return false
      }
      return true
    })
  }, [accounts, filter, egressFilter, search])

  const stats = useMemo(() => {
    const live = accounts.filter((a) => a.cookie_status === 'LIVE').length
    const expired = accounts.filter(
      (a) => a.cookie_status === 'EXPIRED' || a.cookie_status === 'NO_SPC_ST'
    ).length
    const canCart = accounts.filter((a) => a.can_attach_cart === true).length
    const noCart = accounts.filter((a) => a.can_attach_cart === false).length
    const comm30 = accounts.reduce((sum, a) => sum + (a.net_commission_30d || 0), 0)
    return { total: accounts.length, live, expired, canCart, noCart, comm30 }
  }, [accounts])

  const openCreate = (mode: 'single' | 'bulk' = 'single') => {
    setEditing(null)
    setFormInitialMode(mode)
    setFormOpen(true)
  }

  const openEdit = (acc: ShopeeAccountRow) => {
    setEditing(acc)
    setFormInitialMode('single')
    setFormOpen(true)
  }

  const handleToggleEnabled = async (acc: ShopeeAccountRow, nextEnabled: boolean) => {
    try {
      await updateAccountMutation.mutateAsync({
        accountId: acc.id,
        body: { enabled: nextEnabled },
      })
      pushToast('success', `${nextEnabled ? 'Đã bật' : 'Đã tắt'} tài khoản "${acc.name}"`)
    } catch (err) {
      pushToast('error', formatAccountApiError(err))
    }
  }

  const handleCheckLive = async (acc: ShopeeAccountRow) => {
    try {
      const res = await checkLiveMutation.mutateAsync(acc.id)
      const info = cookieBadge(res.cookie_status)
      pushToast(
        res.cookie_status === 'LIVE' ? 'success' : 'warning',
        `Kiểm tra "${acc.name}": ${info.label}`
      )
    } catch (err) {
      pushToast('error', formatAccountApiError(err))
    }
  }

  const handleSync = async (acc: ShopeeAccountRow) => {
    try {
      const res = await syncMutation.mutateAsync(acc.id)
      const info = cookieBadge(res.cookie_status)
      pushToast(
        res.cookie_status === 'LIVE' ? 'success' : 'warning',
        `Đã đồng bộ "${acc.name}" (${info.label})`
      )
    } catch (err) {
      pushToast('error', formatAccountApiError(err))
    }
  }

  const handleBulkCheck = async () => {
    if (selectedIds.length === 0) return
    try {
      const res = await bulkCheckMutation.mutateAsync({ account_ids: selectedIds })
      pushToast('success', `Đã kiểm tra hàng loạt ${res.checked_count} tài khoản Shopee.`)
      setSelectedIds([])
    } catch (err) {
      pushToast('error', formatAccountApiError(err))
    }
  }

  const handleConfirmDelete = async () => {
    if (!deleteTargets || deleteTargets.length === 0) return
    try {
      if (deleteTargets.length === 1) {
        const res = await deleteAccountMutation.mutateAsync(deleteTargets[0].id)
        pushToast(
          'success',
          `Đã xóa "${deleteTargets[0].name}"${res.jobs_cancelled > 0 ? ` (hủy ${res.jobs_cancelled} lịch đăng đang chờ)` : ''}.`
        )
      } else {
        const ids = deleteTargets.map((a) => a.id)
        const res = await bulkDeleteMutation.mutateAsync({ account_ids: ids })
        pushToast(
          'success',
          `Đã xóa ${res.deleted_count} tài khoản${res.jobs_cancelled > 0 ? ` (hủy ${res.jobs_cancelled} lịch đăng đang chờ)` : ''}.`
        )
      }
      setSelectedIds((prev) => prev.filter((id) => !deleteTargets.some((t) => t.id === id)))
      setDeleteTargets(null)
    } catch (err) {
      pushToast('error', formatAccountApiError(err))
    }
  }

  const columns: ColumnSpec<ShopeeAccountRow>[] = [
    {
      id: 'account',
      header: 'Tài khoản Shopee',
      cell: (row) => (
        <button
          type="button"
          data-testid={`account-row-open-${row.id}`}
          onClick={() => setDetailId(row.id)}
          className="flex min-w-0 flex-col text-left group"
        >
          <span className="truncate font-semibold text-ink group-hover:text-brand">
            {row.name || row.username || `UID ${row.spc_u}`}
          </span>
          <span className="mt-0.5 flex flex-wrap items-center gap-1.5 font-mono text-[11.5px] text-ink-muted">
            <span>UID: {row.spc_u}</span>
            {row.username && <span>· @{row.username}</span>}
            {row.group_name && (
              <span className="rounded bg-surface-subtle px-1.5 py-0.2 font-sans text-[11px] text-ink-secondary">
                {row.group_name}
              </span>
            )}
          </span>
        </button>
      ),
    },
    {
      id: 'cookie',
      header: 'Cookie',
      cell: (row) => {
        const info = cookieBadge(row.cookie_status)
        return (
          <StatusText tone={info.tone}>
            <span data-testid={`account-cookie-status-${row.id}`}>{info.label}</span>
          </StatusText>
        )
      },
    },
    {
      id: 'cart',
      header: 'Giỏ hàng',
      cell: (row) => {
        if (row.can_attach_cart === true) {
          return (
            <span
              data-testid={`account-cart-badge-${row.id}`}
              className="inline-flex items-center gap-1 rounded-md bg-emerald-50 px-2 py-0.5 text-[12px] font-semibold text-emerald-700"
            >
              <CheckCircle2 className="h-3.5 w-3.5" />
              Giỏ hàng
            </span>
          )
        }
        if (row.can_attach_cart === false) {
          return (
            <span
              data-testid={`account-cart-badge-${row.id}`}
              className="inline-flex items-center gap-1 rounded-md bg-red-50 px-2 py-0.5 text-[12px] font-semibold text-red-600"
            >
              <XCircle className="h-3.5 w-3.5" />
              Khóa giỏ
            </span>
          )
        }
        return <span className="text-[12px] text-ink-muted">Chưa kiểm tra</span>
      },
    },
    {
      id: 'perf',
      header: 'Đơn 30d / Hoa hồng',
      align: 'right',
      cell: (row) => (
        <div className="font-mono text-[12.5px] tabular-nums" data-testid={`account-perf-${row.id}`}>
          {privacyMode ? (
            <>
              <div className="font-semibold text-ink-muted">•••</div>
              <div className="text-[11.5px] text-ink-faint">Đã ẩn</div>
            </>
          ) : (
            <>
              <div className="font-semibold text-ink">{fmtInt(row.orders_30d)} đơn</div>
              <div className="text-[11.5px] text-emerald-700">{fmtVnd(row.net_commission_30d)}</div>
            </>
          )}
        </div>
      ),
    },
    {
      id: 'quota',
      header: 'Đăng hôm nay',
      align: 'right',
      cell: (row) => (
        <span className="font-mono text-[12.5px] font-medium text-ink tabular-nums">
          {fmtInt(row.published_today)} / {fmtInt(row.daily_quota)}
        </span>
      ),
    },
    {
      id: 'egress',
      header: 'Chế độ mạng',
      cell: (row) => (
        <span
          className={cn(
            'inline-flex rounded-md px-2 py-0.5 text-[11.5px] font-medium',
            row.egress_mode === 'proxy'
              ? 'bg-amber-50 text-amber-800'
              : 'bg-surface-subtle text-ink-secondary'
          )}
        >
          {row.egress_mode === 'proxy' ? 'Proxy' : 'PC Tunnel'}
        </span>
      ),
    },
    {
      id: 'enabled',
      header: 'Bật/Tắt',
      align: 'center',
      cell: (row) => (
        <Switch
          checked={row.enabled}
          onChange={(next) => void handleToggleEnabled(row, next)}
          label={`Bật tài khoản ${row.name}`}
        />
      ),
    },
    {
      id: 'actions',
      header: '',
      align: 'right',
      width: '52px',
      cell: (row) => (
        <RowActionMenu
          items={[
            {
              label: 'Xem chi tiết (5 tab)',
              icon: <Eye className="h-3.5 w-3.5" />,
              onClick: () => setDetailId(row.id),
            },
            {
              label: 'Kiểm tra sống',
              icon: <ShieldCheck className="h-3.5 w-3.5" />,
              onClick: () => void handleCheckLive(row),
            },
            {
              label: 'Đồng bộ tài khoản',
              icon: <RefreshCw className="h-3.5 w-3.5" />,
              onClick: () => void handleSync(row),
            },
            {
              label: 'Chỉnh sửa',
              icon: <Edit3 className="h-3.5 w-3.5" />,
              onClick: () => openEdit(row),
            },
            {
              label: 'Xóa tài khoản',
              icon: <Trash2 className="h-3.5 w-3.5" />,
              danger: true,
              onClick: () => setDeleteTargets([row]),
            },
          ]}
        />
      ),
    },
  ]

  return (
    <div className="flex flex-col gap-4" data-testid="accounts-page">
      <PageHeader
        title="Tài khoản Shopee"
        subtitle={`Quản lý Cookie Mobile (SPC_ST), quyền Giỏ hàng / Khóa giỏ và hồ sơ thiết bị 3-Layer 76B cố định (${stats.total}/${normQuota.maxShopeeAccounts} acc).`}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="secondary"
              size="sm"
              data-testid="bulk-import"
              onClick={() => openCreate('bulk')}
            >
              <Upload className="h-3.5 w-3.5" />
              Nhập hàng loạt
            </Button>
            <Button
              variant="ghost"
              size="sm"
              loading={accountsQuery.isFetching}
              onClick={() => void qc.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEYS.list })}
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Làm mới
            </Button>
            <Button
              variant="primary"
              size="sm"
              data-testid="accounts-add-btn"
              onClick={() => openCreate('single')}
            >
              <Plus className="h-3.5 w-3.5" />
              Thêm tài khoản
            </Button>
          </div>
        }
      />

      <KpiStrip
        items={[
          {
            label: 'Tổng tài khoản',
            value: `${fmtInt(stats.total)} / ${fmtInt(normQuota.maxShopeeAccounts)}`,
            sub: `Gói ${normQuota.displayName}`,
          },
          {
            label: 'Cookie đang sống',
            value: fmtInt(stats.live),
            sub: stats.expired > 0 ? `${stats.expired} hết hạn` : 'Ổn định',
            tone: stats.expired > 0 ? 'warning' : 'success',
          },
          {
            label: 'Giỏ hàng / Khóa giỏ',
            value: `${fmtInt(stats.canCart)} / ${fmtInt(stats.noCart)}`,
            sub: 'Quyền gắn sản phẩm',
            tone: stats.noCart > 0 ? 'warning' : 'neutral',
          },
          {
            label: 'Hoa hồng thực nhận 30d',
            value: privacyMode ? '•••' : fmtVnd(stats.comm30),
            sub: privacyMode ? 'Chế độ riêng tư đang bật' : 'Tổng toàn bộ kênh',
            tone: privacyMode ? 'neutral' : 'success',
          },
        ]}
      />

      <SectionPanel
        title="Danh sách tài khoản Shopee"
        subtitle={`Hiển thị ${fmtInt(filtered.length)} / ${fmtInt(accounts.length)} tài khoản`}
        toolbar={
          <div className="flex flex-wrap items-center gap-2">
            <SegmentedControl
              value={filter}
              onChange={(v) => setFilter(v)}
              options={[
                { value: 'ALL', label: `Tất cả (${stats.total})` },
                { value: 'LIVE', label: `Sống (${stats.live})` },
                { value: 'EXPIRED', label: `Hết hạn (${stats.expired})` },
                { value: 'NO_CART', label: `Khóa giỏ (${stats.noCart})` },
              ]}
            />
            <Select
              aria-label="Lọc chế độ mạng"
              value={egressFilter}
              onChange={(e) => setEgressFilter(e.target.value as 'ALL' | 'pc_tunnel' | 'proxy')}
              className="w-36"
            >
              <option value="ALL">Mọi mạng</option>
              <option value="pc_tunnel">PC Tunnel</option>
              <option value="proxy">Proxy</option>
            </Select>
            <div className="relative w-56">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-faint" />
              <Input
                type="text"
                data-testid="accounts-search-input"
                placeholder="Tìm tên, UID, nhóm..."
                className="pl-9"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
            </div>
          </div>
        }
      >
        <SelectionToolbar count={selectedIds.length} onClear={() => setSelectedIds([])}>
          <div className="flex items-center gap-2">
            <Button
              size="sm"
              variant="secondary"
              data-testid="bulk-check"
              loading={bulkCheckMutation.isPending}
              onClick={() => void handleBulkCheck()}
            >
              <ShieldCheck className="h-3.5 w-3.5" />
              Kiểm tra hàng loạt
            </Button>
            <Button
              size="sm"
              variant="danger"
              data-testid="bulk-delete"
              onClick={() =>
                setDeleteTargets(accounts.filter((a) => selectedIds.includes(a.id)))
              }
            >
              <Trash2 className="h-3.5 w-3.5" />
              Xóa hàng loạt
            </Button>
          </div>
        </SelectionToolbar>

        <DataTable
          columns={columns}
          data={filtered}
          getRowId={(r) => r.id}
          selectable
          selectedIds={selectedIds}
          onSelectedChange={setSelectedIds}
          loading={accountsQuery.isPending}
          emptyTitle="Chưa có tài khoản Shopee nào"
        />
      </SectionPanel>

      <AccountFormModal
        open={formOpen}
        onOpenChange={setFormOpen}
        editing={editing}
        initialMode={formInitialMode}
        defaultDailyQuota={normQuota.dailyPublishPerAccount}
      />

      <AccountDetailDrawer
        accountId={detailId}
        open={Boolean(detailId)}
        onOpenChange={(open) => {
          if (!open) setDetailId(null)
        }}
      />

      <ConfirmDialog
        open={Boolean(deleteTargets && deleteTargets.length > 0)}
        onOpenChange={(open) => {
          if (!open) setDeleteTargets(null)
        }}
        title={
          deleteTargets && deleteTargets.length > 1
            ? `Xóa ${deleteTargets.length} tài khoản Shopee?`
            : `Xóa tài khoản "${deleteTargets?.[0]?.name || ''}"?`
        }
        description="Hành động này sẽ hủy toàn bộ lịch đăng bài đang chờ (QUEUED/SCHEDULED) của tài khoản và kích hoạt thời gian chờ (cooldown) 24 giờ trước khi người dùng khác có thể gắn lại UID Shopee này."
        confirmLabel="Xác nhận xóa"
        danger
        loading={deleteAccountMutation.isPending || bulkDeleteMutation.isPending}
        onConfirm={handleConfirmDelete}
      />
    </div>
  )
}
