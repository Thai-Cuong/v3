import { PageScaffold } from './PageScaffold'

export default function SettingsPage() {
  return (
    <PageScaffold
      title="Cài đặt"
      subtitle="Cấu hình 39 thông số vận hành chia theo 6 nhóm chuẩn, chẩn đoán hệ thống và kiểm tra Webhook."
      routePath="/settings"
      phaseBadge="Khung giao diện chuẩn V2 Next"
      capabilities={[
        'Quản lý đủ 39 cấu hình hệ thống chia theo 6 nhóm chuẩn với quy ước kế thừa cho từng acc/kênh',
        'Cấu hình mẫu caption mặc định, hashtag, khung giờ đăng và ngưỡng đối sánh sản phẩm',
        'Kiểm tra sức khỏe dịch vụ PostgreSQL, Redis, Signer Pool và dọn tệp tạm trên PC',
        'Kiểm tra gửi thử Webhook HTTPS công khai an toàn chống SSRF',
      ]}
    />
  )
}
