> **[LEGACY / SUPERSEDED BY DOC 13–15]** Tài liệu đặc tả gốc V3 Baseline — chỉ giữ để tham chiếu lịch sử. Mọi chuẩn kiến trúc, DB schema, phân quyền Admin và kiểm thử hiện hành lấy bộ **Design Lock v2.2 (`docs/13`–`15`)** làm chuẩn cao nhất.

# 05 — Thiết Kế Hệ Thống Ký Số (Signer Pool) & Quản Lý Device Profile

> **Tài liệu kỹ thuật gốc bắt buộc bám sát 100%:**  
> - [01_qiling_arm64_signer_v2.md](file:///D:/APP/MinShopee/api_docs_hub/signature/01_qiling_arm64_signer_v2.md) — Ký HTTP Request (`x-sap-ri` + 4 Dynamic 8-Hex Headers, vá tràn RAM 56KB)  
> - [06_device_profile_registration_vs_signing_plan.md](file:///D:/APP/MinShopee/api_docs_hub/signature/06_device_profile_registration_vs_signing_plan.md) — Khung nhị phân `enc_dat.bin` (`310 Tags`, `b1_len = 76 B`)  
> - [07_shpssdk_architecture_opcodes_and_evolution_history.md](file:///D:/APP/MinShopee/api_docs_hub/signature/07_shpssdk_architecture_opcodes_and_evolution_history.md) — Kiến trúc `libshpssdk_s22_live.so` (`SDK 6500`)  
> - [08_standalone_multi_model_76b_device_generator.md](file:///D:/APP/MinShopee/api_docs_hub/signature/08_standalone_multi_model_76b_device_generator.md) — Sinh tự động hồ sơ đa dòng máy đạt 100% `b1_len = 76 B` (Tier-1)

---

## 1. Tiêu chuẩn bắt buộc của Hồ sơ Thiết bị & Ký số V3

1. **100% Chuẩn 3-Layer 76B (`SDK 6500`):**
   - Mọi hồ sơ thiết bị (`device_profile`) trước khi sử dụng hoặc cấp phát đều **BẮT BUỘC vượt kiểm tra `b1_len == 76`** (giải mã phần `part[1]` của `device_token`). Tuyệt đối không fallback về bản cũ `84 B` hay `78/79 B`.
   - Hỗ trợ đủ **12 mẫu điện thoại Android phổ biến tại Việt Nam (`HARDWARE_TEMPLATES` trong `device_gen_3layer.py`)** phân bổ theo trọng số thị trường, tất cả đạt 100% `b1_len == 76`:
     - Samsung: `SM-S918B` (S23 Ultra), `SM-S908U1` (S22 Ultra), `SM-S928B` (S24 Ultra), `SM-A546E` (A54), `SM-A556E` (A55)
     - Xiaomi / Redmi: `2210132G` (13 Pro), `23127PN0CG` (14), `2312DRA50G` (Redmi Note 13 Pro)
     - OPPO / Vivo / Google: `PGEM10` (Find X6 Pro), `CPH2525` (Reno), `V2309A` (Vivo), `Pixel 8 Pro`
2. **Quy tắc Gắn cứng `1 SPC_U ↔ 1 Device Profile`, Tab Thiết bị Read-Only & Lưu trữ 1 Thư Mục Duy Nhất:**
   - **CHỈ DÙNG 1 THƯ MỤC DUY NHẤT** `/opt/svs/native/profiles/` (`SVS_PROFILES_DIR`) và **chỉ mount vào container `signer-pool`** (container `api` và `worker` KHÔNG mount thư mục này và **KHÔNG bao giờ `mv`/đổi tên thư mục trên ổ đĩa**).
   - Điều này khớp 100% với hàm bảo mật `_provision_output_dir()` trong `pool_server.py` (chống path traversal) và triệt tiêu hoàn toàn lỗi phân quyền/xung đột volume giữa các container Docker.
   - Trạng thái mỗi hồ sơ đang `READY` hay đã `ASSIGNED` cho `SPC_U` nào được **PostgreSQL quản lý 100%** qua 2 bảng `prewarmed_profiles` và `shopee_uid_registry`.
   - **Bỏ nút tự tạo/đổi profile với User thường:** Trên UI `AccountDetailDrawer`, tab Thiết bị là **chỉ đọc (read-only)**; chỉ `profile_prewarmer` nội bộ (hoặc fallback khi kho cạn lúc thêm UID mới) mới gọi `provision_profile`, tránh cả phá vỡ khóa `1 SPC_U ↔ 1 Profile` lẫn nguy cơ DoS CPU VPS 3 OCPU.
3. **Phạm vi gắn chữ ký (Chống lỗi Nginx `400/431`):**
   - `signer-pool` chỉ được gọi cho các endpoint cần chữ ký (`sv.shopee.vn/*`, `live.shopee.vn/*`, `product_search/01..03`).
   - **CẤM gắn chữ ký Qiling (`af-ac-enc-dat` ~24 KB)** lên `mall.shopee.vn/api/v4/notification/*`, `mall.shopee.vn/api/v4/account/basic/get_account_info`, `affiliate.shopee.vn/api/v3/*`, và `api-quic.mms.shopee.vn/uploadapi/api/v1/vod/*` (chi tiết bảng phân loại 4 nhóm Header xem `06_API_AND_WS_SPEC.md`).

---

## 2. Kiến trúc Process Cô lập & Tối ưu cho VPS Oracle `3 OCPU · 18 GB RAM`

```text
FastAPI Container (`api`: uvicorn --workers 1)  &  ARQ Worker (`worker`)
   │  Async Persistent TCP Pool (Newline-delimited JSON + SIGNER_POOL_SECRET)
   ▼
Signer Pool Container (`signer-pool:9091` — Docker khóa cứng cpus: "2.0", mem_limit: "4g")
   ├── Asyncio TCP Dispatcher (Semaphore MAX_TCP_CONNS = 128, hmac.compare_digest)
   ├── sign_pool (ProcessPoolExecutor: SVS_SIGNER_WORKERS = 2)
   │     ├── Worker #1: Giữ nóng TunedShopeeSignerV2 trong RAM (recycle sau 100 lần ký)
   │     └── Worker #2: Giữ nóng TunedShopeeSignerV2 trong RAM (recycle sau 100 lần ký)
   ├── provision_pool (ProcessPoolExecutor: SVS_PROVISION_WORKERS = 1)
   │     └── Worker #3: Chuyên sinh profile mới 3-Layer 76B (tuần tự, tối đa 1 CPU)
   └── Thư mục dữ liệu (CHỈ mount trong container `signer-pool`):
         ├── /opt/svs/native/arm64_rootfs/  (:ro — libshpssdk.so SDK 6500 + rootfs)
         ├── /opt/svs/native/signer_src/    (:ro — tune_qiling_parameters_v2.py)
         └── /opt/svs/native/profiles/      (:rw — 1 thư mục duy nhất chứa mọi profile 76B)
```

### Bảng thông số cấu hình chuẩn trên Oracle 3 CPU vs Local Windows

| Biến môi trường | Giá trị chuẩn Oracle `3 CPU / 18 GB` | Giá trị Local Test Windows | Lý do kỹ thuật |
| :--- | :-: | :-: | :--- |
| `SVS_SIGNER_WORKERS` | **`2`** | `2` | 2 worker ấm đạt ~5–6 chữ ký/giây (~300–360/phút ≈ 40 video/phút), không tranh CPU với PG/FastAPI |
| `SVS_PROVISION_WORKERS` | **`1`** | `1` | Tạo 1 profile ăn 100% của 1 CPU trong 8–25s → khóa cứng 1 worker để không bao giờ đánh sập CPU |
| `SVS_MAX_SIGNS_PER_WORKER` | **`100`** *(khoảng an toàn `80–100`)* | **`80`** | **Không đặt quá cao (như 250)** vì không gian địa chỉ `mmap` nội bộ bên trong 1 máy ảo Unicorn/Qiling ARM64 bị phân mảnh sau nhiều lần gọi JNI liên tiếp dẫn đến `UC_ERR_MAP`. Ngưỡng `80–100` (kèm cơ chế tự reload khi gặp `UC_ERR_` trong `_sign_in_worker`) là cân bằng tối ưu giữa tốc độ và độ bền |
| `SVS_MAX_PROVISIONS_PER_WORKER` | **`4`** | `4` | Tái tạo process sạch chống rò RAM C/Unicorn |
| `SVS_SIGNER_TIMEOUT_SEC` | `25.0` | `25.0` | Chặn treo worker; tự phát hiện `BrokenProcessPool` và phục hồi tự động |
| `SVS_PROVISION_TIMEOUT_SEC` | `90.0` | `90.0` | Đủ thời gian sinh `enc_dat.bin` + xác minh `b1_len == 76` |
| Docker `cpus` / `cpu_shares` | **`2.0`** / **`512`** | — | Chừa cứng ít nhất **1.0 CPU sạch** ưu tiên cho `api`, `postgres`, `caddy` (`cpu_shares: 1024`) |

---

## 3. Cơ chế Kho Profile Tạo Sẵn (`Pre-warmed Profile Pool`) — 0 Lệnh `mv` Trên Ổ Đĩa

Giải quyết triệt để độ trễ 15–25 giây và đỉnh CPU khi nhiều người dùng thêm tài khoản Shopee cùng lúc:

1. **Tạo sẵn lúc rảnh (ARQ Cron `profile_prewarmer.py` mỗi 5 phút):**
   - Kiểm tra số lượng bản ghi có `status = 'READY'` trong bảng `prewarmed_profiles`.
   - Nếu `< 10` (mục tiêu duy trì `15` hồ sơ phân bổ đều theo trọng số `HARDWARE_TEMPLATES` 12 dòng máy):
     - Đặt tên hồ sơ hợp lệ theo regex `^[A-Za-z0-9._-]{1,64}$` (VD: `pw_s23u_<short_uuid>`).
     - Gọi `signer-pool` bằng lệnh chuẩn **`action: "provision_profile"`** → `signer-pool` sinh file ngay trong `/opt/svs/native/profiles/pw_s23u_<short_uuid>/`, kiểm tra `b1_len == 76`.
     - Worker ghi 1 dòng `status = 'READY'` vào bảng `prewarmed_profiles`, nghỉ 2 giây rồi tạo tiếp hồ sơ tiếp theo nếu vẫn thiếu.
2. **Cấp phát tức thì `< 10 ms` khi khách thêm tài khoản Shopee (`accounts_service.py`) — Chống Race Condition tuyệt đối:**
   - Trong 1 transaction PostgreSQL nguyên tử:
     1. **Khóa tư vấn giao dịch theo đúng `spc_u` (trị tận gốc race condition khi `spc_u` mới chưa có dòng nào):**
        ```sql
        SELECT pg_advisory_xact_lock(hashtextextended('spc_u:' || :spc_u, 0));
        ```
        *(Vì `SELECT ... FOR UPDATE` không khóa được khi dòng chưa tồn tại, `pg_advisory_xact_lock` đảm bảo 2 request đồng thời cho cùng 1 `SPC_U` mới tinh luôn chạy tuần tự, tuyệt đối không rút 2 profile hay gọi tạo thừa 2 profile rác!)*
     2. Kiểm tra `SELECT ... FROM shopee_uid_registry WHERE spc_u = :spc_u FOR UPDATE`.
     3. Nếu đã có `device_profile_name` cũ (chính chủ thêm lại hoặc nhận sau cooldown/Admin `release`) → **tái sử dụng nguyên vẹn tên `device_profile_name` cũ**, KHÔNG tạo mới.
     4. Nếu `spc_u` mới hoàn toàn → lấy nguyên tử 1 hồ sơ sẵn:
        ```sql
        SELECT profile_name, hw_model, android_id
        FROM prewarmed_profiles
        WHERE status = 'READY'
        ORDER BY created_at ASC
        LIMIT 1
        FOR UPDATE SKIP LOCKED;
        ```
        Cập nhật `prewarmed_profiles.status = 'ASSIGNED', assigned_spc_u = :spc_u, assigned_at = NOW()` và `INSERT INTO shopee_uid_registry` giữ nguyên tên `profile_name` đó — **không hề di chuyển hay đổi tên bất kỳ file nào trên ổ đĩa!**
     5. Chỉ khi kho `prewarmed_profiles` bị cạn đột ngột mới gọi nóng `provision_profile` trực tiếp (fallback an toàn).

---

## 4. Giao thức nội bộ TCP :9091 (Khớp 100% Mã Nguồn `v2/signer-pool/pool_server.py`)

Mọi lệnh trên mạng nội bộ Docker (`svs_internal`, không mở cổng ra ngoài) sử dụng **newline-delimited JSON** kèm xác thực `secret` (`hmac.compare_digest`), **tên lệnh và cấu trúc `input` khớp chính xác 100% với `pool_server.py`**:

| Lệnh (`action`) | JSON Request chuẩn (bắt buộc đúng tên khóa) | JSON Response chuẩn |
| :--- | :--- | :--- |
| `health` | `{"action":"health","secret":"..."}` | `{"ok":true,"workers":2,"sign_workers":2,"provision_workers":1,"rootfs_present":true,"signer_src_present":true,"profiles_count":15,"platform":"Linux/aarch64"}` |
| `list_profiles` | `{"action":"list_profiles","secret":"...","limit":200}` | `{"ok":true,"profiles":[{"profile_name":"...","model":"...","sdk":"...","android_id":"...","b1_len":76,"is_3layer_76b":true}]}` |
| `sign_request` | `{"action":"sign_request","secret":"...","input":{"profile_name":"pw_s23u_...","url":"https://sv.shopee.vn/...","body_b64":"..."}}` | `{"ok":true,"headers":{"x-sap-ri":"...","af-ac-enc-dat":"...","...8hex...":"..."},"profile_name":"...","device_id":"...","device_model":"...","sdk":"34","worker_id":123,"elapsed_ms":280.5}` |
| `provision_profile` | `{"action":"provision_profile","secret":"...","input":{"profile_name":"pw_s23u_...","seed_id":"...","hw_key":"auto","spc_f":""}}` | `{"ok":true,"profile_name":"pw_s23u_...","b1_len":76,"is_3layer_76b":true,"search_ready":true,"device_model":"SM-S918B","android_id":"..."}` |

> **Ranh giới trách nhiệm Quota:** `signer-pool` là dịch vụ ký số thuần, **không** giữ logic trừ Quota gói cước của người dùng. Việc kiểm tra & trừ hạn mức `shopee_requests_used` (+ Reserve & Refund) được thực hiện tập trung tại `ShopeeGateway.request()` trong `v3/backend/`; mỗi lần `ShopeeGateway` gọi `sign_request` thành công sẽ đồng thời tăng cột giám sát kỹ thuật `usage_daily.shopee_signs_used` (và đánh dấu `api_usage_ledger.is_signed = true`) để Admin theo dõi tải CPU ký.

---

## 5. Lộ trình tối ưu Signer dài hạn trên chính VPS Oracle ARM64
- **Giai đoạn hiện tại (50–300 user):** `2 sign + 1 provision`, `MAX_SIGNS_PER_WORKER=100`, `redis-cache` 15–30 phút và Pre-warmed Profile Pool là **dư sức tải, cực ổn định, không cần thay đổi hạ tầng**.
- **Giai đoạn mở rộng (> 500–1.000 user):** Nhờ VPS Oracle là phần cứng **ARM64 thật**, sau này có thể thay lõi Qiling emulation bằng thực thi native `libshpssdk.so` (Android ARM64 container / bionic loader) giữ nguyên 100% giao thức TCP `:9091` ở trên — tốc độ ký tăng **20–50×** mà không cần sửa 1 dòng nào ở FastAPI hay Frontend.
