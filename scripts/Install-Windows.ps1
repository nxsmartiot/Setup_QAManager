<#
.SYNOPSIS
Install Nexa Setup & QA Manager under the current user's account.
.DESCRIPTION
Run once on a Windows 10/11 QA workstation. Python 3.11 or 3.12 is required.
Node.js 20+ is needed only if no prebuilt frontend/dist is supplied.
For offline installation, provide a compatible wheelhouse folder and prebuilt frontend.
This script does not install a service, change firewall policy, or expose the application.
#>
param(
    [switch]$Offline,
    [switch]$RebuildFrontend,
    [string]$Wheelhouse = ""
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Venv = Join-Path $Root ".venv"
$Python = Join-Path $Venv "Scripts\python.exe"
if (!(Test-Path $Python)) {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3.12 -m venv $Venv
        if ($LASTEXITCODE -ne 0) { & py -3.11 -m venv $Venv }
    } elseif (Get-Command python -ErrorAction SilentlyContinue) {
        & python -m venv $Venv
    } else {
        throw "Python 3.11 or 3.12 is required."
    }
    if ($LASTEXITCODE -ne 0 -or !(Test-Path $Python)) { throw "Virtual environment creation failed." }
}
& $Python -c "import sys; assert sys.version_info[:2] in ((3,11),(3,12)), 'Use Python 3.11 or 3.12'"
if ($LASTEXITCODE -ne 0) { throw "Unsupported Python version." }
$Requirements = Join-Path $Root "requirements.txt"
if (!(Test-Path $Requirements)) { $Requirements = Join-Path $Root "backend\requirements.txt" }
if (!(Test-Path $Requirements)) { throw "requirements.txt not found" }
if ($Offline) {
    if (!$Wheelhouse) { $Wheelhouse = Join-Path $Root "wheelhouse" }
    if (!(Test-Path $Wheelhouse)) { throw "Offline wheelhouse missing: $Wheelhouse" }
    & $Python -m pip install --no-index --find-links $Wheelhouse -r $Requirements
} else {
    & $Python -m pip install -r $Requirements
}
if ($LASTEXITCODE -ne 0) { throw "Python dependency installation failed." }
$Frontend = Join-Path $Root "frontend"
if ($RebuildFrontend -or !(Test-Path (Join-Path $Frontend "dist\index.html"))) {
    if ($Offline) { throw "Offline mode requires current prebuilt frontend/dist; rebuild on an approved connected build host first." }
    if (!(Get-Command npm.cmd -ErrorAction SilentlyContinue)) { throw "Install Node.js 20 or later." }
    Push-Location $Frontend
    try {
        if (Test-Path "package-lock.json") { & npm.cmd ci } else { & npm.cmd install }
        if ($LASTEXITCODE -ne 0) { throw "Frontend dependency installation failed." }
        & npm.cmd run build
        if ($LASTEXITCODE -ne 0) { throw "Frontend build failed." }
    } finally { Pop-Location }
}
Write-Host "Nexa Setup & QA Manager installed. Run scripts\Start-Windows.ps1."
