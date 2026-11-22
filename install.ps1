#Requires -Version 5.1
<#
.SYNOPSIS
  One-command JARVIS installer for Windows.

.DESCRIPTION
  Creates .venv, installs Python dependencies, seeds .env, and builds the HUD
  when npm is available. Safe to re-run: existing .env and .venv are kept.

.EXAMPLE
  .\install.ps1
  .\install.ps1 -SkipFrontend
#>
[CmdletBinding()]
param(
    [switch]$SkipFrontend
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

Write-Host ""
Write-Host "  J.A.R.V.I.S. installer" -ForegroundColor Cyan
Write-Host "  ----------------------" -ForegroundColor DarkCyan
Write-Host ""

$python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $python) {
    throw "Python 3.10+ is required. Install it from https://www.python.org/downloads/ and enable 'Add python.exe to PATH'."
}
$pyVersion = & python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
if ([version]$pyVersion -lt [version]"3.10") {
    throw "Python 3.10+ is required (found $pyVersion)."
}
Write-Host "[1/5] Python $pyVersion detected" -ForegroundColor Green

$venvPython = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Host "[2/5] Creating .venv" -ForegroundColor Yellow
    & python -m venv .venv
} else {
    Write-Host "[2/5] Reusing existing .venv" -ForegroundColor Green
}

Write-Host "[3/5] Installing Python dependencies (this can take a while)" -ForegroundColor Yellow
& $venvPython -m pip install --upgrade pip --quiet
& $venvPython -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "[4/5] Created .env from .env.example - add your keys when ready" -ForegroundColor Yellow
} else {
    Write-Host "[4/5] Keeping existing .env" -ForegroundColor Green
}

$buildIndex = Join-Path $root "frontend\build\index.html"
if ($SkipFrontend) {
    Write-Host "[5/5] Skipping HUD build (-SkipFrontend)" -ForegroundColor DarkGray
} elseif (Test-Path $buildIndex) {
    Write-Host "[5/5] HUD build already present" -ForegroundColor Green
} else {
    $npm = Get-Command npm -ErrorAction SilentlyContinue
    if ($npm) {
        Write-Host "[5/5] Building the HUD" -ForegroundColor Yellow
        Push-Location frontend
        try {
            if (Test-Path "package-lock.json") { npm ci } else { npm install }
            $env:CI = "false"
            npm run build
        } finally {
            Pop-Location
        }
        if ($LASTEXITCODE -ne 0) { Write-Warning "Frontend build failed; the backend API still runs." }
    } else {
        Write-Warning "[5/5] npm not found. Install Node 18+ and run 'npm run build' in frontend\ to get the HUD."
    }
}

Write-Host ""
Write-Host "Install complete." -ForegroundColor Cyan
Write-Host "Start JARVIS with:" -ForegroundColor White
Write-Host "  .\.venv\Scripts\python.exe start.py" -ForegroundColor Green
Write-Host "Then open http://127.0.0.1:8000 and enroll your voice." -ForegroundColor White
Write-Host ""
