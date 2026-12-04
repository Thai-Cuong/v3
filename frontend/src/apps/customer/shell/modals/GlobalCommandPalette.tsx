import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import {
  ArrowRight,
  CalendarClock,
  Clapperboard,
  EyeOff,
  Film,
  LayoutDashboard,
  LoaderCircle,
  ScrollText,
  Search,
  Settings,
  Share2,
  Sparkles,
  Users,
  X,
} from 'lucide-react'
import { useCommandSearch } from '@/api/queries/system'
import { cn, fmtInt } from '@/shared/format'
import type { NavRoute } from '@/shared/types'
import { useShellUI } from '../ShellUIProvider'

interface QuickNavItem {
  id: NavRoute
  label: string
  description: string
  icon: typeof LayoutDashboard
}

const QUICK_NAV_ITEMS: QuickNavItem[] = [
  { id: 'dashboard', label: 'Tổng quan', description: 'Tình hình hoạt động và cảnh báo', icon: LayoutDashboard },
  { id: 'accounts', label: 'Tài khoản Shopee', description: 'Quản lý Cookie, Proxy và quyền tài khoản', icon: Users },
  { id: 'channels', label: 'Kênh TikTok', description: 'Thêm và quét video từ kênh TikTok', icon: Share2 },
  { id: 'library', label: 'Thư viện video', description: 'Xem, lọc và tải file MP4 về máy', icon: Film },
  { id: 'matching', label: 'Ghép sản phẩm', description: 'Tìm và ghép sản phẩm Shopee vào giỏ', icon: Search },
  { id: 'studio', label: 'Mix video', description: 'Mix video chống trùng hàng loạt', icon: Clapperboard },
  { id: 'publishing', label: 'Lịch đăng', description: 'Tạo bài đăng, lịch tự động và nhập Excel', icon: CalendarClock },
  { id: 'logs', label: 'Nhật ký', description: 'Xem lịch sử hoạt động và lỗi', icon: ScrollText },
  { id: 'settings', label: 'Cài đặt', description: 'Cài đặt mặc định của phần mềm', icon: Settings },
]

interface PaletteEntry {
  id: string
  group: string
  title: string
  subtitle: string
  icon: typeof Search
  action: () => void
}

export function GlobalCommandPalette() {
  const {
    commandOpen,
    setCommandOpen,
    navigate,
    openDesktopModal,
    openQuotaModal,
    privacyMode,
    togglePrivacyMode,
    pushToast,
  } = useShellUI()
  const [query, setQuery] = useState('')
  const [debouncedQuery, setDebouncedQuery] = useState('')
  const [activeIdx, setActiveIdx] = useState(0)
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null
      const isInput =
        target &&
        (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT' || target.isContentEditable)
      if (!isInput && e.key === '/') {
        e.preventDefault()
        setCommandOpen(true)
      } else if ((e.ctrlKey || e.metaKey || e.altKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setCommandOpen((v) => !v)
      } else if (e.key === 'Escape') {
        setCommandOpen(false)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [setCommandOpen])

  useEffect(() => {
    if (!commandOpen) {
      setDebouncedQuery('')
      setActiveIdx(0)
      return
    }
    const focusTimer = window.setTimeout(() => inputRef.current?.focus(), 20)
    const debounceTimer = window.setTimeout(() => {
      setDebouncedQuery(query.trim())
    }, 220)
    return () => {
      window.clearTimeout(focusTimer)
      window.clearTimeout(debounceTimer)
    }
  }, [query, commandOpen])

  const searchQuery = useCommandSearch(debouncedQuery, commandOpen)
  const remoteResults = searchQuery.data

  const closeAndReset = useCallback(() => {
    setCommandOpen(false)
    setQuery('')
    setDebouncedQuery('')
    setActiveIdx(0)
  }, [setCommandOpen])

  const entries = useMemo<PaletteEntry[]>(() => {
    const q = query.trim().toLowerCase()
    const list: PaletteEntry[] = []

    QUICK_NAV_ITEMS.forEach((item) => {
      if (!q || item.label.toLowerCase().includes(q) || item.description.toLowerCase().includes(q)) {
        list.push({
          id: `page_${item.id}`,
          group: 'Chuyển trang nhanh',
          title: item.label,
          subtitle: item.description,
          icon: item.icon,
          action: () => {
            navigate(item.id)
            closeAndReset()
          },
        })
      }
    })

    const quickActions: PaletteEntry[] = [
      {
        id: 'act_desktop',
        group: 'Thao tác nhanh',
        title: 'Kết nối App máy tính',
        subtitle: 'Xem trạng thái hoặc kết nối máy tính mới',
        icon: Sparkles,
        action: () => {
          closeAndReset()
          openDesktopModal()
        },
      },
      {
        id: 'act_quota',
        group: 'Thao tác nhanh',
        title: 'Xem gói dịch vụ',
        subtitle: 'Kiểm tra giới hạn tài khoản và lượt đăng hôm nay',
        icon: Sparkles,
        action: () => {
          closeAndReset()
          openQuotaModal()
        },
      },
      {
        id: 'act_privacy',
        group: 'Thao tác nhanh',
        title: privacyMode ? 'Tắt ẩn doanh thu' : 'Bật ẩn doanh thu (Ctrl+Shift+H)',
        subtitle: 'Ẩn hoa hồng, đơn hàng và video trên kênh',
        icon: EyeOff,
        action: () => {
          const nextHidden = !privacyMode
          togglePrivacyMode()
          closeAndReset()
          pushToast('info', nextHidden ? 'Đã bật chế độ ẩn doanh thu.' : 'Đã tắt chế độ ẩn doanh thu.')
        },
      },
    ]

    quickActions.forEach((act) => {
      if (!q || act.title.toLowerCase().includes(q) || act.subtitle.toLowerCase().includes(q)) {
        list.push(act)
      }
    })

    if (debouncedQuery.length > 0 && remoteResults) {
      remoteResults.accounts.forEach((acc) => {
        list.push({
          id: `acc_${acc.id}`,
          group: 'Tài khoản Shopee',
          title: acc.name,
          subtitle: `${acc.username ? `@${acc.username} · ` : ''}${acc.cookie_status === 'LIVE' ? 'Hoạt động' : 'Hết hạn'}`,
          icon: Users,
          action: () => {
            navigate('accounts', { q: acc.name })
            closeAndReset()
          },
        })
      })
      remoteResults.channels.forEach((ch) => {
        list.push({
          id: `ch_${ch.id}`,
          group: 'Kênh TikTok',
          title: ch.display_name || `@${ch.handle}`,
          subtitle: `@${ch.handle} · ${fmtInt(ch.video_count)} video`,
          icon: Share2,
          action: () => {
            navigate('channels', { q: ch.handle })
            closeAndReset()
          },
        })
      })
      remoteResults.matching_rows.forEach((m) => {
        list.push({
          id: `mr_${m.product_id}`,
          group: 'Ghép sản phẩm',
          title: m.title || m.product_id,
          subtitle: m.row_status === 'CONFIRMED' ? 'Đã ghép' : m.row_status === 'REVIEW' ? 'Chờ duyệt' : 'Chưa ghép',
          icon: Search,
          action: () => {
            navigate('matching', { q: (m.title || m.product_id).slice(0, 28) })
            closeAndReset()
          },
        })
      })
      remoteResults.videos.forEach((v) => {
        list.push({
          id: `vid_${v.video_id}`,
          group: 'Video trong thư viện',
          title: v.caption || `#${v.video_id}`,
          subtitle: `#${v.video_id} · @${v.handle || '—'}`,
          icon: Film,
          action: () => {
            navigate('library', { q: v.video_id })
            closeAndReset()
          },
        })
      })
      remoteResults.publish_jobs.forEach((job) => {
        list.push({
          id: `job_${job.id}`,
          group: 'Lịch đăng bài',
          title: job.caption || job.video_id || job.id,
          subtitle: `${job.account_name || '—'} · ${job.target_date}`,
          icon: CalendarClock,
          action: () => {
            navigate('publishing', { q: job.account_name || job.video_id })
            closeAndReset()
          },
        })
      })
    }

    return list.slice(0, 20)
  }, [
    query,
    debouncedQuery,
    remoteResults,
    privacyMode,
    navigate,
    closeAndReset,
    openDesktopModal,
    openQuotaModal,
    togglePrivacyMode,
    pushToast,
  ])

  useEffect(() => {
    setActiveIdx(0)
  }, [query, debouncedQuery])

  if (!commandOpen) return null

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      e.preventDefault()
      closeAndReset()
    } else if (e.key === 'ArrowDown') {
      e.preventDefault()
      setActiveIdx((prev) => (entries.length > 0 ? (prev + 1) % entries.length : 0))
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setActiveIdx((prev) => (entries.length > 0 ? (prev - 1 + entries.length) % entries.length : 0))
    } else if (e.key === 'Enter' && entries[activeIdx]) {
      e.preventDefault()
      entries[activeIdx].action()
    }
  }

  return createPortal(
    <div className="fixed inset-0 z-50 flex items-start justify-center bg-ink/40 px-4 pt-[10vh] backdrop-blur-[1px]">
      <div className="fixed inset-0" onClick={closeAndReset} />
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Tìm kiếm và điều hướng nhanh"
        data-testid="command-palette"
        className="relative z-10 flex w-full max-w-2xl flex-col overflow-hidden rounded-xl border border-line bg-surface shadow-2xl"
        onKeyDown={handleKeyDown}
      >
        <div className="flex items-center gap-3 border-b border-line px-4 py-3">
          <Search className="h-4 w-4 shrink-0 text-ink-muted" />
          <input
            ref={inputRef}
            type="text"
            data-testid="command-palette-input"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Tìm trang, tài khoản, kênh TikTok, video, sản phẩm..."
            className="h-7 flex-1 bg-transparent text-[14px] text-ink placeholder:text-ink-faint focus:outline-none"
          />
          {searchQuery.isFetching && (
            <LoaderCircle className="h-4 w-4 shrink-0 animate-spin text-ink-faint" />
          )}
          <span className="hidden rounded border border-line bg-surface-subtle px-1.5 py-0.5 font-mono text-[11px] text-ink-muted sm:inline">
            ESC
          </span>
          <button
            type="button"
            onClick={closeAndReset}
            className="flex h-7 w-7 items-center justify-center rounded-md text-ink-muted hover:bg-surface-subtle hover:text-ink"
            aria-label="Đóng"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="max-h-[58vh] overflow-y-auto p-2" data-testid="command-palette-results">
          {entries.length === 0 && !searchQuery.isFetching ? (
            <div className="px-4 py-10 text-center text-[13px] text-ink-muted">
              Không có kết quả cho “{query}”.
            </div>
          ) : (
            entries.map((entry, idx) => {
              const showHeader = idx === 0 || entries[idx - 1].group !== entry.group
              const isActive = idx === activeIdx
              const Icon = entry.icon
              return (
                <React.Fragment key={entry.id}>
                  {showHeader && (
                    <div className="mt-2 mb-1 px-2.5 text-[11px] font-semibold text-ink-faint first:mt-0">
                      {entry.group}
                    </div>
                  )}
                  <button
                    type="button"
                    data-testid={`command-item-${entry.id}`}
                    data-active={isActive ? 'true' : 'false'}
                    onMouseEnter={() => setActiveIdx(idx)}
                    onClick={entry.action}
                    className={cn(
                      'flex w-full items-center justify-between gap-3 rounded-lg px-2.5 py-2 text-left transition-colors',
                      isActive
                        ? 'bg-brand-soft/70 text-ink'
                        : 'text-ink-secondary hover:bg-surface-subtle'
                    )}
                  >
                    <div className="flex min-w-0 items-center gap-2.5">
                      <Icon className={cn('h-4 w-4 shrink-0', isActive ? 'text-brand' : 'text-ink-muted')} />
                      <div className="min-w-0">
                        <div className="truncate text-[13px] font-medium text-ink">{entry.title}</div>
                        <div className="truncate text-[12px] text-ink-muted">{entry.subtitle}</div>
                      </div>
                    </div>
                    <ArrowRight
                      className={cn(
                        'h-3.5 w-3.5 shrink-0 transition-opacity',
                        isActive ? 'text-brand opacity-100' : 'opacity-0'
                      )}
                    />
                  </button>
                </React.Fragment>
              )
            })
          )}
        </div>

        <div className="flex items-center justify-between border-t border-line bg-surface-subtle/60 px-4 py-2 text-[11.5px] text-ink-muted">
          <div className="flex items-center gap-3">
            <span>
              <kbd className="rounded border border-line bg-surface px-1 py-0.5 font-mono text-[10.5px]">↑↓</kbd> chọn
            </span>
            <span>
              <kbd className="rounded border border-line bg-surface px-1 py-0.5 font-mono text-[10.5px]">Enter</kbd> mở
            </span>
          </div>
          <span>
            Phím tắt:{' '}
            <kbd className="rounded border border-line bg-surface px-1 py-0.5 font-mono text-[10.5px]">/</kbd> hoặc{' '}
            <kbd className="rounded border border-line bg-surface px-1 py-0.5 font-mono text-[10.5px]">Ctrl + K</kbd>
          </span>
        </div>
      </div>
    </div>,
    document.body
  )
}
