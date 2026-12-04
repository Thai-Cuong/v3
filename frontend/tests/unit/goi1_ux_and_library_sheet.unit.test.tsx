import React from 'react'
import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { cleanDisplayText, parseSafeBoldSegments } from '@/shared/format'
import { DataTable, type ColumnSpec } from '@/shared/ui'
import { VideoDetailSheet } from '@/apps/customer/features/library/VideoDetailSheet'
import {
  LibraryGridView,
  buildLibraryColumns,
} from '@/apps/customer/features/library/libraryTableAndGrid'
import { MatchRowCard, MatchingListHeader } from '@/apps/customer/features/matching/MatchRowCard'
import type { LibraryVideoItem } from '@/api/queries/library'
import type { MatchingTableRow } from '@/api/queries/matching'

const sampleVideo: LibraryVideoItem = {
  id: 'vid-uuid-1',
  video_id: '7715458899792514312',
  channel_handle: 'thanhdongian.dtt',
  description: '\uFFFCÁo Polo Dài Tay Dệt Kim ZONEF',
  cover_url: 'https://p16-sign.tiktokcdn.com/cover.jpg',
  has_playable_url: false,
  views: 12000,
  likes: 450,
  comments: 12,
  shares: 5,
  duration_sec: 48,
  created_time: '2026-12-04T10:00:00Z',
  updated_at: '2026-12-04T10:00:00Z',
  is_ec_video: true,
  has_shop_product: true,
  local_status: 'REMOTE',
  mix_status: 'NOT_DOWNLOADED',
  asset_id: '',
  latest_render_asset_id: '',
  device_machine_id: '',
  products: [
    {
      product_id: '1732152138839721108',
      title: '\uFFFC[ New Arrival ] Polo Cá Mập Basic',
      anchor_keyword: 'polo ca map basic',
      cover_url: 'https://p16-sign.tiktokcdn.com/prod.jpg',
      confirmed_match_count: 1,
    },
  ],
}

const sampleRejectedRow: MatchingTableRow = {
  id: 'tp-uuid-1',
  product_id: '1732152138839721108',
  title: '\uFFFCÁo Len Half Zip',
  anchor_keyword: 'ao len half zip',
  category_path: 'Thời trang nam',
  cover_url: 'https://p16-sign.tiktokcdn.com/prod.jpg',
  images: ['https://p16-sign.tiktokcdn.com/prod.jpg'],
  selected_image_index: 0,
  crop_box: null,
  auto_match_status: 'REJECTED',
  video_count: 2,
  confirmed_count: 0,
  updated_at: '2026-12-04T10:00:00Z',
  matches: [
    {
      match_id: 'match-rej-1',
      shopee_product_id: 'sp-1',
      item_id: '40818481828',
      shop_id: '123456',
      external_id: 'sp_40818481828',
      shop_name: 'Zonef Official',
      is_mall: true,
      title: '\uFFFCÁo Len Half Zip Shopee',
      price_vnd: 199000,
      sold_count: 1200,
      rating_star: 4.9,
      comm_rate: 8.5,
      offer_link: 'https://shopee.vn/product/123456/40818481828',
      image_url: 'https://down-aka-vn.img.susercontent.com/sp.jpg',
      confidence: 0.94,
      image_score: 0.95,
      text_score: 0.92,
      status: 'REJECTED',
      source: 'hybrid',
    },
  ],
}

describe('Gói 1 UX utilities, unified VideoDetailSheet, Library clicks & Matching reject/restore', () => {
  it('strips U+FFFC junk characters in cleanDisplayText and safely parses <b> tags without raw HTML', () => {
    expect(cleanDisplayText('\uFFFC[ New Arrival ]   Polo\u200B Basic')).toBe('[ New Arrival ] Polo Basic')
    expect(parseSafeBoldSegments('<b></b>')).toEqual([])

    const segments = parseSafeBoldSegments(
      'Thiết lập <b>Dấu vân tay</b> để bảo mật<br/>tốt hơn <script>alert(1)</script>!'
    )
    expect(segments).toEqual([
      { text: 'Thiết lập ', bold: false },
      { text: 'Dấu vân tay', bold: true },
      { text: ' để bảo mật tốt hơn alert(1)!', bold: false },
    ])
    const combined = segments.map((s) => s.text).join('')
    expect(combined).not.toContain('<b>')
    expect(combined).not.toContain('</b>')
    expect(combined).not.toContain('<script>')
  })

  it('VideoDetailSheet groups "Sản phẩm trong giỏ TikTok" with "Mở trên TikTok", enlarges player, and avoids broken iframe for REMOTE videos', () => {
    const onDownload = vi.fn()
    render(
      <VideoDetailSheet
        video={sampleVideo}
        canStreamDetail={false}
        detailStreamUrl=""
        refreshPending={false}
        downloadPending={false}
        onClose={vi.fn()}
        onVideoError={vi.fn()}
        onOpenQuickPipeline={vi.fn()}
        onRefreshUrl={vi.fn()}
        onDownload={onDownload}
        onNavigateStudio={vi.fn()}
        onNavigateMatching={vi.fn()}
      />
    )

    expect(screen.queryByTestId('tiktok-embed-iframe')).toBeNull()
    const stage = screen.getByTestId('library-video-player-stage')
    fireEvent.click(within(stage).getByRole('button', { name: /Tải video về máy/i }))
    expect(onDownload).toHaveBeenCalledWith('7715458899792514312')

    const originAndProducts = screen.getByTestId('library-detail-origin-and-products')
    expect(within(originAndProducts).getByRole('link', { name: /Mở trên TikTok/i })).toBeInTheDocument()
    expect(within(originAndProducts).getByText(/Sản phẩm trong giỏ TikTok \(1\)/i)).toBeInTheDocument()
    expect(within(originAndProducts).getByText('[ New Arrival ] Polo Cá Mập Basic')).toBeInTheDocument()
    expect(screen.queryByText(/\uFFFC/)).toBeNull()
  })

  it('VideoDetailSheet renders large native <video> player when downloaded stream is ready', () => {
    render(
      <VideoDetailSheet
        video={{ ...sampleVideo, local_status: 'DOWNLOADED', asset_id: 'asset-1' }}
        canStreamDetail
        detailStreamUrl="http://127.0.0.1:17890/media/asset-1?token=abc"
        refreshPending={false}
        downloadPending={false}
        onClose={vi.fn()}
        onVideoError={vi.fn()}
        onOpenQuickPipeline={vi.fn()}
        onRefreshUrl={vi.fn()}
        onDownload={vi.fn()}
        onNavigateStudio={vi.fn()}
        onNavigateMatching={vi.fn()}
      />
    )
    const player = screen.getByTestId('library-detail-video-player') as HTMLVideoElement
    expect(player.tagName).toBe('VIDEO')
    expect(player.src).toContain('http://127.0.0.1:17890/media/asset-1')
  })

  it('Library table thumbnail click and grid play click both invoke the single unified onOpenDetail callback', () => {
    const onOpenDetail = vi.fn()
    const cols = buildLibraryColumns({
      autoPrepareByVideo: {},
      defaultPreset: null,
      downloading: false,
      resolveThumbForVideo: (v) => v.cover_url,
      onOpenDetail,
      openQuickPipeline: vi.fn(),
      handleDownloadIds: vi.fn(),
      handleBulkManualMix: vi.fn(),
      handleRefreshUrl: vi.fn(),
      navigate: vi.fn(),
    })

    const { unmount } = render(
      <DataTable
        columns={cols}
        data={[sampleVideo]}
        getRowId={(v) => v.video_id}
        onRowClick={onOpenDetail}
        minWidth="760px"
      />
    )
    fireEvent.click(screen.getByRole('button', { name: /Xem chi tiết video 7715458899792514312/i }))
    expect(onOpenDetail).toHaveBeenCalledTimes(1)
    expect(onOpenDetail).toHaveBeenCalledWith(sampleVideo)
    unmount()

    render(
      <LibraryGridView
        items={[sampleVideo]}
        selectedIds={[]}
        autoPrepareByVideo={{}}
        resolveThumbForVideo={(v) => v.cover_url}
        onToggleSelect={vi.fn()}
        onOpenDetail={onOpenDetail}
      />
    )
    fireEvent.click(screen.getByRole('button', { name: /Xem chi tiết video 7715458899792514312/i }))
    expect(onOpenDetail).toHaveBeenCalledTimes(2)
  })

  it('MatchRowCard renders Khôi phục on REJECTED row with Duyệt disabled, and MatchingListHeader triggers Undo', () => {
    const onRestoreRow = vi.fn()
    const onUndoBanner = vi.fn()
    render(
      <div>
        <MatchingListHeader
          lastRejected={{ title: '\uFFFCÁo Len Half Zip', matchIds: ['match-rej-1'] }}
          restoring={false}
          showShortcuts
          onRestore={onUndoBanner}
          onDismissUndo={vi.fn()}
        />
        <MatchRowCard
          row={sampleRejectedRow}
          isSelected={false}
          isFocused={false}
          busy={false}
          refreshMediaPending={false}
          onRowClick={vi.fn()}
          onToggleSelect={vi.fn()}
          onRefreshRowMedia={vi.fn()}
          onOpenCompare={vi.fn()}
          onSelectSavedPreview={vi.fn()}
          onSelectReviewPreview={vi.fn()}
          onRemoveSavedChip={vi.fn()}
          onConfirm={vi.fn()}
          onReject={vi.fn()}
          onRestore={onRestoreRow}
        />
      </div>
    )

    // Undo banner strips U+FFFC and invokes restore
    const banner = screen.getByTestId('matching-undo-banner')
    expect(banner.textContent).not.toContain('\uFFFC')
    fireEvent.click(within(banner).getByRole('button', { name: /Hoàn tác/i }))
    expect(onUndoBanner).toHaveBeenCalledTimes(1)

    // REJECTED row disables Duyệt (A), previews candidate, and wires Khôi phục
    expect(screen.getByRole('button', { name: /Duyệt \(A\)/i })).toBeDisabled()
    expect(screen.getByText('Áo Len Half Zip Shopee')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Khôi phục/i }))
    expect(onRestoreRow).toHaveBeenCalledTimes(1)
  })

  it('DataTable pins the "actions" column sticky-right to avoid horizontal clipping on narrow screens', () => {
    type Row = { id: string; name: string }
    const cols: ColumnSpec<Row>[] = [
      { id: 'name', header: 'Tên', width: '70%', cell: (r) => r.name },
      { id: 'actions', header: 'Thao tác', align: 'center', width: '120px', cell: () => <button type="button">Sửa</button> },
    ]
    const { container } = render(
      <DataTable columns={cols} data={[{ id: '1', name: 'Row 1' }]} getRowId={(r) => r.id} minWidth="740px" />
    )
    const actionHeader = screen.getByText('Thao tác').closest('th')
    expect(actionHeader?.className).toContain('sticky')
    expect(actionHeader?.className).toContain('right-0')
    const actionCell = container.querySelector('tbody td:last-child')
    expect(actionCell?.className).toContain('sticky')
    expect(actionCell?.className).toContain('right-0')
  })
})
