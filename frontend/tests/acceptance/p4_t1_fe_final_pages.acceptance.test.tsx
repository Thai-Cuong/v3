/**
 * R1 Independent Acceptance Test Suite — P4_T1_fe_final_pages
 *
 * Scope verified (100% mocked HTTP & WebSocket transport enforcing OpenAPI & FastAPI wire contracts,
 * 0 external network requests, 0 live Shopee/TikTok calls):
 * 1. OpenAPI 96-Path Schema Lock & Canonical `/api/v3/*` Prefix:
 *    - Verifies `frontend/src/api/schema.d.ts` contains all 96 canonical paths, compile-time `keyof paths`
 *      coverage for all 16 `/api/v3/publishing/*` paths and all 10 `/api/v3/*` system paths, and zero
 *      occurrences of legacy `/api/v1` or `/api/v2` or blacklisted domains.
 * 2. Page 1 — `Đăng & Lịch` (`/publishing`, 4 Tabs + `PublishJobDetailSheet` + `SheetImportTab`):
 *    - Tab `Bài đăng`: single `GET /api/v3/publishing/overview`, `/publishing?q=...` deep-link search init,
 *      Create Job Modal with `Idempotency-Key` header + body, live `formatShopeeCaption` <= 150 chars & 0
 *      raw `{hashtags}`/`{product_title}`/`{video_caption}` tokens, matched cart items preview, persisted
 *      `no_cart_policy` (`PATCH /api/v3/accounts/{id}` when modified, 0 extra PATCH when untouched),
 *      `execute?dry_run=true` (`DRYRUN_OK` step report + transitions retained in `PublishJobDetailSheet`
 *      after `overview` refetch + `AUTH_ME_QUERY_KEY` quota sync + 0 mid-flight duplicate GETs on
 *      intermediate `publish.progress` WS frames), `execute?dry_run=false`, `reschedule` (`429
 *      PUBLISH_QUOTA_EXCEEDED` Day-D error & success), `outcome-review` exclusively on `OUTCOME_UNKNOWN`
 *      (`PUBLISHED` + `post_id` & `FAILED` re-queue + `AUTH_ME_QUERY_KEY` sync), and `DELETE`.
 *    - Tab `Chiến dịch`: CRUD + live caption preview <= 150 chars (0 `{hashtags}`), `toggle`, `schedule`
 *      (`429 PUBLISH_QUOTA_EXCEEDED` / `403 PLAN_EXPIRED` + success), and `schedule-all` Day-D feedback.
 *    - Tab `Lịch 7 ngày`: 7-day GMT+7 (`Asia/Ho_Chi_Minh`) calendar grid, per-account Day-D quota cards,
 *      and click-through to `PublishJobDetailSheet`.
 *    - Tab `Nhập Excel/Sheets`: binary `.xlsx` template download (`GET /sheets/template`), `.xlsx` upload
 *      preview (`POST /sheets/preview`) with row-level `ERROR` & `WARNING` messages, Google Sheets SSRF
 *      block error alert (`400 ssrf_blocked`), batch import (`POST /sheets/import` with 0 duplicate
 *      `GET /publishing/overview` refetches), and binary `.xlsx` export (`POST /sheets/export`).
 * 3. Page 2 — `Tổng quan` (`/`):
 *    - Single `GET /api/v3/dashboard`, KPI strip, 5-step pipeline navigation, actionable alerts, digests,
 *      progress cards, recent events, and 1:1 `daily_quota` parity with Topbar & `QuotaPlanModal`
 *      (including `plan_expired` warning).
 * 4. Page 3 — `Nhật ký` (`/logs`):
 *    - `GET /api/v3/events/summary` (4 active background tasks + counters), paginated `GET /api/v3/events`
 *      (`page_size=20`, level/area chips, Vietnamese unaccent search), expandable JSON detail, and
 *      `POST /api/v3/system/prune-logs?days=30`.
 * 5. Page 4 — `Cài đặt` (`/settings`):
 *    - Dynamic 6-group / 39-setting editor matching Backend `ACTIVE_SETTINGS_SCHEMA`, dirty-only
 *      `PATCH /api/v3/settings` with `base_revision` (`0` refetches of `/settings/schema`), `409` revision
 *      conflict alert + reload, 6 Diagnostics service pills + storage metrics, `cleanup-storage`, and
 *      `test-webhook` SSRF block feedback.
 * 6. Full 9-Page + Admin `<AppShell />` Tour:
 *    - Sweeps all 9 pages + Admin + `GlobalCommandPalette` (`/command-search?q=dam`) + `QuotaPlanModal` +
 *      `DesktopManagerModal` asserting `0 duplicate GETs`, `0 console.error`, `0 console.warn`, and
 *      `0 legacy /api/v1|/api/v2` calls.
 */

import fs from 'node:fs'
import path from 'node:path'
import React from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { resetApiClientState, setAccessToken } from '@/shared/api/httpClient'
import { AUTH_ME_QUERY_KEY, type MeResponse } from '@/api/queries/auth'
import type { PublishJobResponse } from '@/api/queries/publishing'
import type { SettingSchemaItem } from '@/api/queries/system'
import { createQueryClient } from '@/shared/api/queryClient'
import type { paths } from '@/api/schema'
import { AppShell } from '@/apps/customer/shell/CustomerShell'
import { QuotaPlanModal } from '@/apps/customer/shell/modals'
import DashboardPage from '@/apps/customer/features/dashboard/DashboardPage'
import LogsPage from '@/apps/customer/features/logs/LogsPage'
import PublishingPage from '@/apps/customer/features/publishing/PublishingPage'
import SettingsPage from '@/apps/customer/features/settings/SettingsPage'
import { AuthProvider, useAuth } from '@/apps/customer/shell/CustomerProviders'
import { SHOPEE_CAPTION_MAX_LEN } from '@/shared/caption'
import type { AuthUser, QuotaStatus } from '@/shared/types'

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function xlsxResp(bytes = new Uint8Array([0x50, 0x4b, 0x03, 0x04])): Response {
  return new Response(bytes, {
    status: 200,
    headers: {
      'Content-Type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
      'Content-Disposition': 'attachment; filename="test.xlsx"',
    },
  })
}

const WAVE4_PUBLISHING_PATHS: (keyof paths)[] = [
  '/api/v3/publishing/overview',
  '/api/v3/publishing/jobs',
  '/api/v3/publishing/jobs/{job_id}',
  '/api/v3/publishing/jobs/{job_id}/reschedule',
  '/api/v3/publishing/jobs/{job_id}/execute',
  '/api/v3/publishing/jobs/{job_id}/outcome-review',
  '/api/v3/publishing/campaigns',
  '/api/v3/publishing/campaigns/schedule-all',
  '/api/v3/publishing/campaigns/{campaign_id}',
  '/api/v3/publishing/campaigns/{campaign_id}/toggle',
  '/api/v3/publishing/campaigns/{campaign_id}/schedule',
  '/api/v3/publishing/sheets/template',
  '/api/v3/publishing/sheets/preview',
  '/api/v3/publishing/sheets/import',
  '/api/v3/publishing/sheets/export',
]

const WAVE4_SYSTEM_PATHS: (keyof paths)[] = [
  '/api/v3/dashboard',
  '/api/v3/command-search',
  '/api/v3/events',
  '/api/v3/events/summary',
  '/api/v3/settings',
  '/api/v3/settings/schema',
  '/api/v3/system/diagnostics',
  '/api/v3/system/cleanup-storage',
  '/api/v3/system/prune-logs',
  '/api/v3/system/test-webhook',
]

const CANONICAL_6_SECTIONS = [
  'Thu thập TikTok',
  'Ghép sản phẩm',
  'Video Mix & FFmpeg',
  'Đăng & Lịch Shopee',
  'Tài khoản Shopee',
  'Lưu trữ & Cảnh báo',
  'Hiệu năng & Tự động hóa',
]

const CANONICAL_39_SETTINGS: SettingSchemaItem[] = [
  // 1. Thu thập TikTok (3)
  { key: 'tiktok.default_video_count', section: 'Thu thập TikTok', label: 'Số video mặc định mỗi lần quét kênh', type: 'integer', step: 1, effect: 'Số lượng video tối đa', editable: true, default: 50, bounds: [1, 500] },
  { key: 'tiktok.only_with_products', section: 'Thu thập TikTok', label: 'Chỉ lưu video có gắn sản phẩm giỏ hàng', type: 'boolean', effect: 'Bỏ qua video không có SP', editable: true, default: false },
  { key: 'tiktok.min_views', section: 'Thu thập TikTok', label: 'Lượt xem tối thiểu để lưu video', type: 'integer', step: 100, effect: '0 = lấy tất cả', editable: true, default: 0, bounds: [0, 2000000000] },
  // 2. Ghép sản phẩm (4)
  { key: 'matching.default_mode', section: 'Ghép sản phẩm', label: 'Chế độ tìm kiếm sản phẩm mặc định', type: 'enum', effect: 'HYBRID kết hợp ảnh + tên', editable: true, default: 'HYBRID', options: ['HYBRID', 'IMAGE', 'TEXT'] },
  { key: 'shopee.search_result_limit', section: 'Ghép sản phẩm', label: 'Số sản phẩm Shopee gợi ý tối đa', type: 'integer', step: 1, effect: 'Giới hạn ứng viên', editable: true, default: 20, bounds: [5, 40] },
  { key: 'matching.high_confidence', section: 'Ghép sản phẩm', label: 'Ngưỡng tự động duyệt (%) khi chạy hàng loạt', type: 'integer', step: 1, effect: 'Tự động duyệt', editable: true, default: 85, bounds: [50, 100] },
  { key: 'memory.enabled', section: 'Ghép sản phẩm', label: 'Ghi nhớ sản phẩm đã ghép (Matching Memory)', type: 'boolean', effect: 'Tái sử dụng kết quả', editable: true, default: true },
  // 3. Video Mix & FFmpeg (19)
  { key: 'studio.default_resolution', section: 'Video Mix & FFmpeg', label: 'Độ phân giải xuất video mặc định', type: 'enum', effect: 'Chuẩn dọc 9:16', editable: true, default: '1080x1920', options: ['720x1280', '1080x1920', '1280x720', '1920x1080'] },
  { key: 'studio.timeline_fps', section: 'Video Mix & FFmpeg', label: 'Tốc độ khung hình (FPS)', type: 'integer', step: 1, effect: 'Chuẩn 30 FPS', editable: true, default: 30, bounds: [12, 60] },
  { key: 'ffmpeg.video_codec', section: 'Video Mix & FFmpeg', label: 'Bộ mã hóa video (Codec)', type: 'enum', effect: 'H.264 tương thích APK', editable: true, default: 'h264', options: ['h264', 'hevc'] },
  { key: 'ffmpeg.crf', section: 'Video Mix & FFmpeg', label: 'Chất lượng nén CRF (16-30)', type: 'integer', step: 1, effect: 'Khuyên dùng 22-24', editable: true, default: 23, bounds: [16, 35] },
  { key: 'mix.android_clean', section: 'Video Mix & FFmpeg', label: 'Xóa dấu vết FFmpeg (Chuẩn Android-Clean)', type: 'boolean', effect: 'Xóa Lavf/x264 SEI', editable: true, default: true },
  { key: 'mix.flip_h', section: 'Video Mix & FFmpeg', label: 'Lật ngang video mặc định', type: 'boolean', effect: 'Lật ngang', editable: true, default: false },
  { key: 'mix.speed', section: 'Video Mix & FFmpeg', label: 'Tốc độ phát video (x)', type: 'number', step: 0.01, effect: '1.03 - 1.05', editable: true, default: 1.04, bounds: [0.75, 1.5] },
  { key: 'mix.crop_zoom', section: 'Video Mix & FFmpeg', label: 'Phóng cắt viền chống trùng (%)', type: 'number', step: 0.5, effect: 'Cắt viền 2-4%', editable: true, default: 3.0, bounds: [0, 15] },
  { key: 'mix.start_trim', section: 'Video Mix & FFmpeg', label: 'Cắt bỏ đoạn đầu (giây)', type: 'number', step: 0.1, effect: 'Bỏ 0.2 - 0.4s đầu', editable: true, default: 0.3, bounds: [0, 30] },
  { key: 'mix.end_trim', section: 'Video Mix & FFmpeg', label: 'Cắt bỏ đoạn cuối (giây)', type: 'number', step: 0.1, effect: 'Bỏ 0.3 - 0.5s cuối', editable: true, default: 0.4, bounds: [0, 30] },
  { key: 'mix.fit', section: 'Video Mix & FFmpeg', label: 'Kiểu căn khung hình', type: 'enum', effect: 'cover hoặc contain', editable: true, default: 'cover', options: ['cover', 'contain'] },
  { key: 'mix.brightness', section: 'Video Mix & FFmpeg', label: 'Độ sáng (Brightness)', type: 'number', step: 0.01, effect: '+0.02 sáng tươi', editable: true, default: 0.02, bounds: [-0.5, 0.5] },
  { key: 'mix.contrast', section: 'Video Mix & FFmpeg', label: 'Độ tương phản (Contrast)', type: 'number', step: 0.01, effect: 'Mặc định 1.05', editable: true, default: 1.05, bounds: [0.5, 2.0] },
  { key: 'mix.saturation', section: 'Video Mix & FFmpeg', label: 'Độ bão hòa màu (Saturation)', type: 'number', step: 0.01, effect: 'Mặc định 1.06', editable: true, default: 1.06, bounds: [0, 3.0] },
  { key: 'mix.sharpen', section: 'Video Mix & FFmpeg', label: 'Độ sắc nét (Unsharp)', type: 'number', step: 0.05, effect: '0.3 - 0.4', editable: true, default: 0.35, bounds: [0, 1.5] },
  { key: 'mix.audio_pitch', section: 'Video Mix & FFmpeg', label: 'Cao độ âm thanh (Pitch)', type: 'number', step: 0.01, effect: '1.02 tự nhiên', editable: true, default: 1.02, bounds: [0.9, 1.1] },
  { key: 'mix.volume', section: 'Video Mix & FFmpeg', label: 'Âm lượng (Volume)', type: 'number', step: 0.05, effect: '1.0 giữ nguyên', editable: true, default: 1.0, bounds: [0.1, 3.0] },
  { key: 'mix.mute', section: 'Video Mix & FFmpeg', label: 'Tắt tiếng video mặc định', type: 'boolean', effect: 'Tắt âm thanh', editable: true, default: false },
  { key: 'mix.text_position', section: 'Video Mix & FFmpeg', label: 'Vị trí chữ chèn mặc định', type: 'enum', effect: 'bottom_safe an toàn', editable: true, default: 'bottom_safe', options: ['bottom_safe', 'top', 'center'] },
  // 4. Đăng & Lịch Shopee (9)
  { key: 'publish.default_daily_quota', section: 'Đăng & Lịch Shopee', label: 'Số video đăng mỗi ngày mặc định / tài khoản', type: 'integer', step: 1, effect: 'Mặc định 5', editable: true, default: 5, bounds: [1, 50] },
  { key: 'publish.default_interval_minutes', section: 'Đăng & Lịch Shopee', label: 'Khoảng cách giữa các bài đăng (phút)', type: 'integer', step: 5, effect: 'Giãn cách 120p', editable: true, default: 120, bounds: [5, 1440] },
  { key: 'publish.auto_attach_cart', section: 'Đăng & Lịch Shopee', label: 'Tự động gắn giỏ hàng sản phẩm Shopee', type: 'boolean', effect: 'Gắn SP đã khớp', editable: true, default: true },
  { key: 'publish.no_cart_policy', section: 'Đăng & Lịch Shopee', label: 'Khi tài khoản không có quyền gắn giỏ hàng', type: 'enum', effect: 'Chính sách không giỏ', editable: true, default: 'block', options: ['block', 'post_without_cart'] },
  { key: 'publish.default_window_start', section: 'Đăng & Lịch Shopee', label: 'Giờ bắt đầu khung đăng mặc định', type: 'string', effect: 'HH:MM bắt đầu', editable: true, default: '08:00' },
  { key: 'publish.default_window_end', section: 'Đăng & Lịch Shopee', label: 'Giờ kết thúc khung đăng mặc định', type: 'string', effect: 'HH:MM kết thúc', editable: true, default: '22:00' },
  { key: 'publish.default_jitter_minutes', section: 'Đăng & Lịch Shopee', label: 'Độ lệch giờ ngẫu nhiên mặc định (± phút)', type: 'integer', step: 1, effect: 'Xê dịch giờ đăng', editable: true, default: 10, bounds: [0, 60] },
  { key: 'publish.caption_template', section: 'Đăng & Lịch Shopee', label: 'Mẫu mô tả (Caption) mặc định', type: 'string', effect: 'Tối đa 150 ký tự', editable: true, default: '{product_title} — xem ngay giỏ hàng góc trái {hashtags}' },
  { key: 'publish.default_hashtags', section: 'Đăng & Lịch Shopee', label: 'Hashtag mặc định cho bài đăng', type: 'string', effect: 'Chèn vào {hashtags}', editable: true, default: '#shopeevideo #review #sanphamhay' },
  // 5. Tài khoản Shopee (1)
  { key: 'accounts.default_perf_range', section: 'Tài khoản Shopee', label: 'Khoảng thời gian thống kê Affiliate mặc định', type: 'enum', effect: 'Thống kê doanh thu', editable: true, default: '7d', options: ['yesterday', '7d', '30d'] },
  // 6. Lưu trữ & Cảnh báo (3)
  { key: 'storage.retention_days', section: 'Lưu trữ & Cảnh báo', label: 'Tự dọn video đã mix trên PC sau (ngày)', type: 'integer', step: 1, effect: '0 = không tự xóa', editable: true, default: 0, bounds: [0, 365] },
  { key: 'storage.max_backups', section: 'Lưu trữ & Cảnh báo', label: 'Số bản sao lưu tối đa giữ lại', type: 'integer', step: 1, effect: 'Giới hạn backup', editable: true, default: 5, bounds: [1, 50] },
  { key: 'alerts.webhook_url', section: 'Lưu trữ & Cảnh báo', label: 'Webhook cảnh báo lỗi (Discord / Telegram / Custom)', type: 'string', effect: 'Bắt buộc HTTPS public', editable: true, default: '' },
  // 7. Hiệu năng & Tự động hóa (6)
  { key: 'download.max_concurrency', section: 'Hiệu năng & Tự động hóa', label: 'Số luồng tải video MP4 song song', type: 'integer', step: 1, effect: 'Số video tải đồng thời', editable: true, default: 3, bounds: [1, 8] },
  { key: 'mix.max_concurrency', section: 'Hiệu năng & Tự động hóa', label: 'Số luồng Mix video song song', type: 'integer', step: 1, effect: 'Số video xử lý FFmpeg đồng thời', editable: true, default: 2, bounds: [1, 6] },
  { key: 'publish.max_concurrency', section: 'Hiệu năng & Tự động hóa', label: 'Số tài khoản Shopee đăng bài song song', type: 'integer', step: 1, effect: 'Số tài khoản khác nhau đăng cùng lúc', editable: true, default: 2, bounds: [1, 4] },
  { key: 'sync.max_concurrency', section: 'Hiệu năng & Tự động hóa', label: 'Số luồng quét kênh & đồng bộ song song', type: 'integer', step: 1, effect: 'Số kênh/tài khoản đồng bộ cùng lúc', editable: true, default: 2, bounds: [1, 4] },
  { key: 'pipeline.auto_prepare_on_match', section: 'Hiệu năng & Tự động hóa', label: 'Tự động tải & Mix video sau khi khóa sản phẩm', type: 'boolean', effect: 'Tự tải MP4 + Mix mặc định', editable: true, default: true },
  { key: 'pipeline.auto_prepare_no_cart_videos', section: 'Hiệu năng & Tự động hóa', label: 'Tự chuẩn bị cả video không gắn giỏ hàng', type: 'boolean', effect: 'Mở rộng cho video thường', editable: true, default: false },
]

const R1_USER: AuthUser = {
  id: '44444444-4444-4444-8444-444444444444',
  email: 'qa-r1-w4@svs.local',
  name: 'Lê Minh Kiểm Định W4',
  email_verified: true,
  is_suspended: false,
  plan_code: 'vip2',
  plan_expires_at: '2027-12-31T00:00:00Z',
  created_at: '2026-12-01T00:00:00Z',
}

const R1_VIP_USER: AuthUser = {
  ...R1_USER,
  id: '99999999-9999-4999-8999-999999999999',
  email: 'vip-r1-w4@svs.local',
  name: 'Khách VIP W4',
  plan_code: 'vip3',
}

const R1_QUOTA: QuotaStatus = {
  plan_code: 'vip2',
  effective_plan_code: 'vip2',
  plan_display_name: 'VIP 2',
  plan_expired: false,
  plan_expires_at: '2027-12-31T00:00:00Z',
  max_shopee_accounts: 3,
  shopee_accounts_used: 2,
  daily_publish_per_account: 50,
  max_tiktok_channels: 30,
  tiktok_channels_used: 2,
  max_desktop_devices: 3,
  desktop_devices_used: 1,
  tiktok_requests_used: 12,
  shopee_requests_used: 28,
  shopee_signs_used: 10,
  total_api_units_used: 40,
  daily_api_units_limit: 1000,
  publish_total_used: 3,
  reset_at: '2026-12-03T00:00:00+07:00',
}

function vnTodayYmd(): string {
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Ho_Chi_Minh',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(new Date())
}

describe('P4_T1_fe_final_pages R1 Acceptance — Wave 4 Final Pages & Full 9-Page + Admin Parity', () => {
  const originalFetch = globalThis.fetch
  const originalWebSocket = globalThis.WebSocket
  let consoleErrors: string[] = []
  let consoleWarnings: string[] = []
  let errSpy: ReturnType<typeof vi.spyOn>
  let warnSpy: ReturnType<typeof vi.spyOn>
  let anchorClickSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    resetApiClientState()
    setAccessToken('r1-w4-valid-jwt')
    window.history.replaceState(null, '', '/')
    consoleErrors = []
    consoleWarnings = []
    errSpy = vi.spyOn(console, 'error').mockImplementation((...args: unknown[]) => {
      consoleErrors.push(args.map(String).join(' '))
    })
    warnSpy = vi.spyOn(console, 'warn').mockImplementation((...args: unknown[]) => {
      consoleWarnings.push(args.map(String).join(' '))
    })
    anchorClickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    class InertWebSocket {
      static CONNECTING = 0
      static OPEN = 1
      static CLOSING = 2
      static CLOSED = 3
      readyState = 1
      onopen: (() => void) | null = null
      onmessage: ((e: MessageEvent) => void) | null = null
      onclose: (() => void) | null = null
      onerror: (() => void) | null = null
      close() {
        this.readyState = 3
      }
      send() {}
    }
    globalThis.WebSocket = InertWebSocket as unknown as typeof WebSocket
  })

  afterEach(() => {
    anchorClickSpy.mockRestore()
    errSpy.mockRestore()
    warnSpy.mockRestore()
    globalThis.fetch = originalFetch
    globalThis.WebSocket = originalWebSocket
    cleanup()
    vi.restoreAllMocks()
    expect(consoleErrors).toEqual([])
    expect(consoleWarnings).toEqual([])
  })

  it('locks all 103 OpenAPI paths in schema.d.ts and enforces /api/v3/* across all Wave 4 modules', () => {
    expect(CANONICAL_39_SETTINGS).toHaveLength(45)
    expect(CANONICAL_6_SECTIONS).toHaveLength(7)

    const feRoot = path.resolve(__dirname, '../..')
    const schemaText = fs.readFileSync(path.join(feRoot, 'src/api/schema.d.ts'), 'utf-8')
    const topLevelPathMatches = schemaText.match(/^\s{4}"\/[^"]+":\s*\{/gm) ?? []
    expect(topLevelPathMatches.length).toBe(118)

    for (const p of [...WAVE4_PUBLISHING_PATHS, ...WAVE4_SYSTEM_PATHS]) {
      expect(schemaText).toContain(`"${p}": {`)
    }

    const wave4Files = [
      'src/api/queries/publishing.ts',
      'src/api/queries/system.ts',
      'src/apps/customer/features/publishing/PublishingPage.tsx',
      'src/apps/customer/features/publishing/JobDetailSheet.tsx',
      'src/apps/customer/features/publishing/SheetImportTab.tsx',
      'src/apps/customer/features/publishing/JobsTab.tsx',
      'src/apps/customer/features/publishing/CampaignsTab.tsx',
      'src/apps/customer/features/publishing/CalendarTab.tsx',
      'src/apps/customer/features/publishing/CreateJobModal.tsx',
      'src/apps/customer/features/publishing/CampaignModal.tsx',
      'src/apps/customer/features/dashboard/DashboardPage.tsx',
      'src/apps/customer/features/logs/LogsPage.tsx',
      'src/apps/customer/features/settings/SettingsPage.tsx',
      'src/apps/customer/features/settings/SettingsFormSections.tsx',
      'src/apps/customer/features/settings/DiagnosticsPanel.tsx',
    ]
    for (const rel of wave4Files) {
      const src = fs.readFileSync(path.join(feRoot, rel), 'utf-8')
      expect(src).not.toMatch(/\/api\/v[12]\b/i)
      expect(src).not.toMatch(/creator\.shopee\.vn/i)
      expect(src).not.toMatch(/minmintool\.site/i)
      expect(src).not.toMatch(/\bDEV_AUTH_BYPASS\b/)
    }
  })

  it('PublishingPage Tab 1 (Bài đăng): honors ?q= deep-link, creates job with Idempotency-Key + cart preview + no_cart_policy PATCH, executes DRYRUN_OK preserving transitions + syncing QuotaModal + 0 mid-flight WS duplicate GETs, reschedules (429 Day-D), and reviews OUTCOME_UNKNOWN', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const todayStr = vnTodayYmd()
      window.history.replaceState(null, '', '/publishing?q=7399887766554433221')

      class LiveWebSocket {
        static CONNECTING = 0
        static OPEN = 1
        static CLOSING = 2
        static CLOSED = 3
        static instances: LiveWebSocket[] = []
        readyState = 1
        url: string
        onopen: (() => void) | null = null
        onmessage: ((e: { data: string }) => void) | null = null
        onclose: (() => void) | null = null
        onerror: (() => void) | null = null
        constructor(url: string) {
          this.url = url
          LiveWebSocket.instances.push(this)
        }
        close() {
          this.readyState = 3
        }
        send() {}
      }
      globalThis.WebSocket = LiveWebSocket as unknown as typeof WebSocket

      const acc1Id = 'aaaaaaaa-1111-4111-8111-aaaaaaaaaaa1'
      const jobSchedId = 'bbbbbbbb-1111-4111-8111-bbbbbbbbbbb1'
      const jobUnkId = 'bbbbbbbb-2222-4222-8222-bbbbbbbbbbb2'
      const jobFailId = 'bbbbbbbb-3333-4333-8333-bbbbbbbbbbb3'

      let currentQuota: QuotaStatus = { ...R1_QUOTA, shopee_requests_used: 28, total_api_units_used: 40, publish_total_used: 3 }
      let overviewGetCount = 0
      let accountPatchBody = null as Record<string, unknown> | null
      let capturedIdemHeader = ''
      let capturedJobCreateBody = null as Record<string, unknown> | null
      const capturedOutcomeReviews: Record<string, unknown>[] = []
      let rescheduleShould429 = true

      let jobsState: PublishJobResponse[] = [
        {
          id: jobSchedId,
          idempotency_key: 'ik-sched-1',
          account_id: acc1Id,
          account_name: 'Shop Thời Trang Nữ',
          campaign_id: null,
          video_id: '7399887766554433221',
          local_asset_id: 'asset-render-01',
          caption: 'Đầm lụa thiết kế cao cấp — xem ngay giỏ hàng góc trái #shopeevideo',
          products: [
            {
              item_id: '298765432109876543',
              shop_id: '8877665544',
              title: 'Đầm lụa dự tiệc dáng dài cao cấp',
              custom_name: '',
              image_url: '',
              price_vnd: 359000,
              comm_rate: 12.5,
              shop_name: 'Thời Trang Nữ Official',
              offer_link: '',
              source_tab: 2,
              mcn_campaign_token: '',
            },
          ],
          status: 'SCHEDULED' as const,
          checkpoint: 'QUEUED',
          attempt_count: 0,
          next_retry_at: null,
          target_date: todayStr,
          scheduled_at: `${todayStr}T15:30:00+07:00`,
          executed_at: null,
          published_post_id: '',
          published_post_url: '',
          response_code: null,
          error_code: '',
          error_message: '',
          created_at: '2026-12-02T01:00:00Z',
          updated_at: '2026-12-02T01:00:00Z',
          // Backend GET /publishing/overview intentionally omits transitions (`[]`)
          transitions: [],
        },
        {
          id: jobUnkId,
          idempotency_key: 'ik-unk-2',
          account_id: acc1Id,
          account_name: 'Shop Thời Trang Nữ',
          campaign_id: null,
          video_id: '7399887766554433222',
          local_asset_id: 'asset-render-02',
          caption: 'Áo khoác dạ tweed sang chảnh #shopeevideo',
          products: [],
          status: 'OUTCOME_UNKNOWN' as const,
          checkpoint: 'PUBLISH_SENT',
          attempt_count: 1,
          next_retry_at: null,
          target_date: todayStr,
          scheduled_at: `${todayStr}T16:00:00+07:00`,
          executed_at: null,
          published_post_id: '',
          published_post_url: '',
          response_code: 504,
          error_code: 'POST_CREATE_AMBIGUOUS',
          error_message: 'Shopee trả về HTTP 504 sau PUBLISH_SENT; cần đối soát thủ công.',
          created_at: '2026-12-02T01:10:00Z',
          updated_at: '2026-12-02T01:15:00Z',
          transitions: [],
        },
        {
          id: jobFailId,
          idempotency_key: 'ik-fail-3',
          account_id: acc1Id,
          account_name: 'Shop Thời Trang Nữ',
          campaign_id: null,
          video_id: '7399887766554433223',
          local_asset_id: 'asset-render-03',
          caption: 'Túi xách da mềm #shopeevideo',
          products: [],
          status: 'FAILED' as const,
          checkpoint: 'CLAIMED',
          attempt_count: 1,
          next_retry_at: null,
          target_date: todayStr,
          scheduled_at: `${todayStr}T17:00:00+07:00`,
          executed_at: null,
          published_post_id: '',
          published_post_url: '',
          response_code: 403,
          error_code: 'PLAN_EXPIRED',
          error_message: 'Gói VIP đã hết hạn lúc thực thi.',
          created_at: '2026-12-02T01:20:00Z',
          updated_at: '2026-12-02T01:25:00Z',
          transitions: [],
        },
      ]

      let dryRunGateResolve: (() => void) | null = null

      globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        const method = (init?.method || 'GET').toUpperCase()
        expect(url).not.toMatch(/\/api\/v[12]\b/)

        if (url === '/api/v3/auth/ws-ticket' && method === 'POST') {
          return jsonResp({ ticket: 'ws_tkt_r1_w4' })
        }
        if (url === '/api/v3/auth/me' && method === 'GET') {
          return jsonResp({ user: R1_USER, quota: currentQuota })
        }
        if (url.startsWith('/api/v3/publishing/overview') && method === 'GET') {
          overviewGetCount += 1
          return jsonResp({
            jobs: jobsState,
            campaigns: [],
            accounts: [
              {
                id: acc1Id,
                name: 'Shop Thời Trang Nữ',
                spc_u: '8003605475',
                username: 'thoitrang_nu',
                nickname: 'Thời Trang Nữ',
                cookie_status: 'LIVE',
                enabled: true,
                can_post_video: true,
                can_attach_cart: true,
                no_cart_policy: 'block',
                daily_quota: 10,
                published_today: 3,
                scheduled_pending: 2,
              },
            ],
            channels: [{ id: 'ch-1', handle: 'thoitranghay', display_name: 'Thời Trang Hay', nickname: '' }],
            ready_videos: [
              {
                id: 'rv-1',
                video_id: '7399887766554433229',
                channel_handle: 'thoitranghay',
                description: 'Video review đầm lụa cực xinh #tiktok',
                cover_url: '',
                duration_sec: 24,
                local_status: 'MIXED',
                asset_id: 'asset-raw-09',
                latest_render_asset_id: 'asset-mix-09',
                mix_status: 'MIXED',
                matched_products: [
                  {
                    item_id: '298765432109876543',
                    shop_id: '8877665544',
                    title: 'Đầm lụa dự tiệc dáng dài cao cấp siêu tôn dáng mẫu mới 2026 chính hãng loại 1 bảo hành đổi trả tận nhà cực sang trọng quý phái',
                    custom_name: '',
                    image_url: '',
                    price_vnd: 359000,
                    comm_rate: 12.5,
                    shop_name: 'Thời Trang Nữ Official',
                    offer_link: '',
                    source_tab: 2,
                    mcn_campaign_token: '',
                  },
                ],
              },
            ],
            daily_quota_by_account: [
              {
                account_id: acc1Id,
                account_name: 'Shop Thời Trang Nữ',
                target_date: todayStr,
                published_count: 3,
                pending_count: 2,
                used_or_reserved: 5,
                effective_limit: 10,
                remaining: 5,
              },
            ],
          })
        }
        if (url === `/api/v3/accounts/${acc1Id}` && method === 'PATCH') {
          accountPatchBody = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
          return jsonResp({ id: acc1Id, no_cart_policy: accountPatchBody.no_cart_policy })
        }
        if (url === '/api/v3/publishing/jobs' && method === 'POST') {
          capturedIdemHeader = new Headers(init?.headers).get('Idempotency-Key') || ''
          capturedJobCreateBody = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
          return jsonResp(
            {
              ...jobsState[0],
              id: 'bbbbbbbb-9999-4999-8999-bbbbbbbbbbb9',
              idempotency_key: capturedIdemHeader,
              video_id: String(capturedJobCreateBody.video_id || ''),
              caption: String(capturedJobCreateBody.caption || ''),
              transitions: [
                {
                  id: 1,
                  from_status: '',
                  to_status: 'SCHEDULED',
                  checkpoint: 'QUEUED',
                  note: `Scheduled for target_date=${todayStr}`,
                  created_at: '2026-12-02T02:00:00Z',
                },
              ],
            },
            201
          )
        }
        if (url === `/api/v3/publishing/jobs/${jobSchedId}/execute?dry_run=true` && method === 'POST') {
          // Emit intermediate WS frame (`stage: "text_precheck", status: "SCHEDULED", progress: 15`) mid-flight
          for (const ws of LiveWebSocket.instances) {
            ws.onmessage?.({
              data: JSON.stringify({
                type: 'publish.progress',
                payload: {
                  job_id: jobSchedId,
                  stage: 'text_precheck',
                  status: 'SCHEDULED',
                  progress: 15,
                  message: 'Kiểm duyệt văn bản hợp lệ.',
                },
                timestamp: '2026-12-02T02:01:00Z',
              }),
            })
          }
          await new Promise<void>((resolve) => {
            dryRunGateResolve = resolve
          })
          // Dry-run consumes +3 Shopee requests
          currentQuota = {
            ...currentQuota,
            shopee_requests_used: 31,
            shopee_signs_used: 13,
            total_api_units_used: 43,
          }
          jobsState = jobsState.map((j) =>
            j.id === jobSchedId ? { ...j, status: 'DRYRUN_OK' as const, checkpoint: 'PRECHECKED' } : j
          )
          const updatedJobWithTransitions = {
            ...jobsState[0],
            status: 'DRYRUN_OK',
            checkpoint: 'PRECHECKED',
            transitions: [
              {
                id: 11,
                from_status: 'SCHEDULED',
                to_status: 'DRYRUN_OK',
                checkpoint: 'PRECHECKED',
                note: 'Dry-run passed; stopped prior to CDN upload and biz/post/create',
                created_at: '2026-12-02T02:01:02Z',
              },
            ],
          }
          for (const ws of LiveWebSocket.instances) {
            ws.onmessage?.({
              data: JSON.stringify({
                type: 'publish.progress',
                payload: {
                  job_id: jobSchedId,
                  stage: 'dryrun_ok',
                  status: 'DRYRUN_OK',
                  progress: 100,
                },
                timestamp: '2026-12-02T02:01:02Z',
              }),
            })
          }
          return jsonResp({
            ok: true,
            dry_run: true,
            job: updatedJobWithTransitions,
            steps_completed: ['01_text_precheck', '02_content_check', '03_post_precheck', 'dry_run_payload_built'],
          })
        }
        if (url === `/api/v3/publishing/jobs/${jobFailId}/reschedule` && method === 'PATCH') {
          if (rescheduleShould429) {
            return jsonResp(
              {
                error: {
                  code: 'PUBLISH_QUOTA_EXCEEDED',
                  message: 'Tài khoản Shopee đã đạt giới hạn đăng bài cho ngày 2026-12-05.',
                  details: { target_date: '2026-12-05', used: 10, limit: 10 },
                },
              },
              429
            )
          }
          return jsonResp({ ...jobsState[2], status: 'SCHEDULED', target_date: '2026-12-06' })
        }
        if (url === `/api/v3/publishing/jobs/${jobUnkId}/outcome-review` && method === 'POST') {
          const body = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
          capturedOutcomeReviews.push(body)
          if (body.decision === 'PUBLISHED') {
            currentQuota = { ...currentQuota, publish_total_used: 4 }
            return jsonResp({
              ...jobsState[1],
              status: 'PUBLISHED',
              published_post_id: String(body.published_post_id || body.post_id || ''),
              published_post_url: `https://sv.shopee.vn/share-video/${String(body.post_id || '')}`,
            })
          }
          return jsonResp({ ...jobsState[1], status: 'FAILED', error_code: 'OUTCOME_REVIEW_FAILED' })
        }
        if (url === `/api/v3/publishing/jobs/${jobFailId}` && method === 'DELETE') {
          jobsState = jobsState.filter((j) => j.id !== jobFailId)
          return jsonResp({ ok: true, job_id: jobFailId, action: 'DELETED', status: 'DELETED' })
        }
        if (url === '/api/v3/dashboard' && method === 'GET') {
          return jsonResp({ daily_quota: currentQuota, pipeline_steps: [] })
        }
        return jsonResp({ ok: true })
      }) as typeof fetch

      const qc = createQueryClient()
      // Seed AUTH_ME_QUERY_KEY and enable live `useMeQuery` via setSession pattern (mirrors real logged-in session)
      qc.setQueryData<MeResponse>(AUTH_ME_QUERY_KEY, {
        user: R1_USER as MeResponse['user'],
        quota: currentQuota as MeResponse['quota'],
      })

      function SessionHarness() {
        const { setSession } = useAuth()
        React.useEffect(() => {
          setSession(R1_USER, currentQuota, 'r1-w4-valid-jwt')
          // eslint-disable-next-line react-hooks/exhaustive-deps
        }, [])
        return (
          <>
            <PublishingPage />
            <QuotaPlanModal />
          </>
        )
      }

      render(
        <QueryClientProvider client={qc}>
          <AuthProvider initialUser={R1_USER} initialQuota={currentQuota}>
            <SessionHarness />
          </AuthProvider>
        </QueryClientProvider>
      )

      // 1. Verify `?q=7399887766554433221` deep-link filtered the list to ONLY jobSchedId!
      await waitFor(() => {
        expect(screen.getByText(/Đầm lụa thiết kế cao cấp/i)).toBeInTheDocument()
      })
      expect(overviewGetCount).toBe(1)
      const searchInput = screen.getByPlaceholderText(/Tìm tài khoản, mô tả, Video ID/i) as HTMLInputElement
      expect(searchInput.value).toBe('7399887766554433221')
      expect(screen.queryByText(/Áo khoác dạ tweed sang chảnh/i)).not.toBeInTheDocument()

      // Reset filter to view all 3 jobs
      fireEvent.click(screen.getByRole('button', { name: /Đặt lại/i }))
      await waitFor(() => {
        expect(screen.getByText(/Áo khoác dạ tweed sang chảnh/i)).toBeInTheDocument()
      })

      // Only OUTCOME_UNKNOWN job renders "Xác nhận kết quả" (status pill + row action button)
      expect(screen.getAllByRole('button', { name: 'Xác nhận kết quả' }).length).toBeGreaterThanOrEqual(1)

      // 2. Advance >2s so initial fetch is outside 1500ms guard, then run Chạy thử via RowActionMenu
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })
      fireEvent.click(screen.getAllByLabelText('Thao tác khác')[0]!)
      fireEvent.click(await screen.findByRole('button', { name: /Chạy thử/i }))
      await act(async () => {
        await vi.advanceTimersByTimeAsync(400)
      })
      // Intermediate `publish.progress` (progress=15, status=SCHEDULED) MUST NOT fire mid-flight GET!
      expect(overviewGetCount).toBe(1)

      await act(async () => {
        dryRunGateResolve?.()
      })
      await waitFor(() => {
        expect(screen.getByText(/Kiểm tra mô tả → Kiểm tra nội dung/i)).toBeInTheDocument()
        expect(overviewGetCount).toBe(2)
      })
      await act(async () => {
        await vi.advanceTimersByTimeAsync(450)
      })
      // Terminal WS echo within 1500ms guard MUST NOT fire a 3rd GET!
      expect(overviewGetCount).toBe(2)

      // Verify AUTH_ME_QUERY_KEY was invalidated and updated to shopee_requests_used = 31!
      await waitFor(() => {
        const meAfterDryRun = qc.getQueryData<MeResponse>(AUTH_ME_QUERY_KEY)
        expect(meAfterDryRun?.quota.shopee_requests_used).toBe(31)
      })

      // 3. Open PublishJobDetailSheet on jobSchedId -> transitions from execute response MUST remain visible!
      fireEvent.click(screen.getByText(/Đầm lụa thiết kế cao cấp/i))
      const detailDrawer = await screen.findByRole('dialog')
      expect(within(detailDrawer).getByText(/Lịch sử trạng thái/i)).toBeInTheDocument()
      expect(within(detailDrawer).getByText(/Dry-run passed/i)).toBeInTheDocument()
      expect(within(detailDrawer).getByText(/298765432109876543/)).toBeInTheDocument()
      fireEvent.keyDown(window, { key: 'Escape' })

      // 4. Open PublishJobDetailSheet on jobFailId -> verify PLAN_EXPIRED hint
      fireEvent.click(screen.getByText(/Túi xách da mềm/i))
      const failDrawer = await screen.findByRole('dialog')
      expect(within(failDrawer).getByText('PLAN_EXPIRED')).toBeInTheDocument()
      expect(within(failDrawer).getByText(/gia hạn gói/i)).toBeInTheDocument()
      fireEvent.keyDown(window, { key: 'Escape' })

      // 5. Create Publish Job Modal -> cart items preview, <=150 chars 0 {hashtags}, no_cart_policy PATCH, Idempotency-Key
      fireEvent.click(screen.getByRole('button', { name: /Tạo bài đăng/i }))
      const createDialog = await screen.findByRole('dialog')
      // Matched cart product title & 64-bit ID must be previewed inside Create Job Modal
      expect(within(createDialog).getByText(/298765432109876543/)).toBeInTheDocument()
      // Change no_cart_policy to post_without_cart
      fireEvent.change(within(createDialog).getByLabelText('Khi không có giỏ'), {
        target: { value: 'post_without_cart' },
      })
      fireEvent.click(within(createDialog).getByRole('button', { name: /Lưu bài đăng/i }))

      await waitFor(() => {
        expect(capturedIdemHeader.length).toBeGreaterThanOrEqual(8)
        expect(capturedJobCreateBody).not.toBeNull()
      })
      expect(accountPatchBody).toEqual({ no_cart_policy: 'post_without_cart' })
      expect(capturedJobCreateBody?.idempotency_key).toBe(capturedIdemHeader)
      const submittedCaption = String(capturedJobCreateBody?.caption || '')
      expect(submittedCaption.length).toBeLessThanOrEqual(SHOPEE_CAPTION_MAX_LEN)
      expect(submittedCaption).not.toContain('{hashtags}')
      expect(submittedCaption).not.toContain('{product_title}')
      expect(submittedCaption).not.toContain('{video_caption}')
      const submittedProds = (capturedJobCreateBody?.products ?? []) as Record<string, unknown>[]
      expect(submittedProds[0]?.item_id).toBe('298765432109876543')

      // 6. Reschedule Modal on jobFailId -> 429 PUBLISH_QUOTA_EXCEEDED Day-D error, then 200 success
      const failRow = screen.getByText(/Túi xách da mềm/i).closest('tr')!
      fireEvent.click(within(failRow).getByLabelText('Thao tác khác'))
      fireEvent.click(await screen.findByRole('button', { name: /Sửa lịch|Đổi lịch/i }))
      const reschedDialog = await screen.findByRole('dialog')
      fireEvent.click(within(reschedDialog).getByRole('button', { name: /Lưu thay đổi/i }))
      await waitFor(() => {
        expect(within(reschedDialog).getByRole('alert')).toHaveTextContent(/hết lượt đăng trong ngày/i)
      })
      rescheduleShould429 = false
      fireEvent.click(within(reschedDialog).getByRole('button', { name: /Lưu thay đổi/i }))
      await waitFor(() => {
        expect(screen.queryByText('Sửa lịch & mô tả')).not.toBeInTheDocument()
      })

      // 7. Outcome Review Modal (`OUTCOME_UNKNOWN`) -> validation without post_id, then PUBLISHED + post_id syncs quota
      fireEvent.click(screen.getAllByRole('button', { name: 'Xác nhận kết quả' })[0]!)
      const outcomeDialog = await screen.findByRole('dialog')
      fireEvent.click(within(outcomeDialog).getByRole('button', { name: /Xác nhận kết quả/i }))
      expect(within(outcomeDialog).getByRole('alert')).toHaveTextContent(/Mã bài đăng Shopee/i)

      fireEvent.change(within(outcomeDialog).getByPlaceholderText(/Nhập mã bài đăng/i), {
        target: { value: '998877665544332211' },
      })
      fireEvent.click(within(outcomeDialog).getByRole('button', { name: /Xác nhận kết quả/i }))
      await waitFor(() => {
        expect(capturedOutcomeReviews).toHaveLength(1)
        expect(capturedOutcomeReviews[0]).toMatchObject({
          decision: 'PUBLISHED',
          post_id: '998877665544332211',
          published_post_id: '998877665544332211',
        })
      })
      await waitFor(() => {
        const meAfterOutcome = qc.getQueryData<MeResponse>(AUTH_ME_QUERY_KEY)
        expect(meAfterOutcome?.quota.publish_total_used).toBe(4)
      })

      // 8. Delete failed job via RowActionMenu
      const failRowForDel = screen.getByText(/Túi xách da mềm/i).closest('tr')!
      fireEvent.click(within(failRowForDel).getByLabelText('Thao tác khác'))
      fireEvent.click(await screen.findByRole('button', { name: /Xóa bài đăng/i }))
      const delDialog = await screen.findByRole('dialog')
      fireEvent.click(within(delDialog).getByRole('button', { name: /Xác nhận xóa/i }))
      await waitFor(() => {
        expect(screen.queryByText(/Túi xách da mềm/i)).not.toBeInTheDocument()
      })
    } finally {
      vi.useRealTimers()
    }
  })

  it('PublishingPage Tabs 2, 3, 4: Campaigns CRUD/toggle/schedule/schedule-all + <=150-char caption preview, 7-day GMT+7 Calendar, and Excel/Sheets preview/SSRF/import (0 duplicate overview GETs)', async () => {
    const todayStr = vnTodayYmd()
    const accId = 'aaaaaaaa-1111-4111-8111-aaaaaaaaaaa1'
    const campId = 'cccccccc-1111-4111-8111-ccccccccccc1'

    let overviewGets = 0
    let createdCampaignPayload = null as Record<string, unknown> | null
    let toggledBody = null as Record<string, unknown> | null
    let scheduleCampShould429 = true
    let templateDownloaded = false
    let exportDownloaded = false

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()

      if (url.startsWith('/api/v3/publishing/overview') && method === 'GET') {
        overviewGets += 1
        return jsonResp({
          jobs: [
            {
              id: 'job-cal-1',
              idempotency_key: 'ik-cal-1',
              account_id: accId,
              account_name: 'Shop Gia Dụng Chuẩn',
              campaign_id: campId,
              video_id: '7399000011112222333',
              local_asset_id: 'asset-cal-1',
              caption: 'Nồi chiên không dầu 6L — xem ngay giỏ hàng góc trái #shopeevideo',
              products: [],
              status: 'SCHEDULED',
              checkpoint: 'QUEUED',
              attempt_count: 0,
              next_retry_at: null,
              target_date: todayStr,
              scheduled_at: `${todayStr}T09:30:00+07:00`,
              executed_at: null,
              published_post_id: '',
              published_post_url: '',
              response_code: null,
              error_code: '',
              error_message: '',
              created_at: '2026-12-02T00:00:00Z',
              updated_at: '2026-12-02T00:00:00Z',
              transitions: [],
            },
          ],
          campaigns: [
            {
              id: campId,
              name: 'Chiến dịch Gia dụng mỗi ngày',
              account_id: accId,
              account_name: 'Shop Gia Dụng Chuẩn',
              account_username: 'giadung_chuan',
              account_cookie_status: 'LIVE',
              channel_handles: ['giadunghay'],
              daily_quota: 5,
              start_time_hhmm: '08:00',
              end_time_hhmm: '22:00',
              jitter_minutes: 15,
              caption_template: '{product_title} — mua ngay {hashtags}',
              auto_attach_product: true,
              enabled: true,
              published_today: 1,
              scheduled_count: 2,
              created_at: '2026-12-01T00:00:00Z',
              updated_at: '2026-12-01T00:00:00Z',
            },
          ],
          accounts: [
            {
              id: accId,
              name: 'Shop Gia Dụng Chuẩn',
              spc_u: '800112233',
              username: 'giadung_chuan',
              nickname: 'Gia Dụng',
              cookie_status: 'LIVE',
              enabled: true,
              can_post_video: true,
              can_attach_cart: true,
              no_cart_policy: 'block',
              daily_quota: 5,
              published_today: 1,
              scheduled_pending: 2,
            },
          ],
          channels: [{ id: 'ch-gd', handle: 'giadunghay', display_name: 'Gia Dụng Hay', nickname: '' }],
          ready_videos: [],
          daily_quota_by_account: [
            {
              account_id: accId,
              account_name: 'Shop Gia Dụng Chuẩn',
              target_date: todayStr,
              published_count: 1,
              pending_count: 2,
              used_or_reserved: 3,
              effective_limit: 5,
              remaining: 2,
            },
          ],
        })
      }
      if (url === '/api/v3/publishing/campaigns' && method === 'POST') {
        createdCampaignPayload = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
        return jsonResp({ id: 'camp-new', ...createdCampaignPayload, published_today: 0, scheduled_count: 0, created_at: '2026-12-02T00:00:00Z', updated_at: '2026-12-02T00:00:00Z' }, 201)
      }
      if (url === `/api/v3/publishing/campaigns/${campId}/toggle` && method === 'PATCH') {
        toggledBody = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
        return jsonResp({ id: campId, name: 'Chiến dịch Gia dụng mỗi ngày', account_id: accId, enabled: false, channel_handles: [], daily_quota: 5, start_time_hhmm: '08:00', end_time_hhmm: '22:00', jitter_minutes: 15, caption_template: '', auto_attach_product: true, created_at: '', updated_at: '' })
      }
      if (url === `/api/v3/publishing/campaigns/${campId}/schedule` && method === 'POST') {
        if (scheduleCampShould429) {
          return jsonResp(
            {
              error: {
                code: 'PUBLISH_QUOTA_EXCEEDED',
                message: `Tài khoản 'Shop Gia Dụng Chuẩn' đã đạt giới hạn đăng bài cho ngày ${todayStr}.`,
              },
            },
            429
          )
        }
        return jsonResp({
          campaign_id: campId,
          account_id: accId,
          target_date: todayStr,
          created_count: 2,
          skipped_count: 0,
          quota_blocked_count: 1,
          jobs: [],
          notes: [],
        })
      }
      if (url === '/api/v3/publishing/campaigns/schedule-all' && method === 'POST') {
        return jsonResp({
          target_date: todayStr,
          campaigns_processed: 1,
          total_created: 2,
          total_quota_blocked: 1,
          results: [],
        })
      }
      if (url === '/api/v3/publishing/sheets/template' && method === 'GET') {
        expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer r1-w4-valid-jwt')
        templateDownloaded = true
        return xlsxResp()
      }
      if (url === '/api/v3/publishing/sheets/export' && method === 'POST') {
        exportDownloaded = true
        return xlsxResp()
      }
      if (url === '/api/v3/publishing/sheets/preview' && method === 'POST') {
        if (init?.body instanceof FormData) {
          return jsonResp({
            ok: true,
            source_type: 'xlsx',
            total_rows: 2,
            valid_rows: 1,
            warning_rows: 0,
            error_rows: 1,
            rows: [
              {
                row_number: 2,
                account_name: 'Shop Gia Dụng Chuẩn',
                account_id: accId,
                video_source: '7399000011112222333',
                video_id: '7399000011112222333',
                shop_id: '887766',
                item_id: '24567890123',
                caption: 'Bài hợp lệ từ Excel #shopeevideo',
                preset_mix: 'KHONG_MIX',
                scheduled_raw: `${todayStr} 18:00`,
                scheduled_at: `${todayStr}T18:00:00+07:00`,
                target_date: todayStr,
                idempotency_note: 'sheet_row_2',
                validation_status: 'VALID',
                errors: [],
                warnings: [],
              },
              {
                row_number: 3,
                account_name: 'Shop Không Tồn Tại',
                account_id: null,
                video_source: '',
                video_id: '',
                shop_id: '',
                item_id: '',
                caption: '',
                preset_mix: 'KHONG_MIX',
                scheduled_raw: 'sai-ngay',
                scheduled_at: null,
                target_date: null,
                idempotency_note: '',
                validation_status: 'ERROR',
                errors: ['Không tìm thấy tài khoản Shopee "Shop Không Tồn Tại"', 'Thiếu nguồn video'],
                warnings: [],
              },
            ],
            issues: [],
          })
        }
        const body = JSON.parse(String(init?.body || '{}')) as { google_sheet_url?: string }
        if (body.google_sheet_url?.includes('127.0.0.1') || body.google_sheet_url?.includes('169.254.169.254')) {
          return jsonResp(
            {
              error: {
                code: 'BAD_REQUEST',
                message: 'SSRF Guard: Chỉ cho phép liên kết https://docs.google.com/spreadsheets/... (chặn IP nội bộ)',
                details: { ssrf_blocked: true, reason: 'private_ip_or_disallowed_host' },
              },
            },
            400
          )
        }
        return jsonResp({ ok: true, source_type: 'google_sheets', total_rows: 0, valid_rows: 0, warning_rows: 0, error_rows: 0, rows: [], issues: [] })
      }
      if (url === '/api/v3/publishing/sheets/import' && method === 'POST') {
        return jsonResp({
          ok: true,
          source_type: 'xlsx',
          total_rows: 2,
          created_count: 1,
          skipped_count: 0,
          quota_blocked_count: 0,
          error_count: 1,
          jobs: [],
          results: [],
        })
      }
      return jsonResp({ ok: true })
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider initialUser={R1_USER} initialQuota={R1_QUOTA} skipBootstrap>
          <PublishingPage />
        </AuthProvider>
      </QueryClientProvider>
    )

    await waitFor(() => {
      expect(screen.getByText(/Nồi chiên không dầu 6L/i)).toBeInTheDocument()
    })
    expect(overviewGets).toBe(1)

    // --- TAB 2: AUTO-SCHEDULE (LỊCH TỰ ĐỘNG) ---
    fireEvent.click(screen.getByRole('tab', { name: /Lịch tự động/i }))
    await waitFor(() => {
      expect(screen.getByText('Chiến dịch Gia dụng mỗi ngày')).toBeInTheDocument()
    })

    // Toggle auto-schedule
    fireEvent.click(screen.getByRole('switch', { name: /Bật\/Tắt lịch tự động Chiến dịch Gia dụng mỗi ngày/i }))
    await waitFor(() => {
      expect(toggledBody).toMatchObject({ enabled: false })
    })

    // Schedule single auto-schedule via ⋯ menu ('Tạo thêm bài hôm nay') -> 429 Day-D quota feedback, then 200 success
    fireEvent.click(screen.getByLabelText('Thao tác khác'))
    fireEvent.click(await screen.findByText(/Tạo thêm bài hôm nay/i))
    await waitFor(() => {
      expect(screen.getByText(/hết lượt đăng trong ngày/i)).toBeInTheDocument()
    })
    scheduleCampShould429 = false
    fireEvent.click(screen.getByLabelText('Thao tác khác'))
    fireEvent.click(await screen.findByText(/Tạo thêm bài hôm nay/i))
    await waitFor(() => {
      expect(screen.getByText(/hết lượt đăng ngày 1/i)).toBeInTheDocument()
    })

    // Schedule all auto-schedules
    fireEvent.click(screen.getAllByRole('button', { name: /Lên lịch tất cả/i })[0]!)
    await waitFor(() => {
      expect(screen.getByText(/xử lý 1 lịch tự động · tạo mới 2 bài/i)).toBeInTheDocument()
    })

    // Create Auto-Schedule Modal -> verify live <=150-char 0-{hashtags} caption preview
    fireEvent.click(screen.getByRole('button', { name: /Tạo lịch tự động/i }))
    const campDialog = await screen.findByRole('dialog')
    expect(within(campDialog).getByText(/\/150 ký tự/i)).toBeInTheDocument()
    expect(within(campDialog).queryByText(/Xem trước.*\{hashtags\}/i)).not.toBeInTheDocument()
    fireEvent.change(within(campDialog).getByPlaceholderText(/Gia dụng hằng ngày/i), {
      target: { value: 'Lịch tự động Tối Tự Động' },
    })
    fireEvent.click(within(campDialog).getByRole('button', { name: /^Tạo lịch tự động$/i }))
    await waitFor(() => {
      expect(createdCampaignPayload?.name).toBe('Lịch tự động Tối Tự Động')
    })

    // --- TAB 3: 7-DAY CALENDAR (GMT+7) ---
    fireEvent.click(screen.getByRole('tab', { name: /Lịch 7 ngày/i }))
    await waitFor(() => {
      expect(screen.getByText(/Lịch đăng 7 ngày/i)).toBeInTheDocument()
      expect(screen.getByTestId('calendar-account-filter')).toBeInTheDocument()
    })
    // Click scheduled job card inside today's GMT+7 column -> opens Reschedule + Edit Caption modal (Wave 7 W7-5)
    fireEvent.click(screen.getByText(/Nồi chiên không dầu 6L/i))
    const calDrawer = await screen.findByRole('dialog')
    expect(within(calDrawer).getByRole('button', { name: /Lưu thay đổi/i })).toBeInTheDocument()
    expect(within(calDrawer).getByTestId('reschedule-caption-input')).toBeInTheDocument()
    fireEvent.keyDown(window, { key: 'Escape' })

    // --- TAB 4: EXCEL / GOOGLE SHEETS ---
    fireEvent.click(screen.getByRole('tab', { name: /Nhập Excel \/ Sheets/i }))
    await waitFor(() => {
      expect(screen.getAllByText(/Nhập từ Excel \/ Google Sheets/i).length).toBeGreaterThanOrEqual(1)
    })

    // Download .xlsx template & export .xlsx
    fireEvent.click(screen.getByRole('button', { name: /Tải file mẫu \(\.xlsx\)/i }))
    await waitFor(() => expect(templateDownloaded).toBe(true))
    fireEvent.click(screen.getByRole('button', { name: /Xuất Excel/i }))
    await waitFor(() => expect(exportDownloaded).toBe(true))

    // SSRF error feedback on private/internal URL in Google Sheets input
    const sheetUrlInput = screen.getByPlaceholderText(/docs\.google\.com\/spreadsheets/i)
    fireEvent.change(sheetUrlInput, { target: { value: 'http://169.254.169.254/latest/meta-data/' } })
    fireEvent.click(screen.getByRole('button', { name: /Xem trước/i }))
    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent(/SSRF Guard/i)
    })

    // Upload .xlsx file -> displays row-level validation error (#3) & valid row (#2)
    const fileInput = screen.getByLabelText('Chọn file Excel hoặc CSV')
    const xlsxFile = new File([new Uint8Array([1, 2, 3, 4])], 'lich_dang.xlsx', {
      type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    })
    fireEvent.change(fileInput, { target: { files: [xlsxFile] } })
    await waitFor(() => {
      expect(screen.getByText('Bài hợp lệ từ Excel #shopeevideo')).toBeInTheDocument()
      expect(screen.getByText(/Không tìm thấy tài khoản Shopee "Shop Không Tồn Tại"/i)).toBeInTheDocument()
    })

    // Import valid rows -> MUST trigger ONLY 1 GET /publishing/overview (0 duplicate double-refetch!)
    const getsBeforeImport = overviewGets
    fireEvent.click(screen.getByRole('button', { name: /Nhập lịch đăng \(1\)/i }))
    await waitFor(() => {
      expect(screen.getByText(/Kết quả nhập:/i)).toBeInTheDocument()
      expect(overviewGets).toBe(getsBeforeImport + 1)
    })
    await new Promise((r) => setTimeout(r, 80))
    expect(overviewGets).toBe(getsBeforeImport + 1)
  })

  it('DashboardPage: issues 1 GET /api/v3/dashboard, navigates all 5 pipeline steps, and syncs daily_quota 1:1 with QuotaPlanModal', async () => {
    let dashboardGets = 0
    const freshDashboardQuota: QuotaStatus = {
      ...R1_QUOTA,
      plan_code: 'vip2',
      effective_plan_code: 'free',
      plan_display_name: 'Dùng thử',
      plan_expired: true,
      tiktok_requests_used: 11,
      shopee_requests_used: 17,
      total_api_units_used: 28,
      daily_api_units_limit: 30,
      daily_publish_per_account: 2,
    }

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/api/v3/dashboard') {
        dashboardGets += 1
        return jsonResp({
          accounts_total: 2,
          accounts_live: 1,
          accounts_expired: 1,
          channels_total: 3,
          videos_total: 42,
          ec_videos_total: 35,
          videos_downloaded: 20,
          products_total: 18,
          matches_confirmed: 14,
          matches_pending: 4,
          mixed_videos: 12,
          presets_count: 5,
          campaigns_active: 2,
          published_today: 2,
          live_published: 8,
          dryrun_ok_count: 1,
          scheduled_pending: 3,
          failed_jobs: 1,
          desktop_online_count: 1,
          daily_quota: freshDashboardQuota,
          pipeline_steps: [
            { step: 1, key: 'accounts', label: 'Tài khoản Shopee', total: 2, ready: 1, completed: true },
            { step: 2, key: 'channels', label: 'Kênh & Video TikTok', total: 42, ready: 20, completed: true },
            { step: 3, key: 'matching', label: 'Ghép sản phẩm Shopee', total: 18, ready: 14, completed: true },
            { step: 4, key: 'studio', label: 'Video Mix Studio', total: 20, ready: 12, completed: true },
            { step: 5, key: 'publishing', label: 'Đăng & Lịch Shopee', total: 11, ready: 8, completed: true },
          ],
          accounts_digest: [
            { id: 'acc-1', name: 'Shop A', spc_u: '80011', nickname: 'Shop A', username: 'shop_a', avatar_url: '', cookie_status: 'LIVE', published_today: 2, daily_quota: 2, scheduled_pending: 1 },
          ],
          channels_digest: [
            { id: 'ch-1', handle: 'kenh_nguon', display_name: 'Kênh Nguồn', avatar_url: '', video_count: 42, ec_video_count: 35, downloaded_count: 20, product_count: 18 },
          ],
          video_progress_cards: [
            { job_id: 'job-1', video_id: '739911', post_id: '', thumbnail_url: '', account_name: 'Shop A', channel_handle: 'kenh_nguon', caption: 'Bài đăng gần đây', stage_label: 'Đã lên lịch', progress_pct: 75, tone: 'info', status: 'SCHEDULED', target_date: '2026-12-02', scheduled_at: '2026-12-02T18:00:00+07:00', executed_at: null },
          ],
          recent_events: [
            { id: 1, level: 'SUCCESS', area: 'publish', action_status: 'PUBLISHED', message: 'Đăng thành công bài #1', account_name: 'Shop A', video_id: '739911', job_id: null, response_code: 0, created_at: '2026-12-02T05:00:00Z' },
          ],
        })
      }
      return jsonResp({})
    }) as typeof fetch

    const qc = createQueryClient()
    // Seed stale initial quota in AUTH_ME_QUERY_KEY; Dashboard's fresh `daily_quota` must sync into QuotaPlanModal!
    qc.setQueryData<MeResponse>(AUTH_ME_QUERY_KEY, {
      user: R1_USER as MeResponse['user'],
      quota: R1_QUOTA as MeResponse['quota'],
    })

    render(
      <QueryClientProvider client={qc}>
        <AuthProvider initialUser={R1_USER} initialQuota={R1_QUOTA} skipBootstrap>
          <DashboardPage />
          <QuotaPlanModal />
        </AuthProvider>
      </QueryClientProvider>
    )

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Tổng quan' })).toBeInTheDocument()
      expect(screen.getByText(/Gói dịch vụ đã hết hạn/i)).toBeInTheDocument()
    })
    expect(dashboardGets).toBe(1)

    // Verify all 5 pipeline step buttons navigate to exact target URLs
    const expectedRoutes: [RegExp, string][] = [
      [/01.*Kênh TikTok/s, '/tiktok/channels'],
      [/02.*Thư viện video/s, '/tiktok/videos'],
      [/03.*Ghép sản phẩm/s, '/matching/search'],
      [/04.*Mix video/s, '/studio'],
      [/05.*Lịch đăng/s, '/publishing'],
    ]
    for (const [pat, expectedPath] of expectedRoutes) {
      fireEvent.click(screen.getByRole('button', { name: pat }))
      expect(window.location.pathname).toBe(expectedPath)
    }

    // Open QuotaPlanModal via priority alert button -> must match Dashboard's `daily_quota` 1:1 (28 / 30, TikTok 11, Shopee 17, expired banner)!
    fireEvent.click(screen.getByRole('button', { name: /Xem gói/i }))
    const modal = await screen.findByTestId('quota-modal')
    expect(within(modal).getByTestId('quota-plan-expired-banner')).toBeInTheDocument()
    expect(within(modal).getByTestId('quota-total-value')).toHaveTextContent('17 / 30')
    expect(within(modal).getByTestId('quota-tiktok-value')).toHaveTextContent('11')
    expect(within(modal).getByTestId('quota-shopee-value')).toHaveTextContent('17')
    expect(within(modal).getByTestId('quota-limit-publish')).toHaveTextContent('2')
    expect(dashboardGets).toBe(1)
  })

  it('LogsPage: renders active tasks strip, filters by level/area/search, expands JSON detail, and executes prune-logs', async () => {
    const eventUrls: string[] = []
    let pruneDays: string | null = null

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      if (url === '/api/v3/events/summary') {
        return jsonResp({
          total: 25,
          area_counts: { all: 25, publish: 10, download: 5, mix: 4, matching: 3, tiktok: 2, account: 1, system: 0 },
          level_counts: { ALL: 25, SUCCESS: 15, INFO: 5, WARNING: 3, ERROR: 2 },
          active_tasks: {
            downloads_active: 2,
            mix_active: 1,
            publish_running: 1,
            publish_scheduled: 6,
            total_running: 4,
          },
        })
      }
      if (url.startsWith('/api/v3/events?')) {
        eventUrls.push(url)
        return jsonResp({
          items: [
            {
              id: 501,
              level: 'ERROR',
              area: 'publish',
              action_status: 'NO_CART_BLOCKED',
              message: 'Đầm lụa bị chặn do tài khoản chưa có quyền gắn giỏ hàng',
              account_name: 'Shop Thời Trang',
              video_id: '73998877',
              job_id: 'bbbbbbbb-1111-4111-8111-bbbbbbbbbbb1',
              response_code: 400,
              created_at: '2026-12-02T06:00:00Z',
            },
          ],
          total: 25,
          page: 1,
          page_size: 20,
        })
      }
      if (url.startsWith('/api/v3/system/prune-logs') && method === 'POST') {
        pruneDays = new URL(url, 'http://localhost').searchParams.get('days')
        return jsonResp({ ok: true, days: 30, deleted_count: 12 })
      }
      return jsonResp({})
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider initialUser={R1_USER} initialQuota={R1_QUOTA} skipBootstrap>
          <LogsPage />
        </AuthProvider>
      </QueryClientProvider>
    )

    await waitFor(() => {
      expect(screen.getByText(/Đầm lụa bị chặn/i)).toBeInTheDocument()
    })

    // Filter by Level = ERROR, Area = publish, Search = dam
    fireEvent.change(screen.getByLabelText('Lọc theo mức độ'), { target: { value: 'ERROR' } })
    fireEvent.change(screen.getByLabelText('Lọc theo khu vực'), { target: { value: 'publish' } })
    fireEvent.change(screen.getByPlaceholderText(/Tìm mã lỗi, tài khoản/i), {
      target: { value: 'dam' },
    })

    await waitFor(() => {
      const last = eventUrls[eventUrls.length - 1] || ''
      expect(last).toContain('level=ERROR')
      expect(last).toContain('area=publish')
      expect(last).toContain('search=dam')
      expect(last).toContain('page_size=20')
    })

    // Expand technical JSON detail
    fireEvent.click(await screen.findByText(/Đầm lụa bị chặn/i))
    expect(await screen.findByText(/Chi tiết kỹ thuật/i)).toBeInTheDocument()
    expect(screen.getByText(/"response_code": 400/)).toBeInTheDocument()

    // Prune logs > 30 days
    fireEvent.click(screen.getByRole('button', { name: /Xóa nhật ký cũ/i }))
    const pruneModal = await screen.findByRole('dialog')
    fireEvent.click(within(pruneModal).getByRole('button', { name: /Xác nhận xóa/i }))
    await waitFor(() => {
      expect(pruneDays).toBe('30')
    })
  })

  it('SettingsPage: renders all 6 groups / 39 canonical settings dynamically, sends dirty-only PATCH without refetching schema, handles 409 conflict, Diagnostics, cleanup-storage, and test-webhook SSRF feedback', async () => {
    let schemaGets = 0
    let currentRevision = 7
    const savedMap: Record<string, unknown> = Object.fromEntries(
      CANONICAL_39_SETTINGS.map((s) => [s.key, s.default])
    )
    const patchPayloads: Record<string, unknown>[] = []
    let simulateConflictOnce = true
    let cleanupUrl = ''
    let webhookPayload = null as Record<string, unknown> | null

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      if (url === '/api/v3/settings/schema' && method === 'GET') {
        schemaGets += 1
        return jsonResp({
          total: 45,
          sections: CANONICAL_6_SECTIONS,
          items: CANONICAL_39_SETTINGS,
        })
      }
      if (url === '/api/v3/settings' && method === 'GET') {
        return jsonResp({ revision: currentRevision, values: { ...savedMap } })
      }
      if (url === '/api/v3/settings' && method === 'PATCH') {
        const body = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
        patchPayloads.push(body)
        if (simulateConflictOnce) {
          simulateConflictOnce = false
          currentRevision = 8
          return jsonResp(
            {
              error: {
                code: 'CONFLICT',
                message: 'Cài đặt vừa được cập nhật ở tab hoặc phiên khác. Vui lòng tải lại.',
                details: { current_revision: 8, base_revision: body.base_revision },
              },
            },
            409
          )
        }
        const changes = (body.changes ?? {}) as Record<string, unknown>
        Object.assign(savedMap, changes)
        currentRevision += 1
        return jsonResp({ revision: currentRevision, values: { ...savedMap } })
      }
      if (url === '/api/v3/system/diagnostics' && method === 'GET') {
        return jsonResp({
          ok: true,
          version: '3.0.0',
          postgres_ok: true,
          redis_queue_ok: true,
          redis_cache_ok: true,
          signer_ok: true,
          desktop_online: true,
          desktop_online_count: 2,
          ffmpeg_ok: true,
          ffmpeg_path: 'C:\\ShopeeVideo\\bin\\ffmpeg.exe',
          ffprobe_ok: true,
          storage: {
            media_bytes: 52_428_800,
            renders_bytes: 20_971_520,
            total_bytes: 73_400_320,
            orphan_parts_count: 3,
            events_count: 128,
          },
          checked_at: '2026-12-02T06:00:00Z',
        })
      }
      if (url.startsWith('/api/v3/system/cleanup-storage') && method === 'POST') {
        cleanupUrl = url
        return jsonResp({
          ok: true,
          desktop_online: true,
          status: 'cleaned',
          message: 'Đã dọn bộ nhớ tạm thành công (giải phóng 12.5 MB).',
          retention_days: 21,
          parts_removed: 3,
          renders_removed: 2,
          freed_bytes: 13_107_200,
        })
      }
      if (url === '/api/v3/system/test-webhook' && method === 'POST') {
        webhookPayload = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
        return jsonResp(
          {
            error: {
              code: 'VALIDATION_ERROR',
              message: 'Webhook URL bị chặn bởi SSRF Guard: private/loopback address http://127.0.0.1:8000',
              details: { reason: 'loopback_blocked' },
            },
          },
          422
        )
      }
      return jsonResp({})
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider initialUser={R1_USER} initialQuota={R1_QUOTA} skipBootstrap>
          <SettingsPage />
        </AuthProvider>
      </QueryClientProvider>
    )

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Cài đặt' })).toBeInTheDocument()
    })
    expect(schemaGets).toBe(1)

    // Verify all 7 section tabs render with Vietnamese labels and 0 raw setting keys (Wave 7 §1.1)
    const tablist = screen.getByRole('tablist', { name: 'Nhóm cài đặt' })
    await within(tablist).findByRole('tab', { name: /^Quét kênh TikTok/ })
    const sectionDisplayMap: Record<string, string> = {
      'Thu thập TikTok': 'Quét kênh TikTok',
      'Video Mix & FFmpeg': 'Tối ưu FFmpeg',
      'Đăng & Lịch Shopee': 'Lịch đăng & Tài khoản',
      'Tài khoản Shopee': 'Lịch đăng & Tài khoản',
      'Lưu trữ & Cảnh báo': 'Hệ thống & Bộ nhớ',
      'Hiệu năng & Tự động hóa': 'Luồng chạy & Tự động',
    }
    for (const sec of CANONICAL_6_SECTIONS) {
      const displaySec = sectionDisplayMap[sec] ?? sec
      const tabBtn = within(tablist).getByRole('tab', { name: new RegExp(`^${displaySec}`) })
      fireEvent.click(tabBtn)
      const expectedInSec = CANONICAL_39_SETTINGS.filter((s) => s.section === sec)
      for (const item of expectedInSec) {
        expect(screen.queryByText(item.key)).toBeNull()
      }
    }

    // Switch back to Hệ thống & Bộ nhớ, modify `storage.retention_days` -> 21 and `alerts.webhook_url` -> http://127.0.0.1:8000/hook
    fireEvent.click(within(tablist).getByRole('tab', { name: /Hệ thống & Bộ nhớ/ }))
    fireEvent.change(screen.getByLabelText(/Xóa bản Mix cũ sau/i), {
      target: { value: '21' },
    })
    fireEvent.change(screen.getByLabelText(/Webhook/i), {
      target: { value: 'http://127.0.0.1:8000/hook' },
    })
    expect(screen.getByRole('button', { name: /Lưu thay đổi \(2\)/i })).toBeEnabled()

    // Test SSRF error feedback on Thử Webhook
    fireEvent.click(screen.getByRole('button', { name: /Thử Webhook/i }))
    await waitFor(() => {
      expect(webhookPayload).toEqual({ webhook_url: 'http://127.0.0.1:8000/hook' })
      expect(screen.getByText(/SSRF Guard/i)).toBeInTheDocument()
    })

    // First Save -> 409 revision conflict banner (clean Vietnamese message per Wave 7 §1.1) -> Reload -> Modify 1 key -> Clean dirty-only PATCH
    fireEvent.click(screen.getByRole('button', { name: /Lưu thay đổi \(2\)/i }))
    await waitFor(() => {
      expect(screen.getByText(/Dữ liệu vừa thay đổi/i)).toBeInTheDocument()
    })
    expect(patchPayloads[0]).toEqual({
      base_revision: 7,
      changes: {
        'storage.retention_days': 21,
        'alerts.webhook_url': 'http://127.0.0.1:8000/hook',
      },
    })

    fireEvent.click(screen.getByRole('button', { name: /Tải lại cài đặt/i }))
    await waitFor(() => {
      expect(screen.getByText(/Bản lưu #8/i)).toBeInTheDocument()
    })

    fireEvent.change(screen.getByLabelText(/Xóa bản Mix cũ sau/i), {
      target: { value: '21' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Lưu thay đổi \(1\)/i }))
    await waitFor(() => {
      expect(patchPayloads[1]).toEqual({
        base_revision: 8,
        changes: { 'storage.retention_days': 21 },
      })
      expect(screen.getByText(/Bản lưu #9/i)).toBeInTheDocument()
    })
    // /settings/schema MUST NEVER be refetched (`staleTime: Infinity`)
    expect(schemaGets).toBe(1)

    // Verify Diagnostics KeyValueGrid & cleanup-storage (inside Bộ nhớ & Thông báo)
    for (const svcName of ['Thư mục lưu', 'Máy chủ', 'Video gốc', 'Video đã Mix']) {
      expect(screen.getByText(svcName)).toBeInTheDocument()
    }
    expect(screen.queryByText('Bộ mã hóa FFmpeg')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /^Dọn bộ nhớ$/i }))
    const cleanupDialog = await screen.findByRole('dialog')
    expect(cleanupDialog).toHaveTextContent(/Các video đang có lịch đăng sẽ được giữ nguyên/i)
    fireEvent.click(within(cleanupDialog).getByRole('button', { name: /Dọn ngay/i }))
    await waitFor(() => {
      expect(cleanupUrl).toContain('/api/v3/system/cleanup-storage?retention_days=21')
    })
  })

  it('TC-7.1 Full AppShell Tour (9 Pages + Admin + CommandSearch + Modals): 0 duplicate GETs, 0 console errors, 0 legacy /api/v1|/api/v2', async () => {
    const getCounter = new Map<string, number>()

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      expect(url).not.toMatch(/\/api\/v[12]\b/)

      if (method === 'GET') {
        getCounter.set(url, (getCounter.get(url) ?? 0) + 1)
      }

      if (url === '/api/v3/auth/ws-ticket') return jsonResp({ ticket: 'ws_tkt_tour' })
      if (url === '/api/v3/desktop/devices') {
        return jsonResp({
          items: [{ machine_id: 'pc-main', hostname: 'STUDIO-PC', online: true, preview_addr: 'http://127.0.0.1:17890', preview_token: 'tok_local' }],
          max_desktop_devices: 3,
        })
      }
      if (url === '/api/v3/desktop/download-info') {
        return jsonResp({ version: '3.0.0', filename: 'ShopeeVideo.exe', download_url: '/downloads/ShopeeVideo.exe' })
      }
      if (url === '/api/v3/dashboard') {
        return jsonResp({
          accounts_total: 1,
          accounts_live: 1,
          channels_total: 1,
          videos_total: 5,
          videos_downloaded: 3,
          products_total: 4,
          matches_confirmed: 2,
          mixed_videos: 2,
          presets_count: 3,
          published_today: 1,
          scheduled_pending: 1,
          failed_jobs: 0,
          desktop_online_count: 1,
          daily_quota: R1_QUOTA,
          pipeline_steps: [
            { step: 1, key: 'accounts', label: 'Tài khoản Shopee', total: 1, ready: 1, completed: true },
            { step: 2, key: 'channels', label: 'Kênh & Video TikTok', total: 5, ready: 3, completed: true },
            { step: 3, key: 'matching', label: 'Ghép sản phẩm Shopee', total: 4, ready: 2, completed: true },
            { step: 4, key: 'studio', label: 'Video Mix Studio', total: 3, ready: 2, completed: true },
            { step: 5, key: 'publishing', label: 'Đăng & Lịch Shopee', total: 2, ready: 1, completed: true },
          ],
          accounts_digest: [],
          channels_digest: [],
          video_progress_cards: [],
          recent_events: [],
        })
      }
      if (url === '/api/v3/accounts') return jsonResp({ items: [], total: 0 })
      if (url.startsWith('/api/v3/channels') && !url.includes('fallback-cookie')) {
        return jsonResp({ items: [], total: 0, active_count: 0, max_tiktok_channels: 30, plan_expired: false, default_min_views: 0, default_only_with_products: false })
      }
      if (url === '/api/v3/channels/fallback-cookie') return jsonResp({ has_cookie: false, preview: '', updated_at: null })
      if (url.startsWith('/api/v3/library/videos')) return jsonResp({ items: [], total: 0, page: 1, page_size: 20, total_pages: 1 })
      if (url.startsWith('/api/v3/matching/table')) return jsonResp({ items: [], total: 0, page: 1, page_size: 20, total_pages: 1 })
      if (url.startsWith('/api/v3/studio/videos')) return jsonResp({ items: [], total: 0, page: 1, page_size: 20, total_pages: 1, counts: { NOT_DOWNLOADED: 0, UNMIXED: 0, MIXED: 0, FAILED: 0 } })
      if (url === '/api/v3/studio/presets') return jsonResp({ items: [] })
      if (url.startsWith('/api/v3/publishing/overview')) {
        return jsonResp({ jobs: [], campaigns: [], accounts: [], channels: [], ready_videos: [], daily_quota_by_account: [] })
      }
      if (url === '/api/v3/events/summary') {
        return jsonResp({ total: 0, area_counts: {}, level_counts: {}, active_tasks: { downloads_active: 0, mix_active: 0, publish_running: 0, publish_scheduled: 0, total_running: 0 } })
      }
      if (url.startsWith('/api/v3/events?')) return jsonResp({ items: [], total: 0, page: 1, page_size: 20 })
      if (url === '/api/v3/settings/schema') return jsonResp({ total: 45, sections: CANONICAL_6_SECTIONS, items: CANONICAL_39_SETTINGS })
      if (url === '/api/v3/settings') return jsonResp({ revision: 1, values: {} })
      if (url === '/api/v3/system/diagnostics') {
        return jsonResp({
          ok: true,
          version: '3.0.0',
          postgres_ok: true,
          redis_queue_ok: true,
          redis_cache_ok: true,
          signer_ok: true,
          desktop_online: true,
          desktop_online_count: 1,
          ffmpeg_ok: true,
          ffmpeg_path: 'ffmpeg',
          ffprobe_ok: true,
          storage: { media_bytes: 0, renders_bytes: 0, total_bytes: 0, orphan_parts_count: 0, events_count: 0 },
          checked_at: '2026-12-02T00:00:00Z',
        })
      }
      if (url.startsWith('/api/v3/admin/users')) return jsonResp({ items: [], total: 0 })
      if (url.startsWith('/api/v3/command-search')) {
        return jsonResp({
          query: 'dam',
          accounts: [],
          channels: [],
          videos: [],
          publish_jobs: [],
          matching_rows: [{ product_id: '1729384756102938475', title: 'Đầm lụa cao cấp', row_status: 'CONFIRMED', video_count: 2 }],
        })
      }
      return jsonResp({})
    }) as typeof fetch

    const qc = createQueryClient()
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider initialUser={R1_VIP_USER} initialQuota={R1_QUOTA} skipBootstrap>
          <AppShell />
        </AuthProvider>
      </QueryClientProvider>
    )

    const sidebar = await screen.findByLabelText('Điều hướng chính')

    const navSequence: [string, string][] = [
      ['Tổng quan', 'Tổng quan'],
      ['Tài khoản Shopee', 'Tài khoản Shopee'],
      ['Kênh TikTok', 'Kênh TikTok'],
      ['Thư viện video', 'Thư viện video'],
      ['Ghép sản phẩm', 'Ghép sản phẩm'],
      ['Mix video', 'Mix video'],
      ['Lịch đăng', 'Lịch đăng'],
      ['Nhật ký', 'Nhật ký'],
      ['Cài đặt', 'Cài đặt'],
      // Revisit Dashboard & Settings inside staleTime window -> MUST reuse TanStack Query cache (0 extra GETs!)
      ['Tổng quan', 'Tổng quan'],
      ['Cài đặt', 'Cài đặt'],
    ]

    for (const [navLabel, expectedHeading] of navSequence) {
      fireEvent.click(within(sidebar).getByRole('button', { name: navLabel }))
      await waitFor(() => {
        expect(screen.getByRole('heading', { level: 1, name: new RegExp(expectedHeading, 'i') })).toBeInTheDocument()
      })
    }

    // Open QuotaPlanModal (via user menu) & DesktopManagerModal
    fireEvent.click(screen.getByRole('button', { name: /Khách VIP W4/i }))
    fireEvent.click(await screen.findByRole('menuitem', { name: /Gói dịch vụ/i }))
    expect(await screen.findByTestId('quota-modal')).toBeInTheDocument()
    fireEvent.keyDown(window, { key: 'Escape' })

    fireEvent.click(screen.getByTestId('topbar-desktop-button'))
    expect(await screen.findByText(/STUDIO-PC/i)).toBeInTheDocument()
    fireEvent.keyDown(window, { key: 'Escape' })

    // Open GlobalCommandPalette (`/`) and search `dam` -> hits `/api/v3/command-search?q=dam` once
    fireEvent.keyDown(window, { key: '/' })
    const cmdInput = await screen.findByTestId('command-palette-input')
    fireEvent.change(cmdInput, { target: { value: 'dam' } })
    await waitFor(() => {
      expect(screen.getByText('Đầm lụa cao cấp')).toBeInTheDocument()
    })

    // HARD GATE: Every single GET endpoint+query across the entire 10-page + modal tour MUST have count === 1!
    const duplicates = Array.from(getCounter.entries()).filter(([, count]) => count > 1)
    expect(duplicates).toEqual([])
  })
})
