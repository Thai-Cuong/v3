import React from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { resetApiClientState, setAccessToken } from '@/shared/api/httpClient'
import { createQueryClient } from '@/shared/api/queryClient'
import { AuthProvider } from '@/apps/customer/shell/CustomerProviders'
import type { AuthUser, QuotaStatus } from '@/shared/types'
import SettingsPage from '@/apps/customer/features/settings/SettingsPage'
import {
  SHOPEE_CAPTION_MAX_LEN,
  cleanProductTitle,
  cleanVideoDescription,
  formatShopeeCaption,
} from '@/shared/caption'

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const TEST_USER: AuthUser = {
  id: 'u-settings-test',
  email: 'seller@example.com',
  name: 'Seller',
  plan_code: 'vip1',
  plan_expires_at: null,
  email_verified: true,
  is_suspended: false,
  created_at: '2026-12-01T00:00:00Z',
}

const TEST_QUOTA: QuotaStatus = {
  plan_code: 'vip1',
  effective_plan_code: 'vip1',
  plan_expired: false,
  shopee_accounts_used: 1,
  max_shopee_accounts: 10,
  tiktok_channels_used: 1,
  max_tiktok_channels: 10,
  desktop_devices_used: 1,
  max_desktop_devices: 3,
  daily_publish_per_account: 50,
  tiktok_requests_used: 5,
  shopee_requests_used: 5,
  shopee_signs_used: 2,
  total_api_units_used: 10,
  daily_api_units_limit: 500,
  publish_total_used: 1,
  reset_at: '2026-12-04T00:00:00+07:00',
}

function renderSettingsPage() {
  const qc = createQueryClient()
  return render(
    <QueryClientProvider client={qc}>
      <AuthProvider initialUser={TEST_USER} initialQuota={TEST_QUOTA} skipBootstrap>
        <SettingsPage />
      </AuthProvider>
    </QueryClientProvider>
  )
}

const MOCK_6TAB_SCHEMA = {
  total: 8,
  sections: [
    'Tối ưu FFmpeg',
    'Luồng chạy & Tự động',
    'Quét kênh TikTok',
    'Ghép sản phẩm',
    'Lịch đăng & Tài khoản',
    'Hệ thống & Bộ nhớ',
  ],
  items: [
    {
      key: 'ffmpeg.hw_accel',
      section: 'Tối ưu FFmpeg',
      label: 'Ưu tiên VGA khi Mix (FFmpeg)',
      type: 'enum',
      effect: 'Ưu tiên VGA',
      editable: true,
      default: 'auto',
      options: ['auto', 'nvenc', 'qsv', 'amf', 'cpu'],
    },
    {
      key: 'ffmpeg.preset',
      section: 'Tối ưu FFmpeg',
      label: 'Tốc độ xử lý FFmpeg',
      type: 'enum',
      effect: 'Tốc độ FFmpeg',
      editable: true,
      default: 'veryfast',
      options: ['superfast', 'veryfast', 'fast', 'medium'],
    },
    {
      key: 'ffmpeg.threads',
      section: 'Tối ưu FFmpeg',
      label: 'Số luồng CPU / 1 video Mix',
      type: 'integer',
      step: 1,
      effect: '0 = Tự động',
      editable: true,
      default: 0,
      bounds: [0, 16],
    },
    {
      key: 'download.max_concurrency',
      section: 'Luồng chạy & Tự động',
      label: 'Số video tải cùng lúc',
      type: 'integer',
      step: 1,
      effect: '1-8',
      editable: true,
      default: 3,
      bounds: [1, 8],
    },
    {
      key: 'mix.max_concurrency',
      section: 'Luồng chạy & Tự động',
      label: 'Số video Mix cùng lúc',
      type: 'integer',
      step: 1,
      effect: '1-6',
      editable: true,
      default: 2,
      bounds: [1, 6],
    },
    {
      key: 'tiktok.default_video_count',
      section: 'Quét kênh TikTok',
      label: 'Số video mặc định / lần quét',
      type: 'integer',
      step: 15,
      effect: '15 video/trang',
      editable: true,
      default: 30,
      bounds: [15, 450],
    },
    {
      key: 'storage.retention_days',
      section: 'Hệ thống & Bộ nhớ',
      label: 'Xóa bản Mix cũ sau (ngày)',
      type: 'integer',
      step: 1,
      effect: '0 = giữ nguyên bản Mix',
      editable: true,
      default: 14,
      bounds: [0, 365],
    },
    {
      key: 'alerts.webhook_url',
      section: 'Hệ thống & Bộ nhớ',
      label: 'Link Webhook báo lỗi',
      type: 'string',
      effect: 'Webhook cảnh báo',
      editable: true,
      default: '',
    },
  ],
}

describe('Settings 5-Tab Redesign, Hardware Recommend, Privacy Scoping & Caption Cleaner', () => {
  const origFetch = globalThis.fetch

  beforeEach(() => {
    resetApiClientState()
    setAccessToken('test-jwt-token')
    vi.restoreAllMocks()
  })

  afterEach(() => {
    globalThis.fetch = origFetch
    cleanup()
  })

  it('applies hardware recommendation 1-click, passes retention_days=0 truthfully, and scopes Privacy panel ONLY to Hệ thống & Bộ nhớ', async () => {
    let patchedBody: Record<string, unknown> | null = null
    let cleanupUrl = ''
    const diagUrls: string[] = []

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method || 'GET').toUpperCase()
      if (url === '/api/v3/settings/schema') return jsonResp(MOCK_6TAB_SCHEMA)
      if (url === '/api/v3/settings' && method === 'GET') {
        return jsonResp({
          revision: 5,
          values: {
            'ffmpeg.hw_accel': 'cpu',
            'ffmpeg.preset': 'medium',
            'ffmpeg.threads': 0,
            'download.max_concurrency': 3,
            'mix.max_concurrency': 2,
            'tiktok.default_video_count': 30,
            'storage.retention_days': 0,
            'alerts.webhook_url': '',
          },
        })
      }
      if (url === '/api/v3/settings' && method === 'PATCH') {
        patchedBody = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
        return jsonResp({
          revision: 6,
          values: {
            'ffmpeg.hw_accel': 'cpu',
            'ffmpeg.preset': 'medium',
            'ffmpeg.threads': 0,
            'download.max_concurrency': 3,
            'mix.max_concurrency': 2,
            'tiktok.default_video_count': 30,
            'storage.retention_days': 0,
            'alerts.webhook_url': '',
            ...(patchedBody.changes as Record<string, unknown>),
          },
        })
      }
      if (url.startsWith('/api/v3/system/diagnostics')) {
        diagUrls.push(url)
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
          ffmpeg_path: 'C:\\ffmpeg.exe',
          ffprobe_ok: true,
          storage: {
            data_dir: 'C:\\SVSData',
            media_bytes: 1024 * 1024,
            renders_bytes: 2048 * 1024,
            total_bytes: 3072 * 1024,
            orphan_parts_count: 3,
            events_count: 10,
          },
          hardware: {
            os: 'windows',
            arch: 'amd64',
            cpu_model: 'AMD Ryzen 7 7800X3D',
            cpu_cores: 16,
            ram_gb: 32,
            gpu_name: 'NVIDIA GeForce RTX 4070',
            gpu_vendor: 'nvidia',
            gpus: ['NVIDIA GeForce RTX 4070'],
            ffmpeg_ok: true,
            available_encoders: ['h264_nvenc', 'libx264'],
            recommended: {
              hw_accel: 'nvenc',
              preset: 'veryfast',
              threads: 4,
              mix_concurrency: 3,
              download_concurrency: 4,
              reason: 'Phát hiện VGA RTX 4070 hỗ trợ NVENC.',
            },
          },
          checked_at: '2026-12-03T10:00:00Z',
        })
      }
      if (url.startsWith('/api/v3/system/cleanup-storage') && method === 'POST') {
        cleanupUrl = url
        return jsonResp({
          ok: true,
          desktop_online: true,
          status: 'cleaned',
          message: 'Đã dọn 3 file tạm, giữ nguyên bản Mix.',
          retention_days: 0,
          parts_removed: 3,
          renders_removed: 0,
          freed_bytes: 4096,
        })
      }
      return jsonResp({})
    }) as typeof fetch

    renderSettingsPage()

    // 1. Hardware auto-recommend card renders inside Hiệu suất & FFmpeg and applies values with 1 click
    const recCard = await screen.findByTestId('hardware-recommend-card')
    expect(within(recCard).getByText(/NVIDIA GeForce RTX 4070/i)).toBeInTheDocument()

    // Clicking "Dò lại" must force refresh=true on /api/v3/system/diagnostics
    fireEvent.click(screen.getByTestId('hardware-redetect-btn'))
    await waitFor(() => {
      expect(diagUrls).toContain('/api/v3/system/diagnostics?refresh=true')
    })

    fireEvent.click(screen.getByTestId('apply-hardware-recommend-btn'))

    fireEvent.click(screen.getByRole('button', { name: /Lưu thay đổi/i }))
    await waitFor(() => {
      expect(patchedBody).toEqual({
        base_revision: 5,
        changes: {
          'ffmpeg.hw_accel': 'nvenc',
          'ffmpeg.preset': 'veryfast',
          'ffmpeg.threads': 4,
          'mix.max_concurrency': 3,
          'download.max_concurrency': 4,
        },
      })
    })

    // 2. Triple-click Bản lưu -> switches to Hệ thống & Bộ nhớ and shows privacy panel ONLY in that tab!
    const trigger = screen.getByTestId('settings-version-trigger')
    fireEvent.click(trigger, { detail: 3 })
    expect(await screen.findByTestId('settings-privacy-panel')).toBeInTheDocument()

    // Switch to Quét kênh TikTok -> privacy panel MUST disappear!
    fireEvent.click(screen.getByRole('tab', { name: /Quét kênh TikTok/i }))
    expect(screen.queryByTestId('settings-privacy-panel')).toBeNull()

    // Switch back to Hệ thống & Bộ nhớ -> privacy panel reappears and cleanup respects retention_days=0!
    fireEvent.click(screen.getByRole('tab', { name: /Hệ thống & Bộ nhớ/i }))
    expect(screen.getByTestId('settings-privacy-panel')).toBeInTheDocument()
    expect(screen.getByTestId('settings-test-webhook-btn')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /^Dọn bộ nhớ$/i }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent(/giữ nguyên toàn bộ bản Mix/i)
    fireEvent.click(within(dialog).getByRole('button', { name: /Dọn ngay/i }))
    await waitFor(() => {
      expect(cleanupUrl).toContain('retention_days=0')
    })
  })

  it('cleans noisy Shopee titles & TikTok captions, preserves real specs, applies multi-product A4 rule, and stays <= 150 chars', () => {
    const cleanedTitle = cleanProductTitle(
      '[ 𝐌𝐓𝐌 𝐒𝐓𝐎𝐑𝐄 ] Kem Chống Nắng Kiềm Dầu SPF50+ UV400 Freeship Xtra (Tặng quà) Mã SP092, sẵ....',
      'MTM STORE'
    )
    expect(cleanedTitle).not.toMatch(/MTM|Freeship|Tặng quà|SP092|sẵ/i)
    expect(cleanedTitle).toContain('SPF50+')
    expect(cleanedTitle).toContain('UV400')

    const cleanedVid = cleanVideoDescription(
      'Set đồ đi biển cực xinh nhà @thanhdongian bấm giỏ vàng góc trái nha #thanhdongian #fyp #xuhuong',
      'thanhdongian',
      'Thành Đơn Giản'
    )
    expect(cleanedVid).toBe('Set đồ đi biển cực xinh nhà')

    // Rule A4: 2+ products -> prioritize cleaned video description over single product title
    const multiCap = formatShopeeCaption({
      template: '{product_name} — xem ngay giỏ hàng góc trái {hashtags}',
      videoCaption: 'Outfit đi chơi cuối tuần siêu tôn dáng #fyp #thanhdongian',
      products: [
        { title: 'Áo sơ mi basic A102', comm_rate: 8 },
        { title: 'Chân váy xếp ly cao cấp B205', comm_rate: 15 },
      ],
      defaultHashtags: '#shopeevideo #review #sanphamhay',
      channelHandle: 'thanhdongian',
    })
    expect(multiCap.text).toContain('Outfit đi chơi cuối tuần siêu tôn dáng')
    expect(multiCap.length).toBeLessThanOrEqual(SHOPEE_CAPTION_MAX_LEN)

    // Rule A4 fallback: 2+ products with hashtag-only TikTok caption -> pick highest-commission Shopee product!
    const fallbackCap = formatShopeeCaption({
      template: '{product_name} {hashtags}',
      videoCaption: '#fyp #xuhuong #viral',
      products: [
        { title: '[SALE] Áo sơ mi basic A102', comm_rate: 8 },
        { title: '[CHÍNH HÃNG] Chân váy xếp ly cao cấp B205', comm_rate: 18 },
      ],
      defaultHashtags: '#shopeevideo #review',
    })
    expect(fallbackCap.text).toContain('Chân váy xếp ly cao cấp')
    expect(fallbackCap.text).not.toContain('B205')
    expect(fallbackCap.length).toBeLessThanOrEqual(SHOPEE_CAPTION_MAX_LEN)
  })
})
