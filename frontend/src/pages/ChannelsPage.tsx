import { PageScaffold } from './PageScaffold'

export default function ChannelsPage() {
  return (
    <PageScaffold
      title="Kênh TikTok"
      subtitle="Thêm và quản lý danh sách kênh nguồn TikTok, cấu hình bộ lọc quét video kèm sản phẩm giỏ hàng."
      routePath="/tiktok/channels"
      phaseBadge="Khung giao diện chuẩn V2 Next"
      capabilities={[
        'Thêm kênh đơn lẻ, nhập hàng loạt và lưu trữ kênh theo trạng thái hoạt động',
        'Cấu hình bộ lọc chỉ lấy video có sản phẩm giỏ hàng và ngưỡng lượt xem tối thiểu',
        'Quét danh sách video TikTok kèm bóc tách sản phẩm TikTok Shop qua QuotaGuard',
        'Quản lý Cookie TikTok dự phòng mã hóa an toàn trên máy chủ',
      ]}
    />
  )
}
