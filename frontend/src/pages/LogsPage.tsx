import { PageScaffold } from './PageScaffold'

export default function LogsPage() {
  return (
    <PageScaffold
      title="Nhật ký"
      subtitle="Theo dõi nhật ký sự kiện hệ thống, cảnh báo hạn mức, tiến độ tải/mix/đăng và bộ đếm theo mức độ."
      routePath="/logs"
      phaseBadge="Khung giao diện chuẩn V2 Next"
      capabilities={[
        'Phân trang nhật ký hoạt động theo mức độ thông tin, cảnh báo và lỗi',
        'Hiển thị bộ đếm tóm tắt sự kiện theo thời gian thực qua WebSocket',
        'Hỗ trợ lọc theo từ khóa không dấu tiếng Việt và dọn dẹp nhật ký cũ',
        'Che hoàn toàn dữ liệu nhạy cảm như Cookie phiên và mã xác thực',
      ]}
    />
  )
}
