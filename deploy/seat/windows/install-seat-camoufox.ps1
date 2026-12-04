# One-command idempotent Windows x86_64 seat installer for Camoufox + Open Web Bridge.
# Designed for PSH Windows seats (e.g., mkt-03 / template 693) and standalone Windows hosts.
#
# Example (drop-in replacement on default port 43917):
#   pwsh -ExecutionPolicy Bypass -File .\install-seat-camoufox.ps1 `
#     -Profile "emily-mkt-03" `
#     -Proxy "socks5://127.0.0.1:2080" `
#     -GeoIP `
#     -Port 43917 `
#     -Mirror "https://gh-proxy.com/" `
#     -ReplaceSession
param(
  [string]$Profile = "default-seat",
  [int]$Port = 43917,
  [string]$Proxy = "",
  [switch]$GeoIP,
  [string]$Headless = "false",
  [string]$Locale = "en-US",
  [string]$Window = "1440x900",
  [string]$Mirror = "https://gh-proxy.com/",
  [string]$InstallProxy = "",
  [string]$InstallRoot = "C:\psh\owb-camoufox",
  [string]$DataDir = "C:\psh\camoufox-data",
  [string]$ConfigPath = "C:\psh\camoufox-seat.json",
  [switch]$ReplaceSession,
  [switch]$SkipVerify
)

$ErrorActionPreference = "Continue"
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}

function Invoke-Checked([string]$Label, [scriptblock]$Action) {
  $global:LASTEXITCODE = 0
  & $Action
  if ($LASTEXITCODE -ne 0) { throw "$Label failed (exit=$LASTEXITCODE)" }
}

$RepoSource = (Resolve-Path (Join-Path $PSScriptRoot "..\..\..")).Path
Write-Host "==> [1/6] Staging Open Web Bridge (Camoufox Edition) into $InstallRoot..."
New-Item -ItemType Directory -Force $InstallRoot | Out-Null
New-Item -ItemType Directory -Force $DataDir | Out-Null

if ((Resolve-Path $InstallRoot).Path -ne $RepoSource) {
  foreach ($item in @("package.json", "package-lock.json", "owb-daemon", "owb-camoufox", "owb-extension", "owb-skills", "scripts", "deploy")) {
    $src = Join-Path $RepoSource $item
    if (Test-Path $src) {
      $dst = Join-Path $InstallRoot $item
      if (Test-Path $dst) { Remove-Item -Recurse -Force $dst }
      Copy-Item -Recurse -Force $src $dst
    }
  }
  if (Test-Path (Join-Path $RepoSource "node_modules")) {
    $dstNm = Join-Path $InstallRoot "node_modules"
    if (Test-Path $dstNm) { Remove-Item -Recurse -Force $dstNm }
    Copy-Item -Recurse -Force (Join-Path $RepoSource "node_modules") $dstNm
  }
}

Write-Host "==> [2/6] Installing Camoufox browser binary, fpgen model & GeoIP DB..."
$InstallArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", (Join-Path $InstallRoot "scripts\install-camoufox.ps1"))
if ($Mirror) { $InstallArgs += @("-Mirror", $Mirror) }
if ($InstallProxy) { $InstallArgs += @("-Proxy", $InstallProxy) }
Invoke-Checked "install-camoufox.ps1" { & powershell @InstallArgs }

Write-Host "==> [3/6] Installing global owb / owb-cfx CLI from $InstallRoot..."
Push-Location $InstallRoot
try {
  Invoke-Checked "npm link" { npm link --no-audit --no-fund }
} finally {
  Pop-Location
}

Write-Host "==> [4/6] Writing declarative seat config to $ConfigPath..."
$headlessVal = switch ($Headless.ToLower()) {
  "true" { $true }
  "false" { $false }
  default { $Headless }
}
$seatCfg = [ordered]@{
  schemaVersion = 1
  profile       = $Profile
  port          = $Port
  dataDir       = $DataDir
  os            = "windows"
  headless      = $headlessVal
  locale        = $Locale
  window        = $Window
  proxy         = $Proxy
  geoip         = [bool]($GeoIP.IsPresent -or [bool]$Proxy)
  humanize      = $true
  humanizeMax   = 1.6
  blockWebrtc   = $false
  startUrl      = "about:blank"
  installMirror = $Mirror
  installProxy  = $InstallProxy
}
$cfgDir = Split-Path -Parent $ConfigPath
if ($cfgDir) { New-Item -ItemType Directory -Force $cfgDir | Out-Null }
($seatCfg | ConvertTo-Json -Depth 5) + "`n" | Set-Content -Path $ConfigPath -Encoding utf8

Write-Host "==> [5/6] Updating agent skill & optional seat session.ps1 replacement..."
$cliJs = Join-Path $InstallRoot "owb-daemon\src\cli.js"
& node $cliJs skill install 2>$null | Out-Null

if ($ReplaceSession) {
  $seatDir = "C:\psh\seat"
  $targetSession = Join-Path $seatDir "session.ps1"
  if (Test-Path $targetSession) {
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $backup = "$targetSession.bak-chrome-$stamp"
    Copy-Item -Force $targetSession $backup
    Write-Host "    Backed up legacy Chrome session.ps1 -> $backup"
  }
  New-Item -ItemType Directory -Force $seatDir | Out-Null
  Copy-Item -Force (Join-Path $PSScriptRoot "session.camoufox.ps1") $targetSession
  Write-Host "    Installed Camoufox session.ps1 -> $targetSession"
  Write-Host "    NOTE: Stop existing chrome.exe (9224) and legacy owb-daemon before restarting psh-seat-session."
}

if (-not $SkipVerify) {
  # The probe runs on a free scratch port with a throwaway profile: the browser and owb-daemon that
  # serve the seat port (Chrome and its extension before the switch) are never contacted or stopped,
  # and the seat profile is never opened headless.
  $probePort = [int](& node -e "const s=require('net').createServer();s.listen(0,'127.0.0.1',()=>{console.log(s.address().port);s.close()})")
  $probeProfile = "owb-install-probe-$(Get-Date -Format yyyyMMddHHmmss)"
  Write-Host "==> [6/6] Verifying stealth boot & health on scratch port $probePort (headless probe, throwaway profile)..."
  try {
    Invoke-Checked "camoufox ensure" { & node $cliJs --port $probePort camoufox ensure --config $ConfigPath --profile $probeProfile --headless true }
    Invoke-Checked "camoufox health" { & node $cliJs --port $probePort camoufox health --config $ConfigPath --profile $probeProfile --verify-stealth true }
  } finally {
    & node $cliJs --port $probePort camoufox stop --config $ConfigPath --stop-daemon true | Out-Null
    foreach ($leftover in @((Join-Path $DataDir "profiles\$probeProfile"), (Join-Path $DataDir "work-$probePort"))) {
      for ($i = 0; $i -lt 10 -and (Test-Path $leftover); $i++) {
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $leftover
        if (Test-Path $leftover) { Start-Sleep -Seconds 1 }
      }
    }
  }
}

Write-Host ""
Write-Host "OK: Windows seat Camoufox + Open Web Bridge installed!"
Write-Host "  Config:  $ConfigPath"
Write-Host "  Ensure:  owb camoufox ensure --config `"$ConfigPath`""
Write-Host "  Health:  owb camoufox health --config `"$ConfigPath`" --verify-stealth true"
