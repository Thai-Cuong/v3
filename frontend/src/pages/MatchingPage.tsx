import { PageScaffold } from './PageScaffold'

export default function MatchingPage() {
  return (
    <PageScaffold
      title="Ghép sản phẩm"
      subtitle="Tìm sản phẩm Shopee tương ứng bằng hình ảnh hoặc từ khóa, khoanh vùng Crop ảnh và khóa tối đa 5 sản phẩm."
      routePath="/matching/search"
      phaseBadge="Khung giao diện chuẩn V2 Next"
      capabilities={[
        'Phân trang 20 sản phẩm mỗi trang với dung lượng phản hồi tối ưu dưới 60 KB',
        'Hộp thoại tìm kiếm bằng ảnh kèm công cụ khoanh vùng Crop và so sánh 2 bên',
        'Tra cứu hoa hồng Affiliate Extra có bộ nhớ đệm Redis Cache và tự động ghép hàng loạt',
        'Duyệt đơn lẻ, duyệt hàng loạt và lưu tối đa 5 sản phẩm Shopee gắn giỏ cho mỗi sản phẩm TikTok',
      ]}
    />
  )
}
