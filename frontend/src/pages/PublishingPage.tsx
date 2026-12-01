import { PageScaffold } from './PageScaffold'

export default function PublishingPage() {
  return (
    <PageScaffold
      title="Đăng & Lịch"
      subtitle="Quản lý 4 tab Bài đăng, Chiến dịch tự động hằng ngày, Lịch 7 ngày và Nhập/Xuất Excel hoặc Google Sheets."
      routePath="/publishing"
      phaseBadge="Khung giao diện chuẩn V2 Next"
      capabilities={[
        '4 tab tiêu chuẩn: Bài đăng, Chiến dịch, Lịch 7 ngày và Nhập Excel/Sheets',
        'Rải lịch tự động theo khung giờ, lệch giờ ngẫu nhiên và tự sinh caption dưới 150 ký tự',
        'Hỗ trợ chạy thử DRYRUN_OK và đối soát kết quả thủ công cho trạng thái OUTCOME_UNKNOWN',
        'Kiểm soát chặt hạn mức đăng bài theo ngày hẹn giờ của từng tài khoản Shopee',
      ]}
    />
  )
}
