import { PageScaffold } from './PageScaffold'

export default function StudioPage() {
  return (
    <PageScaffold
      title="Video Mix Studio"
      subtitle="Quản lý Preset FFmpeg Android-Clean, biến đổi video chống trùng lặp trực tiếp trên PC và so sánh A/B."
      routePath="/studio"
      phaseBadge="Khung giao diện chuẩn V2 Next"
      capabilities={[
        'Phân trang 20 video mỗi trang, tách rõ trạng thái Chưa tải MP4, Chưa Mix, Đã Mix và Lỗi',
        'Chặn cứng thao tác Mix đối với video chưa tải MP4 về máy tính (ASSET_NOT_DOWNLOADED)',
        'Quản lý Preset FFmpeg Android-Clean, thử nghiệm Preset và áp dụng Mix hàng loạt',
        'So sánh trực tiếp bản gốc và bản đã Mix qua luồng xem trước cục bộ 127.0.0.1:17890',
      ]}
    />
  )
}
