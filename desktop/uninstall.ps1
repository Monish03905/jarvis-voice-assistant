#Requires -Version 5.1
<#
.SYNOPSIS
  Removes the JARVIS desktop shell (shortcut and Windows startup entry).

.DESCRIPTION
  Keeps your .env, memory database, voiceprint and task history by default.
  Use -Purge to also delete the .venv and logs. Nothing in data\ is removed
  unless you pass -PurgeData explicitly.
#>
[CmdletBinding()]
param(
    [switch]$Purge,
    [switch]$PurgeData
)

$ErrorActionPreference = "Stop"
$desktop = Split-Path -Parent $MyInvocation.MyCommand.Path
$root = Split-Path -Parent $desktop
$venvPython = Join-Path $root ".venv\Scripts\python.exe"

Write-Host "Removing JARVIS desktop entries..." -ForegroundColor Cyan

$linkPath = Join-Path ([Environment]::GetFolderPath("Programs")) "JARVIS.lnk"
if (Test-Path $linkPath) {
    Remove-Item $linkPath -Force
    Write-Host "  Removed $linkPath" -ForegroundColor Green
}

if (Test-Path $venvPython) {
    & $venvPython (Join-Path $desktop "jarvis_tray.py") --remove-autostart
}

if ($Purge) {
    Write-Host "Removing .venv and logs (-Purge)..." -ForegroundColor Yellow
    if (Test-Path (Join-Path $root ".venv")) { Remove-Item (Join-Path $root ".venv") -Recurse -Force }
    if (Test-Path (Join-Path $root "logs")) { Remove-Item (Join-Path $root "logs") -Recurse -Force }
}

if ($PurgeData) {
    Write-Warning "Deleting data\ (memory database, voiceprint, task history)."
    if (Test-Path (Join-Path $root "data")) { Remove-Item (Join-Path $root "data") -Recurse -Force }
}

Write-Host "Done. Configuration (.env) is left in place." -ForegroundColor Green
