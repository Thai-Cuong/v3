import { PageScaffold } from './PageScaffold'

export default function DashboardPage() {
  return (
    <PageScaffold
      title="Tổng quan"
      subtitle="Theo dõi KPI vận hành, tiến độ 5 bước từ thu thập kênh đến đăng bài Shopee Video."
      routePath="/"
      phaseBadge="Khung giao diện chuẩn V2 Next"
      capabilities={[
        'Tổng hợp chỉ số tài khoản Shopee, kênh TikTok, thư viện video và lịch đăng',
        'Thanh tiến độ 5 bước vận hành từ thêm tài khoản đến đăng bài',
        'Hiển thị hạn mức đăng bài hằng ngày từ một nguồn dữ liệu duy nhất',
        'Truy cập nhanh tới các màn hình thao tác chính và tìm kiếm toàn cục',
      ]}
    />
  )
}
