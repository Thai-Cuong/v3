> **[LEGACY / SUPERSEDED BY DOC 13–15]** Tài liệu đặc tả gốc V3 Baseline — chỉ giữ để tham chiếu lịch sử. Mọi chuẩn kiến trúc, DB schema, phân quyền Admin và kiểm thử hiện hành lấy bộ **Design Lock v2.2 (`docs/13`–`15`)** làm chuẩn cao nhất.

# Đặc tả & Kế hoạch Nâng cấp Wave 6: Vá P0 Ảnh Sản Phẩm TikTok, Quản lý Vòng đời File Media, Tự hồi phục Link 2 Tầng & Đồng bộ Lưu trữ PC

> **Mã đợt thay đổi:** `WAVE-6-MEDIA-CDN-LIFECYCLE`  
> **Trạng thái:** Đã hiệu chỉnh theo kết quả kiểm chứng sống trên TikTok (`@shopmemoon22`, `@tramtramthattha`) — Sẵn sàng giao cho `cor` (Swarm Coordinator) thực thi trên nhánh `integration/wave-6-media-cdn` từ `main` (`6ffbe7b54d5b25913a70c69729842057e4431d5b`, sau `GO_PRODUCTION`).  
> **Thay đổi Schema PostgreSQL:** **0 migration** (tận dụng 100% 30 bảng hiện có và `FORCE RLS`, không phá khóa kiến trúc Design Lock v3).  
> **Nguyên tắc giữ nguyên:** `0-byte media trên VPS` · `64-bit ID dạng string` · `follow_redirects=False` khi resolve MP4 · `FORCE RLS` (`svs_app` `NOBYPASSRLS`) · `Multi-PC safe`.

---

## 1. Sự thật kiểm chứng sống về 4 loại URL TikTok (Cơ sở thiết kế)

Đã kiểm chứng trực tiếp bằng HTTP thật trên dữ liệu TikTok công khai & mẫu cũ 6 ngày trước (`26/11 → 02/12`):

| # | Loại đường link | Mẫu thật từ TikTok | Hạn sử dụng thực tế | Chiến lược làm mới chuẩn |
| :-: | :--- | :--- | :--- | :--- |
| **1** | **Trang video TikTok** | `https://www.tiktok.com/@{handle}/video/{video_id}` | **Cố định vĩnh viễn** (chỉ mất khi chủ kênh xóa/ẩn video). | Không cần làm mới; dùng làm nguồn lấy lại metadata cho **riêng 1 video đó** (KHÔNG quét lại cả kênh). |
| **2a** | **Vé đổi link tải (`play_api_url`)** | `https://www.tiktok.com/aweme/v1/play/?...&signaturev3=...` | **Sống rất lâu** (test lại link 6 ngày trước vẫn trả `HTTP 302` sống 100% và cấp link CDN mới vì `signaturev3` chỉ ký trên `video_id;file_id;item_id`). | **Tầng 1 (tiết kiệm quota nhất):** gọi đúng 1 request `resolve_nowm_mp4_url` vào `play_api_url` (không cần tải trang HTML, không cần cookie). Chỉ nhảy sang Tầng 2 mở trang của **riêng video đó** nếu `play_api_url` rỗng hoặc TikTok không trả `302 Location`. |
| **2b** | **Link tải MP4 CDN (`play_url`)** | `https://v16-web-newkey.tiktokcdn.com/.../6b07a1ee/...` | **Hết hạn nhanh (~6 giờ)** (đoạn hex là Unix timestamp hết hạn; link cũ trả `HTTP 403`). | Tự đổi link mới qua **2a** khi PC báo `cdn_expired`. |
| **3** | **Ảnh bìa video (`cover_url`)** | `https://p16-common-sign.tiktokcdn.com/...?x-expires=...&x-signature=...` | **Hết hạn sau ~48 giờ (~2 ngày).** *(Nếu video đã tải MP4 về PC thì Web ưu tiên lấy ảnh PC tự chụp ở `127.0.0.1:17890/thumb/{asset_id}`, không phụ thuộc link này nữa).* | Mở trang của **riêng video đó** (`fetch_video_page_detail`) khi người dùng bấm *Làm mới link & ảnh bìa*. |
| **4** | **Ảnh sản phẩm TikTok Shop** | `https://p16-oec-sg.ibyteimg.com/tos-alisg-i-aphluv4xwc-sg/<hash>~tplv-aphluv4xwc-resize-jpeg:800:800.jpeg` | **KHÔNG hết hạn theo giờ!** Không có `x-expires`/`x-signature` (HTTP 200, `Cache-Control: max-age=30082502` ≈ **348 ngày**). Chỉ đổi/lỗi khi **chủ shop đổi hoặc xóa ảnh**. | Vá ngay bug **M0** để lấy đúng ảnh thật 800×800; giữ nút thủ công *Làm mới từ video gốc* + auto-refresh 1 lần nếu chủ shop xóa/đổi ảnh gây 404/403 (hoặc gặp dữ liệu cũ dính icon giả). |

---

## 2. Danh sách 6 Hạng mục cần xử lý (M0 → M5)

| Mã | Mức độ | Vấn đề hiện tại trong code V3 | Mục tiêu sau khi sửa |
| :-: | :-: | :--- | :--- |
| **M0** | **P0** | `_extract_images` trong `tiktok_crawler.py:279-308` chỉ chấp nhận chuỗi bắt đầu bằng `http`. Thực tế TikTok trả 9 ảnh sản phẩm thật dưới dạng URI ngắn (`tos-alisg-i-aphluv4xwc-sg/...`) nên V3 **bỏ rơi sạch ảnh sản phẩm thật**, rồi nhặt nhầm `inner["icon"]` là **icon giỏ hàng mặc định** (`6805474799129724943shopify.png`)! | Bóc đủ tối đa **9 ảnh sản phẩm thật 800×800** (`https://p16-oec-sg.ibyteimg.com/<uri>~tplv-aphluv4xwc-resize-jpeg:800:800.jpeg`) y hệt V2 và chặn tuyệt đối icon giỏ hàng giả `6805474799129724943shopify.png`. |
| **M1** | **P1** | Khi Mix lại video (`studio.py`, `library.py`), bản Mix cũ (`rnd_*.mp4`) không bị xóa khỏi PC + `media_assets` dù không còn lịch đăng nào dùng tới. | Tự động xóa bản Mix cũ trên PC (`delete_asset`) + `media_assets` nếu không có `PublishJob` còn sống nào tham chiếu; giữ nguyên nếu đang có lịch hẹn và tự dọn nốt sau khi lịch kết thúc. |
| **M2** | **P1** | (a) `_refresh_video_play_url` không phân tầng (không tự fallback mở trang video khi `play_api_url` cũ bị từ chối, không cập nhật `cover_url` / ảnh sản phẩm khi user bấm làm mới thủ công).<br>(b) `crawl_channel` (`tiktok_crawler.py:1044`) khi `on_conflict_do_update` quên cập nhật `play_url` và `play_api_url`. | Áp dụng cơ chế làm mới **2 tầng thông minh chỉ trên riêng 1 video** (Tầng 1 đổi trực tiếp từ `play_api_url`; Tầng 2 mở trang video `/@{handle}/video/{id}` khi Tầng 1 fail hoặc khi user chủ động làm mới cả ảnh bìa); bổ sung `play_url`/`play_api_url` vào `crawl_channel` (chống ghi đè bằng chuỗi rỗng). |
| **M3** | **P1** | `_execute_desktop_download` khi gặp `cdn_expired` (HTTP 401/403/404/410 hoặc `unexpected content-type`) đánh `FAILED` ngay. | Tự động chạy làm mới link **2 tầng** (Tầng 1 trước, nếu fail tự leo Tầng 2) rồi tự thử tải lại đúng **1 lần**; không quét cả kênh, không loop vô tận. |
| **M4** | **P1** | Nếu chủ shop sửa/xóa ảnh sản phẩm (hoặc sản phẩm cũ từng dính icon giả trước M0), trang *Ghép sản phẩm* chưa có nút làm mới ảnh từ video nguồn và tìm bằng ảnh gặp 404/403 sẽ lỗi luôn. | Thêm `POST /api/v3/matching/products/{product_id}/refresh-media` (chỉ gọi 1 video nguồn) + tự cứu 1 lần khi `matcher_engine` gặp 401/403/404/410 (hoặc gặp URL placeholder) + nút *Làm mới ảnh* trong `MatchingSearchModal`. |
| **M5** | **P1** | (a) Nút **Dọn tệp tạm PC** trên `/settings` (`POST /api/v3/system/cleanup-storage`) không bảo vệ `asset_id` đang có lịch đăng và không đồng bộ lại Cloud DB sau khi xóa.<br>(b) Go Desktop `mix`, `upload_cdn`, `extract_frame` dùng `store.Get` (chỉ đọc RAM, không `os.Stat`) nên xóa file khi app đang chạy không tự đồng bộ Web về `REMOTE`. | Truyền `protected_asset_ids` xuống `cleanup_storage` để bảo vệ 100% lịch đăng; tự gọi `sync_assets_on_connect` sau khi dọn; đổi Go sang `store.Exists` + `PruneMissingAsset` và tự đồng bộ DB ngay khi mất file lúc Mix/Publish. |

---

## 3. Đặc tả kỹ thuật chi tiết từng hạng mục

### Hạng mục M0 (P0) — Vá bóc ảnh sản phẩm TikTok Shop thật 800×800

**File sửa:** `v3/backend/app/services/tiktok_crawler.py`, `v3/backend/app/routers/matching.py`

1. **Hằng số & chuẩn hóa ảnh sản phẩm trong `tiktok_crawler.py` (khớp 100% logic đã xác minh ở `v2/server/internal/tiktok/engine.go:842-890`):**
   ```python
   PLACEHOLDER_SHOP_ICON_SUBSTR = "6805474799129724943shopify.png"
   TIKTOK_OEC_IMAGE_PREFIX = "https://p16-oec-sg.ibyteimg.com/"
   TIKTOK_OEC_IMAGE_SUFFIX = "~tplv-aphluv4xwc-resize-jpeg:800:800.jpeg"
   MAX_PRODUCT_IMAGES = 9
   ```
   - Viết hàm `_normalize_product_image_url(raw: str) -> str`:
     - Trim chuỗi; nếu rỗng hoặc chứa `PLACEHOLDER_SHOP_ICON_SUBSTR` → trả `""` (loại bỏ tuyệt đối!).
     - Nếu bắt đầu bằng `http://` hoặc `https://` → giữ nguyên.
     - Nếu là URI ngắn (ví dụ `tos-alisg-i-aphluv4xwc-sg/f3a5d090434d4c3a9173c4ee3f8ea960` hoặc có `/` đầu) → chuẩn hóa:
       `clean = u.lstrip("/")`
       Nếu chưa có `~tplv-` thì trả `f"{TIKTOK_OEC_IMAGE_PREFIX}{clean}{TIKTOK_OEC_IMAGE_SUFFIX}"`, ngược lại `f"{TIKTOK_OEC_IMAGE_PREFIX}{clean}"`.
2. **Sửa `_extract_images(pdata, inner)` (`tiktok_crawler.py:279-308`):**
   - Duyệt theo thứ tự ưu tiên: `pdata["img"]`, `pdata["images"]`, `pdata["image_urls"]`, `pdata["cover_url"]`, `pdata["cover"]`.
   - Hỗ trợ đầy đủ cả 3 dạng phần tử trong mảng:
     - `str` (cả URL `http...` lẫn bare URI `tos-alisg-i-...`)
     - `dict` có `url_list` (lấy phần tử đầu hợp lệ) hoặc `url` hoặc `uri`!
   - Với `inner.get("thumbnail")` / `inner.get("icon")`: **chỉ** dùng làm fallback nếu đã qua `_normalize_product_image_url` (tự động loại bỏ `6805474799129724943shopify.png`!).
   - Khử trùng lặp giữ nguyên thứ tự và giới hạn tối đa **`MAX_PRODUCT_IMAGES = 9`** ảnh.
3. **Sửa `routers/matching.py:286`:**
   - Mở rộng trả `images=[str(u) for u in (p.images_json or [])[:9] if PLACEHOLDER_SHOP_ICON_SUBSTR not in str(u)]` (lọc sạch icon giả ngay cả với dữ liệu cũ nếu có, và trả tối đa 9 ảnh sản phẩm cho modal crop!).

---

### Hạng mục M1 — Tự động dọn bản Mix cũ an toàn (Safe Old-Render Pruning)

**File mới / sửa:**
- **Tạo mới:** `v3/backend/app/services/media_gc.py`
- **Cập nhật:** `v3/backend/app/routers/studio.py`, `v3/backend/app/routers/library.py`, `v3/backend/app/routers/publishing.py`, `v3/backend/app/services/publish_executor.py`

1. **Danh sách trạng thái `PublishJob` còn sống cần bảo vệ:**
   ```python
   ACTIVE_PUBLISH_JOB_STATUSES: tuple[str, ...] = (
       "QUEUED",
       "SCHEDULED",
       "PREPARING_MIX",
       "READY",
       "RUNNING",
       "RETRY_WAIT",
       "OUTCOME_UNKNOWN",
   )
   ```
2. **Hàm `get_protected_asset_ids(session: AsyncSession, user_id: uuid.UUID) -> set[str]`:**
   - Trong `with_tenant_tx(session, user_id)`:
     - Lấy mọi `PublishJob.local_asset_id` khác rỗng thuộc `user_id` có `status IN ACTIVE_PUBLISH_JOB_STATUSES`.
     - Lấy thêm `TiktokVideo.asset_id` và `TiktokVideo.latest_render_asset_id` của mọi `tiktok_video_id` đang có `PublishJob` thuộc `ACTIVE_PUBLISH_JOB_STATUSES` (phòng job chưa chốt `local_asset_id`).
   - Trả về `set[str]` các `asset_id` cấm xóa.
3. **Hàm `prune_superseded_renders(session, user_id, *, video_id: str, keep_asset_id: str, tunnel: TunnelHubProtocol) -> dict[str, Any]`:**
   - Trong `with_tenant_tx(session, user_id)`:
     - Tìm mọi `RenderJob.output_asset_id` của `(user_id, video_id)` khác rỗng và `!= keep_asset_id`.
     - Loại bỏ các `asset_id` nằm trong `get_protected_asset_ids(session, user_id)` (ghi vào `skipped_protected`).
     - Truy vấn bảng `media_assets` (`user_id`, `kind == 'RENDER'`, `asset_id IN candidate_ids`) để lấy các cặp `(device_machine_id, asset_id)` trên mọi PC (Multi-PC safe).
   - Với từng cặp `(machine_id, asset_id)`:
     - Nếu PC `machine_id` online (`tunnel.is_online(user_id, machine_id)`): gửi `delete_asset` (`{"asset_id": asset_id}`, timeout 10s, `try/except` **best-effort — không bao giờ làm fail thao tác Mix/Publish**). Nếu xóa thành công (hoặc PC báo `asset_not_found`) → đưa vào danh sách xóa khỏi `media_assets`.
     - Nếu PC offline → bỏ qua (`skipped_offline`), giữ nguyên dòng `media_assets` của PC đó để khi PC online lại hoặc Disk GC chạy sẽ dọn đồng bộ.
   - Trong `with_tenant_tx(session, user_id)`: xóa các dòng `media_assets` đã xóa thành công trên PC. **KHÔNG xóa bảng `render_jobs`** (giữ lịch sử audit).
4. **Điểm kích hoạt tự động:**
   - Cuối `_run_mix_for_video` (`studio.py`) và Step 2 Mix của `pipeline_quick_run` (`library.py`).
   - Best-effort sau khi `PublishJob` kết thúc (`PUBLISHED` trong `publish_executor.py`, hoặc `CANCELLED` / `DELETE` trong `publishing.py`): nếu `job.tiktok_video_id` khác rỗng và `job.local_asset_id` khác `video.latest_render_asset_id` → gọi `prune_superseded_renders(...)` để dọn nốt bản mix cũ đã hoàn thành nghĩa vụ đăng bài!

---

### Hạng mục M2 — Làm mới URL TikTok 2 tầng thông minh (chỉ 1 video) & Sửa `crawl_channel`

**File sửa:** `v3/backend/app/routers/library.py`, `v3/backend/app/schemas/library.py`, `v3/backend/app/services/tiktok_crawler.py`

1. **Sửa `_refresh_video_play_url` (`library.py:126-195`) theo cơ chế 2 tầng trên RIÊNG 1 VIDEO (tuyệt đối không quét kênh):**
   - Chữ ký hàm:
     ```python
     async def _refresh_video_play_url(
         session: AsyncSession,
         user: User,
         video: TiktokVideo,
         *,
         channel_handle: str,
         crawler: TiktokCrawlerService,
         target_machine_id: str | None = None,
         force_page_refetch: bool = False,
     ) -> tuple[str, str, str, int, str, int]:
     ```
     *(Trả về `(direct_url, play_api_url, tt_chain, http_status, cover_url, products_refreshed)`).*
   - **Tầng 1 (Nhẹ & tiết kiệm quota nhất — chạy khi `not force_page_refetch` và `video.play_api_url` có sẵn):**
     - Gọi ngay `res = await crawler.resolve_nowm_mp4_url(session, user, play_api_url, cookie_str=cookie_header, target_machine_id=target_machine_id)` (`follow_redirects=False`).
     - Kiểm tra: **thành công khi `res.get("location")` khác rỗng** (HTTP `301/302/303/307/308` trả về link CDN mới).
     - Nếu thành công → lưu `play_url = location` vào DB và trả về ngay (tiết kiệm 1 request HTML trang video!).
     - Nếu Tầng 1 **không trả `location`** (ví dụ `play_api_url` bị TikTok từ chối / 403 / 404 / 200 HTML) → **tự động rơi xuống Tầng 2!**
   - **Tầng 2 (Mở trang của RIÊNG video đó — chạy khi `force_page_refetch=True` hoặc `play_api_url` rỗng hoặc Tầng 1 thất bại):**
     - Gọi `detail = await crawler.fetch_video_page_detail(session, user, channel_handle, video.video_id, fallback_cookie=fallback_cookie, target_machine_id=target_machine_id)`.
     - Nếu `detail` hợp lệ (không có `error`):
       - Cập nhật `play_api_url = detail["signed_play_url"]` (nếu khác rỗng).
       - Cập nhật `new_cover_url = detail["cover_url"]` (nếu khác rỗng — làm mới luôn ảnh bìa vốn hết hạn sau ~48h!).
       - Cập nhật `tt_chain` + `cookie_header` từ `detail["cookies"]` (nếu có).
       - Upsert `detail["products"]` (đã đi qua `_extract_images` vá M0!) vào `tiktok_products` + `tiktok_video_products` (chỉ ghi đè khi ảnh mới hợp lệ không rỗng), đếm `products_refreshed`.
     - Sau đó gọi `crawler.resolve_nowm_mp4_url(...)` với `play_api_url` mới (`follow_redirects=False`) → lưu `play_url`, `play_api_url`, `cover_url`, `tt_chain_token` vào DB.
   - **Quy tắc chọn tầng ở từng endpoint:**
     - `POST /api/v3/library/videos/{video_id}/refresh` (user chủ động bấm *"Làm mới link & ảnh bìa"*): gọi với **`force_page_refetch=True`** để làm mới trọn gói cả `play_url`, `cover_url` (~48h) và ảnh sản phẩm của đúng video đó.
     - `POST /api/v3/downloads/{id}/retry` và auto-retry trong `_execute_desktop_download` (M3): gọi với **`force_page_refetch=False`** (thử Tầng 1 siêu nhẹ bằng `play_api_url` trước; chỉ leo Tầng 2 nếu Tầng 1 không trả `302 Location`).
   - **Schema `RefreshVideoUrlResponse` (`schemas/library.py`):** thêm `cover_url: str = ""`, `products_refreshed: int = 0`, `refreshed_via: str = "play_api"` (`"play_api"` hoặc `"video_page"` — backward-compatible 100%).

2. **Sửa `crawl_channel` (`tiktok_crawler.py:1044-1093`):**
   - Bổ sung cập nhật `play_url` và `play_api_url` trong `on_conflict_do_update` của `TiktokVideo`.
   - **Bảo vệ chống ghi đè bằng giá trị rỗng:** dùng SQL `func.coalesce(func.nullif(new_val, ""), TiktokVideo.<col>)` (hoặc điều kiện tương đương trên `excluded`) cho `play_url`, `play_api_url`, `cover_url`, `tt_chain_token`, và cho `TiktokProduct.cover_url` / `images_json` (chỉ ghi đè `images_json` khi mảng mới có ít nhất 1 ảnh hợp lệ).

---

### Hạng mục M3 — Tự động sửa lỗi 1 lần khi đang tải MP4 gặp `cdn_expired`

**File sửa:** `v3/backend/app/routers/library.py` (`_execute_desktop_download`)

1. **Nhận diện lỗi hết hạn CDN:**
   ```python
   def _is_cdn_expired_error(err_msg: str) -> bool:
       low = (err_msg or "").lower()
       return (
           "cdn_expired" in low
           or "http 403" in low
           or "http 410" in low
           or "http 401" in low
           or "unexpected content-type" in low
       )
   ```
2. **Luồng tự cứu trong `_execute_desktop_download`:**
   - Nếu lần gọi `tunnel.dispatch("download")` đầu tiên báo lỗi AND `not refresh_url` AND `_is_cdn_expired_error(str(exc))`:
     1. Emit WebSocket `download.progress` (`status="DOWNLOADING"`, `stage="refreshing_url"`, `message="Link tải MP4 đã hết hạn (~6 giờ) — đang tự động đổi link mới và tải lại..."`).
     2. Gọi `_refresh_video_play_url(..., force_page_refetch=False)` (Tầng 1 trước, fail tự leo Tầng 2 — chỉ đụng riêng video đó, **tối đa 1 lần auto-retry**).
     3. Dispatch lại `tunnel.dispatch("download")` lần 2 với `play_url` & `tt_chain_token` mới (dùng `message_id` mới khác lần 1).
     4. Thành công → hoàn tất `DownloadJob = COMPLETED` êm ru!
     5. Nếu vẫn thất bại ở lần 2 → đánh `DownloadJob = FAILED` với thông báo rõ (gợi ý video có thể đã bị chủ kênh xóa hoặc đặt riêng tư).

---

### Hạng mục M4 — Làm mới ảnh sản phẩm từ 1 video gốc (phòng chủ shop đổi ảnh / dọn icon giả cũ)

**File sửa:** `v3/backend/app/routers/matching.py`, `v3/backend/app/schemas/matching.py`, `v3/backend/app/services/matcher_engine.py`, `v3/frontend/src/api/queries/matching.ts`, `v3/frontend/src/pages/matching/MatchingSearchModal.tsx`, `v3/frontend/src/pages/LibraryPage.tsx`

1. **Endpoint mới `POST /api/v3/matching/products/{product_id}/refresh-media` (`matching.py`):**
   - Dưới `with_tenant_tx(session, user.id)`:
     - Tìm `TiktokProduct` theo `(user.id, product_id)` (404 nếu không tồn tại).
     - Tìm 1 video nguồn mới nhất liên kết với sản phẩm đó (`TiktokVideoProduct` → `TiktokVideo` → `TiktokChannel`).
   - Gọi `crawler.fetch_video_page_detail(session, user, ch.handle, vid.video_id, ...)` (chỉ **1 request cho đúng 1 video đó**, KHÔNG quét cả kênh).
   - Cập nhật `TiktokProduct.cover_url` & `images_json` (đã qua `_extract_images` chuẩn M0 — loại bỏ sạch `6805474799129724943shopify.png`) cho sản phẩm đích và tiện tay cập nhật luôn `cover_url` / `play_api_url` của video đó.
   - Trả `RefreshProductMediaResponse`: `{ product_id, cover_url, images, refreshed_from_video_id }`.
2. **Tự động cứu 1 lần trong `matching/search` & `bulk-auto`:**
   - Nếu `image_url` bị rỗng, hoặc chứa `6805474799129724943shopify.png` (dữ liệu cũ dính bug M0), HOẶC `matcher.fetch_image_from_url(...)` trả HTTP `401/403/404/410` (chủ shop đổi/xóa ảnh cũ):
     - Tự gọi helper refresh ảnh từ 1 video nguồn (tối đa 1 lần), lấy ảnh mới theo `image_index`, rồi retry `search_and_rank(...)`.
   - Cam kết **0-byte ảnh lưu trên VPS** (ảnh chỉ xử lý trong RAM rồi gửi sang Shopee search).
3. **Cập nhật nhỏ Frontend:**
   - `MatchingSearchModal.tsx`: thêm nút nhỏ **`Làm mới ảnh`** cạnh nút `Toàn ảnh` (và hiện gợi ý bấm khi ảnh lỗi tải `onError`), gọi `POST /api/v3/matching/products/{product_id}/refresh-media`, cập nhật ngay dải ảnh trong modal và invalidate `matching.table`.
   - `LibraryPage.tsx`: khi `useRefreshLibraryVideoUrl` xong, invalidate cả `['library']` và `['matching']` để ảnh bìa mới hiển thị ngay.

---

### Hạng mục M5 — Nâng cấp "Dọn tệp tạm & Mix cũ PC" bảo vệ lịch đăng + Đồng bộ mất file tức thời

**File sửa:**
- **Go Desktop:** `v3/desktop/internal/media/store.go`, `v3/desktop/internal/tunnel/client.go`, `v3/desktop/internal/media/store_test.go`, `v3/desktop/internal/tunnel/tunnel_v3_test.go`
- **Backend:** `v3/backend/app/routers/system.py`, `v3/backend/app/routers/studio.py`, `v3/backend/app/routers/library.py`, `v3/backend/app/services/publish_executor.py`
- **Frontend:** `v3/frontend/src/pages/SettingsPage.tsx`, `v3/frontend/src/api/queries/system.ts`

1. **Go Desktop (`store.go` & `client.go`):**
   - Thêm `CleanupWithProtection(retentionDays int, cleanParts bool, protectedIDs map[string]bool) CleanupResult` (giữ `Cleanup(retentionDays, cleanParts)` gọi sang hàm mới với `nil` để tương thích ngược).
   - Mở rộng `CleanupResult` thêm `RemovedAssetIDs []string` (`json:"removed_asset_ids,omitempty"`).
   - Khi dọn `s.RenderDir()`, tách `assetID := strings.TrimSuffix(e.Name(), filepath.Ext(e.Name()))`; nếu `protectedIDs[assetID]` là `true` → **bỏ qua không xóa**.
   - Trong `client.go` case `"cleanup_storage"`: đọc `protected_asset_ids` từ `payload`, gọi `CleanupWithProtection`, trả thêm `"removed_asset_ids"`.
   - Thêm `PruneMissingAsset(assetID string)` trên `AssetStore` (xóa entry mồ côi khỏi `s.index` + lưu lại `assets.json`).
   - Tại `client.go` các case `"mix"`, `"upload_cdn"`, `"extract_frame"`: đổi `store.Get(assetID)` sang **`store.Exists(assetID)`** (kiểm tra `os.Stat` thật trên đĩa); nếu `!ok` → gọi `store.PruneMissingAsset(assetID)` rồi trả đúng mã lỗi chuẩn (`source_asset_not_found` / `local_asset_not_found` / `asset_not_found`).
2. **Backend (`system.py`, `studio.py`, `library.py`, `publish_executor.py`):**
   - `POST /api/v3/system/cleanup-storage`: lấy `protected_ids = sorted(await get_protected_asset_ids(session, current_user.id))`, truyền `protected_asset_ids` xuống PC đích; sau khi dọn nếu `renders_removed > 0` hoặc có `removed_asset_ids` → tự động gọi `hub.sync_assets_on_connect(...)` cho PC vừa dọn để cập nhật DB + bắn WebSocket `library.synced`.
   - Khi `mix` trả `source_asset_not_found` (`studio.py`, `library.py`) hoặc `upload_cdn` trả `local_asset_not_found` (`publish_executor.py`): tự động gọi `sync_assets_on_connect(...)` best-effort ngay lập tức để Web hạ trạng thái chính xác mà không cần chờ restart `ShopeeVideo.exe`; ghi mã lỗi rõ `LOCAL_ASSET_MISSING` cho bài đăng.
3. **Frontend (`SettingsPage.tsx`, `api/queries/system.ts`):**
   - Đổi nhãn nút thành **`Dọn tệp tạm & Mix cũ PC`**, hộp thoại xác nhận giải thích rõ: *"Giữ an toàn toàn bộ video đang có lịch hẹn đăng bài; tự đồng bộ lại trạng thái thư viện sau khi dọn."*
   - `useCleanupStorage` sau khi thành công tự `invalidateQueries` cho `['system', 'diagnostics']`, `['library']`, `['studio', 'videos']`.

---

## 4. Phân công Worker & Quy trình Kiểm chứng 2 Cấp – 2 Vòng cho `cor`

| Worker | Workspace | Phạm vi sở hữu (không chồng chéo file) |
| :--- | :--- | :--- |
| **`coder-w6-desktop`** | `share` | `v3/desktop/internal/media/store.go`, `v3/desktop/internal/tunnel/client.go`, `store_test.go`, `tunnel_v3_test.go` (M5 Go + rebuild `ShopeeVideo.exe`). |
| **`coder-w6-be`** | `share` | `v3/backend/app/services/media_gc.py` (mới), `services/{tiktok_crawler,matcher_engine,publish_executor}.py`, `routers/{studio,library,matching,publishing,system}.py`, `schemas/{library,matching}.py` + full unit/acceptance tests PG16 `svs_app` FORCE RLS (M0 + M1 + M2 + M3 + M4 + M5 Backend) + chạy `export_openapi.py`. |
| **`coder-w6-fe`** | `share` | Chạy sau khi merge `coder-w6-be` & có `openapi.json` mới: chạy `npm run gen:api`, cập nhật `api/queries/{matching,library,system}.ts`, `MatchingSearchModal.tsx`, `LibraryPage.tsx`, `SettingsPage.tsx` + Vitest tests (M4 + M5 Frontend). |
| **`verifier-r1`** | `inherit` | Chạy full regression suite (`go test ./...`, `pytest` PG16 `svs_app`, `tsc --noEmit`, `vitest`, `vite build`, `static_audit.py`), kiểm thử đủ `TC-W6.0 → TC-W6.10` gồm test thật TikTok (`@tramtramthattha` — không cần tài khoản) + `ShopeeVideo.exe` thật + Playwright Chromium `1920×1080`, lưu bằng chứng tại `v3/.qa_evidence/wave_6_media_cdn/attempt_1/`. |
| **`verifier-r2`** | `inherit` | Review độc lập diff & bằng chứng của R1, kiểm chứng chéo toàn bộ kịch bản phá hoại & 2-tenant FORCE RLS, ký `06_r2_final_seal.md` trước khi `cor` merge vào `main` và push. |

---

## 5. Ma trận Test Case Bắt buộc (11 TC: `TC-W6.0` → `TC-W6.10`)

| Mã TC | Kịch bản kiểm thử | Kết quả bắt buộc (PASS) |
| :-: | :--- | :--- |
| **TC-W6.0** | **M0 (P0) — Bóc ảnh sản phẩm thật TikTok Shop & lọc icon giả:** (a) Unit test payload thật có `pdata["img"] = ["tos-alisg-i-aphluv4xwc-sg/..."]` + `inner["icon"] = "...6805474799129724943shopify.png..."`; (b) Test live quét 1 video EC thật từ `@tramtramthattha`. | `images` trả về URL đầy đủ `https://p16-oec-sg.ibyteimg.com/...~tplv-aphluv4xwc-resize-jpeg:800:800.jpeg` (tối đa 9 ảnh), **0 chứa `6805474799129724943shopify.png`**, và mở HTTP 200 là `image/jpeg` thật. |
| **TC-W6.1** | **M1 — Mix lại video khi KHÔNG có lịch đăng:** Video đã Mix lần 1 (`rnd_1`), Mix lại lần 2 (`rnd_2`). | PC nhận `delete_asset(rnd_1)` → xóa file `rnd_1.mp4` + xóa `media_assets(rnd_1)`; `latest_render_asset_id == rnd_2`; lịch sử `render_jobs` giữ đủ 2 dòng. |
| **TC-W6.2** | **M1 — Mix lại video khi ĐANG có `PublishJob(SCHEDULED)` dùng bản cũ:** Tạo `PublishJob(SCHEDULED, local_asset_id=rnd_1)`, Mix lại ra `rnd_2`, sau đó hủy/xóa job đó. | Lúc Mix lại: `rnd_1` được bảo vệ (`skipped_protected`), file còn nguyên trên PC & `media_assets`. Sau khi job kết thúc/bị hủy: `rnd_1` được tự động dọn sạch. |
| **TC-W6.3** | **M2 — Làm mới 2 tầng chỉ trên 1 video (KHÔNG quét kênh):**<br>• **3a (Tầng 1):** Video có `play_api_url` còn sống, gọi `_refresh_video_play_url(force_page_refetch=False)` → chỉ gọi `resolve_nowm_mp4_url`, **0 gọi `fetch_video_page_detail`**, nhận `302 Location` mới (`refreshed_via="play_api"`).<br>• **3b (Tầng 2):** Tầng 1 không trả `Location` HOẶC user gọi `POST /library/videos/{id}/refresh` (`force_page_refetch=True`) → gọi `fetch_video_page_detail` cho đúng 1 video đó, cập nhật `play_api_url`, `play_url`, `cover_url`, `tt_chain_token` và `tiktok_products` (`refreshed_via="video_page"`). | Cả 3a và 3b pass đúng số lần gọi mock/real, **0 gọi `crawl_channel`**, `cover_url` mới được trả về ở 3b. |
| **TC-W6.4** | **M2 — Quét lại kênh cập nhật cả `play_url`/`play_api_url` và không ghi đè bằng chuỗi rỗng:** Video cũ đã có trong DB; quét lại kênh lần 1 có link mới, lần 2 trả chuỗi rỗng. | Lần 1 cập nhật mới đủ `play_url`, `play_api_url`, `cover_url`; lần 2 giữ nguyên URL cũ không bị xóa trắng. |
| **TC-W6.5** | **M3 — Tự sửa lỗi 1 lần khi tải MP4 gặp `cdn_expired`:** Lần dispatch `download` đầu trả `cdn_expired HTTP 403`. | Tự emit `download.progress(stage="refreshing_url")`, chạy refresh 2 tầng (Tầng 1 trước, fail tự leo Tầng 2) đúng **1 lần**, tải lại lần 2 thành công `COMPLETED`. Nếu lần 2 vẫn `403` → dừng `FAILED` (không loop vô tận). |
| **TC-W6.6** | **M4 — Refresh ảnh sản phẩm từ 1 video nguồn & tự cứu khi Matching gặp 404/icon giả:** (a) Gọi `POST /matching/products/{pid}/refresh-media`; (b) Gọi `POST /matching/search(mode="image")` khi ảnh cũ trả 404 hoặc dính `6805474799129724943shopify.png`. | (a) Gọi đúng 1 video nguồn, cập nhật đủ `images[]` 800×800 mới (0 byte lưu VPS). (b) Tự refresh 1 lần, crop ảnh mới thành công và trả ứng viên Shopee. |
| **TC-W6.7** | **M5 Go — `cleanup_storage` bảo vệ `protected_asset_ids`:** 2 render cũ > 14 ngày (`rnd_protected.mp4`, `rnd_expired.mp4`), gọi `cleanup_storage` với `protected_asset_ids: ["rnd_protected"]`. | `rnd_expired.mp4` bị xóa và nằm trong `removed_asset_ids`; `rnd_protected.mp4` còn nguyên trên đĩa & `assets.json`. |
| **TC-W6.8** | **M5 Backend + Web — Bấm `Dọn tệp tạm & Mix cũ PC` tự đồng bộ DB:** Gọi `POST /api/v3/system/cleanup-storage`. | Truyền đủ `protected_asset_ids`, PC xóa file cũ không được bảo vệ, Backend tự gọi `sync_assets_on_connect` → xóa `media_assets` tương ứng, hạ trạng thái video, bắn WebSocket `library.synced`. |
| **TC-W6.9** | **M5 Mất file tức thời khi `ShopeeVideo.exe` đang chạy:** Xóa thẳng `src_<vid>.mp4` trên ổ cứng (không restart app), rồi bấm Mix và bấm Đăng. | Go `store.Exists` bắt ngay mất file, xóa rác `assets.json`, trả `source_asset_not_found` / `local_asset_not_found`; Backend tự đồng bộ DB hạ về `REMOTE` (Mix) và đánh `LOCAL_ASSET_MISSING` (Publish). Nếu Multi-PC có PC khác còn file thì không hạ `REMOTE`. |
| **TC-W6.10** | **UI Playwright Chromium `1920×1080` + 2-Tenant `FORCE RLS` + Test thật TikTok:** Kiểm tra nút *Dọn tệp tạm & Mix cũ PC* trên `/settings`, nút *Làm mới ảnh* trên `MatchingSearchModal`, test 2-tenant `svs_app` (User A không dọn/refresh được của User B), test thật tải/refresh/bóc ảnh sản phẩm từ kênh công khai `@tramtramthattha`. | 0 lỗi console, 0 lỗi 500, ảnh sản phẩm thật hiển thị rõ (không phải icon giỏ hàng giả), đủ screenshot & log trong `.qa_evidence/wave_6_media_cdn/`. |

---

## 6. Tiêu chuẩn Chốt bàn giao (Definition of Done)

1. **Zero Regression:** Toàn bộ test suite cũ + mới (`go test ./...`, `pytest` PG16 `svs_app`, `tsc --noEmit`, `vitest`, `vite build`, `static_audit.py`) đạt **100% PASS**.
2. **OpenAPI & Binary đồng bộ:** Chạy lại `export_openapi.py` + `npm run gen:api` và build lại `ShopeeVideo.exe`.
3. **Chỉ `cor` merge vào `main` và push lên `git@github-svs-v3:Thai-Cuong/v3.git`** sau khi `verifier-r2` ký `PASS` tại `.qa_evidence/wave_6_media_cdn/attempt_N/06_r2_final_seal.md` và cập nhật `PROGRESS_LEDGER.md` + `STATE.json`.
