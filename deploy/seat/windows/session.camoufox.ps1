# PSH Windows seat (Camoufox + Open Web Bridge Edition)
# Drop-in replacement for C:\psh\seat\session.ps1 (template 693).
# Preserves Selkies (3000) and cua-driver untouched, and replaces Chrome-for-Testing (9224) +
# legacy OWB daemon with declarative Camoufox (`C:\psh\camoufox-seat.json`) on port 43917.
$ErrorActionPreference = 'Continue'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

$root = 'C:\psh'
$logs = Join-Path $root 'logs'
New-Item -ItemType Directory -Force $logs | Out-Null

$seatConfig = Join-Path $root 'camoufox-seat.json'
$owbCliCandidates = @(
  (Join-Path $root 'owb-camoufox\owb-daemon\src\cli.js'),
  (Join-Path $env:APPDATA 'npm\node_modules\open-web-bridge\owb-daemon\src\cli.js')
)
$owbCli = $owbCliCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
$nodeExe = (Get-Command node -ErrorAction SilentlyContinue).Source
if (-not $nodeExe) { $nodeExe = Join-Path $env:ProgramFiles 'nodejs\node.exe' }
$cua = Get-ChildItem (Join-Path $root 'cua') -Recurse -Filter cua-driver.exe -ErrorAction SilentlyContinue | Select-Object -First 1

function Test-Port([int]$port) {
  [bool](Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)
}
function Start-Hidden([string]$file, [string]$arguments, [string]$log) {
  Start-Process -FilePath $file -ArgumentList $arguments -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $logs "$log.out") -RedirectStandardError (Join-Path $logs "$log.err")
}

$selkiesWaiting = $null
while ($true) {
  # 1. Desktop streaming (Selkies on loopback 3000) — identical to template 693
  if (Test-Port 3000) {
    $selkiesWaiting = $null
  } else {
    $running = @(Get-Process SelkiesWin -ErrorAction SilentlyContinue)
    if ($running.Count -gt 0) {
      if ($null -eq $selkiesWaiting) { $selkiesWaiting = Get-Date }
      elseif (((Get-Date) - $selkiesWaiting).TotalSeconds -gt 600) { $running | Stop-Process -Force; $running = @() }
    }
    if ($running.Count -eq 0) {
      $selkiesExe = Join-Path $root 'selkies\SelkiesWin.exe'
      if (Test-Path $selkiesExe) {
        $extra = if (Test-Path (Join-Path $root 'selkies\args.txt')) { (Get-Content -Raw (Join-Path $root 'selkies\args.txt')).Trim() } else { '' }
        Start-Hidden $selkiesExe "--bind 127.0.0.1 --port 3000 --web C:/psh/selkies/web --settings C:/psh/selkies/server_settings.json --log C:/psh/logs/selkies.log --resize $extra" 'selkies'
        $selkiesWaiting = Get-Date
      }
    }
  }

  # 2. Desktop automation daemon (cua-driver) — identical to template 693
  if ($cua -and -not (Get-Process cua-driver -ErrorAction SilentlyContinue)) {
    Start-Hidden $cua.FullName 'serve --grant existing-profile' 'cua-driver'
  }

  # 3. Seat browser + OWB daemon (Camoufox driven by C:\psh\camoufox-seat.json)
  # Idempotent: exits in <150ms as noop when daemon + Camoufox bridge are healthy;
  # cleanly restarts either component if crashed.
  if ($owbCli -and (Test-Path $seatConfig) -and (Test-Path $nodeExe)) {
    try {
      & $nodeExe $owbCli camoufox ensure --config $seatConfig --compact true 1>> (Join-Path $logs 'camoufox-ensure.log') 2>&1
    } catch {
      "$(Get-Date -Format s) ensure error: $_" | Out-File -Append (Join-Path $logs 'camoufox-ensure.log') -Encoding utf8
    }
  }

  Start-Sleep -Seconds 15
}
