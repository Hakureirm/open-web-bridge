# One-command rollback for Windows seats back to the backed-up legacy Chrome session.ps1.
param(
  [string]$ConfigPath = "C:\psh\camoufox-seat.json",
  [string]$SeatDir = "C:\psh\seat"
)

$ErrorActionPreference = "Continue"
$target = Join-Path $SeatDir "session.ps1"
$latestBackup = Get-ChildItem $SeatDir -Filter "session.ps1.bak-chrome-*" -ErrorAction SilentlyContinue |
  Sort-Object LastWriteTime -Descending | Select-Object -First 1

if (-not $latestBackup) {
  throw "No backup matching $SeatDir\session.ps1.bak-chrome-* found."
}

if (Test-Path $ConfigPath) {
  owb camoufox stop --config $ConfigPath --stop-daemon true 2>$null | Out-Null
}
Copy-Item -Force $latestBackup.FullName $target
Write-Host "OK: Restored $target from $($latestBackup.FullName)"
Write-Host "Restart scheduled task 'psh-seat-session' to resume legacy Chrome-for-Testing."
