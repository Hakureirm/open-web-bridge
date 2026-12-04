# Cross-platform installer for Open Web Bridge + Camoufox on Windows x86_64 (PowerShell)
param(
  [string]$Mirror = $env:OWB_GITHUB_MIRROR,
  [string]$Proxy = $env:OWB_INSTALL_PROXY
)

$ErrorActionPreference = "Continue"
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
if ($Proxy) {
  $env:HTTP_PROXY = $Proxy
  $env:HTTPS_PROXY = $Proxy
  $env:ALL_PROXY = $Proxy
}
try {
  [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
} catch {}

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

function Invoke-Checked {
  param(
    [string]$Label,
    [scriptblock]$Action
  )
  $global:LASTEXITCODE = 0
  & $Action
  if ($LASTEXITCODE -ne 0) {
    throw "$Label failed with exit code $LASTEXITCODE"
  }
}

Write-Host "==> [1/4] Ensuring uv is available on Windows x86_64..."
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  if ($LASTEXITCODE -ne 0) {
    throw "Failed to install uv (exit code $LASTEXITCODE)"
  }
  $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

Write-Host "==> [2/4] Installing camoufox[geoip] + websockets (Python 3.12 x86_64)..."
Invoke-Checked "uv tool install camoufox" {
  uv tool install --force --python 3.12 "camoufox[geoip]" --with websockets
}

$Candidates = @(
  "$env:APPDATA\uv\tools\camoufox\Scripts\python.exe",
  "$env:LOCALAPPDATA\uv\tools\camoufox\Scripts\python.exe",
  "$env:USERPROFILE\.local\share\uv\tools\camoufox\Scripts\python.exe"
)
$CamouPy = $Candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $CamouPy) {
  throw "Could not find uv camoufox python.exe in standard locations."
}

Write-Host "==> [3/4] Fetching Camoufox Windows x86_64 browser bundle, fpgen model & GeoIP DB..."
Invoke-Checked "owb-camoufox installer.py" {
  $InstallerArgs = @((Join-Path $RepoRoot "owb-camoufox\installer.py"))
  if ($Mirror) { $InstallerArgs += @("--mirror", $Mirror) }
  if ($Proxy) { $InstallerArgs += @("--proxy", $Proxy) }
  & $CamouPy @InstallerArgs
}

Write-Host "==> [4/4] Installing Node dependencies..."
Push-Location $RepoRoot
try {
  Invoke-Checked "npm install" {
    npm install --no-audit --no-fund
  }
} finally {
  Pop-Location
}

Write-Host ""
Write-Host "OK: Open Web Bridge (Camoufox Windows x86_64 Edition) is ready!"
Write-Host "  Start Camoufox: node owb-daemon\src\cli.js camoufox start --profile default"
Write-Host "  Drive browser:  node owb-daemon\src\cli.js --cfx open https://example.com"
