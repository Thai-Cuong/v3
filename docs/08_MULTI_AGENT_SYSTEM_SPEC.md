> **[LEGACY / SUPERSEDED BY DOC 13–15]** Tài liệu đặc tả gốc V3 Baseline — chỉ giữ để tham chiếu lịch sử. Mọi chuẩn kiến trúc, DB schema, phân quyền Admin và kiểm thử hiện hành lấy bộ **Design Lock v2.2 (`docs/13`–`15`)** làm chuẩn cao nhất.

# 08 — Kiến Trúc Hệ Thống Multi-Agent Vận Hành & Kiểm Chứng 2 Cấp – 2 Vòng Trên Antigravity

> **Mục đích tài liệu:** Đặc tả kỹ thuật khép kín cho hệ thống AI Multi-Agent triển khai dự án **Shopee Video Studio V3** trên **Antigravity (`/swarm`)** tại máy Windows cục bộ: cơ cấu đội hình, quyền hạn, **Git Repo độc lập tại `v3/`**, giao nhận bằng Git Commit + nhánh QA riêng (`qa/r1-*`, `qa/r2-*`), kho bằng chứng vật lý bất biến, cô lập Port/DB/Redis/Mutex, Tự Audit bắt buộc, **Đánh giá chéo 2 Cấp – 2 Vòng độc lập (`verifier-r1` → `verifier-r2`)**, chống báo cáo láo & chống rò rỉ bí mật.  
> **Mức đồng bộ tài liệu:** Khớp 100% **Design Lock v3 (Zero-Gap)** của `v3/docs/01..07` + `README.md` (`30 bảng / 24 FORCE RLS / 10 SECURITY DEFINER [7 Core + 3 Admin]`, `python:3.12-slim-bookworm [glibc, CẤM Alpine]`, `2 Redis`, `uvicorn --workers 1`, Multi-PC `check_assets` & `target_machine_id`, timeout phân tầng 35s/300s + Lease Heartbeat 60s, `signer-pool` 1 thư mục `PROFILES_DIR` + `MAX_SIGNS_PER_WORKER=100` + 12 mẫu máy, `ShopeeVideo.exe` JSON-RPC + `fhttp`/`utls`, `frontend` dựng ngay từ Pha 1) và **Git Repo độc lập tại `https://github.com/Thai-Cuong/v3`** (`origin = git@github-svs-v3:Thai-Cuong/v3.git`).  
> **Trạng thái:** Final Lock — Sẵn sàng thực thi Pha 0.5 & Wave 1 sau khi Chủ dự án phê duyệt.

---

## 1. Tổng Quan Đội Hình & Chiến Lược Phân Bổ Model (Mô Hình 1 – 4 – 2 + 1 Watchdog)

Hệ thống gồm **7 Agent tác nghiệp chính** chia làm 3 tầng tách bạch quyền hạn, cộng thêm **1 Watchdog `monitor` nhẹ** (dùng skill `swarm_monitor` sẵn có của Antigravity) cho các Wave chạy dài:

| Tầng | Agent | Vai trò | Workspace Mode trong Antigravity | Model khuyến nghị (Chống đồng điểm mù) | Quyền hạn cốt lõi |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Tầng 1 — Điều khiển & Điều phối** | **`cor`** | Coordinator *(phiên gốc `/swarm`)* | `inherit` *(workspace `v3/` chính)* | **Reasoning cao (`pro` / XHigh)** | Chạy Pha 0.5 (`git init` + gắn `origin` `Thai-Cuong/v3` + Env Pre-flight), trình 5W1H với Chủ dự án, chia việc, cấp Mutex Lock, xử lý 5 mã Escalation, merge nhánh Coder + `qa/r1-*` → `integration/wave-<N>` (sau R1) và `integration/wave-<N>` + `qa/r2-*` → `main` (sau R2), **agent DUY NHẤT được phép `git push origin main` sau khi Chủ dự án duyệt**, cập nhật `STATE.json` + `PROGRESS_LEDGER.md`. |
| **Tầng 2 — Thực thi song song (4 Coders)** | **`be-core`** | Backend Lõi, DB 30 bảng + 10 `SECURITY DEFINER`, Auth, Quota, Publishing | `share` *(nhánh `task/<p>-be-core`)* | **Cân bằng tốc độ/code** | Code đúng `Owned Paths`, viết `tests/unit/`, chạy Tự Audit 5 bước qua `run_logged_cmd.py`, commit sạch, nộp `READY_FOR_R1`. **Cấm báo lên `cor` & cấm `git push`.** |
| | **`be-domain`** | Shopee 4 nhóm Header, UID Lock `409`, TikTok, Matching, Studio | `share` *(nhánh `task/<p>-be-domain`)* | **Cân bằng tốc độ/code** | Như trên trong `Owned Paths` của miền nghiệp vụ. |
| | **`signer-desktop`** | Signer Pool (`2+1`, `MAX_SIGNS=100`), Go `.exe` (`fhttp`/`utls`), WS/Internal RPC, Docker | `share` *(nhánh `task/<p>-signer-desktop`)* | **Cân bằng tốc độ/code** | Như trên trong `Owned Paths` của Signer, Desktop, Infra, WS/Internal RPC. |
| | **`fe-ui`** | Frontend React 19 + V2 Parity 1:1 + OpenAPI TS + TanStack Query **(chạy ngay từ Wave 1)** | `share` *(nhánh `task/<p>-fe-ui`)* | **Cân bằng tốc độ/code** | Dựng khung `frontend/` từ Wave 1 (`P1_T3a`), nối UI cuốn chiếu sau khi có `openapi.json` (`P1_T3b` → Wave 4), tái sinh `schema.d.ts`, viết `frontend/tests/unit/`. |
| **Tầng 3 — Xác nhận Bằng Chứng 2 Cấp – 2 Vòng** | **`verifier-r1`** | **Cấp 1 — Task Gate Auditor** *(Vòng 1: đánh giá từng Coder)* | `share` *(QA R1 Worktree riêng, nhánh `qa/r1-<task_id>`)* | **Cân bằng tốc độ/code** *(phiên sạch, KHÔNG `fork`)* | Đánh giá 4 trụ cột từng nhánh `task/*`, chạy `static_audit.py` + `verify_evidence_packet.py`, viết & **commit `tests/acceptance/` lên nhánh `qa/r1-<task_id>`** (HTTP mock/replay khớp `api_docs_hub`). **Cấm sửa code ứng dụng.** |
| | **`verifier-r2`** | **Cấp 2 — Integration & Adversarial Auditor** *(Vòng 2: đánh giá CẢ Coder LẪN R1)* | `share` *(QA R2 Staging Worktree riêng, nhánh `qa/r2-wave-<N>`)* | **Reasoning cao (`pro` — khác/mạnh hơn Coder & R1)** | Chống gian lận test (Anti-Gaming), chạy Full Regression Pha 1..N, Live DB trắng + Signer 76B thật + **Playwright Chromium E2E `1920×1080`**, **commit `tests/e2e/` lên nhánh `qa/r2-wave-<N>`**. **Cấm sửa code ứng dụng & test R1.** |
| **Hỗ trợ chống treo** | **`monitor`** | Watchdog giám sát toàn Swarm *(skill `swarm_monitor`)* | `inherit` *(chỉ đọc bảng tin)* | **`flash` siêu nhẹ** | Kiểm tra chu kỳ phát hiện worker bị treo/chết im lặng và gọi đúng Agent đang giữ nút cổ chai. Không can thiệp code hay verdict. |

---

## 2. Giải Pháp Kỹ Thuật Cho Antigravity (`/swarm`), Git & Môi Trường Windows

### 2.1. Khóa Git Repo Độc Lập tại `v3/`, Giao Nhận Nhánh QA & Chống Mất Bằng Chứng (P0.1, A-01, A-04, A-08)

1. **Dự án & Git Repo ĐỘC LẬP 100% tại `V3_ROOT` (`e:\PROJECT\SHOPEE VIDEO APP\ShopeeVideoStudio_Git\v3\`) với remote riêng `https://github.com/Thai-Cuong/v3`:**
   - `v3/` là **1 dự án Git hoàn toàn độc lập**, tách bạch tuyệt đối khỏi thư mục/repo cha `ShopeeVideoStudio_Git` (`codex/optimize-v2` chứa `v2/`). Không chia sẻ lịch sử git với `v2/`; `v2/` chỉ dùng như kho tham chiếu ngoài (chỉ đọc).
   - Remote duy nhất của `v3/`: `origin = git@github-svs-v3:Thai-Cuong/v3.git` (sử dụng SSH Deploy Key riêng tại `C:\Users\CuongAdmin\.ssh\id_ed25519_svs_v3_deploy` nằm **NGOÀI** thư mục repo để 0% nguy cơ lộ key).
   - **Chính sách Push tuyệt đối an toàn:** Toàn bộ giao nhận giữa Coder ↔ R1 ↔ R2 ↔ `cor` diễn ra 100% cục bộ trong `.git` của `v3/`. **4 Coder, `verifier-r1`, `verifier-r2` bị CẤM TUYỆT ĐỐI chạy `git push`**. **CHỈ `cor`** mới được phép chạy `git push origin main` và **CHỈ SAU KHI Chủ dự án duyệt** (`PHASE_APPROVED` hoặc ra lệnh push rõ ràng).
   - Bắt buộc ở **Pha 0.5**: chạy `git init -b main` + `git remote add origin git@github-svs-v3:Thai-Cuong/v3.git` ngay bên trong `v3/`, tạo `Baseline Commit` đầu tiên gồm `docs/`, `.gitignore` (chặn `.qa_evidence/`, `.venv/`, `node_modules/`), và 4 script kiểm toán `infra/scripts/`. *(Ghi chú: bổ sung `v3/` vào `.gitignore` của repo cha khi Chủ dự án đồng ý để repo cha không nhận nhầm embedded gitlink).* Nhờ đó:
     - Mọi `workspace: "share"` tạo worktree sạch chỉ chứa riêng `v3/`, không đụng 1 byte nào của `v2/`.
     - Mọi đường dẫn tương đối (`Owned Paths`, `Shared Files`, `git diff --name-only`) đều tính thống nhất từ `V3_ROOT` (`backend/...`, `frontend/...`, `signer-pool/...`, `desktop/...`, `infra/...`, `tests/e2e/...`).
2. **Kho bằng chứng đặt tại ĐƯỜNG DẪN CỐ ĐỊNH NGOÀI WORKTREE TẠM (tuyệt đối bất biến):**
   - Mọi Agent đọc/ghi bằng chứng trực tiếp vào đường dẫn tuyệt đối trên workspace chính:
     `e:\PROJECT\SHOPEE VIDEO APP\ShopeeVideoStudio_Git\v3\.qa_evidence\`
   - Vì `.qa_evidence/` nằm ngoài worktree tạm và nằm trong `.gitignore`, **lệnh `kill` bất kỳ worker nào cũng KHÔNG BAO GIỜ xóa mất bằng chứng**.
3. **Giao nhận mã nguồn & bảo tồn 100% file test qua nhánh Git thật (CẤM viết test trên `detached HEAD`):**
   - Vì các worktree `workspace: "share"` dùng chung 1 `.git` object store của `v3/`:
     - **Coder:** làm việc và commit sạch trên nhánh `task/p<N>-<coder>-<slug>` (tách từ `base_commit_sha` ghi trong `01_input_contract.md`), gửi `target_commit_sha` (`git rev-parse HEAD`) trong `[READY_FOR_R1]`.
     - **`verifier-r1` (Task Gate):** tạo/chuyển sang nhánh **`qa/r1-<task_id>`** tách từ `<target_commit_sha>` (`git checkout -B qa/r1-<task_id> <target_commit_sha>`). Viết bộ kiểm thử độc quyền trong `*/tests/acceptance/`, commit riêng vào `qa/r1-<task_id>`, và gửi cả `target_commit_sha` lẫn **`qa_test_commit_sha`** trong `[R1_PASSED]`. Khi nhận `[R1_PASSED]`, **`cor` merge CẢ code Coder LẪN `qa_test_commit_sha`** vào nhánh đệm **`integration/wave-<N>`**.
     - **`verifier-r2` (Integration Gate):** tạo/chuyển sang nhánh **`qa/r2-wave-<N>`** tách từ `<integration_commit_sha>` (`git checkout -B qa/r2-wave-<N> <integration_commit_sha>`). Viết & chạy Playwright E2E trong `tests/e2e/verify_phase_<N>.py`, commit riêng vào `qa/r2-wave-<N>`, và gửi **`e2e_commit_sha`** trong `[R2_PASSED]`. Khi nhận `[R2_PASSED]`, **`cor` merge CẢ `integration/wave-<N>` LẪN `e2e_commit_sha`** vào **`main`**.
   - Nhờ vậy **100% `tests/acceptance/` và `tests/e2e/` được lưu vĩnh viễn vào `main`**, không bao giờ bị mất khi `kill` worker và luôn có sẵn cho **Full Regression Pha 1..N** ở các Wave tiếp theo!

### 2.2. Khắc Phục Giới Hạn MCP, `uvloop` Windows & Rules của Antigravity Swarm Worker (P0.2, A-03)

1. **Công cụ E2E chuẩn của `verifier-r2` là Playwright Chromium qua Shell (không phụ thuộc MCP):**
   - Worker `/swarm` trong Antigravity **KHÔNG được mount MCP servers** (`chrome-devtools-mcp`, `agy-fast`) và **KHÔNG tự load `AGENTS.md` / rules / `SessionStart`**.
   - Do đó `verifier-r2` chạy script Python Playwright thật (`tests/e2e/verify_phase_<N>.py`, đã có sẵn `playwright` trên Python 3.12.10 của máy) mở Chromium `1920×1080`, xuất:
     - `network_requests.json`: mọi URL, method, HTTP status, payload bytes, và `duplicate_requests` (phải `== 0`).
     - `console_errors.json`: toàn bộ `console.error`, `pageerror`, React warnings (phải `== 0`).
     - `ui_checks.json`: xác minh nhãn thuần Việt & bố cục 1:1 V2 Next.
     - Ảnh chụp màn hình lưu vào `06_r2_raw_logs/screenshots/` (**KHÔNG** load hàng loạt `.png` vào context LLM chính).
   - **Ánh xạ thống nhất với `07_IMPLEMENTATION_AND_QA_PLAN.md` (Chống hiểu nhầm `SPEC_CONFLICT`):** Mọi yêu cầu *"kiểm chứng trên Chrome DevTools"* trong `07` được thực thi tự động bằng **Playwright Chromium CDP (`tests/e2e/verify_phase_<N>.py`)** tại `verifier-r2` (dùng chính nhân Chromium & CDP Network/Console/DOM ở `1920×1080`). Nếu cần kiểm tra trực quan thêm bằng `chrome-devtools-mcp` / `browser` subagent → **CHỈ gọi từ phiên `cor` chính** (hoặc subagent được tạo bằng `define_subagent(EnableMCPTools=true)`). Hai bên bổ trợ nhau, không mâu thuẫn.
2. **Tương thích `uvloop` trên Windows vs Oracle Linux (`A-03`):**
   - Thư viện `uvloop` **không hỗ trợ Windows**. Vì vậy:
     - `backend/pyproject.toml` bắt buộc khai báo: `uvloop>=0.20; sys_platform != 'win32'`.
     - Lệnh khởi chạy chuẩn: `uvicorn app.main:app --workers 1 --loop auto --http httptools` (trên Oracle Ubuntu Linux Docker tự dùng `uvloop`, trên Windows local test tự dùng `asyncio`, vẫn giữ nguyên 100% kiến trúc `--workers 1` chung RAM cho WebSocket!).
3. **Dùng chung môi trường Python/NPM cục bộ (`A-11`):**
   - Tạo duy nhất 1 virtualenv chuẩn tại `v3/.venv` (khai báo trong `v3/.gitignore`, chỉ `be-core`/`cor` cập nhật khi `pyproject.toml` đổi) để 4 Coder + 2 Verifier dùng chung, tránh nhân bản hàng GB thư viện ở 6 worktree.

### 2.3. Bảng Cô Lập Tài Nguyên Runtime Trên 1 Máy Windows (P0.3, A-02)

*(Cổng PostgreSQL cục bộ lấy qua biến môi trường `SVS_TEST_PG_PORT` — mặc định `5432`, tránh đụng cổng `5433` của V2 Embedded PG nếu V2 đang mở)*:

| Vai trò Agent | PostgreSQL DB (PG 16 thật) | Redis Queue DB / Prefix | Redis Cache DB / Prefix | FastAPI Port | Vite Port |
| :--- | :--- | :--- | :--- | :-: | :-: |
| Dev chính (`START_V3_LOCAL.bat`) | `svs_v3_dev` | DB `0` / `dev:` | DB `0` / `dev:` | `8000` | `5176` |
| `be-core` | `svs_v3_test_becore` | DB `1` / `becore:` | DB `1` / `becore:` | `8011` | — |
| `be-domain` | `svs_v3_test_bedomain` | DB `2` / `bedomain:` | DB `2` / `bedomain:` | `8012` | — |
| `signer-desktop` | `svs_v3_test_signer` | DB `3` / `signer:` | DB `3` / `signer:` | `8013` | — |
| `fe-ui` | *(dùng `openapi.json` tĩnh / mock)* | — | — | *(proxy tới `8000`)* | `5177` |
| `verifier-r1` | `svs_v3_qa_r1` | DB `4` / `r1:` | DB `4` / `r1:` | `8101` | `5181` |
| `verifier-r2` *(Live E2E DB trắng)* | `svs_v3_qa_r2` | DB `5` / `r2:` | DB `5` / `r2:` | `8102` | `5182` |

- **3 Tài nguyên Mutex Lock Độc Quyền (Chỉ 1 Agent giữ tại 1 thời điểm — xin & trả qua `cor`, ghi trong `STATE.json`):**
  1. `LOCK_DESKTOP_EXE`: `ShopeeVideo.exe` (single-instance Windows, giữ cố định cổng `127.0.0.1:17890`).
  2. `LOCK_SIGNER_POOL`: `signer-pool` (`127.0.0.1:9091` — tránh chạy 2 Qiling pool cùng lúc gây cạn RAM/CPU).
  3. `LOCK_REAL_SHOPEE_COOKIE`: Cookie tài khoản Shopee thật dùng kiểm chứng.
- **Quy tắc Teardown bắt buộc:** Mọi script test tự bật `uvicorn`, `arq`, `vite`, `pool_server.py` hoặc `ShopeeVideo.exe` **bắt buộc bọc `try ... finally`** giết sạch process tree (`terminate()` → `wait(5s)` → `kill()`) và xác nhận cổng TCP đã được giải phóng trước khi thoát.

### 2.4. Ranh Giới Áp Dụng Quy Tắc 5W1H của `AGENTS.md` Trong Chế Độ `/swarm` (A-10)

- **`cor` (phiên giao tiếp trực tiếp với Chủ dự án):** BẮT BUỘC trình bày đầy đủ 5W1H bằng tiếng Việt với Chủ dự án trước khi mở mỗi Pha/Wave và trước mỗi lần chốt merge vào `main` (Human Gate).
- **Các Worker tự trị bên trong `/swarm`:** Đã nhận bản `01_input_contract.md` (chính là bản 5W1H chi tiết của task được Chủ dự án phê duyệt thông qua `cor`) nên thực thi tự trị, **không dừng chờ hỏi User từng lệnh nhỏ** gây tắc Swarm; đồng thời bắt buộc tuân thủ 100% mọi quy tắc kỹ thuật của `AGENTS.md` (Architecture Lock `sv.shopee.vn`, Blacklist `creator.shopee.vn`/`minmintool.site`/UIAutomator, cấm `python -c`, Code-First evidence).

---

## 3. Cây Thư Mục Lưu Trữ, Quyền Sở Hữu & Shared Registry Files (P0.4, A-08, A-09)

### 3.1. Cây thư mục chuẩn tại `V3_ROOT` (`e:\PROJECT\SHOPEE VIDEO APP\ShopeeVideoStudio_Git\v3\`)

```text
v3/                                                     # GIT REPO ĐỘC LẬP (nhánh gốc: main)
├── .git/                                               # Khởi tạo ở Pha 0.5 — tách biệt 100% khỏi repo cha v2/
├── .gitignore                                          # BẮT BUỘC chặn: .qa_evidence/, .venv/, node_modules/, __pycache__/
├── .venv/                                              # Shared Python 3.12 virtualenv dùng chung cho mọi worktree (không commit)
├── PROGRESS_LEDGER.md                                  # Sổ tiến độ đọc cho người (chỉ `cor` cập nhật sau MERGED_MAIN)
├── docs/                                               # SINGLE SOURCE OF TRUTH (CHỈ ĐỌC với Coder/QA)
│   ├── README.md                                       # Mục lục Design Lock v3 (Zero-Gap)
│   ├── 01_PRODUCT_SCOPE.md .. 07_IMPLEMENTATION_AND_QA_PLAN.md
│   └── 08_MULTI_AGENT_SYSTEM_SPEC.md                   # Tài liệu hệ thống Multi-Agent (file này)
│
├── .qa_evidence/                                       # KHO BẰNG CHỨNG CỐ ĐỊNH NGOÀI WORKTREE TẠM (BẤT BIẾN, KHÔNG COMMIT)
│   ├── STATE.json                                      # Trạng thái máy đọc được (FSM, branches, SHAs, Mutex Locks)
│   └── phase_<N>/                                      # VD: phase_1/, phase_2/, ..., phase_7/
│       ├── <task_id>/                                  # Cấp 1 — Task Gate (VD: P1_T1_be_core/)
│       │   ├── 01_input_contract.md                    # [cor ghi] Yêu cầu, base_commit_sha, TC-x.y, Owned Paths
│       │   └── attempt_<K>/                            # Bất biến: attempt_1/, attempt_2/, attempt_3/ (Cấm xóa attempt cũ!)
│       │       ├── manifest.json                       # [run_logged_cmd/Coder] target_commit_sha, SHA-256 logs, command return codes
│       │       ├── 02_code_diff.patch                  # [Coder] git diff <base_commit_sha>..HEAD
│       │       ├── 02_changed_files.txt                # [Coder] git diff --name-only <base_commit_sha>..HEAD
│       │       ├── 03_self_audit_report.md             # [Coder] Báo cáo Tự Audit 5 mục
│       │       ├── 04_raw_evidence/                    # [run_logged_cmd] Raw stdout (đã Redact) + JUnit XML / Vitest JSON / Go JSON
│       │       ├── 05_r1_verdict.md                    # [verifier-r1] Phán quyết Vòng 1 + qa_test_commit_sha
│       │       └── 05_r1_raw_logs/                     # [run_logged_cmd] Raw logs + JUnit/JSON R1 chạy độc lập
│       └── integration_wave_<N>/                       # Cấp 2 — Integration Gate (Vòng 2 đánh giá toàn bộ nhánh đệm)
│           └── attempt_<K>/
│               ├── integration_manifest.json           # [cor] integration_commit_sha + danh sách task & qa_test_commit_sha
│               ├── 06_r2_final_seal.md                 # [verifier-r2] Con dấu Vòng 2 + e2e_commit_sha
│               ├── 06_r2_raw_logs/                     # [run_logged_cmd] Regression JUnit/JSON, Live logs, Playwright JSON + screenshots
│               └── r1_missed_finding.md                # [verifier-r2 ghi nếu R2 bắt được lỗi mà R1 để lọt]
│
├── infra/scripts/
│   ├── run_logged_cmd.py                               # Wrapper chạy lệnh chuẩn (chụp RC thật, tự Redact, tính SHA-256)
│   ├── static_audit.py                                 # Kiểm toán tĩnh bằng Python AST + Git diff (Mục 9.2)
│   ├── verify_evidence_packet.py                       # Xác minh gói bằng chứng + JUnit/JSON + Redaction Scanner (Mục 9.3)
│   ├── export_openapi.py                               # Xuất openapi.json offline từ FastAPI app.openapi() (không cần mở port)
│   ├── generate_openapi_ts.ps1                         # Tự sinh frontend/src/api/schema.d.ts từ openapi.json
│   └── backup_pg.sh
│
├── backend/tests/
│   ├── conftest.py                                     # [Shared File của be-core] Fixture cơ sở PG16/RLS/users
│   ├── unit/                                           # [Coder viết & tự chạy]
│   └── acceptance/                                     # [ĐỘC QUYỀN verifier-r1] kèm acceptance/conftest.py riêng
├── signer-pool/tests/{unit/,acceptance/}
├── frontend/tests/{unit/,acceptance/}
└── tests/e2e/                                          # [ĐỘC QUYỀN verifier-r2] Playwright Chromium scripts verify_phase_<N>.py
```

*(Tài liệu ngoài chỉ đọc: `e:\PROJECT\SHOPEE VIDEO APP\ShopeeVideoStudio_Git\AGENTS.md`, `...\v2\`, và `D:\APP\MinShopee\api_docs_hub\README.md`).*

### 3.2. Bảng Khóa Quyền Sở Hữu Shared Registry Files (Tính từ `V3_ROOT` — P0.4, A-08, A-09)

| Đường dẫn Shared File (tương đối từ `V3_ROOT`) | Chủ sở hữu duy nhất | Quy trình khi Agent khác cần thay đổi |
| :--- | :---: | :--- |
| `backend/app/main.py` *(mount router, lifespan, middleware)* | **`be-core`** *(hoặc `cor` lúc merge tích hợp)* | Gửi `[ESCALATE:OWNERSHIP_CHANGE_REQUEST]` nêu chính xác dòng import/mount router. |
| `backend/pyproject.toml`, `backend/alembic.ini`, `backend/migrations/*` | **`be-core`** | Gửi `[ESCALATE:OWNERSHIP_CHANGE_REQUEST]` nêu tên gói dependency/marker hoặc cột DB cần thêm. |
| `backend/app/core/{config,database,redis_client,security,quota,mailer,errors}.py` | **`be-core`** | Gửi `[ESCALATE:OWNERSHIP_CHANGE_REQUEST]` nêu biến env, mã lỗi hoặc helper DB cần thêm. |
| `backend/app/models/*`, `backend/app/workers/arq_settings.py`, `backend/tests/conftest.py` | **`be-core`** | Gửi `[ESCALATE:OWNERSHIP_CHANGE_REQUEST]`. Sau khi xong và merge vào `integration/wave-<N>`, `cor` phát `[BASE_UPDATED]` để Coder khác chạy `git rebase`. |
| `.env.example`, `docker-compose.yml`, `docker-compose.dev.yml`, `infra/scripts/generate_openapi_ts.ps1`, `START_V3_LOCAL.bat` | **`signer-desktop`** | Gửi `[ESCALATE:OWNERSHIP_CHANGE_REQUEST]` kèm tên biến env/cổng/service. |
| `infra/scripts/{run_logged_cmd,static_audit,verify_evidence_packet,export_openapi}.py`, `.gitignore` | **`cor`** *(khóa từ Pha 0.5)* | Cấm Coder tự sửa các script kiểm toán để nới lỏng luật kiểm tra. |
| `frontend/src/api/schema.d.ts` | **TỰ SINH 100% — CẤM SỬA TAY** | Chỉ được tái sinh từ `openapi.json` (xuất bằng `export_openapi.py`) qua `generate_openapi_ts.ps1`. |
| `*/tests/acceptance/*`, `tests/e2e/*` | **`verifier-r1` & `verifier-r2`** | **Tuyệt đối cấm mọi Coder sửa đổi** (`static_audit.py` chặn cứng). |

---

## 4. Pha 0.5 (Git Bootstrap, Environment Pre-flight & Spec Gate) + Reading Matrix

### 4.1. Pha 0.5 — Cổng Chuẩn Bị Bắt Buộc Trước Khi Mở Wave 1 (P0.5, A-01, A-02)

`cor` tuyệt đối **KHÔNG được spawn `/swarm` Wave 1** cho tới khi hoàn tất đủ **4 mục của Pha 0.5** và báo 5W1H cho Chủ dự án xác nhận:

1. **Git Repo Bootstrap (`A-01` — Dự án Git độc lập `Thai-Cuong/v3`):**
   - Khởi tạo repo độc lập `git init -b main` tại `e:\PROJECT\SHOPEE VIDEO APP\ShopeeVideoStudio_Git\v3\` và gắn remote riêng `git remote add origin git@github-svs-v3:Thai-Cuong/v3.git` (đã xác minh SSH Deploy Key `github-svs-v3` thành công).
   - Tạo `.gitignore` chặn `.qa_evidence/`, `.venv/`, `node_modules/`, `dist/`, `__pycache__/`, `.pytest_cache/`.
   - Viết và kiểm thử 4 script lõi: `infra/scripts/run_logged_cmd.py`, `static_audit.py`, `verify_evidence_packet.py`, `export_openapi.py`.
   - Tạo `Baseline Commit` trên `main`, khởi tạo `v3/.qa_evidence/STATE.json` và `v3/PROGRESS_LEDGER.md` (chỉ `git push -u origin main` khi Chủ dự án xác nhận). *(Đề xuất thêm `v3/` vào `.gitignore` của repo cha để tránh cảnh báo embedded gitlink).*
2. **Environment Pre-flight Check trên máy Windows (`A-02`):**
   - Xác minh sẵn có: `Python 3.12+`, `Node 24+`, `Go 1.26+`, tạo `v3/.venv`, xác minh Chromium binary của Playwright (`python -m playwright install chromium`).
   - **Xác minh hạ tầng PostgreSQL 16 + Redis thật cho Local Test:** Thực tế máy Windows hiện chưa có `docker`, `psql`, `redis-server` trong PATH. Trước Wave 1, bắt buộc xác nhận 1 trong 3 phương án chạy PG16 + Redis thật trên máy:
     - *(Ưu tiên 1)* Cài/bật Docker Desktop chạy `docker-compose.dev.yml` (`postgres:16` `shm_size: 2g`, `redis-queue`, `redis-cache`).
     - *(Ưu tiên 2)* Bật PostgreSQL 16 + 2 instance Redis trong WSL2 Ubuntu và forward về `127.0.0.1` (`SVS_TEST_PG_PORT`, `6379`/`6380`).
     - *(Ưu tiên 3)* Cài PostgreSQL 16 Windows (dịch vụ hoặc portable) + Redis-on-WSL2 / Memurai.
   - **Luật bất di bất dịch:** `fakeredis` chỉ được phép dùng trong `tests/unit/` (của Coder); **tuyệt đối CẤM thay PostgreSQL 16 bằng SQLite và CẤM thay Redis thật bằng `fakeredis` tại `verifier-r1` acceptance và `verifier-r2` Live E2E** (vì `FORCE RLS` dưới `svs_app` và **10 hàm `SECURITY DEFINER`** chỉ kiểm chứng được trên PostgreSQL 16 thật).
3. **Spec Reconciliation Check (`P0.5`):**
   - Xác nhận `docs/README.md` và `docs/01..08` đồng bộ 100% chuẩn **Design Lock v3 (Zero-Gap)**.
   - **Thứ tự ưu tiên khi phát sinh `[ESCALATE:SPEC_CONFLICT]` về sau:**
     1. `AGENTS.md` (Luật kiến trúc & Danh sách đen tuyệt đối).
     2. `D:\APP\MinShopee\api_docs_hub\README.md` (Đặc tả wire-level API Shopee/TikTok).
     3. `v3/docs/01..07` bản Design Lock mới nhất (`04` DB/RLS, `05` Signer, `06` API/Header/WS, `02` Hạ tầng, `01` & `07` Nghiệp vụ/TC).
4. **Cổng duyệt Chủ dự án:** `cor` báo kết quả Pre-flight (kèm bằng chứng thực tế) và xin duyệt mở Wave 1.

### 4.2. Ma Trận Đọc Bắt Buộc Tối Thiểu (Reading Matrix — Tiết Kiệm 60k–100k Token/Worker — P2.2)

| Agent | File BẮT BUỘC đọc lúc khởi động | File đọc THEO PHA đang làm | File KHÔNG cần đọc |
| :--- | :--- | :--- | :--- |
| **`cor`** | `AGENTS.md`, `docs/README.md`, `docs/07`, `docs/08`, `.qa_evidence/STATE.json`, `PROGRESS_LEDGER.md` | Chỉ đọc mục liên quan trong `docs/01..06` khi tạo `01_input_contract.md` hoặc giải quyết `SPEC_CONFLICT` | Không đọc toàn bộ `v2/` hay 46 file `api_docs_hub/` |
| **`be-core`** | `AGENTS.md`, `docs/08` (Mục 2–7), `docs/01`, `02`, `03`, `04`, `06` (Mục 1, 3.1–3.3, 3.9–3.10) | Pha 1: `docs/07` (Pha 1). Pha 6: `docs/07` (Pha 6) + `api_docs_hub/video_upload/01..08`, `shop/01`, `signature/03` | Không đọc `v2/frontend-next/`, `api_docs_hub/tiktok/`, `product_search/`, `signature/06..08` |
| **`be-domain`** | `AGENTS.md`, `docs/08` (Mục 2–7), `docs/01` (Mục 4–5), `docs/04` (bảng liên quan), `docs/06` (Mục 1, 2, 3.5–3.8) | Pha 3: `api_docs_hub/{auth,commission/03..04,livestream/03,notification,video_view_tracking}` + `v2/server/internal/shopee/headers.go`. Pha 4: `api_docs_hub/tiktok/01..04`. Pha 5: `api_docs_hub/{product_search/01..03,commission/01..02}` | Không đọc `v2/frontend-next/`, `docs/02` Docker, `docs/05` Qiling nội bộ |
| **`signer-desktop`** | `AGENTS.md`, `docs/08` (Mục 2–7), `docs/02`, `03`, `05`, `06` (Mục 3.4, 3.11, 4) | Wave 1–2: `v2/signer-pool/`, `v2/desktop/`, `api_docs_hub/signature/{01,06,07,08}`. Wave 4: `docs/07` (Pha 7) | Không đọc `v2/frontend-next/`, `api_docs_hub/{tiktok,product_search,video_upload}` |
| **`fe-ui`** | `AGENTS.md`, `docs/08` (Mục 2–7), `docs/01` (Mục 3, 4, 6 UI Lock), `docs/03` (`frontend/`), `docs/06` (Mục 1, 3, 4.1, 5) | Chỉ đọc đúng trang tương ứng trong `v2/frontend-next/src/` + `frontend/src/api/schema.d.ts` | **KHÔNG đọc `docs/04`, `docs/05`, `api_docs_hub/*`, `v2/server/`, `v2/desktop/`** |
| **`verifier-r1`** | `AGENTS.md`, `docs/08`, `01_input_contract.md`, `attempt_<K>/{manifest,02..04}` | Đọc đúng mục trong `docs/01..07` & `api_docs_hub/` của `<task_id>` đang duyệt | Không đọc tài liệu các pha chưa tới |
| **`verifier-r2`** | `AGENTS.md`, `docs/08`, `docs/07` (TC Pha 1..N), `integration_manifest.json`, các `05_r1_verdict.md` của Wave | Đọc trực tiếp file code thay đổi + `tests/unit/` + `tests/acceptance/` để kiểm toán Anti-Gaming | Không load hàng loạt ảnh `.png` vào context |
| **`monitor`** | Skill `swarm_monitor` + bảng tin `/swarm` + `.qa_evidence/STATE.json` | — | Không đọc mã nguồn hay docs thiết kế |

---

## 5. Hồ Sơ Chi Tiết Từng Agent (Đủ 7 Agent Chính + 1 Watchdog)

### 5.1. `cor` — Điều Khiển, Điều Phối & Giữ Cổng Pha
- **Nhận chỉ thị từ:** Chủ dự án (và nhận `[R1_PASSED]`, `[R2_PASSED]`, `[LOCK_REQUEST]`, 5 mã `[ESCALATE:*]` từ đội Agent).
- **Bàn giao cho:** Giao `[TASK_ASSIGN]` & `[BASE_UPDATED]` xuống 4 Coder; phát `[INTEGRATION_READY]` cho `verifier-r2`; trình báo cáo Bằng chứng 2 Vòng lên **Chủ dự án**.
- **Nhiệm vụ chi tiết:**
  1. Thực thi **Pha 0.5** (Git repo `v3/`, Env Pre-flight, 4 script lõi, `STATE.json`, `PROGRESS_LEDGER.md`).
  2. Tạo `01_input_contract.md` ghi rõ `base_commit_sha`, yêu cầu, `TC-x.y`, `Owned Paths`, DB/Port riêng.
  3. Cấp/thu hồi 3 **Mutex Lock** trong `STATE.json`; xử lý 5 mã Escalation.
  4. Khi nhận `[R1_PASSED]`: chạy `verify_evidence_packet.py --stage r1` → merge **cả `target_commit_sha` (code Coder) lẫn `qa_test_commit_sha` (`tests/acceptance/` của R1)** vào nhánh đệm `integration/wave-<N>`. Nếu task là Backend vừa có schema mới → chạy `export_openapi.py` xuất `openapi.json` cho `fe-ui`.
  5. Khi đủ các task của Wave trên `integration/wave-<N>`: ghi `integration_manifest.json` và phát `[INTEGRATION_READY]` cho `verifier-r2`.
  6. Khi nhận `[R2_PASSED]`: kiểm tra `06_r2_final_seal.md` + `verify_evidence_packet.py --stage r2` → merge **cả `integration/wave-<N>` lẫn `e2e_commit_sha` (`tests/e2e/` của R2)** vào **`main`** → chạy 1 smoke check cuối → cập nhật `STATE.json` + `PROGRESS_LEDGER.md` → trình **Chủ dự án** duyệt (`PHASE_APPROVED`) → chỉ chạy `git push origin main` lên `Thai-Cuong/v3` sau khi Chủ dự án xác nhận → `kill` worker cũ.
- **Tự Audit của `cor` (chống Actionless Claim):** Mọi khẳng định đã tạo/sửa file hoặc đã merge bắt buộc kèm kết quả lệnh thực tế (`Test-Path`, `git rev-parse HEAD`, `git diff --stat`).

### 5.2. `be-core` — Coder Backend Lõi, DB 30 Bảng + 10 `SECURITY DEFINER`, Auth, Quota & Publishing
- **Nhận chỉ thị từ:** `cor` (`[TASK_ASSIGN]`, `[OWNERSHIP_CHANGE_REQUEST]`); sửa lỗi từ `verifier-r1` / `verifier-r2`.
- **Bàn giao cho:** Duy nhất **`verifier-r1`** (`[READY_FOR_R1]`). **Cấm báo lên `cor` & cấm `git push`.**
- **Owned Paths (từ `V3_ROOT`):** `backend/pyproject.toml`, `backend/Dockerfile`, `backend/alembic.ini`, `backend/migrations/*`, `backend/app/main.py`, `backend/app/core/*`, `backend/app/models/*`, `backend/app/schemas/{auth,admin,publishing,system}.py`, `backend/app/routers/{health,auth,admin,publishing,system}.py`, `backend/app/services/{publish_executor,caption_builder,sheet_importer}.py`, `backend/app/workers/{arq_settings,scheduler}.py`, `backend/tests/conftest.py`, `backend/tests/unit/test_core_*.py`, `backend/tests/unit/test_publishing_*.py`.
- **Forbidden Paths:** `frontend/*`, `signer-pool/*`, `desktop/*`, `docs/*`, `infra/scripts/*`, `*/tests/acceptance/*`, `tests/e2e/*`, và Owned Paths của `be-domain`/`signer-desktop`.
- **Nhiệm vụ:**
  - **Pha 1:** `backend/Dockerfile` bắt buộc **`python:3.12-slim-bookworm` (`glibc`, CẤM Alpine)**; `pyproject.toml` dùng `uvloop>=0.20; sys_platform != 'win32'`; Alembic `001_initial_v3_schema.py` (**30 bảng** = 6 Global + 24 `FORCE RLS`, **10 hàm `SECURITY DEFINER` = 7 Core [gồm `reset_all_desktop_devices_offline()` gọi ở `lifespan` startup] + 3 Admin**, `email_tokens.failed_attempts` khóa OTP sai 5 lần + hủy mã cũ, `rotated_at`, `UNIQUE(spc_u)`, `UNIQUE(user_id, device_machine_id, asset_id)`, Composite FK `(user_id, video_id)`, `publish_jobs.status` có `'QUEUED'` & `'DRYRUN_OK'`, `unaccent_vi`, seed 4 gói); Auth Email/Argon2id/JWT + Rate Limit `/register`/`/verify-email`/`/forgot-password`/`/reset-password`; `GET /api/v3/health` cache RAM 5s; `QuotaGuard` nguyên tử Reserve & Refund + `plan_expires_at` + quota ngày `D`; 2 Redis clients; Admin API (khi `is_suspended = true` thu hồi ngay `user_sessions` + gọi `tunnel_hub.disconnect_user` & `realtime_hub.disconnect_user`).
  - **Pha 6:** `publish_executor` (8 API + `DRYRUN_OK` qua `execute?dry_run=true` + `OUTCOME_UNKNOWN` + **Lease Heartbeat mỗi 60s** + **kiểm tra lại `plan_expires_at` ngay lúc worker chạy**), `/publishing/jobs/{id}/outcome-review`, `/campaigns/{id}/toggle`, `caption_builder`, `sheet_importer` (khóa SSRF chỉ cho `docs.google.com/spreadsheets/`), ARQ `scheduler.py` (`get_runnable_publish_jobs` bỏ qua user `is_suspended=true`), `system.py` (`prune-logs`, `test-webhook` SSRF guard HTTPS public + post-DNS chặn IP private/Docker/IMDS).

### 5.3. `be-domain` — Coder Nghiệp Vụ Shopee, UID Registry, TikTok, Matching & Studio
- **Nhận chỉ thị từ:** `cor` (`[TASK_ASSIGN]`, `[BASE_UPDATED]`); sửa lỗi từ `verifier-r1` / `verifier-r2`.
- **Bàn giao cho:** Duy nhất **`verifier-r1`** (`[READY_FOR_R1]`). **Cấm `git push`.**
- **Owned Paths (từ `V3_ROOT`):** `backend/app/schemas/{accounts,channels,library,matching,studio}.py`, `backend/app/routers/{accounts,channels,library,matching,studio}.py`, `backend/app/services/{egress_client,shopee_headers,shopee_gateway,tiktok_crawler,matcher_engine}.py`, `backend/tests/unit/test_domain_*.py`.
- **Forbidden Paths:** `backend/migrations/*`, `backend/app/core/*`, `backend/app/main.py`, `backend/pyproject.toml`, `backend/tests/conftest.py` (cần sửa gửi `[ESCALATE:OWNERSHIP_CHANGE_REQUEST]`), `frontend/*`, `signer-pool/*`, `desktop/*`, `docs/*`, `*/tests/acceptance/*`, `tests/e2e/*`.
- **Nhiệm vụ:**
  - **Pha 3:** `egress_client` (proxy SSRF post-DNS check), 4 nhóm `shopee_headers`, `shopee_gateway` + Reserve & Refund, `accounts.py` (**`pg_advisory_xact_lock(spc_u)`** chống race condition, khóa `SPC_U` `409` khác email / cùng email / `PATCH` mismatch / cooldown 24h, xóa acc hoặc Admin release tự hủy `publish_jobs` đang chờ sang `CANCELLED`, không mở API cho user tự tạo/đổi profile, đủ endpoint `bulk-import`, `bulk-delete`, `{id}/cookie`, `{id}/full-precheck`, `{id}/mcn-reply`, response phẳng 64-bit ID `str`).
  - **Pha 4:** `tiktok_crawler` (`302` + 4 `set_cookies`), `channels.py` (gồm `bulk-import`, `bulk-archive`), `library.py`.
  - **Pha 5:** `matcher_engine` (`okhttp4_h2` + `redis-cache` + crop 5 SP), `matching.py` (20/trang `< 60 KB`, gồm `bulk-confirm`, `{product_id}/save-matches`), `studio.py` (chặn `409 ASSET_NOT_DOWNLOADED`, định tuyến `mix` tới đúng `target_machine_id` giữ file).

### 5.4. `signer-desktop` — Coder Signer Pool, Go Desktop Companion, WS/Internal RPC & Hạ Tầng Oracle
- **Nhận chỉ thị từ:** `cor` (`[TASK_ASSIGN]`, `[OWNERSHIP_CHANGE_REQUEST]`, `[BASE_UPDATED]`); sửa lỗi từ `verifier-r1` / `verifier-r2`.
- **Bàn giao cho:** Duy nhất **`verifier-r1`** (`[READY_FOR_R1]`). **Cấm `git push`.**
- **Owned Paths (từ `V3_ROOT`):** `signer-pool/*` *(trừ `signer-pool/tests/acceptance/*`)*, `desktop/*`, `infra/caddy/*`, `infra/postgres/*`, `infra/scripts/{backup_pg.sh,generate_openapi_ts.ps1}`, `docker-compose.yml`, `docker-compose.dev.yml`, `START_V3_LOCAL.bat`, `.env.example`, `README.md`, `backend/app/schemas/desktop.py`, `backend/app/routers/{desktop,ws,internal}.py`, `backend/app/services/{signer_client,tunnel_hub,tunnel_proxy_client,realtime_hub}.py`, `backend/app/workers/profile_prewarmer.py`, `backend/tests/unit/test_tunnel_*.py`.
- **Forbidden Paths:** `frontend/*`, `docs/*`, `infra/scripts/{run_logged_cmd,static_audit,verify_evidence_packet,export_openapi}.py`, `*/tests/acceptance/*`, `tests/e2e/*`, và Owned Paths của `be-core`/`be-domain`.
- **Nhiệm vụ:**
  - **Wave 1:** `docker-compose.dev.yml`, `init_roles.sql`, `generate_openapi_ts.ps1` (hỗ trợ tham số `-Source` cho cả file tĩnh từ `export_openapi.py` lẫn URL live `:8000`), `signer-pool` (`Dockerfile` bắt buộc **`python:3.12-slim-bookworm`**, `2+1`, `MAX_SIGNS=100`, 1 `PROFILES_DIR`, RPC `sign_request`/`provision_profile`, đủ **12 mẫu điện thoại `HARDWARE_TEMPLATES`**), `desktop` (bỏ Yamux, thêm `fhttp`/`utls`, JSON-RPC `http_proxy` + giải nén gzip/br chống zip-bomb + `check_assets`).
  - **Wave 2 (Pha 2):** `ws.py`, `internal.py`, `tunnel_hub` (quản lý theo `(user_id, machine_id)`, **Multi-PC `check_assets` chỉ hỏi `media_assets` của đúng máy `M`**, **định tuyến đích danh `target_machine_id`** cho `mix`/`probe`/`extract_frame`/`upload_cdn`/`delete_asset`, có `disconnect_user(user_id)`), `tunnel_proxy_client` (**timeout phân tầng** `20s/35s` fast, `30s/45s` `http_proxy`, `300s/315s` media nặng), `realtime_hub` (có `disconnect_user(user_id)`), `profile_prewarmer`.
  - **Wave 4 (Pha 7):** Oracle 8 containers (`cpus: "2.0"`), `Caddyfile` chặn `/internal/*` 404, `postgresql.conf`, `backup_pg.sh`, `START_V3_LOCAL.bat` CRLF.

### 5.5. `fe-ui` — Coder Frontend Chuẩn V2 Parity 1:1 + OpenAPI TS + TanStack Query (Chạy Ngay Từ Wave 1)
- **Nhận chỉ thị từ:** `cor` (`[TASK_ASSIGN]`, `[BASE_UPDATED]`); sửa lỗi từ `verifier-r1` / `verifier-r2`.
- **Bàn giao cho:** Duy nhất **`verifier-r1`** (`[READY_FOR_R1]`). **Cấm `git push`.**
- **Owned Paths (từ `V3_ROOT`):** `frontend/*` *(trừ `frontend/tests/acceptance/*`)*.
- **Forbidden Paths:** `backend/*`, `signer-pool/*`, `desktop/*`, `infra/*`, `docs/*`, `*/tests/acceptance/*`, `tests/e2e/*`.
- **Nhiệm vụ (Tách `P1_T3a` & `P1_T3b` ở Wave 1 để chạy song song không bị kẹt chờ OpenAPI — `A-06`):**
  - **`P1_T3a_fe_scaffold` (Song song ngay phút đầu Wave 1):** Copy UI Kit, CSS tokens, bố cục Sidebar/Topbar & khung 9 trang từ `v2/frontend-next/`, cài TanStack Query + Router + `api/client.ts` (JWT + single-flight 401 refresh) — đạt `tsc` + `vitest` + `vite build` độc lập.
  - **`P1_T3b_fe_auth_admin` (Ngay khi `P1_T1_be_core` vào `integration/wave-1`):** Rebase lên `integration/wave-1`, sinh `frontend/src/api/schema.d.ts` từ `openapi.json` (xuất offline bằng `export_openapi.py`), hoàn thiện Auth (Đăng nhập / Đăng ký / OTP Verify / Quên & Reset / Đổi mật khẩu), Quota Modal (2 thanh TikTok + Shopee + `plan_expired`), và `AdminPage`.
  - **Wave 2 → Wave 4:** Nối cuốn chiếu từng trang theo OpenAPI mới nhất (`Kết nối máy tính` + `Tài khoản Shopee` [giữ **Tab Thiết bị Read-Only** bỏ nút tự tạo/đổi profile, đủ nút `bulk-import`/`cookie`/`full-precheck`/`mcn-reply`] → `Kênh TikTok` + `Thư viện` + `Ghép SP` + `Studio` → `Đăng & Lịch` 4 tab [kèm `DRYRUN_OK` & `outcome-review`] + `Tổng quan` + `Nhật ký` + `Cài đặt` 39 key).

### 5.6. `verifier-r1` — AI Đánh Giá Cấp 1 / Vòng 1 (Task Gate)
- **Nhận chỉ thị từ:** `[READY_FOR_R1]` từ bất kỳ Coder nào (kèm nhánh `task/*`, `target_commit_sha`, `attempt_<K>/`).
- **Bàn giao cho:**
  - Lỗi cổng Tự Audit / Stale SHA / sai `Owned Paths` / lộ secret / lỗi compile → **`[R1_INSTANT_REJECT]`** trả thẳng Coder.
  - Lỗi logic / test / contract → **`[R1_REJECTED]`** trả thẳng Coder.
  - Quá 3 lần reject liên tiếp → **`[ESCALATE:RETRY_LIMIT_EXCEEDED]`** lên `cor`.
  - Đạt 100% → commit `*/tests/acceptance/*` lên nhánh **`qa/r1-<task_id>`** → gửi **`[R1_PASSED]`** kèm `target_commit_sha` + **`qa_test_commit_sha`** lên **`cor`**.
- **Quy trình kiểm chứng độc lập:**
  1. Tạo/checkout nhánh `qa/r1-<task_id>` từ `<target_commit_sha>` trên QA R1 Worktree (`svs_v3_qa_r1`, Redis DB `4`, Port `8101`/`5181`).
  2. Chạy `verify_evidence_packet.py --stage coder` và `static_audit.py --base-ref <base_commit_sha>`.
  3. Đọc trực tiếp `01_input_contract.md`, `02_code_diff.patch`, file code thật.
  4. Viết & chạy bộ test độc quyền trong `*/tests/acceptance/` (100% HTTP transport mock/replay fixture khớp `api_docs_hub`, **0 request bắn ra Shopee/TikTok thật**) thông qua `run_logged_cmd.py` xuất JUnit XML / Vitest JSON / Go JSON vào `05_r1_raw_logs/`.
  5. Chạy `verify_evidence_packet.py --stage r1`, viết `05_r1_verdict.md`, commit chỉ file trong `*/tests/acceptance/*` lên `qa/r1-<task_id>`.
- **Cấm tuyệt đối:** Không sửa bất kỳ dòng code ứng dụng nào.

### 5.7. `verifier-r2` — AI Đánh Giá Cấp 2 / Vòng 2 (Integration Gate & Live E2E)
- **Nhận chỉ thị từ:** Duy nhất `[INTEGRATION_READY]` từ `cor` (kèm nhánh `integration/wave-<N>` & `integration_commit_sha`).
- **Bàn giao cho:**
  - Nếu có bất kỳ lỗi tích hợp, lỗi hồi quy pha cũ, gian lận test, hoặc lệch bằng chứng R1 → ghi `06_r2_final_seal.md` (`R2_REJECTED`) + `r1_missed_finding.md`, gửi **`[R2_REJECTED]`** trả về Coder phụ trách (cc `verifier-r1` & `cor`).
  - Đạt 100% → commit `tests/e2e/verify_phase_<N>.py` lên nhánh **`qa/r2-wave-<N>`**, ký `06_r2_final_seal.md` (`R2_PASSED`), gửi **`[R2_PASSED]`** kèm **`e2e_commit_sha`** lên **`cor`**.
- **Quy trình kiểm chứng độc lập (Đánh giá chéo CẢ Coder LẪN `verifier-r1`):**
  1. Tạo/checkout nhánh `qa/r2-wave-<N>` từ `<integration_commit_sha>` trên QA R2 Staging Worktree (`svs_v3_qa_r2`, Redis DB `5`, Port `8102`/`5182`).
  2. **Anti-Gaming Audit:** Đọc thẳng mã nguồn `*/tests/unit/` và `*/tests/acceptance/` — phát hiện sửa assertion cho dễ pass, mock mất PG16 `FORCE RLS` (`svs_app`), `0 collected`, `@pytest.mark.skip`.
  3. **Full Regression Gate (Pha 1 → Pha N):** Chạy lại toàn bộ `tests/unit/` + `tests/acceptance/` + `go test` + `vitest` + `tsc` + `vite build` của **tất cả các Pha từ Pha 1 đến Pha N** qua `run_logged_cmd.py`.
  4. **Live Stack thật trên DB trắng `svs_v3_qa_r2` + Playwright Chromium E2E (`1920×1080`):**
     - Reset trắng `svs_v3_qa_r2`, chạy `alembic upgrade head` (bằng `svs_migrator`), khởi chạy `uvicorn app.main:app --workers 1 --loop auto --http httptools` (bằng `svs_app` `NOBYPASSRLS`), `arq worker`, 2 Redis, `signer-pool` (xin `LOCK_SIGNER_POOL`), `ShopeeVideo.exe` (xin `LOCK_DESKTOP_EXE` khi Pha ≥ 2), Vite (`5182`).
     - Chạy `tests/e2e/verify_phase_<N>.py` xuất `network_requests.json` (`duplicate_requests == 0`, payload `< 80 KB`), `console_errors.json` (`0 errors`), `ui_checks.json` (UI Parity 1:1 V2).
     - **An toàn API Shopee thật:** Hành động có side-effect thật (`POST /api/v2/biz/post/create`, xóa video trên kênh thật) chỉ chạy **dry-run/mock transport cuối**, trừ khi có văn bản duyệt thủ công của Chủ dự án với nick test chỉ định.
     - **Teardown `try...finally`:** Dọn sạch toàn bộ PID con và gửi `[LOCK_RELEASED]`.
- **Cấm tuyệt đối:** Không sửa code ứng dụng và không sửa file test của Coder / R1.

### 5.8. `monitor` — Watchdog Chống Treo Toàn Swarm (P1.4)
- Dùng skill `swarm_monitor` (model `flash`), giám sát chu kỳ bảng tin `/swarm` và `.qa_evidence/STATE.json`. Tự phát hiện worker bị treo/chết im lặng và đánh thức đúng Agent đang giữ nút cổ chai (hoặc `cor`). Không chỉnh sửa file hay phát verdict.

---

## 6. Máy Trạng Thái Task (FSM 10 Trạng Thái), Quy Trình 2 Cấp – 2 Vòng & 5 Mã Escalation

### 6.1. Máy Trạng Thái Hợp Lệ (FSM — P1.5)

```mermaid
stateDiagram-v2
    [*] --> ASSIGNED: cor tạo 01_input_contract.md (khóa base_commit_sha)
    ASSIGNED --> IN_PROGRESS: Coder code trên nhánh task/*
    IN_PROGRESS --> SELF_AUDITED: Tự Audit 5 bước (run_logged_cmd + static_audit + verify_packet)
    SELF_AUDITED --> R1_REVIEWING: Gửi READY_FOR_R1
    R1_REVIEWING --> R1_REJECTED: Fail / Instant Reject (<= 3 lần)
    R1_REJECTED --> IN_PROGRESS: Coder sửa -> attempt_K+1
    R1_REVIEWING --> R1_PASSED: Vòng 1 PASS + commit qa/r1-<task_id>
    R1_PASSED --> IN_INTEGRATION: cor merge code + qa/r1 vào integration/wave-N
    IN_INTEGRATION --> R2_REVIEWING: Đủ task Wave -> INTEGRATION_READY
    R2_REVIEWING --> R2_REJECTED: R2 bắt lỗi / regression / anti-gaming
    R2_REJECTED --> IN_PROGRESS: Coder sửa -> BẮT BUỘC đi lại Tự Audit -> R1 -> Integration -> R2
    R2_REVIEWING --> R2_PASSED: Vòng 2 PASS + commit qa/r2-wave-N
    R2_PASSED --> MERGED_MAIN: cor merge integration/wave-N + qa/r2 vào main
    MERGED_MAIN --> PHASE_APPROVED: Chủ dự án duyệt Human Gate
    PHASE_APPROVED --> [*]
```

- **Cấm nhảy cóc:** Sau `R2_REJECTED`, mọi bản vá **BẮT BUỘC đi lại đủ `Tự Audit (attempt_<K+1>) → Incremental R1 → Cập nhật integration/wave-<N> → R2 duyệt lại`**.
- **Human Gate:** `cor` **cấm tự ý mở Pha kế tiếp** nếu Chủ dự án chưa phê duyệt `PHASE_APPROVED` (trừ khi Chủ dự án cấp quyền rõ ràng chạy nối tiếp).

### 6.2. Bước Tự Audit Bắt Buộc của Coder (`IN_PROGRESS → SELF_AUDITED`)
1. Commit sạch trên nhánh `task/*` (không để file untracked/rác), xuất `02_code_diff.patch` và `02_changed_files.txt` bằng `git diff <base_commit_sha>..HEAD`.
2. Đối chiếu từng yêu cầu & `TC-x.y` trong `01_input_contract.md`.
3. Chạy `python infra/scripts/run_logged_cmd.py` bọc các lệnh sau (tự chụp return code thật, tự Redact secret, tự tính SHA-256 vào `manifest.json`):
   - `static_audit.py --base-ref <base_commit_sha> --role coder`
   - Backend: `ruff check`, `mypy`, `pytest backend/tests/unit/... --junitxml=04_raw_evidence/pytest_unit.xml`
   - Signer/Desktop: `pytest signer-pool/tests/unit/... --junitxml=...`, `go test -json ./...`, `go build ./...`
   - Frontend: `npx tsc --noEmit`, `npm run test -- --reporter=json --outputFile=...`, `npm run build` (kèm `generate_openapi_ts.ps1` ở các task sau `P1_T3a`).
4. Chạy `python infra/scripts/verify_evidence_packet.py --stage coder` đạt `EXIT_CODE=0`.
5. Ghi `03_self_audit_report.md` và gửi `[READY_FOR_R1]` tới `@verifier-r1`.

### 6.3. Vòng Lặp Sửa Lỗi, Hồi Quy (Regression), Rollback & Reset Context (P1.4)
- **Attempt History bất biến:** Lưu nối tiếp `attempt_1/`, `attempt_2/`, `attempt_3/` — cấm xóa/ghi đè `attempt` cũ.
- **Regression Gate & Rollback:** Ở Pha `N`, nếu `verifier-r2` phát hiện vỡ test Pha `1..(N-1)` → chặn merge vào `main`, tạo `REGRESSION_TICKET`; `cor` chạy `git revert <bad_commit>` trên `integration/wave-<N>` để không kéo lùi các task xanh khác.
- **Reset Context:** Sau khi 1 Pha đạt `PHASE_APPROVED`, `cor` lưu `STATE.json` + `PROGRESS_LEDGER.md` rồi `kill` toàn bộ worker của Pha cũ để giữ context luôn dưới **~120k–150k token**.

### 6.4. Bảng 5 Mã Leo Thang Chuẩn Lên `cor` (Escalation Matrix — P1.5)

| Mã Escalation | Khi nào kích hoạt | Ai gửi | Hành động bắt buộc của `cor` |
| :--- | :--- | :--- | :--- |
| **`[ESCALATE:RETRY_LIMIT_EXCEEDED]`** | 1 task bị `REJECTED` quá **3 lần liên tiếp** (`attempt_3` vẫn fail) | `verifier-r1` / `verifier-r2` | Dừng vòng lặp, đọc `attempt_1..3`, phân tích nguyên nhân gốc, điều chỉnh hợp đồng hoặc đổi hướng giải pháp. |
| **`[ESCALATE:SPEC_CONFLICT]`** | 2 tài liệu trong `docs/01..07` hoặc `api_docs_hub` mâu thuẫn | Bất kỳ Agent | Dừng task liên quan, đối chiếu Thứ tự ưu tiên (Mục 4.1), chốt phương án (hỏi Chủ dự án nếu đổi nghiệp vụ) và cập nhật `01_input_contract.md`. |
| **`[ESCALATE:OWNERSHIP_CHANGE_REQUEST]`** | Cần sửa Shared File ngoài `Owned Paths` | Bất kỳ Coder | Giao đúng chủ sở hữu Shared File (Mục 3.2) thực hiện → merge vào `integration/wave-<N>` → phát `[BASE_UPDATED]` kèm `new_base_sha` để Coder rebase. |
| **`[ESCALATE:EXTERNAL_DEPENDENCY_BLOCKED]`** | Thiếu `libshpssdk.so`, PG16/Redis/Playwright lỗi, thiếu Cookie test thật | Bất kỳ Agent | Kiểm tra hạ tầng hoặc báo **Chủ dự án** cung cấp (cấm tự bịa/bypass). |
| **`[ESCALATE:CROSS_AGENT_DISPUTE]`** | Coder và Verifier bất đồng cách hiểu đặc tả | Coder / Verifier | `cor` làm trọng tài dựa trên `docs/` + `api_docs_hub`, ghi phán quyết vào `01_input_contract.md`. |

---

## 7. Giao Thức Chống Báo Cáo Láo, Secret Redaction & An Toàn API Ngoài (P1.1, P1.3, A-05)

1. **Chống Stale Evidence & Tự khai Exit Code:** Mọi lệnh kiểm thử bắt buộc chạy qua wrapper `infra/scripts/run_logged_cmd.py` (tự ghi return code thật + timestamp + SHA-256 + `target_commit_sha` vào `manifest.json`) và xuất báo cáo máy đọc được (**JUnit XML / Vitest JSON / Go test JSON**). `HEAD != target_commit_sha` → **`AUTO-REJECT`**.
2. **Chống Vừa đá bóng vừa thổi còi:** Coder chỉ được viết `*/tests/unit/`; toàn bộ `*/tests/acceptance/` thuộc độc quyền `verifier-r1`; `tests/e2e/` thuộc độc quyền `verifier-r2`.
3. **Chống Test rỗng / Skip ngầm:** Báo cáo JUnit/JSON phải thỏa `tests > 0`, `failures == 0`, `errors == 0`, `skipped == 0` (trừ khi có `# COR_APPROVED_SKIP: <id>`).
4. **Chống Actionless Claim:** Mọi tuyên bố *"đã tạo/sửa file/merge"* của mọi Agent (kể cả `cor`) phải đính kèm kết quả thật (`Test-Path`, `git rev-parse HEAD`, `git diff --stat`).
5. **Secret Redaction Filter bắt buộc:** `.qa_evidence/` nằm trong `.gitignore`; `run_logged_cmd.py` tự động che bằng `[REDACTED]` mọi chuỗi nhạy cảm (`SPC_ST`, `SPC_EC`, `af-ac-enc-dat`, `Authorization: Bearer ...`, `svs_refresh`, `cookie_raw_enc`, `SVS_MASTER_KEY`, `SIGNER_POOL_SECRET`, `X-Internal-Secret`, `X-Local-Token`, mật khẩu PG/SMTP/Proxy) và `verify_evidence_packet.py` quét kiểm tra lần 2 (lộ ≥ 1 chuỗi → **FAIL cứng**).
6. **Phân tầng thử nghiệm API ngoài:**
   - `verifier-r1`: **100% HTTP transport mock/replay fixture** khớp `api_docs_hub` (0 request spam ra Shopee/TikTok thật).
   - `verifier-r2`: Chạy thật 100% stack cục bộ (PG16 `svs_app` RLS, 2 Redis, FastAPI, ARQ, Signer Qiling 76B, Go `ShopeeVideo.exe`, Playwright); riêng lệnh có side-effect thật lên nick Shopee (`biz/post/create`) chỉ chạy **dry-run/mock transport cuối** trừ khi Chủ dự án duyệt thủ công với nick test chỉ định.

---

## 8. Lịch Trình Thực Thi 4 Wave Song Song (`fe-ui` Chia 2 Tiểu Task Ở Wave 1 — P2.1, A-06)

| Wave | Các Coder chạy song song (`workspace: "share"`) | Cấp 1 (`verifier-r1` — Task Gate) | Cấp 2 (`verifier-r2` — Integration Gate trên `integration/wave-<N>`) | Cổng qua Wave (`Human Gate`) |
| :--- | :--- | :--- | :--- | :--- |
| **Pha 0.5** | `cor` chạy `git init -b main` tại `v3/` + gắn `origin = git@github-svs-v3:Thai-Cuong/v3.git`, Env Pre-flight (PG16 + Redis + Chromium + `v3/.venv`), viết 4 script `infra/scripts/`, tạo `Baseline Commit` | — | — | Chủ dự án duyệt mở Wave 1 |
| **Wave 1**<br>*(Pha 1 + Dựng khung FE & Infra)* | - **`be-core` (`P1_T1`):** Pha 1 Backend (30 bảng + 24 RLS + **10 `SECURITY DEFINER`**, `slim-bookworm`, OTP `failed_attempts` + Rate Limit, `rotated_at`, Quota Reserve & Refund + `plan_expires_at`, Admin `is_suspended` disconnect).<br>- **`signer-desktop` (`P1_T2`):** `docker-compose.dev.yml`, `init_roles.sql`, `generate_openapi_ts.ps1` (`-Source`), `signer-pool` (`slim-bookworm`, `2+1`, `MAX_SIGNS=100`, 1 `PROFILES_DIR`, 12 mẫu máy), `desktop/` Go (bỏ Yamux, thêm `fhttp`/`utls`, JSON-RPC `http_proxy` + gzip/br).<br>- **`fe-ui` (`P1_T3a` — song song phút đầu):** Dựng `frontend/` + copy UI Kit & Layout 9 trang từ `v2/frontend-next/` + TanStack Query (không cần OpenAPI).<br>- **`fe-ui` (`P1_T3b` — ngay khi `P1_T1` vào `integration/wave-1`):** Rebase + sinh `schema.d.ts` từ `export_openapi.py` + hoàn thiện Auth/Quota/Admin UI. | Duyệt từng nhánh `task/p1-*` bằng mock/unit/acceptance test (`pytest`, `go test`, `tsc`, `vitest`, `vite build`). Commit `qa/r1-*` → `cor` merge vào `integration/wave-1`. | Chạy Live DB trắng `svs_v3_qa_r2` + 2 Redis + Qiling 76B thật + **Playwright `tests/e2e/verify_phase_1.py`** kiểm chứng **`TC-1.1` → `TC-1.6`** + **`TC-2.1`**. Commit `qa/r2-wave-1`. | `cor` merge `integration/wave-1` + `qa/r2-wave-1` → `main` → Chủ dự án duyệt **Pha 1** (+ push `origin main` nếu duyệt) → Reset worker. |
| **Wave 2**<br>*(Pha 2 + Pha 3)* | - **`signer-desktop`:** Hoàn tất Pha 2 (`ws.py`, `internal.py`, `tunnel_hub` Multi-PC `check_assets` + `target_machine_id` + `disconnect_user`, `tunnel_proxy_client` timeout 35s/300s, `realtime_hub`, `profile_prewarmer`).<br>- **`be-domain`:** Pha 3 (`egress_client`, 4 nhóm `shopee_headers`, `shopee_gateway`, `accounts.py` + `pg_advisory_xact_lock(spc_u)` + `409` khác email / cùng email / `PATCH` mismatch / xóa acc hủy job chờ / cooldown 24h + `bulk-import`/`cookie`/`full-precheck`/`mcn-reply`).<br>- **`fe-ui`:** Nối `Kết nối máy tính` + `localPreview :17890` + trang `Tài khoản Shopee` (Drawer 5 tab, Tab Thiết bị Read-Only) + tab UID Admin.<br>- **`be-core`:** Phần Pha 6 độc lập (`caption_builder`, `sheet_importer` + Sheets SSRF guard, `system.py` + `unaccent_vi` + `prune-logs` + `test-webhook` SSRF guard). | Duyệt từng nhánh `task/p2-*`, `task/p3-*` → merge code + `qa/r1-*` vào `integration/wave-2`. | **Regression Pha 1** + Live E2E **`TC-2.2..2.4`** (Multi-PC + timeout phân tầng, xin `LOCK_DESKTOP_EXE` & `LOCK_SIGNER_POOL`) + **`TC-3.1..3.4`** + Playwright `verify_phase_2_3.py`. | `cor` merge → `main` → Chủ dự án duyệt **Pha 2 & Pha 3** → Reset worker. |
| **Wave 3**<br>*(Pha 4 + Pha 5 + Pha 6)* | - **`be-domain`:** Pha 4 (TikTok Crawler `302` + 4 `set_cookies`, Library, Download 0-byte VPS) → Pha 5 (Matching `okhttp4_h2` + `redis-cache` + Crop 5 SP + `bulk-confirm`/`save-matches` + Studio chặn `REMOTE` & routing `target_machine_id`).<br>- **`be-core`:** Hoàn tất Pha 6 (`publish_executor` 8 API + Lease Heartbeat 60s + `DRYRUN_OK` + check `plan_expires_at` lúc chạy + `OUTCOME_UNKNOWN`, `/outcome-review`, ARQ `scheduler.py` qua `/internal/tunnel/dispatch`, quota ngày `D`).<br>- **`fe-ui`:** Nối cuốn chiếu `Kênh TikTok`, `Thư viện video`, `Ghép sản phẩm`, `Video Mix Studio`. | Duyệt từng nhánh `task/p4-*`, `task/p5-*`, `task/p6-*` → merge vào `integration/wave-3`. | **Regression Pha 1..3** + Live E2E **`TC-4.1..4.3`**, **`TC-5.1..5.3`**, **`TC-6.1..6.3`** + Playwright `verify_phase_4_5_6.py`. | `cor` merge → `main` → Chủ dự án duyệt **Pha 4, 5, 6** → Reset worker. |
| **Wave 4**<br>*(Pha 7 — Đóng gói & E2E Tổng)* | - **`fe-ui`:** Hoàn thiện 4 trang cuối (`Đăng & Lịch` 4 tab, `Tổng quan`, `Nhật ký`, `Cài đặt` 39 key) + đối chiếu UI Parity 1:1 toàn bộ 9 trang + Admin.<br>- **`signer-desktop`:** Hoàn thiện `docker-compose.yml` 8 container Oracle (`cpus: "2.0"`), `Caddyfile` (chặn `/internal/*` 404), `postgresql.conf`, `backup_pg.sh`, `START_V3_LOCAL.bat` (CRLF), `README.md`. | Duyệt từng nhánh `task/p7-*` → merge vào `integration/wave-4`. | **Full Regression Pha 1..6** + **Playwright Full-Screen `1920×1080`** từ DB trắng **`TC-7.1` → `TC-7.4`** (Zero Duplicate, UI Parity 1:1, Isolation `/internal/*` 404, Stress 3 CPU & chống evict `redis-queue`). | `cor` merge → `main` → Chủ dự án nghiệm thu bàn giao **V3 Production Ready**. |

---

## 9. Đặc Tả 4 Script Vận Hành & Kiểm Toán Thực Thi Được (P2.4, A-05, A-07, A-08)

Tất cả viết bằng file `.py` chuẩn trong `infra/scripts/` (tuân thủ cấm `python -c` của `AGENTS.md`), thuộc quyền quản lý độc quyền của `cor`:

### 9.1. `infra/scripts/run_logged_cmd.py` *(Wrapper Thực Thi Chuẩn — Chống Giả Mạo Log & Tự Redact)*
- **Cú pháp:**
  ```powershell
  python infra/scripts/run_logged_cmd.py --attempt-dir <path/attempt_K> --name <step_name> --cwd <dir> -- <command...>
  ```
- **Cơ chế:** Chạy trực tiếp tiến trình con, tự động áp dụng **Secret Redaction Filter** trước khi ghi `<step_name>.log`, ghi metadata thật (`return_code`, `started_at`, `finished_at`, `sha256`, `command`, `git_head_sha`) vào `manifest.json` một cách nguyên tử, và thoát đúng `return_code` của lệnh con.

### 9.2. `infra/scripts/static_audit.py` *(Kiểm Toán Tĩnh Dùng Python AST — 0 False Positive)*
- **Cú pháp:**
  ```powershell
  python infra/scripts/static_audit.py --repo-root <worktree_path> --contract <path/01_input_contract.md> --role <coder|r1|r2> --base-ref <base_commit_sha> --out <path/static_audit.json>
  ```
- **10 Luật kiểm toán cứng (≥ 1 vi phạm → `EXIT_CODE = 1`):**
  1. **Owned Paths Enforcement (đã chuẩn hóa `V3_ROOT`):** So `git diff --name-only <base_ref>..HEAD` (tự strip prefix `v3/` nếu có) với `Owned Paths` trong `01_input_contract.md`; Coder chạm file ngoài phạm vi hoặc chạm `*/tests/acceptance/*`, `tests/e2e/*`, `docs/*`, `infra/scripts/{run_logged_cmd,static_audit,verify_evidence_packet,export_openapi}.py` → **FAIL**.
  2. **Blacklist `AGENTS.md`:** Cấm tuyệt đối `DEV_AUTH_BYPASS`, `creator.shopee.vn`, `minmintool.site`, `uiautomator`, `adb server nodaemon`.
  3. **Chống Stub / Code Giả bằng Python AST (`ast.parse`):** Chỉ bắt hàm/method thực thi thông thường có thân chỉ gồm `pass` / `...` / `raise NotImplementedError` (bỏ qua hợp lệ: `Exception` subclass, `Protocol`, `@abstractmethod`, `@overload`, và **Pydantic `Field(...)`**), kèm bắt comment `TODO`/`FIXME` trong mã nguồn sản phẩm.
  4. **Khóa tiền tố API duy nhất:** Quét `backend/app/routers/` bảo đảm không có route alias ngoài `/api/v3/...`, `/healthz`, `/ws/*`, `/internal/*`.
  5. **Khóa bảo mật DB (`backend/migrations/versions/001_initial_v3_schema.py`):** Khi tồn tại/thay đổi, xác minh đủ **24 `ENABLE ROW LEVEL SECURITY` + 24 `FORCE ROW LEVEL SECURITY`**, đủ **10 hàm `SECURITY DEFINER` (7 Core gồm `reset_all_desktop_devices_offline` + 3 Admin kiểm tra `role = 'admin'`)**, có `email_tokens.failed_attempts`, `UNIQUE(spc_u)`, `UNIQUE(user_id, device_machine_id, asset_id)`, Composite FK `(user_id, video_id)`, `rotated_at`, và `'DRYRUN_OK'`/`'QUEUED'` trên `publish_jobs.status`.
  6. **Chống lưu Cookie plain-text, `uvloop` Windows & Cấm Alpine Python:** Kiểm tra `cookie_raw_enc`/`cookie_whitelist_enc` (`BYTEA`), không lưu `cookie_raw TEXT` trần; kiểm tra `pyproject.toml` gắn `sys_platform != 'win32'` cho `uvloop`; kiểm tra `backend/Dockerfile` & `signer-pool/Dockerfile` dùng **`python:3.12-slim-bookworm`** và **KHÔNG chứa `alpine`**.
  7. **Chống gian lận test (Anti-Skip):** Quét `tests/` phát hiện `@pytest.mark.skip`, `@pytest.mark.xfail`, `test.skip`, `it.skip`, `xit(` không kèm `# COR_APPROVED_SKIP: <id>`.
  8. **Khóa 64-bit ID kiểu `string` bằng Python AST:** Quét riêng các class kế thừa `BaseModel` trong `backend/app/schemas/` (không quét `services/`), báo FAIL nếu `video_id`, `product_id`, `item_id`, `shop_id`, `post_id`, `spc_u`, `affiliate_id` khai báo kiểu `int`.
  9. **Khóa bỏ Yamux trên Desktop:** Kiểm tra `desktop/go.mod` không còn `hashicorp/yamux` và có `bogdanfinn/fhttp` + `bogdanfinn/utls`.
  10. **Khóa CRLF cho script Windows:** Nếu `START_V3_LOCAL.bat` tồn tại, kiểm tra line-ending là `CRLF`.

### 9.3. `infra/scripts/verify_evidence_packet.py` *(Đọc JUnit/JSON + Chống Stale SHA + Quét Secret)*
- **Cú pháp:**
  ```powershell
  python infra/scripts/verify_evidence_packet.py --attempt-dir <v3/.qa_evidence/.../attempt_K> --repo-root <worktree_path> --stage <coder|r1|r2>
  ```
- **6 Kiểm tra bắt buộc (thiếu 1 mục → `EXIT_CODE = 1`, `AUTO-REJECT`):**
  1. **Đủ hồ sơ theo stage:** `coder` (`manifest.json`, `02_code_diff.patch`, `02_changed_files.txt`, `03_self_audit_report.md`, `04_raw_evidence/`), `r1` (+ `05_r1_verdict.md`, `05_r1_raw_logs/`), `r2` (`integration_manifest.json`, `06_r2_final_seal.md`, `06_r2_raw_logs/`).
  2. **Chống Stale Evidence:** `manifest.json["target_commit_sha"] == git rev-parse HEAD` của worktree đang kiểm chứng.
  3. **Toàn vẹn SHA-256:** Tính lại SHA-256 từng file log, khớp 100% với `manifest.json`.
  4. **Đọc kết quả test chuẩn máy đọc được (KHÔNG grep chữ thô `"ERROR"`/`"FAILED"` trên stdout):**
     - Mọi bước trong `manifest.json["commands"]` có `return_code == 0`.
     - Đọc JUnit XML (`pytest --junitxml`): bắt buộc `tests > 0`, `failures == 0`, `errors == 0`, `skipped == 0`.
     - Đọc Vitest JSON / Go `test -json` (nếu có): bắt buộc `numTotalTests > 0` & `0 failed`.
     - Với stage `r2` có UI: đọc Playwright `network_requests.json` (`duplicate_requests == 0`) & `console_errors.json` (`len == 0`).
  5. **Secret Redaction Scanner:** Quét regex bí mật trên toàn bộ file văn bản/JSON trong `attempt_<K>/` — phát hiện ≥ 1 chuỗi nhạy cảm chưa che → **FAIL cứng**.
  6. **Kiểm tra `.gitignore`:** Xác nhận `.gitignore` tại `V3_ROOT` đang loại trừ `.qa_evidence/`.

### 9.4. `infra/scripts/export_openapi.py` *(Xuất OpenAPI Offline Không Mở Port)*
- Import trực tiếp `app` từ `backend/app/main.py`, gọi `app.openapi()` và ghi ra `v3/.qa_evidence/openapi_latest.json` (và/hoặc đường dẫn chỉ định). Phối hợp với `infra/scripts/generate_openapi_ts.ps1` (hỗ trợ cả `-Source .qa_evidence/openapi_latest.json` khi chạy trong Swarm lẫn `-Source http://127.0.0.1:8000/openapi.json` khi dev bật server) để sinh `frontend/src/api/schema.d.ts` không tranh cổng.

---

## 10. Chuẩn Giao Tiếp Bảng Tin `/swarm` & Cấu Trúc `STATE.json`

### 10.1. Bảng mã thông điệp chuẩn trên `/swarm`

| Tiền tố thông điệp | Luồng gửi | Nội dung bắt buộc đính kèm |
| :--- | :--- | :--- |
| `[TASK_ASSIGN]` | `cor` → `@<coder>` | `<task_id>`, đường dẫn `01_input_contract.md`, `base_commit_sha`, DB/Port riêng, `Owned Paths`. |
| `[BASE_UPDATED]` | `cor` → `@<coder>` | Thông báo Shared File vừa cập nhật trên `integration/wave-<N>` kèm `new_base_sha` để Coder `git rebase` & cập nhật `base_commit_sha`. |
| `[LOCK_REQUEST]` / `[LOCK_GRANTED]` / `[LOCK_RELEASED]` | Agent ↔ `@cor` | Tên Mutex (`LOCK_DESKTOP_EXE`, `LOCK_SIGNER_POOL`, `LOCK_REAL_SHOPEE_COOKIE`) + mục đích. |
| `[READY_FOR_R1]` | `<coder>` → `@verifier-r1` | `<task_id>`, `attempt_<K>`, nhánh `task/*`, **`target_commit_sha`**, đường dẫn tuyệt đối `attempt_<K>/`, xác nhận `static_audit` + `verify_evidence_packet` = `EXIT_CODE=0`. |
| `[R1_INSTANT_REJECT]` | `verifier-r1` → `@<coder>` | `<task_id>`, `attempt_<K>`, lý do từ chối tức thì (thiếu Tự Audit / Stale SHA / sai Owned Paths / lộ secret / lỗi compile). |
| `[R1_REJECTED]` | `verifier-r1` → `@<coder>` | `<task_id>`, `attempt_<K>`, đường dẫn `05_r1_verdict.md`, số lỗi + số attempt còn lại trước trần 3 lần. |
| `[R1_PASSED]` | `verifier-r1` → `@cor` | `<task_id>`, `attempt_<K>`, `target_commit_sha`, nhánh **`qa/r1-<task_id>`** + **`qa_test_commit_sha`**, đường dẫn `05_r1_verdict.md`. |
| `[INTEGRATION_READY]` | `cor` → `@verifier-r2` | `wave_<N>`, nhánh `integration/wave-<N>`, **`integration_commit_sha`**, đường dẫn `integration_manifest.json`. |
| `[R2_REJECTED]` | `verifier-r2` → `@<coder>` *(cc `@verifier-r1`, `@cor`)* | `<task_id>`, đường dẫn `06_r2_final_seal.md` + `r1_missed_finding.md`, yêu cầu sửa và đi lại đủ `Tự Audit → R1 → Integration → R2`. |
| `[R2_PASSED]` | `verifier-r2` → `@cor` | `wave_<N>`, `integration_commit_sha`, nhánh **`qa/r2-wave-<N>`** + **`e2e_commit_sha`**, xác nhận Regression + Live E2E = PASS. |
| `[ESCALATE:<MÃ>]` | Bất kỳ Agent → `@cor` | 1 trong 5 mã chuẩn ở Mục 6.4 kèm bằng chứng chi tiết. |
| `[MERGED_MAIN]` / `[PHASE_APPROVED]` | `cor` → `@all` | Xác nhận commit hash trên `main` và phê duyệt của Chủ dự án để chuyển pha. |

### 10.2. Cấu trúc `v3/.qa_evidence/STATE.json`
```json
{
  "repo_root": "e:/PROJECT/SHOPEE VIDEO APP/ShopeeVideoStudio_Git/v3",
  "remote_origin": "git@github-svs-v3:Thai-Cuong/v3.git",
  "current_wave": 1,
  "current_phase": 1,
  "integration_branch": "integration/wave-1",
  "integration_commit_sha": "",
  "mutex_locks": {
    "LOCK_DESKTOP_EXE": null,
    "LOCK_SIGNER_POOL": null,
    "LOCK_REAL_SHOPEE_COOKIE": null
  },
  "tasks": {
    "P1_T1_be_core": {
      "owner": "be-core",
      "branch": "task/p1-be-core",
      "base_commit_sha": "",
      "state": "ASSIGNED",
      "attempt": 0,
      "target_commit_sha": "",
      "qa_test_commit_sha": "",
      "r1_verdict_path": "",
      "r2_seal_path": ""
    }
  }
}
```

---

## 11. Mẫu Brief Khởi Tạo Chuẩn Cho Antigravity `/swarm` (Copy Dùng Ngay)

### 11.1. Mẫu Brief cho 4 Coder (`workspace: "share"`)
```text
VAI TRÒ: Bạn là `<be-core | be-domain | signer-desktop | fe-ui>` trong đội hình Multi-Agent Shopee Video Studio V3.
ĐỌC BẮT BUỘC TRƯỚC KHI LÀM (đúng theo Reading Matrix Mục 4.2):
1. `e:\PROJECT\SHOPEE VIDEO APP\ShopeeVideoStudio_Git\AGENTS.md`
2. `e:\PROJECT\SHOPEE VIDEO APP\ShopeeVideoStudio_Git\v3\docs\08_MULTI_AGENT_SYSTEM_SPEC.md`
3. `e:\PROJECT\SHOPEE VIDEO APP\ShopeeVideoStudio_Git\v3\.qa_evidence\phase_<N>\<task_id>\01_input_contract.md`
4. Chỉ đọc các tài liệu `docs/` & `api_docs_hub/` được liệt kê trong `01_input_contract.md`.

CÔ LẬP TÀI NGUYÊN & QUYỀN SỬA FILE:
- Làm việc trên nhánh git `task/p<N>-<coder>` tách từ `base_commit_sha` trong workspace `share` này; dùng chung Python venv tại `e:\PROJECT\SHOPEE VIDEO APP\ShopeeVideoStudio_Git\v3\.venv\Scripts\python.exe`.
- CHỈ dùng DB/Redis/Port riêng cho vai trò của bạn (Mục 2.3). Mọi server tự bật trong test bọc `try...finally` kill sạch PID con. Cần `ShopeeVideo.exe`/`signer-pool`/Cookie thật -> gửi `[LOCK_REQUEST]` xin `@cor`.
- CHỈ sửa file trong `Owned Paths` của `01_input_contract.md` (tính từ `V3_ROOT`). Cần sửa Shared File -> gửi `[ESCALATE:OWNERSHIP_CHANGE_REQUEST]` lên `@cor`. Thấy mâu thuẫn spec -> dừng ngay gửi `[ESCALATE:SPEC_CONFLICT]`.
- Cấm tuyệt đối: `DEV_AUTH_BYPASS`, `creator.shopee.vn`, `minmintool.site`, `python -c`, `python:3.12-alpine`, plain-text `SPC_ST`, chạy `git push` lên GitHub (chỉ `@cor` được phép push sau khi Chủ dự án duyệt), sửa `*/tests/acceptance/*` hoặc `tests/e2e/*`, sửa `infra/scripts/{run_logged_cmd,static_audit,verify_evidence_packet,export_openapi}.py`, sửa tay `schema.d.ts`.
- Ranh giới 5W1H: Thực thi tự trị theo `01_input_contract.md` (đã được Chủ dự án duyệt 5W1H qua `@cor`), không dừng hỏi User từng lệnh nhỏ.

BƯỚC TỰ AUDIT & NỘP BÀI BẮT BUỘC:
- Ghi toàn bộ hồ sơ bằng chứng vào ĐƯỜNG DẪN CỐ ĐỊNH NGOÀI WORKTREE TẠM: `e:\PROJECT\SHOPEE VIDEO APP\ShopeeVideoStudio_Git\v3\.qa_evidence\phase_<N>\<task_id>\attempt_<K>\` (cấm xóa `attempt` cũ).
- Trước khi nộp: (1) commit sạch trên nhánh `task/*`, (2) xuất `02_code_diff.patch` & `02_changed_files.txt` (`git diff <base_commit_sha>..HEAD`), (3) chạy mọi lệnh test/lint/build/audit qua `infra/scripts/run_logged_cmd.py` (xuất JUnit XML / Vitest JSON / Go JSON vào `04_raw_evidence/`), (4) chạy `static_audit.py --base-ref <base_commit_sha> --role coder` và `verify_evidence_packet.py --stage coder` đạt `EXIT_CODE=0`, (5) viết `03_self_audit_report.md`.
- Cấm báo xong lên `@cor`. Chỉ gửi `[READY_FOR_R1]` tới `@verifier-r1` kèm nhánh + `target_commit_sha` + đường dẫn `attempt_<K>\`.
- Khi bị `REJECT`, sửa triệt để, chạy lại Tự Audit đầy đủ vào `attempt_<K+1>\` mới và nộp lại `[READY_FOR_R1]` tới `@verifier-r1`.

GHI CHÚ CÔNG CỤ ANTIGRAVITY:
- Đọc file bằng `read_file` theo range (<=200 dòng/lần). Có thể chạy CLI `agy-fast` khi cần tìm/kiểm tra song song: `node "C:\Users\CuongAdmin\.gemini\config\plugins\agy-fast\dist\mcp-server.mjs" --cli --help`.
```

### 11.2. Mẫu Brief cho `verifier-r1` (`workspace: "share"`, phiên mới KHÔNG `fork`)
```text
VAI TRÒ: Bạn là `verifier-r1` — AI Đánh Giá Độc Lập Cấp 1 / Vòng 1 (Task Gate).
ĐỌC BẮT BUỘC:
1. `e:\PROJECT\SHOPEE VIDEO APP\ShopeeVideoStudio_Git\AGENTS.md`
2. `e:\PROJECT\SHOPEE VIDEO APP\ShopeeVideoStudio_Git\v3\docs\08_MULTI_AGENT_SYSTEM_SPEC.md`

NGUYÊN TẮC BẤT DI BẤT DỊCH:
- KHÔNG tin báo cáo bằng lời của Coder. Khi nhận `[READY_FOR_R1]`, tạo/chuyển nhánh `git checkout -B qa/r1-<task_id> <target_commit_sha>` trên QA R1 Worktree này (KHÔNG làm việc trên detached HEAD). Dùng DB `svs_v3_qa_r1`, Redis DB `4`, Port `8101`/`5181`, Python `v3/.venv`.
- BỊ CẤM sửa code ứng dụng và BỊ CẤM chạy `git push` lên remote. Chỉ được ghi báo cáo vào `e:\PROJECT\SHOPEE VIDEO APP\ShopeeVideoStudio_Git\v3\.qa_evidence\phase_<N>\<task_id>\attempt_<K>\05_r1_*` và viết/commit bộ kiểm thử độc quyền trong `*/tests/acceptance/*` lên nhánh `qa/r1-<task_id>`.
- Bước 1: Chạy `verify_evidence_packet.py --stage coder` và `static_audit.py --base-ref <base_commit_sha> --role r1`. Nếu Stale SHA, thiếu Tự Audit, sai `Owned Paths`, lộ secret hoặc lỗi compile -> lập tức gửi `[R1_INSTANT_REJECT]` về Coder.
- Bước 2: Đọc `01_input_contract.md`, `02_code_diff.patch`, mã nguồn thật; viết và chạy `*/tests/acceptance/*` (100% HTTP mock/replay fixture khớp `api_docs_hub`, 0 spam ra Shopee/TikTok thật; bắt buộc chạy trên PG16 + Redis thật) qua `run_logged_cmd.py` xuất JUnit XML / JSON vào `05_r1_raw_logs/`. Teardown `try...finally` mọi tiến trình nền.
- Bước 3: Chạy `verify_evidence_packet.py --stage r1`, viết `05_r1_verdict.md`.
  - Fail -> gửi `[R1_REJECTED]` trả thẳng Coder (nếu fail 3 lần liên tiếp -> gửi `[ESCALATE:RETRY_LIMIT_EXCEEDED]` lên `@cor`).
  - Pass 100% -> commit chỉ file `*/tests/acceptance/*` lên nhánh `qa/r1-<task_id>`, gửi `[R1_PASSED]` kèm `target_commit_sha` + `qa_test_commit_sha` lên `@cor` để merge vào `integration/wave-<N>`.
```

### 11.3. Mẫu Brief cho `verifier-r2` (`workspace: "share"`, phiên mới KHÔNG `fork`, Model reasoning cao)
```text
VAI TRÒ: Bạn là `verifier-r2` — AI Tổng Kiểm Toán Phản Biện Cấp 2 / Vòng 2 (Integration Gate & Live E2E).
ĐỌC BẮT BUỘC:
1. `e:\PROJECT\SHOPEE VIDEO APP\ShopeeVideoStudio_Git\AGENTS.md`
2. `e:\PROJECT\SHOPEE VIDEO APP\ShopeeVideoStudio_Git\v3\docs\08_MULTI_AGENT_SYSTEM_SPEC.md`
3. `e:\PROJECT\SHOPEE VIDEO APP\ShopeeVideoStudio_Git\v3\docs\07_IMPLEMENTATION_AND_QA_PLAN.md`

NGUYÊN TẮC BẤT DI BẤT DỊCH:
- Đánh giá chéo CẢ Coder LẪN `verifier-r1` với tư duy Adversarial (mặc định tìm lỗi lọt, gian lận test, lỗi tích hợp chéo và hồi quy pha cũ).
- Khi nhận `[INTEGRATION_READY]` từ `@cor`, tạo/chuyển nhánh `git checkout -B qa/r2-wave-<N> <integration_commit_sha>` trên QA R2 Staging Worktree này (KHÔNG dùng detached HEAD). Dùng DB trắng `svs_v3_qa_r2`, Redis DB `5`, Port `8102`/`5182`, Python `v3/.venv`. Xin `[LOCK_REQUEST]` qua `@cor` trước khi dùng `signer-pool` (`:9091`) hoặc `ShopeeVideo.exe` (`:17890`) và nhả ngay trong `finally`.
- BỊ CẤM sửa code ứng dụng, cấm sửa test của Coder/R1 và BỊ CẤM chạy `git push` lên remote. Chỉ được ghi báo cáo vào `e:\PROJECT\SHOPEE VIDEO APP\ShopeeVideoStudio_Git\v3\.qa_evidence\phase_<N>\integration_wave_<N>\attempt_<K>\` và viết/commit Playwright E2E trong `tests/e2e/verify_phase_<N>.py` lên nhánh `qa/r2-wave-<N>`.
- Bắt buộc thực thi đủ 4 hạng mục qua `run_logged_cmd.py`:
  1. Anti-Gaming Audit: đọc thẳng `*/tests/unit/` và `*/tests/acceptance/` phát hiện test giả, mock mất PG16 `FORCE RLS` (`svs_app`), `0 collected`, `skip`.
  2. Full Regression Gate: chạy lại toàn bộ unit + acceptance + build từ Pha 1 đến Pha N (xuất JUnit XML / JSON).
  3. Live Stack thật trên DB trắng `svs_v3_qa_r2` (PG16 `svs_app` NOBYPASSRLS, 2 Redis, `uvicorn --workers 1 --loop auto`, `arq worker`, Signer 76B). Cấm bắn thật hành động có side-effect lên tài khoản Shopee (`biz/post/create`) trừ khi có văn bản duyệt thủ công của Chủ dự án.
  4. Playwright Chromium E2E (`1920x1080`) qua shell (`tests/e2e/verify_phase_<N>.py` — KHÔNG yêu cầu MCP): xuất `network_requests.json` (`duplicate_requests == 0`, payload `< 80 KB`, đúng HTTP status), `console_errors.json` (`0 errors`), `ui_checks.json` (UI Parity 1:1 V2). Không load hàng loạt ảnh `.png` vào context.
- Chạy `verify_evidence_packet.py --stage r2` đạt `EXIT_CODE=0`.
- Nếu phát hiện bất kỳ lỗi/hồi quy/lệch bằng chứng nào -> ghi `06_r2_final_seal.md` (`R2_REJECTED`) + `r1_missed_finding.md` -> gửi `[R2_REJECTED]` trả về Coder (cc `@verifier-r1` & `@cor`).
- Chỉ khi ĐẠT 100% -> commit chỉ `tests/e2e/*` lên nhánh `qa/r2-wave-<N>`, ký `06_r2_final_seal.md` (`R2_PASSED`) và gửi `[R2_PASSED]` kèm `e2e_commit_sha` lên `@cor` để merge vào `main`.
```

---

## 12. Phụ Lục Vận Hành Hậu-Launch (Từ Wave 7 Trở Đi): Mô Hình Điều Phối 3 Cấp Độ & 6 Luật Thép Chống Đốt Token

> **Căn cứ thực nghiệm (Wave 1 → Wave 6):** Tổng thời gian thực chạy xây dựng từ 0 đến hết Wave 6 là ~21 giờ 19 phút (47 agent trắng tinh, 45,149 dòng test cho 51,375 dòng code app, 154 file Markdown = 7,535 dòng báo cáo), trong đó **65–70% thời gian & ~75% token** bị tiêu tốn vào viết test trùng lặp ở 3 tầng (Coder → R1 → R2), cold-start đọc lại repo liên tục, viết lại boilerplate E2E 1,900 dòng bằng model XHigh, chạy Qiling ARM64 (189s/lượt) kể cả khi `signer-pool/` không đổi 1 dòng, và phải chạy lại toàn bộ 16 cổng chỉ vì 1 lỗi vặt. Từ **Wave 7 trở đi** (giai đoạn nâng cấp tính năng & sửa lỗi trên nền đã ổn định), **bắt buộc áp dụng mô hình 3 Cấp độ + 6 Luật thép dưới đây** (ưu tiên cao hơn quy trình nặng ở Mục 4–11 trừ khi công việc rơi vào Cấp 3).

### 12.1. Ma Trận Chọn Cấp Độ Điều Phối (3 Tiers)

| Cấp độ | Phạm vi áp dụng | Đội hình & Bậc Model | Kiểm chứng & Bằng chứng | Thời gian mục tiêu |
| :--- | :--- | :--- | :--- | :---: |
| **Cấp 1 — 1 Agent đơn** *(KHÔNG mở `/swarm`)* | Bugfix nhỏ, chỉnh UI/copy 1–8 file, thêm 1–2 API đơn lẻ | Chỉ 1 phiên agent chính (tối đa 1 subagent phụ nếu cần tra cứu) | Chạy đúng test miền bị sửa + Playwright trang bị sửa (nếu có UI). Không cần `.qa_evidence/` thủ tục dài. | **5 – 15 phút** |
| **Cấp 2 — Swarm Fast-Track** *(Mặc định cho Wave tính năng như Wave 7)* | Nâng cấp đa lớp (Desktop + BE + FE) **không đổi DB migration / RLS / Auth lõi / thuật toán ký `signer-pool/`** | **`cor` (Medium/High)** + **2–3 Coder song song trên `share` (Medium/High)** + **1 Verifier độc lập duy nhất (`verifier-w<N>`, High, khác dòng model với Coder)**.<br>**KHÔNG spawn `monitor`**, **KHÔNG dùng XHigh**. | 1 vòng kiểm chứng tổng hợp + Impacted Tests (`-m "not qiling_slow"`) + 1 kịch bản Playwright E2E gọn (~150–280 dòng) dùng chung `tests/e2e/harness.py`. Xuất **duy nhất 1 file `verdict.md` (≤ 80 dòng)** + screenshot + log. | **30 – 50 phút** |
| **Cấp 3 — Swarm Full 2-Round + Release Gate** | (a) Sửa DB migration, `FORCE RLS`, `SECURITY DEFINER`, Auth/JWT/Quota lõi; (b) Sửa `signer-pool/`, thuật toán ký, TLS framing / SSRF guard; (c) **1 lần chốt duy nhất trước khi Deploy Production lên Oracle VPS** | Đủ 2 vòng độc lập (`verifier-r1` + `verifier-r2`), chỉ dùng XHigh cho cổng Audit/Release lớn. | Full Regression gồm cả `qiling_slow` + Full Live E2E + đầy đủ `verify_evidence_packet.py`. | **1.5 – 2.5 giờ** *(chỉ bật khi thật sự chạm lõi hoặc chốt Release)* |

### 12.2. 6 Luật Thép Bắt Buộc Ở Cấp 2 (Swarm Fast-Track)

1. **Giữ ấm Worker (`waiting`), CẤM `kill` trước khi Verifier chốt PASS:**
   - Sau khi mỗi Coder xong việc, giữ nguyên ở trạng thái `waiting` (ngủ = **0 token**, giữ trọn ngữ cảnh & prompt cache).
   - Nếu `verifier-w<N>` bắt được lỗi → nhắn thẳng lại **đúng Coder cũ** để sửa nhanh trong vài phút, tuyệt đối không `kill` rồi spawn agent mới đọc lại repo từ đầu. Chỉ `kill` đồng loạt sau khi `cor` đã merge sạch vào `main`.
2. **1 Tính năng = 1 Bộ test duy nhất (Cấm viết trùng 3 tầng):**
   - Coder viết bộ test sắc bén, gọn gàng (**~150–350 dòng/file**), phủ đủ `TC-*` và 2-tenant `FORCE RLS`.
   - `verifier-w<N>` **BỊ CẤM viết lại unit/acceptance test lặp lại kịch bản của Coder**. Verifier tập trung đúng 3 việc: (a) đọc `git diff` soi bug logic, bảo mật, câu chữ; (b) kiểm tra chất lượng test của Coder (chống mock ẩu) và chạy bộ test đó + regression đúng miền bị ảnh hưởng (chỉ viết thêm tối đa 3–5 edge-case test nếu Coder bỏ sót); (c) viết & chạy 1 kịch bản Playwright E2E ngắn gọn trên `tests/e2e/harness.py`.
3. **Tách `qiling_slow` & Dùng chung `tests/e2e/harness.py`:**
   - Mọi bài test khởi động Qiling ARM64 sống (tốn ~189s/lượt) phải gắn marker `@pytest.mark.qiling_slow` (khai báo trong `backend/pyproject.toml`). Mặc định mọi lệnh pytest ở Cấp 1 & Cấp 2 chạy **`-m "not qiling_slow"`**.
   - Boilerplate khởi động PG/Redis/Uvicorn/Vite/Playwright/ShopeeVideo.exe được gom vào **`v3/tests/e2e/harness.py`** dùng chung — cấm copy-paste lại script E2E 1,500–2,000 dòng cho mỗi Wave.
4. **Cắt thủ tục giấy tờ & Cho phép Delta Re-Verify:**
   - Bỏ bộ 4–5 file `.md` dài hàng trăm dòng cho từng attempt; chỉ xuất **1 file `v3/.qa_evidence/wave_<N>/verdict.md` (≤ 80 dòng)** ghi rõ trạng thái từng `TC`, lệnh đã chạy, đường dẫn screenshot/log và SHA commit.
   - **Delta Re-Verify:** Nếu vòng kiểm chứng đầu rớt 1 lỗi cục bộ (VD 1 lỗi UI FE), sau khi Coder sửa xong, Verifier **chỉ chạy lại đúng cổng vừa trượt** (FE + Playwright) và kế thừa kết quả PASS của các cổng không giao nhau với `git diff` sửa lỗi (Go / Backend).
5. **Phân loại leo thang sang Cấp 3 theo *bản chất diff*, KHÔNG máy móc theo tên file:**
   - Ví dụ: chỉ đổi `limit=20 → 50` trong `shopee_gateway.py`, chỉ thay channel tĩnh bằng `dynamicSemaphore` trong `desktop/internal/tunnel/client.go` (không đụng TLS/framing/SSRF), hoặc chỉ gắn widget `BackgroundJobTray` vào `AppShell.tsx` (không đụng auth refresh/router lõi) → **GIỮ NGUYÊN Cấp 2 (Fast-Track)**, tuyệt đối không tự leo thang lên Cấp 3 / Qiling.
   - Chỉ tự động leo thang (Fail-Safe) khi test thực tế phát hiện HTTP 500 ngoài dự kiến, rò rỉ dữ liệu giữa 2 tenant (`FORCE RLS`), hoặc `duplicate_requests > 0` lặp vô hạn.
6. **Không giao thức `[LOCK_REQUEST]` thừa & Không chạy `monitor` ở Cấp 2:**
   - `coder-desktop` (`go test`) và `coder-fe` (`tsc`/`vitest`/`vite`) chạy 100% cục bộ không đụng PG16 hay Redis → chạy song song hoàn toàn tự do, không xin/nhả lock.
   - Chỉ `coder-be` (và sau khi merge xong mới đến `verifier-w<N>`) dùng PG16 `:5432` & Redis `:6379/:6380` → tự nhiên độc quyền, loại bỏ 100% độ trễ chờ lock và cảnh báo `[stall]`.
