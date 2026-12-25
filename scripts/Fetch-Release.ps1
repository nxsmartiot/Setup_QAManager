<#
.SYNOPSIS
Download explicitly named, authorized GitHub release assets to the local package inbox.
.DESCRIPTION
Uses the operator's authenticated GitHub CLI session. No token is stored in the manager.
This does NOT install or execute the downloaded assets; import their verified manifest in Software Packages.
#>
param(
    [Parameter(Mandatory=$true)][ValidatePattern('^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')][string]$Repository,
    [Parameter(Mandatory=$true)][ValidatePattern('^[A-Za-z0-9_.-]+$')][string]$Tag,
    [Parameter(Mandatory=$true)][string[]]$AssetNames,
    [string]$DataDirectory = "",
    [string]$Subfolder = ""
)
$ErrorActionPreference = "Stop"
if (!(Get-Command gh -ErrorAction SilentlyContinue)) { throw "Install the authorized GitHub CLI and authenticate using your approved account." }
if (!$DataDirectory) { $DataDirectory = Join-Path $env:LOCALAPPDATA "Nexa\QAManager" }
if (!$Subfolder) { $Subfolder = $Tag }
if ($Subfolder -notmatch '^[A-Za-z0-9_.-]+$' -or $Subfolder -in @('.','..')) { throw "Invalid inbox subfolder." }
foreach ($Asset in $AssetNames) {
    if ($Asset -notmatch '^[A-Za-z0-9][A-Za-z0-9_.-]+$' -or $Asset -in @('.','..')) { throw "Use exact safe artifact filenames, not wildcard patterns." }
}
$Inbox = Join-Path (Join-Path $DataDirectory "package-inbox") $Subfolder
if (Test-Path $Inbox) { throw "Destination already exists. Choose a new empty subfolder." }
New-Item -ItemType Directory -Path $Inbox -Force | Out-Null
foreach ($Asset in $AssetNames) {
    & gh release download $Tag --repo $Repository --pattern $Asset --dir $Inbox
    if ($LASTEXITCODE -ne 0 -or !(Test-Path (Join-Path $Inbox $Asset))) { throw "Release download incomplete. Do not import until all files and digests are independently verified." }
}
Write-Host "Downloaded to package inbox subfolder: $Subfolder"
Write-Host "Review the release and independently verify the manifest SHA-256 values in Setup & QA Manager. Nothing was installed."
