#Requires -Version 5.1
<#
.SYNOPSIS
  Installs the JARVIS desktop shell (tray icon, background start, autostart).

.DESCRIPTION
  Run .\install.ps1 first: this script reuses its .venv. It installs the tray
  extras, creates a Start Menu shortcut, and optionally registers JARVIS to
  start with Windows. It never edits the firewall, never stores credentials,
  and never disables authentication.

.EXAMPLE
  .\desktop\install.ps1
  .\desktop\install.ps1 -Autostart -Port 8000
#>
[CmdletBinding()]
param(
    [int]$Port = 8000,
    [switch]$Autostart,
    [switch]$SkipShortcut
)

$ErrorActionPreference = "Stop"
$desktop = Split-Path -Parent $MyInvocation.MyCommand.Path
$root = Split-Path -Parent $desktop
$venvPython = Join-Path $root ".venv\Scripts\python.exe"

Write-Host ""
Write-Host "  JARVIS desktop installer" -ForegroundColor Cyan
Write-Host "  ------------------------" -ForegroundColor DarkCyan

if (-not (Test-Path $venvPython)) {
    throw "No .venv found. Run .\install.ps1 in the repository root first."
}

Write-Host "[1/3] Installing tray dependencies" -ForegroundColor Yellow
& $venvPython -m pip install -r (Join-Path $desktop "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Tray dependency installation failed." }

if (-not $SkipShortcut) {
    Write-Host "[2/3] Creating a Start Menu shortcut" -ForegroundColor Yellow
    $pythonw = Join-Path $root ".venv\Scripts\pythonw.exe"
    if (-not (Test-Path $pythonw)) { $pythonw = $venvPython }
    $tray = Join-Path $desktop "jarvis_tray.py"
    $programs = [Environment]::GetFolderPath("Programs")
    $linkPath = Join-Path $programs "JARVIS.lnk"
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($linkPath)
    $shortcut.TargetPath = $pythonw
    $shortcut.Arguments = "`"$tray`" --port $Port --minimized"
    $shortcut.WorkingDirectory = $root
    $shortcut.Description = "JARVIS personal AI operating system"
    $shortcut.Save()
    Write-Host "      $linkPath" -ForegroundColor Green
} else {
    Write-Host "[2/3] Skipping shortcut (-SkipShortcut)" -ForegroundColor DarkGray
}

if ($Autostart) {
    Write-Host "[3/3] Registering start with Windows" -ForegroundColor Yellow
    & $venvPython $tray --install-autostart
} else {
    Write-Host "[3/3] Autostart not enabled (use the tray menu or -Autostart)" -ForegroundColor DarkGray
}

Write-Host ""
Write-Host "Done. Start it from the Start Menu (JARVIS) or:" -ForegroundColor Green
Write-Host "  .\.venv\Scripts\python.exe desktop\jarvis_tray.py --port $Port"
Write-Host ""
Write-Host "First run:" -ForegroundColor Cyan
Write-Host "  1. The HUD opens at http://127.0.0.1:$Port"
Write-Host "  2. Enroll your voice (2-5 recordings) from the Voice panel"
Write-Host "  3. Pair your phone: Devices -> Show pairing QR"
Write-Host ""
