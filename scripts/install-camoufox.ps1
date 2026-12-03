# Cross-platform installer for Open Web Bridge + Camoufox on Windows x86_64 (PowerShell)
param(
  [string]$Mirror = $env:OWB_GITHUB_MIRROR
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

Write-Host "==> [1/4] Ensuring uv is available on Windows x86_64..."
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

Write-Host "==> [2/4] Installing camoufox[geoip] + websockets (Python 3.12 x86_64)..."
uv tool install --force --python 3.12 "camoufox[geoip]" --with websockets

$Candidates = @(
  "$env:APPDATA\uv\tools\camoufox\Scripts\python.exe",
  "$env:LOCALAPPDATA\uv\tools\camoufox\Scripts\python.exe",
  "$env:USERPROFILE\.local\share\uv\tools\camoufox\Scripts\python.exe"
)
$CamouPy = $Candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $CamouPy) {
  throw "Could not find uv camoufox python.exe in standard locations."
}

Write-Host "==> [3/4] Fetching Camoufox Windows x86_64 browser bundle & GeoIP DB..."
if ($Mirror) {
  & $CamouPy (Join-Path $RepoRoot "owb-camoufox\installer.py") --mirror $Mirror
} else {
  & $CamouPy (Join-Path $RepoRoot "owb-camoufox\installer.py")
}

Write-Host "==> [4/4] Installing Node dependencies..."
Push-Location $RepoRoot
try {
  npm install --no-audit --no-fund
} finally {
  Pop-Location
}

Write-Host ""
Write-Host "✓ Open Web Bridge (Camoufox Windows x86_64 Edition) is ready!"
Write-Host "  Start Camoufox: node owb-daemon\src\cli.js camoufox start --profile default"
Write-Host "  Drive browser:  node owb-daemon\src\cli.js --cfx open https://example.com"
