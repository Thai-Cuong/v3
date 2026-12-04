@echo off
setlocal EnableExtensions
chcp 65001 >nul
set "PYTHONUTF8=1"
cd /d "%~dp0"

title Shopee Video Studio V3 - Local Launcher

echo ========================================================================
echo   SHOPEE VIDEO STUDIO V3 - KHOI CHAY HE THONG LOCAL WINDOWS
echo ========================================================================

set "V3_ROOT=%~dp0"
if "%V3_ROOT:~-1%"=="\" set "V3_ROOT=%V3_ROOT:~0,-1%"
set "VENV_PY=%V3_ROOT%\.venv\Scripts\python.exe"

if not exist "%VENV_PY%" (
    echo [LOI] Khong tim thay Python virtualenv tai: "%VENV_PY%"
    echo Vui long tao .venv va cai dat dependencies trong backend\ truoc khi chay.
    pause
    exit /b 1
)

rem --- Nap bien moi truong tu .env neu ton tai (khong bao gio in secret) ---
if exist "%V3_ROOT%\.env" (
    echo [1/5] Dang nap cau hinh tu .env...
    for /f "usebackq eol=# tokens=1,* delims==" %%A in ("%V3_ROOT%\.env") do (
        if not "%%A"=="" if not defined %%A set "%%A=%%B"
    )
) else (
    echo [1/5] Khong thay .env, su dung cau hinh local dev mac dinh ^(setup_local_env.py^).
)

rem --- Dong bo JWT_SECRET <-> JWT_SECRET_KEY va tu sinh secret 32-byte hex neu thieu ---
if defined JWT_SECRET if not defined JWT_SECRET_KEY set "JWT_SECRET_KEY=%JWT_SECRET%"
if defined JWT_SECRET_KEY if not defined JWT_SECRET set "JWT_SECRET=%JWT_SECRET_KEY%"

set "SVS_SECRETS_UPDATED=0"
if not defined SVS_MASTER_KEY (
    call :gen_secret32 SVS_MASTER_KEY
    set "SVS_SECRETS_UPDATED=1"
)
if not defined JWT_SECRET (
    call :gen_secret32 JWT_SECRET
    set "JWT_SECRET_KEY=%JWT_SECRET%"
    set "SVS_SECRETS_UPDATED=1"
)
if not defined JWT_SECRET_KEY (
    set "JWT_SECRET_KEY=%JWT_SECRET%"
    set "SVS_SECRETS_UPDATED=1"
)
if not defined INTERNAL_SECRET (
    call :gen_secret32 INTERNAL_SECRET
    set "SVS_SECRETS_UPDATED=1"
)
if not defined SIGNER_POOL_SECRET (
    call :gen_secret32 SIGNER_POOL_SECRET
    set "SVS_SECRETS_UPDATED=1"
)

if "%SVS_SECRETS_UPDATED%"=="1" (
    echo [1/5] Da tu dong sinh khoa bao mat local dev hop le va luu vao .env.
    call :persist_local_secrets
)

rem --- Thiet lap gia tri mac dinh cho Local Dev (khop setup_local_env.py & .env.example) ---
if not defined APP_ENV set "APP_ENV=local"
if not defined APP_VERSION set "APP_VERSION=3.0.0"
if not defined SVS_TEST_PG_HOST set "SVS_TEST_PG_HOST=127.0.0.1"
if not defined SVS_TEST_PG_PORT set "SVS_TEST_PG_PORT=5432"
if not defined POSTGRES_DB set "POSTGRES_DB=svs_v3_dev"
if not defined SVS_PG_APP_USER set "SVS_PG_APP_USER=svs_app"
if not defined SVS_PG_APP_PASS set "SVS_PG_APP_PASS=svs_app_local_dev"
if not defined SVS_PG_MIGRATOR_USER set "SVS_PG_MIGRATOR_USER=svs_migrator"
if not defined SVS_PG_MIGRATOR_PASS set "SVS_PG_MIGRATOR_PASS=svs_migrator_local_dev"

set "PG_APP_AUTH=%SVS_PG_APP_USER%:%SVS_PG_APP_PASS%"
set "PG_MIG_AUTH=%SVS_PG_MIGRATOR_USER%:%SVS_PG_MIGRATOR_PASS%"
if not defined DATABASE_URL set "DATABASE_URL=postgresql+asyncpg://%PG_APP_AUTH%@%SVS_TEST_PG_HOST%:%SVS_TEST_PG_PORT%/%POSTGRES_DB%"
set "LOCAL_MIGRATION_URL=%MIGRATION_DATABASE_URL%"
if not defined LOCAL_MIGRATION_URL set "LOCAL_MIGRATION_URL=postgresql+psycopg://%PG_MIG_AUTH%@%SVS_TEST_PG_HOST%:%SVS_TEST_PG_PORT%/%POSTGRES_DB%"

if not defined REDIS_QUEUE_URL set "REDIS_QUEUE_URL=redis://127.0.0.1:6379/0"
if not defined REDIS_CACHE_URL set "REDIS_CACHE_URL=redis://127.0.0.1:6380/0"
if not defined SIGNER_POOL_HOST set "SIGNER_POOL_HOST=127.0.0.1"
if not defined SIGNER_POOL_PORT set "SIGNER_POOL_PORT=9091"
if not defined SVS_SIGNER_HOST set "SVS_SIGNER_HOST=127.0.0.1"
if not defined SVS_SIGNER_PORT set "SVS_SIGNER_PORT=9091"
if not defined API_INTERNAL_URL set "API_INTERNAL_URL=http://127.0.0.1:8000"
if not defined INTERNAL_API_BASE_URL set "INTERNAL_API_BASE_URL=http://127.0.0.1:8000"

rem --- Khoi dong & kiem tra PostgreSQL 16 + Dual Redis ---
echo [2/5] Dang khoi dong PostgreSQL 16 va Dual Redis (queue + cache)...
"%VENV_PY%" "%V3_ROOT%\infra\scripts\setup_local_env.py" start-all
if errorlevel 1 (
    echo [LOI] Khong the khoi dong PostgreSQL/Redis cuc bo.
    pause
    exit /b 1
)
"%VENV_PY%" "%V3_ROOT%\infra\scripts\setup_local_env.py" check
if errorlevel 1 (
    echo [LOI] Kiem tra suc khoe PostgreSQL/Redis that bai.
    pause
    exit /b 1
)

rem --- Chay Alembic migration trong scope rieng (chi dung svs_migrator) ---
echo [3/5] Dang chay database migration (alembic upgrade head)...
setlocal
set "MIGRATION_DATABASE_URL=%LOCAL_MIGRATION_URL%"
pushd "%V3_ROOT%\backend"
"%VENV_PY%" -m alembic upgrade head
set "MIG_RC=%ERRORLEVEL%"
popd
endlocal & set "MIG_RC=%MIG_RC%"
if not "%MIG_RC%"=="0" (
    echo [LOI] Chay alembic upgrade head that bai ^(exit code %MIG_RC%^).
    pause
    exit /b 1
)

rem --- Xoa sach thong tin quyen cao truoc khi mo cac tien trinh runtime ---
set "MIGRATION_DATABASE_URL="
set "LOCAL_MIGRATION_URL="
set "PG_MIG_AUTH="
set "SVS_PG_MIGRATOR_PASS="
set "SVS_MIGRATOR_PASSWORD="
set "POSTGRES_PASSWORD="

echo [4/5] Dang khoi chay 4 dich vu nen V3 (su dung role svs_app)...
start "SVS V3 Signer Pool (:9091)" /D "%V3_ROOT%\signer-pool" cmd /k ""%VENV_PY%" -u pool_server.py"
start "SVS V3 API Gateway (:8000)" /D "%V3_ROOT%\backend" cmd /k ""%VENV_PY%" -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1"
start "SVS V3 ARQ Worker" /D "%V3_ROOT%\backend" cmd /k ""%VENV_PY%" -m arq app.workers.arq_settings.WorkerSettings"

rem --- Khoi chay Frontend Vite & Desktop Companion trong scope sach khong ke thua secret backend ---
setlocal
set "SVS_MASTER_KEY="
set "JWT_SECRET="
set "JWT_SECRET_KEY="
set "INTERNAL_SECRET="
set "SIGNER_POOL_SECRET="
set "DATABASE_URL="
set "SVS_PG_APP_PASS="
set "SVS_APP_PASSWORD="
set "PG_APP_AUTH="
set "SMTP_PASSWORD="
set "REDIS_QUEUE_PASSWORD="
set "REDIS_CACHE_PASSWORD="
set "SVS_BOOTSTRAP_ADMIN_PASSWORD="
start "SVS V3 Frontend Vite (:5176)" /D "%V3_ROOT%\frontend" cmd /k "npm run dev -- --port 5176"

rem --- Tuy chon mo ShopeeVideo.exe o che do Local Dev (SVS_DEV_MODE=true) ---
set "SVS_DEV_MODE=true"
if exist "%V3_ROOT%\desktop\ShopeeVideo.exe" (
    echo [5/5] Phat hien desktop\ShopeeVideo.exe - dang khoi chay Desktop Companion ^(SVS_DEV_MODE=true^)...
    start "SVS V3 Desktop Companion" "%V3_ROOT%\desktop\ShopeeVideo.exe"
) else if exist "%V3_ROOT%\downloads\ShopeeVideo.exe" (
    echo [5/5] Phat hien downloads\ShopeeVideo.exe - dang khoi chay Desktop Companion ^(SVS_DEV_MODE=true^)...
    start "SVS V3 Desktop Companion" "%V3_ROOT%\downloads\ShopeeVideo.exe"
) else (
    echo [5/5] Chua co file ShopeeVideo.exe ^(bo qua khoi chay Desktop Companion^).
)
endlocal

echo.
echo ========================================================================
echo   HE THONG SHOPEE VIDEO STUDIO V3 DA KHOI DONG!
echo   - Giao dien Web UI : http://127.0.0.1:5176
echo   - Tai lieu API     : http://127.0.0.1:8000/docs
echo   - Healthcheck API  : http://127.0.0.1:8000/healthz
echo   - Signer Pool TCP  : 127.0.0.1:9091
echo ========================================================================
echo.
pause
exit /b 0

:gen_secret32
for /f "usebackq delims=" %%S in (`powershell -NoProfile -Command "$b = New-Object byte[] 32; $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create(); $rng.GetBytes($b); $rng.Dispose(); ([System.BitConverter]::ToString($b) -replace '-','').ToLowerInvariant()"`) do set "%~1=%%S"
exit /b 0

:persist_local_secrets
powershell -NoProfile -Command "$envPath = Join-Path $env:V3_ROOT '.env'; $lines = [System.Collections.Generic.List[string]]::new(); if (Test-Path $envPath) { foreach ($ln in @(Get-Content -Path $envPath -Encoding UTF8)) { if ($null -ne $ln) { [void]$lines.Add([string]$ln) } } }; $keys = @('SVS_MASTER_KEY','JWT_SECRET','JWT_SECRET_KEY','INTERNAL_SECRET','SIGNER_POOL_SECRET'); foreach ($k in $keys) { $val = [Environment]::GetEnvironmentVariable($k); if ([string]::IsNullOrEmpty($val)) { continue }; $found = $false; for ($i = 0; $i -lt $lines.Count; $i++) { if ($lines[$i] -match ('^' + [regex]::Escape($k) + '=')) { $found = $true; if ($lines[$i].Trim() -eq ($k + '=')) { $lines[$i] = ($k + '=' + $val) }; break } }; if (-not $found) { [void]$lines.Add($k + '=' + $val) } }; [System.IO.File]::WriteAllText($envPath, ($lines -join [Environment]::NewLine) + [Environment]::NewLine, [System.Text.UTF8Encoding]::new($false))"
exit /b 0
