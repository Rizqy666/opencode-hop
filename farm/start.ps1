# Starts the parallel TokenHarbor farm supervisor (one worker per WARP HTTP proxy).
# Safe to run twice: exits if the supervisor is already alive.
$ErrorActionPreference = 'SilentlyContinue'

$par = Split-Path -Parent $MyInvocation.MyCommand.Path
$sup = Join-Path $par 'supervisor.mjs'

$alive = Get-CimInstance Win32_Process |
  Where-Object { $_.Name -eq 'node.exe' -and $_.CommandLine -match 'supervisor\.mjs' }

if ($alive) {
  Write-Host ('supervisor already running (pid ' + (($alive | ForEach-Object ProcessId) -join ',') + ')')
  exit 0
}

$node = (Get-Command node).Source
if (-not $node) { $node = 'C:\Program Files\nodejs\node.exe' }

$p = Start-Process -FilePath $node -ArgumentList @($sup) `
  -WorkingDirectory $par -WindowStyle Hidden `
  -RedirectStandardOutput (Join-Path $par 'sup.out.log') `
  -RedirectStandardError  (Join-Path $par 'sup.err.log') `
  -PassThru

Write-Host ('supervisor started (pid ' + $p.Id + ')')
