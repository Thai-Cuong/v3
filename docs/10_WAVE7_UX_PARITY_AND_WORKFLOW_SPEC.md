> **[LEGACY / SUPERSEDED BY DOC 13–15]** Tài liệu đặc tả gốc V3 Baseline — chỉ giữ để tham chiếu lịch sử. Mọi chuẩn kiến trúc, DB schema, phân quyền Admin và kiểm thử hiện hành lấy bộ **Design Lock v2.2 (`docs/13`–`15`)** làm chuẩn cao nhất.

# 10 — Wave 7: Chuẩn Hóa Giao Diện 1:1 (AI Studio UX Parity), Luồng Tự Chuẩn Bị & Tối Ưu Vận Hành Hàng Loạt

> **Mã Wave:** `WAVE-7-UX-PARITY-AND-PRO-WORKFLOW`  
> **Nền tảng xuất phát:** `main` sau Wave 6 (`WAVE_6_COMPLETE`, commit `a271998c5021970529b6e44e4e7aced2a69c34b8`, 97 OpenAPI paths, 0 DB migrations mới).  
> **Ràng buộc CSDL:** **0 migration PostgreSQL mới** — toàn bộ cột cần thiết (`shopee_products.images_json`, `shopee_account_videos`, `shopee_accounts.timeline_has_more`, `shopee_accounts.timeline_next_cursor`, `user_settings`, `publish_campaigns.jitter_minutes`, `publish_jobs`, `tiktok_videos`) **đều đã tồn tại sẵn** trong schema V3!  
> **Nguồn tham chiếu Giao diện & Ngôn ngữ chuẩn 1:1:** `v2/frontend/shopee-video-studio/src/` *(bản giao diện người vận hành đã tinh chỉnh kỹ lưỡng trên AI Studio / Visual Studio)*.  
> **Kho đặc tả API Shopee nguồn:** `D:\APP\MinShopee\api_docs_hub\` (`video_view_tracking/01_timeline_me.md`, `product_search/01_get_image_bounding_box.md`, `product_search/02_image_search.md`, `pdp_floating_window/01_mall_pdp_get.md`).

---

## 1. Mục Tiêu Cốt Lõi & Luật Khóa Giao Diện (UX & Copy Parity Lock)

Wave 7 giải quyết dứt điểm hai mục tiêu song song:
1. **Đồng bộ trọn vẹn trải nghiệm & câu chữ 1:1 với bản `v2/frontend/shopee-video-studio/src/`** một cách liền mạch, nhất quán (tuyệt đối **không chắp vá**), xóa sạch toàn bộ từ ngữ kỹ thuật / dịch thô của giai đoạn phát triển V3.
2. **Nâng cấp 7 khối nghiệp vụ vận hành thực chiến (`W7-1` → `W7-7`)** theo đúng xác nhận cuối cùng của chủ dự án — giúp xử lý trơn tru quy mô lớn (10+ tài khoản Shopee × 50 video/ngày) mà không nhầm luồng, không spam server và kiểm soát được số luồng tải/mix/đăng/đồng bộ.

### 1.1. Bảng Bắt Buộc Thay Thế Câu Chữ Toàn Giao Diện (Zero Raw Technical Jargon)

Mọi màn hình, nút bấm, tab, modal, drawer, tooltip, thông báo toast, Command Palette và nhãn trong V3 **bắt buộc** tuân theo bảng câu chữ thuần Việt tự nhiên sau:

| Tuyệt đối KHÔNG hiển thị cho người dùng (Cũ / Dịch thô / Kỹ thuật) | Bắt buộc thay bằng (Thuần Việt, khớp bản AI Studio) |
| :--- | :--- |
| `Đối sánh Shopee` / `Đối sánh sản phẩm` | **`Ghép sản phẩm`** |
| `Chiến dịch` / `Chiến dịch tự động` / `Tạo chiến dịch` | **`Lịch tự động`** / **`Tạo lịch tự động`** |
| `Lưu trữ PC (0-byte VPS)` / `0-byte VPS` | **`MP4`** *(trạng thái: `Đã tải` / `Chưa tải` / `Đã Mix`)* |
| `Asset gốc` / `Asset đã Mix` / `local_asset_id` / `:17890` | **`Video gốc`** / **`Video đã Mix`** / **`Tệp video trên máy`** |
| `OUTCOME_UNKNOWN` | **`Cần kiểm tra kết quả`** |
| `Dry-run` | **`Chạy thử`** |
| `block` / `post_without_cart` (hiển thị raw code) | **`Chặn đăng`** / **`Vẫn đăng video thường`** |
| `64-bit ID` / `redis-cache · 0 quota` / `Android-Clean` *(khi không cần thiết)* | **Ẩn khỏi giao diện người dùng cuối** |
| `409 ASSET_NOT_DOWNLOADED` / `429 PUBLISH_QUOTA_EXCEEDED` / `409 REVISION_CONFLICT` | Thông báo tiếng Việt rõ ràng (*"Video chưa được tải về máy tính"*, *"Tài khoản đã hết hạn mức đăng trong ngày"*, *"Dữ liệu vừa thay đổi, vui lòng tải lại"*) |
| Raw setting keys (`mix.android_clean`, `publish.default_jitter_minutes`, `download.max_concurrency`, ...) | **Ẩn hoàn toàn mã key thô**, chỉ hiện nhãn tiếng Việt dễ hiểu + mô tả ngắn |

### 1.2. Các Tính Năng Độc Quyền Của V3 Phải Giữ Lại (Gói Gọn Đúng Design System AI Studio)

Tuyệt đối **KHÔNG xóa** các năng lực nền tảng mà V3 đã xây vượt trội hơn bản AI Studio, nhưng phải thiết kế giao diện hòa quyện 100% cùng bảng màu `#E04322` / `#F7F8FA`, font `Plus Jakarta Sans` + `JetBrains Mono` và giọng văn tiếng Việt sạch:
1. **Hệ thống Tài khoản người dùng**: Đăng nhập, Đăng ký, Xác thực Email OTP, Quên mật khẩu, Đổi mật khẩu, Thông tin gói cước & Ngày hết hạn VIP.
2. **Trang Quản trị (`AdminPage`)**: Chỉ hiển thị khi `user.role === 'admin'`.
3. **Đa máy tính (Multi-PC)**: Chọn máy tính đích khi user kết nối ≥ 2 PC trong các tác vụ tải/mix/đăng & ghép nối máy tính mới qua mã 6 ký tự.
4. **Hạn mức kép (Dual Quota)**: Hiển thị rõ cả hạn mức **Quét TikTok** lẫn **Tìm/Đăng Shopee** theo ngày.
5. **Tab `Thiết bị` (chỉ đọc) trong Chi tiết tài khoản Shopee**: Giữ nguyên thông tin thiết bị đăng nhập gắn với tài khoản (không cho chỉnh sửa phá định danh).
6. **Tab `Nhập từ Excel / Google Sheets` trên trang Đăng bài**: Giữ trọn vẹn tính năng tải mẫu, dán link Google Sheet, xem trước, kiểm lỗi và nhập hàng loạt.
7. **Màn hình xác nhận bài `Cần kiểm tra kết quả`** *(trạng thái `OUTCOME_UNKNOWN`)*: Cho người dùng xác nhận "Đã lên kênh Shopee" hoặc "Chưa lên — thử lại" bằng ngôn ngữ dễ hiểu.
8. **Trang Nhật ký nâng cấp (`LogsPage`)**: Giữ các thẻ thống kê nhanh, chip lọc theo loại sự kiện, nút dọn nhật ký cũ.
9. **Tính năng Wave 6**: Nút **`Làm mới ảnh`** cho từng sản phẩm TikTok (tải lại từ đúng 1 video nguồn) và **`Dọn tệp tạm & bản Mix cũ trên máy tính`** trong Cài đặt.

### 1.3. Danh Sách Các Tính Năng BỊ LOẠI BỎ DỨT KHOÁT (Explicit Exclusions)

Không cài đặt và phải xóa bỏ nếu còn sót lại trong V3:
- **KHÔNG** làm `ShopeeSafeZoneOverlay` (Khung Vùng An Toàn Shopee) trong Studio.
- **KHÔNG** làm `Text Overlay` (Chữ phủ trên video) trong Studio.
- **KHÔNG** làm chế độ tự kéo/vẽ khung cắt ảnh thủ công trong Ghép sản phẩm (chỉ giữ `Tự bắt khung` + `Full ảnh`).
- **KHÔNG** hiện các nút văn bản *"Vị trí 1 / Vị trí 2"* bên ngoài ảnh khi `Tự bắt khung`.
- **KHÔNG** hiện cảnh báo bài đăng sát nhau `< 60 phút` trên Lịch 7 ngày.
- **KHÔNG** giữ Modal cập nhật Cookie ngay trong trang Đăng bài (chỉ cập nhật ở trang Tài khoản Shopee).
- **KHÔNG** giữ nút *"Chạy nhanh"* (chọn tài khoản Shopee) ở Kho Video (`LibraryPage`) để tránh nối chéo nhầm kênh TikTok sang tài khoản Shopee khác.
- **KHÔNG** giữ checkbox chọn nhiều & nút Play khi di chuột trên thẻ chế độ Lưới (Grid View) ở Kho Video.
- **KHÔNG** giữ nút *"Lên lịch"* dư thừa đứng cạnh nút *"Sửa"* trên thẻ `Lịch tự động`.

---

## 2. Đặc Tả Chi Tiết 7 Khối Công Việc (`W7-1` → `W7-7`)

### W7-1 — Tab "Video trên kênh" (Tài khoản Shopee): Đồng Bộ Đủ 1 Trang 50 Video, Phân Trang & Xóa Hàng Loạt

- **Tham chiếu API Shopee:** `D:\APP\MinShopee\api_docs_hub\video_view_tracking\01_timeline_me.md` (`limit=50` là tối đa 1 trang của endpoint `timeline/me`, trả về `has_more` và `page_context`).
- **Backend (`v3/backend/app/services/shopee_gateway.py` & `v3/backend/app/routers/accounts.py` & `v3/backend/app/schemas/accounts.py`):**
  1. `shopee_gateway.py` (`sync_account`, dòng ~1029): nâng tham số gọi `self.list_account_videos(..., limit=20)` thành **`limit=50`** để khi bấm **Đồng bộ** ở ngoài hàng tài khoản, hệ thống nạp đúng đủ 1 trang đầu (tối đa 50 video) vào `shopee_account_videos`, cập nhật `timeline_has_more`, `timeline_next_cursor` và `perf_30d_json["channel_video_count"]`.
  2. `GET /api/v3/accounts/{account_id}/videos`:
     - Đổi giá trị mặc định `limit` từ `20` thành **`50`** (`ge=1, le=50`).
     - Khi `refresh=True` và `page_context == ""` (tải lại trang 1 từ Shopee): đồng bộ upsert lại trang 1 vào bảng `shopee_account_videos` và cập nhật `acc.timeline_has_more`, `acc.timeline_next_cursor` (trong `with_tenant_tx`) để DB và UI khớp nhau.
     - Khi `refresh=True` và `page_context != ""` (người dùng chủ động bấm **Trang sau**): gọi `gateway.list_account_videos(..., limit=50, page_context=page_context)` và trả trực tiếp trang đó cùng `has_more`, `page_context` kế tiếp (không làm phình DB vô hạn).
  3. **Endpoint mới — Xóa nhiều video trên kênh Shopee:**
     - `POST /api/v3/accounts/{account_id}/videos/bulk-delete`
     - Request (`BulkDeleteAccountVideosRequest`): `{ "post_ids": list[str] (1..50), "target_machine_id": str | None = None }`
     - Response (`BulkDeleteAccountVideosResponse`): `{ "account_id": str, "requested": int, "deleted_count": int, "failed_count": int, "deleted_post_ids": list[str], "failures": list[{"post_id": str, "error": str}] }`
     - Thực thi: gọi `gateway.delete_account_video(...)` **tuần tự từng `post_id`** (có thể nghỉ ngắn ~200–350ms giữa các lệnh xóa để tránh rate-limit Shopee trên cùng 1 tài khoản); mọi `post_id` xóa thành công thì xóa luôn bản ghi tương ứng trong `shopee_account_videos` bên trong `with_tenant_tx(session, current_user.id)` và giảm `perf_30d_json["channel_video_count"]` tương ứng (không âm).
- **Frontend (`v3/frontend/src/pages/accounts/AccountDetailDrawer.tsx`):**
  1. Tab **"Video trên kênh"**:
     - Mặc định hiển thị trang 1 lấy từ DB (tối đa 50 video đã tải lúc bấm Đồng bộ ngoài hàng tài khoản) — không gọi lại API Shopee khi chỉ mới mở Drawer.
     - Thêm cột/ô **checkbox** trên từng dòng video + **Chọn tất cả trên trang này**.
     - Khi có ≥ 1 video được chọn: hiển thị thanh hành động nổi **`Đã chọn N video` + nút đỏ `Xóa N video đã chọn`** (bắt buộc mở `ConfirmDialog` cảnh báo *"Video đã xóa khỏi kênh Shopee sẽ không thể khôi phục"*).
     - Giữ nút xóa đơn trên từng dòng video.
     - Thanh phân trang cuối danh sách: **`Trang trước` · `Trang X` · `Trang sau`**. Giữ `pageStack` trong state React để bấm **Trang sau** gọi `GET /api/v3/accounts/{id}/videos?refresh=true&limit=50&page_context=<nextCursor>`, còn bấm **Trang trước** trả về trang đã tải trong bộ nhớ ngay lập tức mà không tốn request Shopee.

---

### W7-2 — Trang Ghép Sản Phẩm: Tự Bắt Khung Bằng Icon Camera Trên Ảnh, Album Nhiều Ảnh Shopee & UX AI Studio 1:1

- **Tham chiếu API Shopee:**
  - `D:\APP\MinShopee\api_docs_hub\product_search\01_get_image_bounding_box.md` (`POST https://shopee.vn/api/v4/search/get_image_bounding_box`)
  - `D:\APP\MinShopee\api_docs_hub\product_search\02_image_search.md`
  - `D:\APP\MinShopee\api_docs_hub\pdp_floating_window\01_mall_pdp_get.md` (`GET https://mall.shopee.vn/api/v4/pdp/get` dùng header `if-none-match-` thuần Python — **không cần Qiling Signer**)
- **Backend (`v3/backend/app/services/matcher_engine.py`, `v3/backend/app/routers/matching.py`, `v3/backend/app/schemas/matching.py`):**
  1. **Endpoint mới `POST /api/v3/matching/detect-boxes`:**
     - Request (`DetectImageBoxesRequest`): `{ "tiktok_product_id": str, "image_index": int = 0, "account_id": str | None = None, "target_machine_id": str | None = None }`
     - Thực thi: lấy URL ảnh thứ `image_index` của `TiktokProduct` (có tự giải cứu nếu gặp ảnh hỏng/placeholder giống cơ chế Wave 6), kiểm tra cache 20 phút trên `redis-cache` theo key `img_boxes:<sha256(image_url)>`. Nếu cache miss: tải ảnh qua proxy/egress (hoặc `fetch_image_bytes`), xác định kích thước gốc `(img_w, img_h)` bằng Pillow, gọi hàm **`matcher.detect_image_bounding_box(...)`** có sẵn trong `matcher_engine.py`.
     - Response (`DetectImageBoxesResponse`):
       ```json
       {
         "image_url": "https://...",
         "img_w": 800,
         "img_h": 800,
         "cached": false,
         "boxes": [
           {
             "index": 0,
             "left": 0.12, "top": 0.15, "width": 0.54, "height": 0.62,
             "x": 96, "y": 120, "w": 432, "h": 496,
             "score": 0.94, "label": "product"
           }
         ]
       }
       ```
     - Lưu ý: Shopee API (`product_search/01_get_image_bounding_box.md`) trả `candidate_boxes.list[]` với các khóa `left, top, width, height, score, label` (giá trị có thể là pixel `> 1` hoặc tỷ lệ chuẩn hóa `[0..1]`; cũng cần dự phòng đọc `xmin/ymin/xmax/ymax` nếu có). Backend chuẩn hóa linh hoạt cả 2 dạng về đủ cả tỷ lệ `[0..1]` (`left, top, width, height`) lẫn pixel (`x, y, w, h`), loại bỏ box không hợp lệ (`w <= 0` hoặc `h <= 0`), và giữ nguyên thứ tự/sắp giảm dần theo `score`.
  2. **Lưu & Trả về Album nhiều ảnh sản phẩm Shopee (`ShopeeProduct.images_json`):**
     - Trong `matcher_engine.py` (`search_by_image` và `search_by_keyword`): ngoài ảnh chính `image`, trích xuất mảng `item_obj.get("images")` (tối đa **8 ảnh**, chuẩn hóa URL `https://down-vn.img.susercontent.com/file/<hash>` và lọc trùng, fallback `[image_url]` nếu mảng rỗng).
     - Khi upsert `ShopeeProduct` trong `matching.py`, lưu mảng ảnh vào cột **`ShopeeProduct.images_json`** (đã có sẵn trong PostgreSQL, không đụng migration).
     - Bổ sung trường `images: list[str] = Field(default_factory=list)` vào `MatchedShopeeItem` (và đảm bảo trả đủ trong `MatchingSearchResponse` lẫn `MatchingTableResponse`).
  3. **Endpoint mới lazy lấy đủ album ảnh Shopee khi Soi so sánh:**
     - `GET /api/v3/matching/shopee-item/{shop_id}/{item_id}/images` (query optional: `account_id`, `target_machine_id`)
     - Kiểm tra `shopee_products.images_json` trong DB và cache 20 phút trên `redis-cache` (`shopee_pdp_imgs:<shop_id>:<item_id>`). Nếu đã có `>= 2` ảnh thì trả ngay lập tức (**0 request Shopee**).
     - Nếu `<= 1` ảnh: gọi `GET https://mall.shopee.vn/api/v4/pdp/get?item_id=<item_id>&shop_id=<shop_id>` sử dụng thuật toán sinh header `if-none-match-` thuần Python (`55b03-<md5(...)>`) theo đúng `api_docs_hub/pdp_floating_window/01_mall_pdp_get.md` (đi qua proxy/desktop egress của user, **tuyệt đối không gọi Qiling Signer**). Trích tối đa 8 ảnh từ `data.item.images` (hoặc `item.images`), cập nhật `ShopeeProduct.images_json` trong DB và cache 20 phút rồi trả về `{ "shop_id", "item_id", "images": [...], "source": "pdp"|"db"|"cache" }`.
- **Frontend (`v3/frontend/src/pages/MatchingPage.tsx`, `MatchingSearchModal.tsx`, `MatchingCompareModal.tsx`):**
  1. **Cơ chế `Tự bắt khung` & `Full ảnh` trong `MatchingSearchModal.tsx`:**
     - **Xóa bỏ hoàn toàn** code chuột kéo vẽ khung / kéo 4 góc thủ công.
     - Thanh điều khiển phía trên khung ảnh chỉ có đúng 2 nút chế độ: **`Tự bắt khung`** và **`Full ảnh`** (cùng dải thumbnail chọn 1 trong tối đa 9 ảnh TikTok gốc).
     - Khi mở Modal (hoặc đổi sang ảnh TikTok khác) ở chế độ `Tự bắt khung`: gọi `POST /api/v3/matching/detect-boxes` để lấy `boxes[]`.
     - Hiển thị trên ảnh:
       - **KHÔNG** vẽ nút văn bản `"Vị trí 1"`, `"Vị trí 2"` ngoài ảnh.
       - Tại mỗi thời điểm, vẽ **duy nhất 1 khung chữ nhật cam nổi bật (`border-2 border-[#E04322]`)** ứng với `activeBoxIndex` (mặc định `0`), kèm hiệu ứng làm dịu nhẹ vùng ngoài khung.
       - Tất cả các box còn lại (`i !== activeBoxIndex`) được biểu diễn bằng **icon Camera tròn (`w-9 h-9 rounded-full bg-white/95 shadow-lg border-2 border-[#E04322]`)** đặt chính giữa tọa độ `(left + width/2, top + height/2)` ngay trên ảnh, có tooltip nhẹ *"Tìm vật thể này"*.
     - **Luồng bấm icon Camera (khóa chống spam bắt buộc):**
       - Khi người dùng bấm vào icon Camera của vị trí `#k`:
         1. Ngay lập tức đổi `activeBoxIndex = k` (khung vẽ nhảy sang vị trí `#k`, vị trí cũ quay thành icon Camera).
         2. **Tự động gửi lệnh tìm kiếm bằng ảnh ngay** với tọa độ `crop_rect` của box `#k` (`POST /api/v3/matching/search`).
         3. Trong suốt thời gian request đang chạy (`isSearching || isDetecting`): **làm mờ & khóa cứng vùng ảnh + toàn bộ icon Camera + nút chế độ + dải thumbnail** (`opacity-60 pointer-events-none select-none` + badge loading nhỏ *"Đang tìm sản phẩm..."*) để người dùng không bấm loạn sang vị trí khác khi server chưa trả kết quả.
         4. Khi có kết quả: mở khóa lại và **giữ nguyên mảng `boxes[]` đã phát hiện** — nếu người dùng không ưng kết quả ở `#k`, chỉ việc bấm lại icon Camera của `#0` (hoặc vị trí khác) để tìm lại mà không cần gọi lại `detect-boxes`.
     - Khi bấm **`Full ảnh`**: ẩn khung con & icon Camera, gọi ngay `POST /api/v3/matching/search` với toàn bộ ảnh (không truyền `crop_rect`). Khi bấm lại **`Tự bắt khung`**: hiện lại các vị trí đã bắt (tái sử dụng `boxes[]` trong state nếu cùng ảnh) và tìm theo khung đang chọn.
  2. **Chuẩn UX AI Studio trên toàn trang Ghép sản phẩm:**
     - Bộ lọc trong `MatchingSearchModal`: checkbox **`Ẩn HH 0%`**, dropdown Sắp xếp (**`Liên quan nhất`** | **`Hoa hồng cao`** | **`Bán chạy`**), nút **`Soi`** (`ZoomIn`) đặt trực tiếp trên từng thẻ kết quả 3 cột để mở nhanh `MatchingCompareModal`.
     - Bảng chính `MatchingPage`: hiển thị tối đa **5 chip sản phẩm Shopee đã khóa** trên mỗi dòng sản phẩm TikTok (ảnh thu nhỏ + giá + `%HH` + nút `×` gỡ nhanh), giữ nút **`Làm mới ảnh`** (Wave 6), thanh duyệt nhanh bằng bàn phím (`↑ / ↓` chọn dòng, `A` xác nhận, `X` từ chối, `Enter` mở modal tìm kiếm).
     - `MatchingCompareModal` (**Soi so sánh**): bố cục 2 cột cạnh nhau — bên trái lật tối đa **9 ảnh sản phẩm TikTok**, bên phải lật **nhiều ảnh sản phẩm Shopee** (tự gọi lazy `GET /api/v3/matching/shopee-item/{shop_id}/{item_id}/images` nếu ứng viên đang soi chỉ có `<= 1` ảnh), kèm thanh chọn nhanh ứng viên `#1, #2, #3...` ở đầu modal để đối chiếu liên tục mà không cần đóng/mở lại.

---

### W7-3 — Studio Mix Video: Bỏ Vùng An Toàn & Chữ Phủ, Mở Khóa 4 Thông Số FFmpeg Thực Dụng

- **Frontend (`v3/frontend/src/pages/StudioPage.tsx`) & Backend (`v3/backend/app/routers/studio.py`):**
  1. **KHÔNG** render `ShopeeSafeZoneOverlay` và **KHÔNG** render nhóm nhập `Text Overlay` (`text`, `text_position`).
  2. Giữ trình phát `<video controls>` so sánh A/B trực tiếp từ máy tính khách hàng (chạy mượt qua preview server nội bộ) với câu chữ thuần Việt (**`Video gốc`** vs **`Video đã Mix`**, ẩn hoàn toàn `:17890`, `Asset gốc`, `0-byte VPS`).
  3. **Mở khóa 4 thông số thực dụng đã được Go Desktop (`v3/desktop/internal/media/ffmpeg_mix.go`) và `studio.py` (`_GO_MIX_OPTION_KEYS`) hỗ trợ sẵn:**
     - **`Cắt đầu (giây)`** (`trim_start`, `0` → `15`, bước `0.5`)
     - **`Cắt đuôi (giây)`** (`trim_end`, `0` → `15`, bước `0.5`)
     - **`Tăng độ nét`** (`sharpen`, **thanh trượt số thực `float` `0.0` → `1.5`, bước `0.1`, mặc định `0.0`** — BẮT BUỘC kiểu `number`/`float64` vì `MixOptions.Sharpen` trong `v3/desktop/internal/media/ffmpeg_mix.go` là `float64` `clampFloat(opt.Sharpen, 0.0, 1.5)`, tuyệt đối KHÔNG gửi `boolean`!)
     - **`Tắt tiếng gốc`** (`mute`, công tắc Bật/Tắt)
  4. Đồng bộ nhãn Preset mẫu sang tiếng Việt tự nhiên hơn (giữ nguyên tên preset đã lưu của người dùng, không ghi đè dữ liệu cũ).

---

### W7-4 — Kho Video & Luồng Tự Chuẩn Bị (`Auto-Prepare`) Sau Khi Khóa Sản Phẩm

- **Triết lý luồng mới (đã thống nhất 100%):**
  ```text
  Quét kênh TikTok → Khóa sản phẩm Shopee ở trang Ghép sản phẩm
    └─► Tự động Tải MP4 + Mix theo Preset mặc định cho các video gắn sản phẩm đó (nếu PC đang mở)
         └─► Video đạt trạng thái "Đã Mix" nằm sẵn trong Kho Video
              └─► "Lịch tự động" của từng Tài khoản Shopee chỉ nhặt video thuộc ĐÚNG kênh TikTok đã gắn!
  ```
- **Backend — Dịch vụ mới `v3/backend/app/services/auto_prepare.py` & Hook trong `v3/backend/app/routers/matching.py`:**
  1. Đọc 2 cài đặt mới từ `user_settings`:
     - `pipeline.auto_prepare_on_match` (boolean, mặc định **`True`**)
     - `pipeline.auto_prepare_no_cart_videos` (boolean, mặc định **`False`**)
  2. Sau khi các endpoint khóa sản phẩm commit thành công:
     - `POST /api/v3/matching/confirm`
     - `POST /api/v3/matching/bulk-confirm`
     - `PUT /api/v3/matching/products/{tiktok_product_id}/matches` *(chỉ khi danh sách `items` không rỗng)*
     Nếu `pipeline.auto_prepare_on_match` đang Bật và user có ít nhất 1 PC đang online (`tunnel.get_online_devices(user.id)` không rỗng):
     - Tìm toàn bộ `TiktokVideo` của `user.id` đang gắn với các `tiktok_product_id` vừa khóa mà `local_status != "MIXED"` (bỏ qua video đang xử lý hoặc đang chạy trong in-flight set để chống trùng lặp!).
     - Lên lịch chạy nền không chặn HTTP response (`asyncio.create_task` được quản lý an toàn trong `AutoPrepareManager` kèm per-video dedup lock + tôn trọng `download.max_concurrency` và `mix.max_concurrency` của user).
     - Với mỗi video cần chuẩn bị:
       1. Nếu `local_status == "REMOTE"` (hoặc thiếu `asset_id`): chạy tải MP4 qua máy tính đích (tái sử dụng trọn vẹn cơ chế tự sửa link 2 tầng khi gặp `cdn_expired` của Wave 6!).
       2. Sau khi đã có MP4 gốc (`DOWNLOADED`), lấy `MixPreset` mặc định của user (`is_default=True`, fallback tạo/lấy preset mặc định đầu tiên), chạy Mix FFmpeg trên đúng máy tính đó (và chạy `prune_superseded_renders` an toàn như Wave 6).
       3. Phát sự kiện realtime rõ ràng qua `RealtimeHub` (`pipeline.progress` với `stage`: `queued` / `downloading` / `mixing` / `done` / `error`, `video_id`, `progress`, `message` tiếng Việt) để **Khay Tiến trình Topbar** hiển thị trực tiếp cho người dùng.
     - Nếu không có PC online tại thời điểm khóa sản phẩm: không báo lỗi hỏng thao tác khóa; phát 1 thông báo nhẹ `pipeline.progress` trạng thái `skipped_offline` (hoặc hiển thị gợi ý nhẹ trên UI *"Mở ứng dụng máy tính để tự tải & Mix video"*).
  3. **Tương thích ngược & Dọn UI ở `LibraryPage.tsx`:**
     - **Xóa bỏ hoàn toàn** nút *"Chạy nhanh"* (và Modal chọn tài khoản Shopee) khỏi `LibraryPage.tsx`. *(Endpoint `/api/v3/pipeline/quick-run` ở backend có thể giữ lại cho tương thích test cũ hoặc đánh dấu deprecated, nhưng giao diện Kho Video không còn nút chọn tài khoản Shopee nữa).*
     - **Xóa bỏ** checkbox chọn nhiều và nút Play khi di chuột trên thẻ chế độ Lưới (Grid View) của `LibraryPage.tsx`.
     - **Đồng bộ 1:1** thanh lọc + **Bộ lọc nhanh (Saved Views)** của `v2/frontend/shopee-video-studio/src/pages/LibraryPage.tsx` vào V3, kèm lọc trạng thái tải/mix (`Chưa tải`, `Đã tải`, `Đã Mix`, `Lỗi`) và nút tải/mix hàng loạt thủ công cho người dùng muốn chủ động bổ sung.

---

### W7-5 — Trang Đăng Bài: Đổi Tên "Lịch tự động", Xem Trước Mốc Giờ, Cảnh Báo Đỏ `< 5 Phút`, Lịch 7 Ngày Lọc Theo Tài Khoản & Kéo-Thả

- **Backend (`v3/backend/app/routers/publishing.py`, `v3/backend/app/schemas/publishing.py`):**
  1. **Chuẩn hóa thuật toán rải giờ `_generate_spread_times` (tôn trọng `jitter_minutes` đúng thực tế):**
     - Tính `total_minutes` của khung `[start_hhmm, end_hhmm]`. Khi `target_day == vn_today()`, nếu `start_dt < now_vn + 2 phút`, đẩy mốc bắt đầu hiệu dụng lên `min(end_dt, now_vn + 2 phút)` để các video vừa tạo không bị xếp ngược về quá khứ rồi đăng dồn cùng 1 giây.
     - Tính khoảng cách trung bình `avg_interval = total_minutes / count` (khi `count > 1`).
     - Chặn trần lệch giờ an toàn: `effective_jitter = min(max(0, min(jitter_minutes, 60)), int(avg_interval * 0.4))` khi `count > 1` (khi `count == 1`, `effective_jitter = min(jitter, total_minutes // 2)`), đảm bảo các mốc giờ giữ đúng trật tự, phân bố đều tự nhiên và **không trùng/đảo mốc**.
     - Tính thêm cờ cảnh báo `too_dense: bool = (count > 1 and avg_interval < 5.0)`.
  2. **Endpoint mới `POST /api/v3/publishing/preview-slots`:**
     - Request: `{ "target_date": date | None, "count": int (1..200), "start_time_hhmm": str, "end_time_hhmm": str, "jitter_minutes": int (0..60), "seed": int | None }`
     - Response: `{ "target_date": str, "slots": list[str] (ISO), "display_times": list[str] ("HH:MM"), "avg_interval_minutes": float, "requested_jitter": int, "effective_jitter": int, "jitter_clamped": bool, "too_dense": bool, "warning_level": "none" | "info" | "danger", "summary_text": str }`
     - Frontend cũng có thể tính preview tức thì phía client theo đúng công thức này (0 độ trễ khi gõ số) và đồng bộ 100% logic với backend.
  3. **Tự động lên lịch khi Tạo mới hoặc Bật `Lịch tự động` (loại bỏ nút "Lên lịch" dư thừa):**
     - `CreateCampaignRequest`: thêm `auto_schedule_today: bool = True`. Khi `enabled=True` và `auto_schedule_today=True`, sau khi lưu `PublishCampaign`, tự gọi `_schedule_single_campaign_tx(..., raise_on_quota_full=False)` cho hôm nay, trả kèm trên `PublishCampaignResponse` 2 trường optional: `last_scheduled_count: int = 0` và `last_schedule_notes: list[str] = Field(default_factory=list)`.
     - `POST /api/v3/publishing/campaigns/{campaign_id}/toggle`: khi chuyển sang `enabled=True`, tự gọi `_schedule_single_campaign_tx(..., raise_on_quota_full=False)` để lên lịch bổ sung ngay cho hôm nay nếu còn hạn mức và còn video `MIXED` sẵn sàng.
     - Vẫn giữ nguyên `POST /api/v3/publishing/campaigns/{campaign_id}/schedule` cho menu `⋯` (*"Bổ sung lịch hôm nay"*) và `schedule-all`.
  4. **Đổi lịch kèm sửa Mô tả (`PATCH /api/v3/publishing/jobs/{job_id}/reschedule`):**
     - Mở rộng `ReschedulePublishJobRequest` thêm trường optional `caption: str | None = None`.
     - Nếu `payload.caption is not None`: làm sạch & cắt an toàn ≤ 150 ký tự qua `build_publish_caption` (hoặc kiểm tra chuẩn Shopee) rồi cập nhật `job.caption`.
  5. **Tạo bài đăng nhiều video một lúc (`POST /api/v3/publishing/jobs/batch`):**
     - Request (`BatchCreatePublishJobsRequest`):
       - `account_id: str`
       - `video_ids: list[str]` (1..50 video đã `MIXED`)
       - `target_date: date`
       - `start_time_hhmm: str` (VD `"08:00"`)
       - `end_time_hhmm: str` (VD `"22:00"`)
       - `jitter_minutes: int = 10` (0..60)
       - `scheduled_slots: list[datetime] | None = None` *(nếu frontend gửi đúng danh sách mốc giờ người dùng vừa xem trước trên ô preview thì dùng chính xác các mốc đó!)*
       - `caption_template: str = ""`
       - `auto_attach_product: bool = True`
       - `no_cart_policy: Literal["block", "post_without_cart"] = "block"`
       - `target_machine_id: str | None = None`
     - Thực thi: kiểm tra hạn mức ngày `target_date` dưới advisory lock `_acquire_publish_quota_lock`, gán đúng từng `local_asset_id` & tối đa 5 sản phẩm đã khóa, tạo đồng loạt các `PublishJob` và trả về `{ "created_count", "skipped_count", "jobs", "errors" }`.
- **Frontend (`v3/frontend/src/pages/PublishingPage.tsx`, `PublishJobDetailSheet.tsx`):**
  1. Đổi toàn bộ nhãn `"Chiến dịch"` → **`"Lịch tự động"`** (tab, nút `+ Tạo lịch tự động`, tiêu đề modal, xác nhận xóa, empty state).
  2. Trên mỗi thẻ `Lịch tự động`: **bỏ nút `"Lên lịch"` đứng cạnh `"Sửa"`**; chỉ giữ công tắc **Bật/Tắt**, nút **`Sửa`**, nút **`Xóa`**, và menu **`⋯`** chứa *"Bổ sung lịch hôm nay"*.
  3. Trong cả Modal **Tạo/Sửa Lịch tự động** và Modal **Tạo bài đăng (chọn nhiều video)**:
     - Có đủ 4 trường: `Số bài/ngày` (hoặc số video đã chọn), `Từ giờ`, `Đến giờ`, **`Lệch giờ (± phút)`**.
     - Hiển thị **Ô Xem trước các mốc giờ đăng** dạng thẻ chip `08:04`, `08:21`, `08:38`, ... bên trong khung cuộn gọn (tối đa cao ~110px) kèm nút nhỏ **`Tạo lại mốc giờ`**.
     - Khi khoảng cách trung bình **≥ 5 phút/video**: hiện banner vàng dịu tóm tắt mật độ + ghi chú nếu `Lệch giờ` được tự co.
     - Khi khoảng cách trung bình **`< 5 phút/video`**: đổi banner sang **MÀU ĐỎ cảnh báo rõ ràng** (*"Cảnh báo: Các video đang cách nhau dưới 5 phút (~X phút/video) — mật độ đăng quá dày, hãy giãn khung giờ hoặc giảm số bài."*).
     - Khi người dùng bấm tạo bài nhiều video, gửi chính xác mảng `scheduled_slots` đang hiện trong ô xem trước lên `POST /api/v3/publishing/jobs/batch` để giờ thực tế khớp 100% những gì họ vừa nhìn thấy!
  4. **Tab Lịch 7 ngày (Calendar View):**
     - **BẮT BUỘC có bộ lọc theo Tài khoản Shopee** ngay thanh tiêu đề của Lịch 7 ngày (dropdown / pill bar hiện tên từng tài khoản + số bài trong tuần, mặc định chọn tài khoản đầu tiên có lịch, có thêm mục *"Tất cả tài khoản"* để chuyển khi cần).
     - Hỗ trợ **kéo-thả (`draggable` / `onDrop`)** thẻ bài đăng sang ngày khác trong tuần → gọi `PATCH /api/v3/publishing/jobs/{id}/reschedule` (giữ nguyên `HH:MM`, đổi `YYYY-MM-DD`, xử lý lỗi hạn mức ngày mới bằng toast tiếng Việt rõ ràng).
     - **KHÔNG** hiện cảnh báo bài sát nhau `< 60 phút`.
  5. **Hộp thoại Đổi lịch (`Reschedule`)**: bổ sung ô **`Mô tả bài đăng (tối đa 150 ký tự)`** + bộ đếm ký tự + nút chèn nhanh biến mô tả.
  6. **Xóa hẳn Modal Cập nhật Cookie** khỏi `PublishingPage.tsx`.

---

### W7-6 — Cài Đặt Giới Hạn Luồng Song Song (Settings + Backend + Go Desktop)

| Setting Key (lưu trong `user_settings`, KHÔNG lộ key thô trên UI) | Nhãn hiển thị tiếng Việt | Kiểu | Mặc định | Biên an toàn | Phạm vi áp dụng |
| :--- | :--- | :---: | :---: | :---: | :--- |
| `download.max_concurrency` | **Số luồng tải video MP4 song song** | `int` | `3` | `1 .. 8` | Tải hàng loạt, Auto-Prepare, Go Desktop `download` RPC |
| `mix.max_concurrency` | **Số luồng Mix video song song** | `int` | `2` | `1 .. 6` | Mix hàng loạt, Auto-Prepare, Go Desktop `mix` RPC |
| `publish.max_concurrency` | **Số tài khoản Shopee đăng bài song song** | `int` | `2` | `1 .. 4` | Scheduler & Publish Worker, Go Desktop `upload_cdn` RPC *(tuyệt đối tối đa 1 bài/tài khoản Shopee cùng lúc!)* |
| `sync.max_concurrency` | **Số luồng quét kênh & đồng bộ song song** | `int` | `2` | `1 .. 4` | Quét tất cả kênh TikTok, đồng bộ tất cả tài khoản Shopee |
| `pipeline.auto_prepare_on_match` | **Tự động tải & Mix video sau khi khóa sản phẩm** | `bool` | `True` | — | Hook sau `confirm` / `bulk-confirm` / `save_matches` |
| `pipeline.auto_prepare_no_cart_videos` | **Tự chuẩn bị cả video không gắn giỏ hàng** | `bool` | `False` | — | Tùy chọn mở rộng cho Auto-Prepare |

- **Go Desktop (`v3/desktop/internal/tunnel/client.go` & `v3/desktop/internal/tunnel/concurrency.go`):**
  1. Tạo kiểu **`dynamicSemaphore`** (dùng `sync.Mutex` + `sync.Cond` hoặc channel notify, hỗ trợ `Acquire(ctx context.Context) error`, `Release()`, `SetLimit(n int)` an toàn đa goroutine, không bao giờ deadlock khi hạ limit lúc đang có goroutine chạy).
  2. Thay 3 channel cố định `dlSem`, `mixSem`, `uploadSem` bằng 3 thực thể `dynamicSemaphore` khởi tạo mặc định `(3, 2, 2)`.
  3. Hỗ trợ lệnh JSON-RPC mới **`set_concurrency`**:
     ```json
     { "download": 4, "mix": 2, "upload": 2 }
     ```
     Clamp an toàn trên Go: `download: 1..8`, `mix: 1..6`, `upload: 1..4`; trả về `{ "ok": true, "download": ..., "mix": ..., "upload": ... }`.
- **Backend (`v3/backend/app/routers/system.py`, `ws.py`, `library.py`, `studio.py`, `channels.py`, `accounts.py`, `workers/scheduler.py`):**
  1. Đăng ký đủ 6 cấu hình mới vào `ACTIVE_SETTINGS_SCHEMA` trong `system.py` (nhóm mới `"Hiệu năng & Tự động hóa"` → nâng tổng `ACTIVE_SETTINGS_SCHEMA` từ **39 → 45** cấu hình), đồng thời đổi tên nhóm cũ `"Đối sánh Shopee"` trong `system.py` thành **`"Ghép sản phẩm"`** (và thông báo `"Không tìm thấy chiến dịch."` trong `publishing.py` thành **`"Không tìm thấy lịch tự động."`**) để đồng bộ câu chữ từ Backend tới Frontend. Cập nhật `backend/tests/unit/test_core_system.py` sang `45`.
  2. Helper `push_concurrency_to_desktops(session, user_id, tunnel_hub)`:
     - Gọi tự động khi Desktop vừa kết nối thành công ở `/ws/desktop` (`ws.py`, trong background task giống `_background_sync_assets`).
     - Gọi tự động khi `PATCH /api/v3/settings` cập nhật bất kỳ khóa `*.max_concurrency` nào (đẩy sang toàn bộ máy tính đang online của user, bỏ qua êm nếu không có PC online).
  3. Áp dụng `asyncio.Semaphore(limit)` đọc từ `user_settings` vào:
     - Tải video hàng loạt (`library.py` `POST /api/v3/downloads`) dùng `download.max_concurrency`.
     - Mix video hàng loạt (`studio.py` `POST /api/v3/studio/apply-bulk`) dùng `mix.max_concurrency`.
     - Luồng tự chuẩn bị (`auto_prepare.py`) dùng `download.max_concurrency` cho bước tải và `mix.max_concurrency` cho bước mix.
     - Quét tất cả kênh (`channels.py`) & đồng bộ tất cả tài khoản (`accounts.py`) dùng `sync.max_concurrency`.
     - **Đăng bài (`workers/scheduler.py`):**
       - **Luật bất di bất dịch (Anti-Ban / Per-Account Serial Lock):** Tại mọi thời điểm, **1 tài khoản Shopee chỉ được phép chạy tối đa 1 tác vụ đăng bài** (dùng khóa theo `account_id` hoặc kiểm tra trạng thái đang chạy `CLAIMED`/`UPLOADING`/`UPLOAD_RECEIPTED`/`PUBLISH_SENT` của `account_id` đó trước khi chạy).
       - Giữa **các tài khoản Shopee KHÁC nhau** của cùng 1 user, cho phép chạy song song tối đa `publish.max_concurrency` tài khoản (mặc định `2`, trần `4`).
- **Frontend (`v3/frontend/src/pages/SettingsPage.tsx`):**
  - Thêm mục **"Hiệu năng & Tự động hóa"** sạch đẹp với 4 thanh kéo / ô nhập số kèm giải thích tiếng Việt rõ ràng (*"Tăng quá cao trên máy cấu hình yếu có thể làm chậm CPU/mạng"*), cộng 2 công tắc Bật/Tắt luồng tự động chuẩn bị sau khi khóa sản phẩm — **tuyệt đối không hiển thị mã key thô**.

---

### W7-7 — Hoàn Thiện Toàn Cục: Chế Độ Riêng Tư, Khay Tiến Trình Thời Gian Thực, Command Palette & Chèn Biến Mô Tả

1. **Chế độ Riêng tư bí mật (`privacyMode`):**
   - Lưu tại `localStorage` (`svs_privacy_mode`), quản lý trong App context.
   - Kích hoạt / tắt bằng **`Ctrl + Shift + H`** ở bất kỳ trang nào, HOẶC **nhấn nhanh 3 lần (triple-click)** vào nhãn phiên bản ứng dụng ở góc trang Cài đặt.
   - Khi Bật: che mờ/ẩn toàn bộ số liệu hoa hồng, doanh thu (GMV), số đơn hàng trên Dashboard & Tài khoản Shopee, đồng thời ẩn 2 tab nhạy cảm (*Hiệu suất* & *Video trên kênh*) trong Drawer Tài khoản.
2. **Khay Tiến trình Thời gian thực (`BackgroundJobTray`) trên Topbar (`AppShell.tsx`):**
   - Giao diện giống hệt bản `v2/frontend/shopee-video-studio/src/App.tsx`, nhưng nối **100% dữ liệu thật**:
     - Khởi tạo từ `GET /api/v3/events/summary` (`active_tasks`).
     - Cập nhật thời gian thực qua WebSocket `/ws/web` cho các sự kiện: `download.progress`, `mix.progress`, `publish.progress`, `pipeline.progress`, `crawl.progress`, `matching.updated`.
     - Hiển thị thanh tiến độ, trạng thái từng việc (đang tải, đang Mix, đang đăng, hoàn thành, lỗi), nút xóa danh sách đã xong. **Tuyệt đối không dùng `setInterval` tạo tiến độ giả**.
3. **`GlobalCommandPalette` (`Ctrl + K`):**
   - Bê chuẩn tương tác bàn phím từ `v2/frontend/shopee-video-studio/src/components/GlobalCommandPalette.tsx`: `↑ / ↓` di chuyển, `Enter` mở mục, `Esc` đóng, có icon cho từng trang, thêm nhóm **Thao tác nhanh** (*Kiểm tra kết nối máy tính*, *Xem hạn mức hôm nay*, *Tạo lịch tự động mới*), và chân hướng dẫn phím tắt rõ ràng.
   - Đổi toàn bộ nhãn trong Command Palette sang chuẩn mới (*`Ghép sản phẩm`*, *`Lịch tự động`*, ...).
4. **Nút chèn nhanh biến Mô tả (`Caption Variable Chips`):**
   - Component tái sử dụng gọn nhẹ gồm 3 chip bấm chèn thẳng vào vị trí con trỏ trong `<textarea>`:
     - **`+ Tên sản phẩm`** (`{product_name}`)
     - **`+ Hashtag mặc định`** (`{hashtags}`)
     - **`+ Mô tả gốc`** (`{video_desc}`)
   - Gắn ở 3 nơi: **Cài đặt mẫu mô tả**, **Modal Tạo/Sửa Lịch tự động**, và **Modal Tạo bài đăng / Đổi lịch**.

---

## 3. Phân Chia Sở Hữu File Cho 3 Coder (Zero Overlap Trên `share` Worktrees)

Để 3 Coder chạy song song tối đa không bao giờ xung đột merge:

| Worker | Worktree | Bậc Model | Phạm vi sở hữu file ĐỘC QUYỀN |
| :--- | :---: | :---: | :--- |
| **`coder-w7-desktop`** | `share` | Medium / High | `v3/desktop/internal/tunnel/**` (`concurrency.go`, `client.go`, `client_test.go`, `concurrency_test.go`). Chạy `go test -race ./...` thuần cục bộ (**0 cần xin lock PG/Redis**). |
| **`coder-w7-be`** | `share` | Medium / High | `v3/backend/app/**` (`services/auto_prepare.py`, `services/shopee_gateway.py`, `services/matcher_engine.py`, `routers/accounts.py`, `routers/matching.py`, `routers/publishing.py`, `routers/library.py`, `routers/studio.py`, `routers/channels.py`, `routers/system.py`, `routers/ws.py`, `schemas/*.py`, `workers/scheduler.py`) + `v3/backend/tests/unit/test_wave7_*.py` + `v3/backend/tests/unit/test_core_system.py` *(cập nhật 39 → 45)* *(gọn ~250–350 dòng/file)*. Độc quyền dùng PG16/Redis trong pha code. **Lưu ý:** KHÔNG chạm `*/tests/acceptance/*` (tránh lỗi `R1_FORBIDDEN_AREA` của `static_audit.py` — việc gắn marker `qiling_slow` do `cor` làm sẵn ở Bước 0, còn cập nhật assertion cũ trong `tests/acceptance/` do `verifier-w7` xử lý). |
| **`coder-w7-fe`** | `share` | High *(không dùng XHigh)* | `v3/frontend/src/**` (toàn bộ pages, components, hooks, api wrappers, context — KHÔNG sửa tay `frontend/src/api/schema.d.ts`) + `v3/frontend/tests/unit/**` *(unit tests gọn ~150–300 dòng)*. Chạy `tsc` + `vitest run tests/unit` + `vite build` thuần cục bộ (**0 cần xin lock PG/Redis**, không đụng `frontend/tests/acceptance/`). |
| **`verifier-w7`** *(chỉ 1 Verifier duy nhất)* | `inherit` *(trên `integration/wave-7-ux-workflow`)* | High *(khác dòng model Coder, KHÔNG dùng XHigh)* | (a) Cập nhật các assertion cũ bị lạc hậu theo Wave 7 trong `backend/tests/acceptance/test_p2_t1_be_core_acceptance.py` (`39 → 45`) và `frontend/tests/acceptance/` (câu chữ mới `Ghép sản phẩm`, `Lịch tự động`, bỏ `0-byte VPS`); (b) trích `v3/tests/e2e/harness.py` (~150 dòng) + viết `v3/tests/e2e/verify_wave_7.py` (~180–280 dòng); (c) tối đa 3–5 edge-case test nếu Coder bỏ sót; (d) xuất **1 file duy nhất `v3/.qa_evidence/wave7/verdict.md` (≤ 80 dòng)** + screenshot/log. |

> **Lưu ý phối hợp hợp đồng API:** `coder-w7-be` chốt chính xác chữ ký Request/Response của 5 endpoint mới (`POST /api/v3/accounts/{id}/videos/bulk-delete`, `POST /api/v3/matching/detect-boxes`, `GET /api/v3/matching/shopee-item/{shop_id}/{item_id}/images`, `POST /api/v3/publishing/preview-slots`, `POST /api/v3/publishing/jobs/batch`) + trường mở rộng (`MatchedShopeeItem.images`, `ReschedulePublishJobRequest.caption`, `CreateCampaignRequest.auto_schedule_today`, `PublishCampaignResponse.last_scheduled_count`/`last_schedule_notes`, 6 settings keys mới) đúng như Section 2 ở trên. Nhờ hợp đồng đã khóa rõ ràng trong tài liệu này, cả 3 coder chạy **song song ngay từ phút đầu**.

---

## 4. Quy Trình Kiểm Thử Nghiệm Thu Cấp 2 — Swarm Fast-Track (`TC-W7.1` → `TC-W7.12`)

Wave 7 **BẮT BUỘC** vận hành theo **Cấp 2 (Swarm Fast-Track — Mục 12 của `docs/08_MULTI_AGENT_SYSTEM_SPEC.md`)**, mục tiêu hoàn thành toàn bộ trong **35–50 phút**:

- **Khóa 6 Luật thép cho Wave 7:**
  1. **Không leo thang máy móc lên Cấp 3:** Thay đổi ở `shopee_gateway.py` (chỉ đổi `limit=20 → 50`), `desktop/internal/tunnel/client.go` (chỉ thay semaphore động, không sửa TLS/framing/SSRF) và `AppShell.tsx` (thêm `BackgroundJobTray` + hotkey) **KHÔNG** kích hoạt Full 2-Round hay Qiling Signer.
  2. **Không spawn `monitor`, không dùng XHigh, không xin `[LOCK_REQUEST]` thừa:** 3 Coder chạy song song 100% không chờ nhau.
  3. **Giữ ấm 3 Coder ở trạng thái `waiting` (CẤM kill sớm):** Nếu `verifier-w7` tìm thấy lỗi → nhắn thẳng lại đúng coder đó sửa trong 2 phút bằng trí nhớ sẵn có; chỉ kill toàn bộ worker sau khi đã merge `main`.
  4. **Cấm viết test trùng lặp:** `verifier-w7` **KHÔNG** viết lại unit/acceptance test lặp lại kịch bản của Coder; tập trung review `git diff`, chạy test của Coder + targeted regressions (`pytest -m "not qiling_slow"`), bổ sung tối đa 3–5 edge-case test nếu cần, và chạy 1 kịch bản Playwright `tests/e2e/verify_wave_7.py` (~180–280 dòng trên `tests/e2e/harness.py` dùng chung).
  5. **1 Báo cáo gọn duy nhất:** Xuất duy nhất **`v3/.qa_evidence/wave7/verdict.md` (≤ 80 dòng)** + ảnh chụp màn hình `v3/.qa_evidence/wave7/*.png` + log thực thi (không viết 4–5 file `.md` dài dòng).
  6. **Delta Re-Verify:** Nếu vòng verify đầu rớt 1 cổng nhỏ, sau khi sửa **chỉ chạy lại đúng cổng bị rớt**, kế thừa các cổng đã PASS không giao nhau với `git diff`.

| Mã TC | Khối | Kịch bản kiểm chứng bắt buộc | Điều kiện ĐẠT |
| :---: | :---: | :--- | :--- |
| **TC-W7.1** | `W7-1` | `sync_account` gọi `timeline/me` với `limit=50`; `GET /accounts/{id}/videos` mặc định `limit=50`, hỗ trợ `page_context` + `refresh=true`; `POST /accounts/{id}/videos/bulk-delete` xóa thành công nhiều `post_id` cả trên mock gateway lẫn bảng `shopee_account_videos` (FORCE RLS). | Pytest pass 100%, không rò rỉ tenant. |
| **TC-W7.2** | `W7-2` | `POST /matching/detect-boxes` trả `boxes[]` chuẩn normalized + pixel, cache 20 phút `redis-cache`; `matcher_engine` trích tối đa 8 ảnh lưu vào `shopee_products.images_json`; `GET /matching/shopee-item/{shop_id}/{item_id}/images` gọi `mall.shopee.vn/api/v4/pdp/get` thuần Python `if-none-match-` (0 gọi Qiling) khi DB chỉ có `<=1` ảnh. | Pytest pass 100% + kiểm tra header `if-none-match-` đúng chuẩn. |
| **TC-W7.3** | `W7-2 UI` | Playwright mở `MatchingSearchModal`: chỉ có 2 nút `Tự bắt khung` & `Full ảnh` (0 crop vẽ tay, 0 nút chữ "Vị trí 1/2" ngoài ảnh); chỉ vẽ 1 khung đang chọn + các vị trí còn lại là icon Camera trên ảnh; bấm icon Camera #2 → khung nhảy sang #2, vùng ảnh mờ & khóa trong lúc request đang chạy, tìm xong giữ nguyên các vị trí cũ để bấm lại được. `MatchingCompareModal` lật được ảnh TikTok ↔ nhiều ảnh Shopee. | Playwright pass + screenshot bằng chứng. |
| **TC-W7.4** | `W7-3` | Playwright mở `StudioPage`: KHÔNG có SafeZone overlay, KHÔNG có Text overlay, KHÔNG lộ chữ `:17890` / `Asset gốc` / `0-byte VPS`; có đủ 4 điều khiển `Cắt đầu`, `Cắt đuôi`, `Tăng độ nét`, `Tắt tiếng gốc` và gửi đúng JSON options khi lưu/test preset. | Playwright + Vitest + Pytest pass. |
| **TC-W7.5** | `W7-4` | Xác nhận khóa sản phẩm Shopee (`POST /matching/confirm` & `PUT /matching/products/{id}/matches`) khi `pipeline.auto_prepare_on_match=True` và PC online: `AutoPrepareManager` tự động tải MP4 (kèm retry `cdn_expired` 2 tầng) → Mix bằng Preset mặc định → phát sự kiện `pipeline.progress` qua `RealtimeHub`; video chưa khóa sản phẩm KHÔNG bị tự tải. | Pytest async integration pass 100%. |
| **TC-W7.6** | `W7-4 UI` | Playwright mở `LibraryPage`: KHÔNG còn nút "Chạy nhanh" chọn tài khoản Shopee, KHÔNG còn checkbox/play hover trên thẻ Grid View; có đầy đủ Bộ lọc nhanh (Saved Views) chuẩn AI Studio. | Playwright pass + screenshot bằng chứng. |
| **TC-W7.7** | `W7-5` | Tạo `Lịch tự động` đang Bật → tự động lên lịch hôm nay; Bật công tắc ON → tự bổ sung lịch; `POST /publishing/preview-slots` & `_generate_spread_times` co `effective_jitter` không trùng giờ và bật cờ `too_dense=True` khi `< 5 phút/video`; `PATCH /publishing/jobs/{id}/reschedule` cập nhật được `caption`; `POST /publishing/jobs/batch` tạo nhiều bài khớp `scheduled_slots` & tôn trọng hạn mức ngày `D`. | Pytest pass 100%. |
| **TC-W7.8** | `W7-5 UI` | Playwright mở `PublishingPage`: toàn bộ chữ là `"Lịch tự động"` (0 chữ `"Chiến dịch"`), KHÔNG còn nút `"Lên lịch"` cạnh nút `"Sửa"`, KHÔNG còn Modal Cookie; Modal tạo/sửa hiện **ô các mốc giờ xem trước**, hiện **cảnh báo ĐỎ** khi nhập mật độ `< 5 phút/video`; Tab Lịch 7 ngày có **bộ lọc Tài khoản Shopee** + kéo-thả đổi ngày + KHÔNG có cảnh báo `< 60 phút`. | Playwright pass + screenshot bằng chứng. |
| **TC-W7.9** | `W7-6 Go` | `go test ./...` trên `v3/desktop`: kiểm thử `dynamicSemaphore` tăng/giảm limit runtime không deadlock, hủy theo `context.Context`, và lệnh RPC `set_concurrency` clamp an toàn (`dl: 1..8`, `mix: 1..6`, `upload: 1..4`). | `go test -race ./...` pass 100%. |
| **TC-W7.10** | `W7-6 BE` | `PATCH /api/v3/settings` cập nhật 6 khóa mới + tự đẩy `set_concurrency` tới PC online; kết nối `/ws/desktop` tự nhận `set_concurrency`; Scheduler đảm bảo **tối đa 1 job chạy cùng lúc cho 1 tài khoản Shopee**, đồng thời cho phép tối đa `publish.max_concurrency` tài khoản KHÁC nhau chạy song song. | Pytest pass 100%. |
| **TC-W7.11** | `W7-7 UI` | Playwright kiểm thử: (a) `Ctrl+Shift+H` bật/tắt `privacyMode` ẩn hoa hồng/GMV/tab nhạy cảm; (b) `BackgroundJobTray` trên Topbar nhận sự kiện WebSocket thật hiển thị tiến trình; (c) `Ctrl+K` Command Palette điều hướng phím `↑/↓/Enter/Esc`; (d) Chip chèn biến mô tả hoạt động; (e) Quét toàn bộ DOM 9 trang kiểm tra **0 chuỗi dịch thô / kỹ thuật** (`Đối sánh Shopee`, `Chiến dịch`, `0-byte VPS`, `OUTCOME_UNKNOWN`, `Dry-run`, `:17890`). | Playwright pass + DOM copy audit 0 lỗi. |
| **TC-W7.12** | `Build/Gate` | `python infra/scripts/export_openapi.py --out .qa_evidence/openapi_latest.json`, `.\infra\scripts\generate_openapi_ts.ps1 -Source .qa_evidence/openapi_latest.json`, `tsc --noEmit`, `vitest run`, `vite build`, `python infra/scripts/static_audit.py` đều xanh 100%, `0` migration mới, `0` lỗi console / pageerror trên Playwright, bảo toàn nguyên vẹn tiến trình V2 (`:5433`, `:8080`). | Toàn bộ cổng xanh → `GO_PRODUCTION` (`WAVE_7_COMPLETE`). |
