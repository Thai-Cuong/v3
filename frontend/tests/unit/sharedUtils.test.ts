import { describe, expect, it } from 'vitest'
import {
  DEFAULT_CAPTION_TEMPLATE,
  DEFAULT_HASHTAGS,
  SHOPEE_CAPTION_MAX_LEN,
  formatShopeeCaption,
  normalizeHashtags,
  stripHashtags,
} from '@/shared/caption'
import { fmtBytes, fmtCompact, fmtDateOnly, fmtDuration, fmtVnd } from '@/shared/format'
import { pathForRoute, readLocationQuery, routeFromLocation, routeFromPath } from '@/shared/router'

describe('shared/caption.ts', () => {
  it('normalizes and deduplicates hashtags', () => {
    expect(normalizeHashtags('shopeevideo, #review review #sanphamhay')).toEqual([
      '#shopeevideo',
      '#review',
      '#sanphamhay',
    ])
  })

  it('strips hashtags cleanly from text', () => {
    expect(stripHashtags('Áo thun mát lạnh #shopee #sale1212 mua ngay')).toBe('Áo thun mát lạnh mua ngay')
  })

  it('enforces max 150 characters while preserving hashtags', () => {
    const longTitle = 'Bộ quần áo thể thao nam nữ cao cấp thoáng khí co giãn 4 chiều mặc đi tập gym chạy bộ dạo phố siêu bền đẹp mẫu mới nhất năm nay giá cực kỳ ưu đãi'
    const res = formatShopeeCaption({
      template: DEFAULT_CAPTION_TEMPLATE,
      productTitle: longTitle,
      defaultHashtags: DEFAULT_HASHTAGS,
    })
    expect(res.length).toBeLessThanOrEqual(SHOPEE_CAPTION_MAX_LEN)
    expect(res.wasTrimmed).toBe(true)
    expect(res.hashtags).toContain('#shopeevideo')
  })
})

describe('shared/format.ts', () => {
  it('formats compact numbers, VND currency, bytes, duration, and date', () => {
    expect(fmtCompact(1_500_000)).toBe('1.5M')
    expect(fmtCompact(2_400)).toBe('2.4K')
    expect(fmtCompact(null)).toBe('—')
    expect(fmtVnd(1_250_000)).toBe('1.25tr ₫')
    expect(fmtBytes(1536)).toBe('1.5 KB')
    expect(fmtDuration(75)).toBe('1:15')
    expect(fmtDuration(45)).toBe('45s')
    expect(fmtDateOnly(null)).toBe('Không giới hạn')
  })
})

describe('shared/router.ts', () => {
  it('maps all 9 canonical V2 Next customer paths and falls back unknown /admin path to dashboard', () => {
    expect(routeFromPath('/')).toBe('dashboard')
    expect(routeFromPath('/accounts')).toBe('accounts')
    expect(routeFromPath('/tiktok/channels')).toBe('channels')
    expect(routeFromPath('/tiktok/videos')).toBe('library')
    expect(routeFromPath('/matching/search')).toBe('matching')
    expect(routeFromPath('/studio')).toBe('studio')
    expect(routeFromPath('/publishing')).toBe('publishing')
    expect(routeFromPath('/logs')).toBe('logs')
    expect(routeFromPath('/settings')).toBe('settings')
    expect(routeFromPath('/admin')).toBe('dashboard')
  })

  it('builds and parses query parameters cleanly', () => {
    expect(pathForRoute('library', { channel: 'demo', q: 'ao thun' })).toBe(
      '/tiktok/videos?channel=demo&q=ao+thun'
    )
    expect(routeFromLocation('/accounts', '#/studio')).toBe('studio')
    expect(readLocationQuery('?channel=abc&q=test')).toEqual({ channel: 'abc', q: 'test' })
  })
})
