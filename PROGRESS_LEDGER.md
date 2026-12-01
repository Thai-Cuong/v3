# Shopee Video Studio V3 — Sổ Tiến Độ Nghiệm Thu Thật (PROGRESS_LEDGER)

> **Quy tắc ghi sổ:** Chỉ `cor` (Coordinator) được phép cập nhật file này **SAU KHI** task/Wave đã vượt qua đủ 2 Vòng kiểm chứng độc lập (`verifier-r1` Task Gate + `verifier-r2` Integration Gate) và đã merge vào `main`.  
> **Git Repo độc lập:** `https://github.com/Thai-Cuong/v3` (`origin = git@github-svs-v3:Thai-Cuong/v3.git`)  
> **Chuẩn thiết kế:** Design Lock v3 (`docs/README.md` + `docs/01..08`).

## Trạng thái hiện tại

| Pha / Wave | Trạng thái | Commit trên `main` | Bằng chứng 2 Vòng | Ghi chú |
| :--- | :---: | :---: | :--- | :--- |
| **Pha 0 — Design Lock v3** | `APPROVED` | Baseline | `docs/01..08` + `docs/README.md` | 9 file tài liệu đồng bộ 100% Zero-Conflict |
| **Pha 0.5 — Git Bootstrap & Audit Tooling** | `DONE` | `53f1f34` + Env Ready | `.gitignore` + 5 script `infra/scripts/` + `v3/.venv` + PG16.9 `:5432` (6 DBs owner `svs_migrator`, `svs_app NOBYPASSRLS`) + 2 Memurai Redis 7.2.5 (`:6379 noeviction`, `:6380 allkeys-lru`) | Đã push `origin main` (`Thai-Cuong/v3`); sẵn sàng mở Wave 1 |
| **Wave 1 (Pha 1 + Khung FE + Infra)** | `PENDING` | — | — | `P1_T1` (`be-core`), `P1_T2` (`signer-desktop`), `P1_T3a`/`P1_T3b` (`fe-ui`) |
| **Wave 2 (Pha 2 + Pha 3)** | `PENDING` | — | — | Multi-PC Tunnel + 4 nhóm Header Shopee + `SPC_U` lock `409` |
| **Wave 3 (Pha 4 + Pha 5 + Pha 6)** | `PENDING` | — | — | TikTok Crawler + Matching H2/Crop + Studio + Publishing/Scheduler |
| **Wave 4 (Pha 7 — Oracle VPS & Full E2E)** | `PENDING` | — | — | 8 containers Oracle 3 CPU + Full Regression + Playwright `1920×1080` |
