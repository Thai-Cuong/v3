---
trigger: always_on
description: 5 mandatory quality gates for refactoring, splitting large files, SSOT cutovers, test integrity, and pre-commit adversarial audits.
---

# Refactor & Verification Quality Gates (5 Chốt Chặn Bắt Buộc)

Áp dụng nghiêm ngặt cho mọi đợt refactor, tách file lớn, thay đổi kiến trúc, và viết/sửa test trong dự án này.

## Chốt 1 — Bảng Kiểm Kê 1:1 Trước Khi Tách File (Extract-First, Không Viết Lại Từ Đầu)
- Trước khi tách bất kỳ file lớn nào, **bắt buộc** lập danh sách kiểm kê 100% hiện trạng:
  - **Backend / Worker / Go:** toàn bộ hàm, nhánh xử lý (`branch`), mã lỗi (`error_code`), transaction/side-effect, schema field.
  - **Frontend:** toàn bộ input form, badge, cột bảng, modal/drawer section, điều khiển phân trang, quyền hiển thị, `data-testid`.
- Ưu tiên **di chuyển nguyên logic cũ** sang sub-module / sub-component rồi mới dọn gọn cấu trúc. **Nghiêm cấm** viết lại phiên bản rút gọn từ trí nhớ làm rơi tính năng.

## Chốt 2 — Luật Bất Khả Xâm Phạm Test Cũ (No Test Weakening)
- Khi refactor, chỉ được phép cập nhật **phần nối dây** của test cũ: đường dẫn `import`, fixture, route path, hoặc `data-testid` tương ứng.
- **Cấm tuyệt đối** xóa hoặc nới lỏng bất kỳ business / security / UI assertion nào (ví dụ: đổi `toEqual` → `toMatchObject`, bỏ check trường dữ liệu, bỏ check badge, bỏ check action/API call).
- Nếu một assertion cũ bị fail sau refactor → mặc định đó là **lỗi hồi quy ở production code**, phải sửa production code chứ không sửa test cho pass.

## Chốt 3 — Cắt Chuyển SSOT Trọn Gói (Zero Split-Brain)
- Hễ tạo một module/hàm/constant SSOT mới (service, auth dependency, parser, hằng số, schema), phải **nối hoặc alias 100% các đầu gọi cũ ngay trong cùng một bước/commit**.
- Chạy `batch_search` xác nhận còn **0 chỗ đọc/ghi song song** bằng key hoặc hàm trùng lặp cũ trước khi chuyển bước tiếp theo.

## Chốt 4 — Chống Test Xanh Giả (Exact-Branch + Real-Path Testing)
- Mọi bài test phủ định/bảo mật phải dựng payload **hợp lệ ở tất cả các trường khác và chỉ sai đúng 1 điều kiện đang kiểm tra** (ví dụ: đặt đúng `"typ": "access"` khi test trường hợp thiếu/sai `"aud"`).
- Luôn assert chính xác `status_code` + `error.code` (và `details` nếu có) để chắc chắn test đi đúng nhánh xử lý mong muốn.
- Gọi thật endpoint HTTP / hàm SQL / luồng UI thay vì chỉ grep chuỗi mã nguồn (ngoại trừ các bài test AST khóa biên giới kiến trúc).

## Chốt 5 — Cổng Kiểm Toán Phản Biện Độc Lập Trước Mỗi Lần Commit
- Sau khi toàn bộ `pytest` / `vitest` / `go test` / `mypy` / `tsc` / `ruff` xanh 100%, **KHÔNG `git commit` ngay**.
- Bắt buộc chạy một bước **kiểm toán phản biện độc lập** trên toàn bộ `git diff` chưa commit:
  1. Soi kỹ `git diff` của tất cả file test đã sửa để bắt mọi assertion bị xóa hoặc làm yếu.
  2. Đối chiếu 1:1 giữa file gốc và file sau khi tách (không rơi tính năng).
  3. Đối chiếu 1:1 với Checklist kế hoạch thực thi (`docs/14`) và từng yêu cầu assert của kế hoạch test (`docs/15`), **bao gồm cả luồng E2E**.
- Chỉ được phép `git commit` khi kết quả kiểm toán còn **0 lỗi P0 và 0 lỗi P1**.
