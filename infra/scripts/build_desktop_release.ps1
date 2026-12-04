<#
.SYNOPSIS
    Build production-hardened Windows release binary for ShopeeVideo.exe (Wave 8 Pillar 4).
.DESCRIPTION
    Compiles `v3/desktop/cmd/shopeevideo` with `-trimpath` and stripped debug symbols (`-s -w -H=windowsgui`).
    Automatically uses `garble` (obfuscated symbols/literals) when installed on PATH, or cleanly falls back to `go build`.
.EXAMPLE
    .\infra\scripts\build_desktop_release.ps1 -ServerURL "https://shopeevideo.duckdns.org"
#>
param(
    [string]$ServerURL = "https://shopeevideo.duckdns.org",
    [string]$TrustedHosts = "",
    [string]$FFmpegZipURL = "",
    [string]$FFmpegSHA256 = "",
    [string]$OutputPath = "",
    [switch]$NoGarble
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$DesktopDir = Join-Path $RepoRoot "desktop"
if (-not $OutputPath) {
    $OutputPath = Join-Path $DesktopDir "ShopeeVideo.exe"
} elseif (-not [System.IO.Path]::IsPathRooted($OutputPath)) {
    $OutputPath = Join-Path $RepoRoot $OutputPath
}

$OutputDir = Split-Path -Parent $OutputPath
if (-not (Test-Path $OutputDir)) {
    New-Item -ItemType Directory -Path $OutputDir -Force | Out-Null
}

$LdFlags = "-s -w -H=windowsgui -X 'svs/desktop/internal/config.DefaultServerURL=$($ServerURL.Trim())'"
if ($TrustedHosts.Trim()) {
    $LdFlags = "$LdFlags -X 'svs/desktop/internal/config.TrustedServerHostsOverride=$($TrustedHosts.Trim())'"
}
if ($FFmpegZipURL.Trim()) {
    $LdFlags = "$LdFlags -X 'svs/desktop/internal/media.PinnedFFmpegZipURL=$($FFmpegZipURL.Trim())'"
}
if ($FFmpegSHA256.Trim()) {
    $LdFlags = "$LdFlags -X 'svs/desktop/internal/media.PinnedFFmpegSHA256=$($FFmpegSHA256.Trim())'"
}

$GarbleCmd = if ($NoGarble) { $null } else { Get-Command "garble" -ErrorAction SilentlyContinue }
$GoCmd = Get-Command "go" -ErrorAction SilentlyContinue
if (-not $GoCmd) {
    throw "Go toolchain not found on PATH. Please install Go 1.24+ before building ShopeeVideo.exe."
}

$WindresCmd = Get-Command "windres" -ErrorAction SilentlyContinue
$RcFile = Join-Path $DesktopDir "cmd\shopeevideo\shopeevideo.rc"
$SysoFile = Join-Path $DesktopDir "cmd\shopeevideo\rsrc_windows_amd64.syso"

$PrevCGO = $env:CGO_ENABLED
$PrevGOOS = $env:GOOS
$PrevGOARCH = $env:GOARCH
$env:CGO_ENABLED = "0"
$env:GOOS = "windows"
$env:GOARCH = "amd64"

Push-Location $DesktopDir
try {
    if ($WindresCmd -and (Test-Path $RcFile)) {
        Write-Host "[build_desktop_release] Compiling Windows resource metadata (.syso)..." -ForegroundColor Cyan
        Push-Location (Split-Path -Parent $RcFile)
        try {
            & $WindresCmd.Source -O coff -F pe-x86-64 -o $SysoFile (Split-Path -Leaf $RcFile)
            if ($LASTEXITCODE -ne 0) {
                throw "windres failed with exit code $LASTEXITCODE"
            }
        } finally {
            Pop-Location
        }
    }
    if ($GarbleCmd) {
        Write-Host "[build_desktop_release] Using garble obfuscation build..." -ForegroundColor Cyan
        & $GarbleCmd.Source -literals -tiny build -trimpath -ldflags $LdFlags -o $OutputPath ./cmd/shopeevideo
    } else {
        Write-Host "[build_desktop_release] garble not found; falling back to hardened go build (-trimpath -s -w -H=windowsgui)..." -ForegroundColor Yellow
        & $GoCmd.Source build -trimpath -ldflags $LdFlags -o $OutputPath ./cmd/shopeevideo
    }
    if ($LASTEXITCODE -ne 0) {
        throw "Desktop release build failed with exit code $LASTEXITCODE"
    }
} finally {
    Pop-Location
    if ($null -eq $PrevCGO) { Remove-Item Env:CGO_ENABLED -ErrorAction SilentlyContinue } else { $env:CGO_ENABLED = $PrevCGO }
    if ($null -eq $PrevGOOS) { Remove-Item Env:GOOS -ErrorAction SilentlyContinue } else { $env:GOOS = $PrevGOOS }
    if ($null -eq $PrevGOARCH) { Remove-Item Env:GOARCH -ErrorAction SilentlyContinue } else { $env:GOARCH = $PrevGOARCH }
}

$FileInfo = Get-Item $OutputPath
$HashInfo = Get-FileHash -Algorithm SHA256 -Path $OutputPath
Write-Host "[build_desktop_release] Built: $($FileInfo.FullName)" -ForegroundColor Green
Write-Host "[build_desktop_release] Size : $([Math]::Round($FileInfo.Length / 1MB, 2)) MB"
Write-Host "[build_desktop_release] SHA256: $($HashInfo.Hash)"
