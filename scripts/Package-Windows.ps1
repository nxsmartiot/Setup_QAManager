<#
.SYNOPSIS
Build an installable ZIP for Windows.
Run on Windows, with Python and Node.js installed.
Use -IncludeWheelhouse for a target workstation with matching Python ABI/architecture.
This is an installable package, not a standalone signed .exe.
#>
param([switch]$IncludeWheelhouse, [string]$OutputDirectory = "")
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
if (!$OutputDirectory) { $OutputDirectory = Join-Path $Root "dist" }
& (Join-Path $PSScriptRoot "Install-Windows.ps1")
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$Frontend = Join-Path $Root "frontend"
Push-Location $Frontend
try {
    if (Test-Path "package-lock.json") { & npm.cmd ci } else { & npm.cmd install }
    if ($LASTEXITCODE -ne 0) { throw "Frontend install failed." }
    & npm.cmd run build
    if ($LASTEXITCODE -ne 0) { throw "Frontend build failed." }
} finally { Pop-Location }
$Stage = Join-Path ([System.IO.Path]::GetTempPath()) ("nexa-qa-" + [Guid]::NewGuid().ToString("N"))
try {
    New-Item -ItemType Directory -Path $Stage -Force | Out-Null
    foreach ($File in @("README.md", "AGENTS.md", "requirements.txt", "requirements-dev.txt", "requirements-optional.txt", ".env.example", "pyproject.toml")) {
        if (Test-Path (Join-Path $Root $File)) { Copy-Item (Join-Path $Root $File) (Join-Path $Stage $File) }
    }
    foreach ($Folder in @("backend", "scripts", "docs", "tests", "examples")) {
        if (Test-Path (Join-Path $Root $Folder)) { Copy-Item (Join-Path $Root $Folder) (Join-Path $Stage $Folder) -Recurse }
    }
    $StageFront = Join-Path $Stage "frontend"
    New-Item -ItemType Directory -Path $StageFront | Out-Null
    Copy-Item (Join-Path $Frontend "dist") (Join-Path $StageFront "dist") -Recurse
    foreach ($File in @("package.json", "package-lock.json", "index.html", "tsconfig.json", "vite.config.ts", "playwright.config.ts")) {
        if (Test-Path (Join-Path $Frontend $File)) { Copy-Item (Join-Path $Frontend $File) (Join-Path $StageFront $File) }
    }
    Copy-Item (Join-Path $Frontend "src") (Join-Path $StageFront "src") -Recurse
    if (Test-Path (Join-Path $Frontend "tests")) { Copy-Item (Join-Path $Frontend "tests") (Join-Path $StageFront "tests") -Recurse }
    Get-ChildItem $Stage -Directory -Recurse -Force | Where-Object { $_.Name -in @("__pycache__", ".pytest_cache", ".venv") } | Remove-Item -Recurse -Force
    if ($IncludeWheelhouse) {
        $Requirements = Join-Path $Root "requirements.txt"
        if (!(Test-Path $Requirements)) { $Requirements = Join-Path $Root "backend\requirements.txt" }
        $Wheelhouse = Join-Path $Stage "wheelhouse"
        New-Item -ItemType Directory -Path $Wheelhouse | Out-Null
        & $Python -m pip download --only-binary=:all: --dest $Wheelhouse -r $Requirements
        if ($LASTEXITCODE -ne 0) { throw "Wheelhouse creation failed; inspect incompatible packages." }
    }
    New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
    $Archive = Join-Path $OutputDirectory "Nexa-Setup-QA-Manager-Windows.zip"
    Compress-Archive -Path (Join-Path $Stage "*") -DestinationPath $Archive -Force
    $Hash = Get-FileHash -Path $Archive -Algorithm SHA256
    "$($Hash.Hash.ToLower())  Nexa-Setup-QA-Manager-Windows.zip" | Set-Content "$Archive.sha256"
    Write-Host "Package: $Archive"
} finally {
    if (Test-Path $Stage) { Remove-Item $Stage -Recurse -Force }
}
