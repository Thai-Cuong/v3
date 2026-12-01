import { PageScaffold } from './PageScaffold'

export default function AccountsPage() {
  return (
    <PageScaffold
      title="Tài khoản Shopee"
      subtitle="Quản lý Cookie phiên di động (SPC_ST), kiểm tra quyền Giỏ hàng / Khóa giỏ và hồ sơ thiết bị 3-Layer 76B cố định."
      routePath="/accounts"
      phaseBadge="Khung giao diện chuẩn V2 Next"
      capabilities={[
        'Phân tích Cookie Mobile và khóa cứng 1 UID Shopee (SPC_U) với 1 thiết bị 76B duy nhất',
        'Kiểm tra sống/chết Cookie, quyền đăng video, quyền Giỏ hàng / Khóa giỏ và thuế/thanh toán',
        'Drawer chi tiết 5 tab gồm Tổng quan, Hiệu suất 30 ngày, Thông báo, Video đã đăng và Thiết bị (chỉ đọc)',
        'Hỗ trợ nhập hàng loạt, cập nhật Cookie đúng UID, sao chép Cookie và trả lời lời mời MCN',
      ]}
    />
  )
}
