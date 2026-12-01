<#
.SYNOPSIS
    Generates frontend/src/api/schema.d.ts from a FastAPI OpenAPI JSON file or live URL.
.DESCRIPTION
    Supports two modes per docs/06_API_AND_WS_SPEC.md (Section 5):
      - Offline Swarm mode (default): reads .qa_evidence/openapi_latest.json
      - Local Dev Live mode: reads http://127.0.0.1:8000/openapi.json
.EXAMPLE
    .\infra\scripts\generate_openapi_ts.ps1
    .\infra\scripts\generate_openapi_ts.ps1 -Source "http://127.0.0.1:8000/openapi.json"
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $false)]
    [string]$Source = ".qa_evidence/openapi_latest.json",

    [Parameter(Mandatory = $false)]
    [string]$OutFile = "frontend/src/api/schema.d.ts"
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$isUrl = $Source -match '^https?://'

if (-not $isUrl) {
    $resolvedSource = if ([System.IO.Path]::IsPathRooted($Source)) {
        $Source
    } else {
        Join-Path $repoRoot $Source
    }
    if (-not (Test-Path -LiteralPath $resolvedSource -PathType Leaf)) {
        Write-Error "OpenAPI source file not found: $resolvedSource. Run 'python infra/scripts/export_openapi.py' first or pass -Source http://127.0.0.1:8000/openapi.json."
        exit 1
    }
    $targetSource = (Resolve-Path -LiteralPath $resolvedSource).Path
} else {
    $targetSource = $Source
}

$resolvedOut = if ([System.IO.Path]::IsPathRooted($OutFile)) {
    $OutFile
} else {
    Join-Path $repoRoot $OutFile
}

$outDir = Split-Path -Parent $resolvedOut
if ($outDir -and -not (Test-Path -LiteralPath $outDir)) {
    New-Item -ItemType Directory -Path $outDir -Force | Out-Null
}

$frontendDir = Join-Path $repoRoot "frontend"
$npxWorkDir = if (Test-Path -LiteralPath $frontendDir) { $frontendDir } else { $repoRoot }

Write-Host "[generate_openapi_ts] Source : $targetSource"
Write-Host "[generate_openapi_ts] OutFile: $resolvedOut"

Push-Location $npxWorkDir
try {
    & npx --yes openapi-typescript $targetSource -o $resolvedOut
    if ($LASTEXITCODE -ne 0) {
        Write-Error "openapi-typescript failed with exit code $LASTEXITCODE"
        exit $LASTEXITCODE
    }
} finally {
    Pop-Location
}

Write-Host "[generate_openapi_ts] Successfully generated $resolvedOut"
exit 0
