<#
.SYNOPSIS
Start the local Nexa Setup & QA Manager service in the foreground.
Use Ctrl+C for graceful shutdown; never close the workstation while QA cleanup is active.
#>
param(
    [int]$Port = 8765,
    [string]$DataDirectory = "",
    [switch]$NoBrowser
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (!(Test-Path $Python)) { throw "Run scripts\Install-Windows.ps1 first." }
if ($Port -lt 1024 -or $Port -gt 65535) { throw "Choose a port between 1024 and 65535." }
if (!$DataDirectory) { $DataDirectory = Join-Path $env:LOCALAPPDATA "Nexa\QAManager" }
New-Item -ItemType Directory -Path $DataDirectory -Force | Out-Null
$env:NEXA_QA_DATA = $DataDirectory
$env:NEXA_QA_PORT = "$Port"
$env:NEXA_QA_FRONTEND = Join-Path $Root "frontend\dist"
$Url = "http://127.0.0.1:$Port"
Write-Host "Nexa Setup & QA Manager - $Url"
Write-Host "Data directory: $DataDirectory"
Write-Host "Ctrl+C stops the local server. Allow cleanup to complete."
if (!$NoBrowser) {
    $null = Start-Job -ScriptBlock {
        param($address)
        for ($attempt = 0; $attempt -lt 15; $attempt++) {
            Start-Sleep -Seconds 1
            try {
                $null = Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 -Uri $address
                Start-Process $address
                return
            } catch {}
        }
    } -ArgumentList $Url
}
Push-Location (Join-Path $Root "backend")
try {
    & $Python -m nexa_qa
} finally {
    Pop-Location
}
