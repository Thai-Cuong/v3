import { PageScaffold } from './PageScaffold'

export default function LibraryPage() {
  return (
    <PageScaffold
      title="Thư viện video"
      subtitle="Kho video TikTok đã thu thập, theo dõi trạng thái tải MP4 về máy tính và khởi chạy chuỗi xử lý nhanh."
      routePath="/tiktok/videos"
      phaseBadge="Khung giao diện chuẩn V2 Next"
      capabilities={[
        'Phân trang phía máy chủ theo kênh, trạng thái tải MP4, trạng thái ghép sản phẩm và từ khóa',
        'Gửi lệnh tải tệp MP4 không logo trực tiếp về ổ cứng PC qua ShopeeVideo.exe (0-byte VPS)',
        'Xem trước khung hình 9:16 trực tiếp từ máy tính qua cổng cục bộ 127.0.0.1:17890',
        'Làm mới liên kết tải và kích hoạt chuỗi xử lý nhanh Tải MP4 → Mix → Lên lịch',
      ]}
    />
  )
}
