import { PageScaffold } from './PageScaffold'

export default function AdminPage() {
  return (
    <PageScaffold
      title="Quản trị"
      subtitle="Trang quản trị dành riêng cho tài khoản Admin: quản lý người dùng, gói VIP, thống kê lượt gọi và mở khóa UID Shopee."
      routePath="/admin"
      phaseBadge="Chỉ hiển thị với quyền Admin"
      capabilities={[
        'Tra cứu danh sách người dùng, gói cước hiện tại, hạn VIP và tình trạng tạm khóa',
        'Thống kê lượt gọi TikTok, Shopee và số lần ký Qiling theo ngày và theo người dùng',
        'Điều chỉnh thông số giới hạn của 4 gói cước Free, VIP 1, VIP 2 và VIP 3',
        'Tra cứu UID Shopee (SPC_U), hồ sơ thiết bị gắn kèm và mở khóa chuyển chủ khi cần',
      ]}
    />
  )
}
