import React, { useCallback, useEffect, useMemo, useState } from 'react'
import {
  AlertCircle,
  Bell,
  Edit3,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  Trash2,
  Upload,
  Users,
} from 'lucide-react'
import {
  useAccounts,
  useBulkCheckAccounts,
  useBulkDeleteAccounts,
  useDeleteAccount,
  useSyncAccount,
  type ShopeeAccountRow,
} from '@/api/queries/accounts'
import { useSettingsValues } from '@/api/queries/system'
import { useCustomerAuth } from '@/apps/customer/shell/CustomerAuthProvider'
import { useShellUI } from '@/apps/customer/shell/ShellUIProvider'
import { cn, fmtInt, fmtRelativeTime, fmtVnd } from '@/shared/format'
import { readLocationQuery } from '@/shared/router'
import { normalizeQuota } from '@/shared/types'
import {
  Button,
  ConfirmDialog,
  DataTable,
  Input,
  PageHeader,
  RowActionMenu,
  SectionPanel,
  Select,
  SelectionToolbar,
  StatusText,
  type ColumnSpec,
} from '@/shared/ui'
import AccountDetailDrawer from './drawer/AccountDetailDrawer'
import AccountFormModal, { formatAccountApiError } from './AccountFormModal'

type AccountFilter = 'ALL' | 'LIVE' | 'EXPIRED' | 'NO_CART'

export default function AccountsPage() {
  const { quota } = useCustomerAuth()
  const { pushToast, privacyMode } = useShellUI()
  const normQuota = normalizeQuota(quota)

  const accountsQuery = useAccounts(true)
  const settingsQuery = useSettingsValues(true)
  const deleteAccountMutation = useDeleteAccount()
  const bulkDeleteMutation = useBulkDeleteAccounts()
  const syncMutation = useSyncAccount()
  const bulkCheckMutation = useBulkCheckAccounts()

  const initialQuery = readLocationQuery(window.location.search, window.location.hash)

  const [filter, setFilter] = useState<AccountFilter>(() =>
    initialQuery.status === 'EXPIRED' ? 'EXPIRED' : 'ALL'
  )
  const [egressFilter, setEgressFilter] = useState<'ALL' | 'pc_tunnel' | 'proxy'>('ALL')
  const [search, setSearch] = useState(() => initialQuery.q || initialQuery.query || '')
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [syncingIds, setSyncingIds] = useState<Record<string, boolean>>({})

  // Modals & Detail Sheet
  const [formOpen, setFormOpen] = useState(false)
  const [formInitialMode, setFormInitialMode] = useState<'single' | 'bulk'>('single')
  const [editing, setEditing] = useState<ShopeeAccountRow | null>(null)
  const [detailId, setDetailId] = useState<string | null>(null)
  const [deleteTargetIds, setDeleteTargetIds] = useState<string[] | null>(null)

  useEffect(() => {
    const q = readLocationQuery(window.location.search, window.location.hash)
    if (q.status === 'EXPIRED') setFilter('EXPIRED')
    if (q.q || q.query) setSearch(q.q || q.query || '')
  }, [])

  const accounts = accountsQuery.data?.items ?? []

  const defaultDailyQuota = useMemo(() => {
    const v = settingsQuery.data?.values?.['publish.default_daily_quota']
    if (typeof v === 'number' && v > 0) return v
    return normQuota.dailyPublishPerAccount || 50
  }, [settingsQuery.data?.values, normQuota.dailyPublishPerAccount])

  const defaultPerfRange = useMemo<'2d' | '7d' | '30d'>(() => {
    const v = settingsQuery.data?.values?.['accounts.default_perf_range']
    if (v === '2d' || v === '7d' || v === '30d') return v
    if (v === 'yesterday') return '2d'
    return '7d'
  }, [settingsQuery.data?.values])

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    return accounts.filter((a) => {
      if (filter === 'LIVE' && a.cookie_status !== 'LIVE') return false
      if (
        filter === 'EXPIRED' &&
        a.cookie_status !== 'EXPIRED' &&
        a.cookie_status !== 'NO_SPC_ST' &&
        a.cookie_status !== 'ERROR'
      ) {
        return false
      }
      if (filter === 'NO_CART' && a.can_attach_cart !== false) return false
      if (egressFilter !== 'ALL' && a.egress_mode !== egressFilter) return false
      if (
        q &&
        !`${a.name} ${a.username} ${a.spc_u} ${a.affiliate_id}`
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
      (a) =>
        a.cookie_status === 'EXPIRED' ||
        a.cookie_status === 'NO_SPC_ST' ||
        a.cookie_status === 'ERROR'
    ).length
    const noCart = accounts.filter((a) => a.can_attach_cart === false).length
    const comm30 = accounts.reduce((sum, a) => sum + (a.net_commission_30d || 0), 0)
    return { total: accounts.length, live, expired, noCart, comm30 }
  }, [accounts])

  const hasActiveFilters =
    filter !== 'ALL' || egressFilter !== 'ALL' || search.trim() !== ''

  const resetFilters = () => {
    setFilter('ALL')
    setEgressFilter('ALL')
    setSearch('')
  }

  const openCreate = (mode: 'single' | 'bulk' = 'single') => {
    setEditing(null)
    setFormInitialMode(mode)
    setFormOpen(true)
  }

  const openEdit = useCallback((acc: ShopeeAccountRow) => {
    setEditing(acc)
    setFormInitialMode('single')
    setFormOpen(true)
  }, [])

  const handleSyncOne = useCallback(
    async (acc: ShopeeAccountRow) => {
      setSyncingIds((prev) => ({ ...prev, [acc.id]: true }))
      try {
        const res = await syncMutation.mutateAsync(acc.id)
        pushToast(
          res.cookie_status === 'LIVE' ? 'success' : 'warning',
          res.cookie_status === 'LIVE'
            ? `Đã đồng bộ "${acc.name || acc.username}"`
            : `Kiểm tra "${acc.name || acc.username}": Cookie đã hết hạn`
        )
      } catch (err) {
        pushToast('error', formatAccountApiError(err))
      } finally {
        setSyncingIds((prev) => {
          const next = { ...prev }
          delete next[acc.id]
          return next
        })
      }
    },
    [syncMutation, pushToast]
  )

  const handleBulkCheck = async () => {
    if (selectedIds.length === 0) return
    try {
      const res = await bulkCheckMutation.mutateAsync({ account_ids: selectedIds })
      pushToast('success', `Đã đồng bộ ${fmtInt(res.checked_count)} tài khoản Shopee.`)
      setSelectedIds([])
    } catch (err) {
      pushToast('error', formatAccountApiError(err))
    }
  }

  const handleConfirmDelete = async () => {
    if (!deleteTargetIds || deleteTargetIds.length === 0) return
    try {
      if (deleteTargetIds.length === 1) {
        const targetAcc = accounts.find((a) => a.id === deleteTargetIds[0])
        const res = await deleteAccountMutation.mutateAsync(deleteTargetIds[0])
        pushToast(
          'success',
          `Đã xóa tài khoản "${targetAcc?.name || targetAcc?.username || 'Shopee'}"${res.jobs_cancelled > 0 ? ` (hủy ${res.jobs_cancelled} lịch đăng đang chờ)` : ''}.`
        )
      } else {
        const res = await bulkDeleteMutation.mutateAsync({ account_ids: deleteTargetIds })
        pushToast(
          'success',
          `Đã xóa ${fmtInt(res.deleted_count)} tài khoản khỏi hệ thống.`
        )
      }
      setSelectedIds((prev) => prev.filter((id) => !deleteTargetIds.includes(id)))
      if (detailId && deleteTargetIds.includes(detailId)) {
        setDetailId(null)
      }
      setDeleteTargetIds(null)
    } catch (err) {
      pushToast('error', formatAccountApiError(err))
    }
  }

  const columns = useMemo<ColumnSpec<ShopeeAccountRow>[]>(
    () => [
      {
        id: 'name',
        header: 'Tài khoản',
        width: privacyMode ? '30%' : '23%',
        sortValue: (a) => a.name || a.username,
        cell: (a) => (
          <div className="min-w-0" data-testid={`account-row-open-${a.id}`}>
            <div className="flex items-center gap-1.5">
              <span className="truncate font-semibold text-ink">
                {a.name || a.username || 'Tài khoản Shopee'}
              </span>
              {a.unread_notifications > 0 && (
                <span
                  title={`${a.unread_notifications} thông báo chưa đọc`}
                  className="inline-flex shrink-0 items-center gap-0.5 font-mono text-[11px] font-semibold text-brand tabular-nums"
                >
                  <Bell className="h-3 w-3" />
                  {a.unread_notifications}
                </span>
              )}
            </div>
            <div className="mt-0.5 truncate text-[12px] text-ink-muted">
              {a.username ? `@${a.username}` : 'Chưa đồng bộ'}
            </div>
          </div>
        ),
      },
      {
        id: 'status',
        header: 'Cookie',
        width: privacyMode ? '20%' : '14%',
        sortValue: (a) => a.cookie_status,
        cell: (a) => {
          const isSyncing = Boolean(syncingIds[a.id])
          if (isSyncing) {
            return (
              <div className="min-w-0">
                <StatusText tone="info">Đang đồng bộ...</StatusText>
              </div>
            )
          }
          const isLive = a.cookie_status === 'LIVE'
          const isUnverified = a.cookie_status === 'UNVERIFIED' || a.cookie_status === 'UNKNOWN'
          return (
            <div className="min-w-0">
              <StatusText tone={isLive ? 'success' : isUnverified ? 'warning' : 'danger'}>
                <span data-testid={`account-cookie-status-${a.id}`}>
                  {isLive ? 'Hoạt động' : isUnverified ? 'Chưa kiểm tra' : 'Hết hạn'}
                </span>
              </StatusText>
              <div className="mt-0.5 truncate text-[11.5px] text-ink-muted">
                {isLive
                  ? fmtRelativeTime(a.last_synced_at || a.last_checked_at)
                  : isUnverified
                    ? 'Chưa kiểm tra'
                    : 'Cần cập nhật'}
              </div>
            </div>
          )
        },
      },
      {
        id: 'permissions',
        header: 'Quyền',
        width: privacyMode ? '20%' : '14%',
        cell: (a) => (
          <div className="flex min-w-0 flex-col gap-0.5 text-[12px]" data-testid={`account-cart-badge-${a.id}`}>
            <span
              className={cn(
                'truncate font-medium',
                a.can_post_video ? 'text-emerald-700' : 'text-red-600'
              )}
            >
              {a.can_post_video ? '✓ Đăng video' : '✕ Đăng video'}
            </span>
            <span
              className={cn(
                'truncate font-medium',
                a.can_attach_cart === true ? 'text-emerald-700' : 'text-red-600'
              )}
            >
              {a.can_attach_cart === true ? '✓ Giỏ hàng' : '✕ Giỏ hàng'}
            </span>
          </div>
        ),
      },
      {
        id: 'network',
        header: 'Proxy / IP',
        width: privacyMode ? '20%' : '14%',
        cell: (a) => (
          <div
            className="min-w-0 text-[12px]"
            title={
              a.egress_mode === 'proxy' && a.proxy_url
                ? `${a.proxy_url}${a.proxy_ip ? ` · IP ${a.proxy_ip}` : ''}`
                : a.proxy_ip || 'No proxy'
            }
          >
            <div className="truncate font-medium text-ink-secondary">
              {a.egress_mode === 'proxy' ? 'Proxy' : 'No proxy'}
            </div>
            <div className="truncate font-mono text-[11.5px] text-ink-muted tabular-nums">
              {a.proxy_ip || '—'}
            </div>
          </div>
        ),
      },
      ...(!privacyMode
        ? [
            {
              id: 'videos',
              header: 'Đơn / Video',
              width: '12%',
              sortValue: (a: ShopeeAccountRow) => a.orders_30d,
              cell: (a: ShopeeAccountRow) => (
                <div className="font-mono tabular-nums" data-testid={`account-perf-${a.id}`}>
                  <div className="font-semibold text-ink">{fmtInt(a.orders_30d)} đơn</div>
                  <div className="text-[11.5px] text-ink-muted">{fmtInt(a.channel_video_count)} video</div>
                </div>
              ),
            },
            {
              id: 'commission',
              header: 'Hoa hồng',
              width: '13%',
              sortValue: (a: ShopeeAccountRow) => a.net_commission_30d,
              cell: (a: ShopeeAccountRow) => (
                <div className="font-mono tabular-nums">
                  <div className="font-semibold text-emerald-700">{fmtVnd(a.net_commission_30d)}</div>
                  <div className="text-[11.5px] text-ink-muted">GMV {fmtVnd(a.gmv_30d)}</div>
                </div>
              ),
            },
          ]
        : []),
      {
        id: 'actions',
        header: 'Thao tác',
        align: 'center',
        width: '92px',
        cell: (a) => {
          const isSyncing = Boolean(syncingIds[a.id])
          return (
            <div
              className="flex items-center justify-center gap-1"
              onClick={(e) => e.stopPropagation()}
            >
              <Button
                size="sm"
                variant="ghost"
                loading={isSyncing}
                disabled={isSyncing}
                title="Đồng bộ trạng thái & hiệu suất"
                aria-label={`Đồng bộ ${a.name || a.username}`}
                data-testid={`account-sync-btn-${a.id}`}
                onClick={() => void handleSyncOne(a)}
                className="w-8 px-0"
              >
                <RefreshCw className="h-3.5 w-3.5" />
              </Button>
              <RowActionMenu
                items={[
                  {
                    label: 'Chỉnh sửa',
                    icon: <Edit3 className="h-3.5 w-3.5" />,
                    onClick: () => openEdit(a),
                  },
                  {
                    label: 'Xóa tài khoản',
                    icon: <Trash2 className="h-3.5 w-3.5" />,
                    danger: true,
                    onClick: () => setDeleteTargetIds([a.id]),
                  },
                ]}
              />
            </div>
          )
        },
      },
    ],
    [privacyMode, syncingIds, handleSyncOne, openEdit]
  )

  return (
    <div className="flex flex-col gap-5 pb-10">
      <PageHeader
        title="Tài khoản Shopee"
        count={accounts.length}
        subtitle="Quản lý tài khoản Shopee, Cookie, Proxy và hiệu suất bán hàng."
        actions={
          <>
            {!privacyMode && (
              <div className="flex items-center gap-2 rounded-lg border border-line bg-surface px-3 py-1.5 text-[12.5px]">
                <span className="text-ink-muted">Hoa hồng 30 ngày:</span>
                <span className="font-mono font-semibold text-emerald-700 tabular-nums">
                  {fmtVnd(stats.comm30)}
                </span>
              </div>
            )}
            <Button
              variant="secondary"
              data-testid="accounts-bulk-import-btn"
              onClick={() => openCreate('bulk')}
            >
              <Upload className="h-3.5 w-3.5" /> Nhập hàng loạt
            </Button>
            <Button
              variant="primary"
              data-testid="accounts-add-btn"
              onClick={() => openCreate('single')}
            >
              <Plus className="h-3.5 w-3.5" /> Thêm tài khoản
            </Button>
          </>
        }
      />

      {accountsQuery.isError && (
        <div
          data-testid="accounts-load-error"
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-[13px] text-red-700"
        >
          <div className="flex items-center gap-2">
            <AlertCircle className="h-4 w-4 shrink-0" />
            <span>
              Không thể tải danh sách tài khoản Shopee ({formatAccountApiError(accountsQuery.error)}).
            </span>
          </div>
          <Button
            size="sm"
            variant="secondary"
            onClick={() => void accountsQuery.refetch()}
          >
            <RefreshCw className="h-3.5 w-3.5" /> Thử lại
          </Button>
        </div>
      )}

      <SectionPanel
        selectionBar={
          selectedIds.length > 0 ? (
            <SelectionToolbar
              count={selectedIds.length}
              label="tài khoản"
              onClear={() => setSelectedIds([])}
            >
              <Button
                size="sm"
                variant="primary"
                loading={bulkCheckMutation.isPending}
                onClick={() => void handleBulkCheck()}
              >
                <RefreshCw className="h-3.5 w-3.5" /> Đồng bộ
              </Button>
              <Button
                size="sm"
                variant="danger"
                onClick={() => setDeleteTargetIds(selectedIds)}
              >
                <Trash2 className="h-3.5 w-3.5" /> Xóa đã chọn
              </Button>
            </SelectionToolbar>
          ) : undefined
        }
        toolbar={
          <div className="flex w-full flex-wrap items-center gap-2 lg:flex-nowrap">
            <div className="relative min-w-[200px] flex-1">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-muted" />
              <Input
                data-testid="accounts-search-input"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Tìm tên tài khoản, @username, UID..."
                className="pl-9"
              />
            </div>

            <Select
              data-testid="accounts-status-filter"
              value={filter}
              onChange={(e) => setFilter(e.target.value as AccountFilter)}
              className="w-44 shrink-0"
            >
              <option value="ALL">Tất cả ({accounts.length})</option>
              <option value="LIVE">Hoạt động ({stats.live})</option>
              <option value="EXPIRED">Hết hạn ({stats.expired})</option>
              <option value="NO_CART">Không có giỏ ({stats.noCart})</option>
            </Select>

            <Select
              data-testid="accounts-egress-filter"
              value={egressFilter}
              onChange={(e) => setEgressFilter(e.target.value as 'ALL' | 'pc_tunnel' | 'proxy')}
              className="w-36 shrink-0"
            >
              <option value="ALL">Mạng / Proxy</option>
              <option value="pc_tunnel">No proxy</option>
              <option value="proxy">Có Proxy</option>
            </Select>

            <Button
              variant="secondary"
              disabled={!hasActiveFilters}
              onClick={resetFilters}
              className="shrink-0"
            >
              <RotateCcw className="h-3.5 w-3.5" /> Đặt lại
            </Button>
          </div>
        }
      >
        <DataTable
          columns={columns}
          data={filtered}
          getRowId={(a) => a.id}
          loading={accountsQuery.isPending}
          selectable
          selectedIds={selectedIds}
          onSelectedChange={setSelectedIds}
          onRowClick={(a) => setDetailId(a.id)}
          minWidth="740px"
          emptyIcon={<Users className="h-5 w-5" />}
          emptyTitle={hasActiveFilters ? 'Không tìm thấy tài khoản phù hợp' : 'Chưa có tài khoản Shopee nào'}
          emptyDetail={
            hasActiveFilters
              ? 'Thử xóa bộ lọc tìm kiếm hoặc chọn trạng thái khác.'
              : 'Thêm tài khoản Shopee đầu tiên để bắt đầu quản lý video và lên lịch đăng.'
          }
          emptyAction={
            <Button variant="primary" size="sm" onClick={() => openCreate('single')}>
              <Plus className="h-3.5 w-3.5" /> Thêm tài khoản đầu tiên
            </Button>
          }
        />
      </SectionPanel>

      <AccountFormModal
        open={formOpen}
        onOpenChange={setFormOpen}
        editing={editing}
        initialMode={formInitialMode}
        defaultDailyQuota={defaultDailyQuota}
        defaultPerfRange={defaultPerfRange}
      />

      <AccountDetailDrawer
        accountId={detailId}
        open={Boolean(detailId)}
        onOpenChange={(open) => {
          if (!open) setDetailId(null)
        }}
      />

      <ConfirmDialog
        open={Boolean(deleteTargetIds?.length)}
        onOpenChange={(open) => {
          if (!open) setDeleteTargetIds(null)
        }}
        title={`Xóa ${deleteTargetIds?.length || 0} tài khoản Shopee?`}
        description="Xóa tài khoản khỏi phần mềm. Các video đã đăng trên Shopee vẫn được giữ nguyên."
        confirmLabel="Xóa tài khoản"
        loading={deleteAccountMutation.isPending || bulkDeleteMutation.isPending}
        onConfirm={handleConfirmDelete}
      />
    </div>
  )
}
