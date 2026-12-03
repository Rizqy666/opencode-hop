# Stops the parallel TokenHarbor farm supervisor and its worker trees.
# The main farm worker (service-managed) is never touched.
$ErrorActionPreference = 'SilentlyContinue'

$par = Split-Path -Parent $MyInvocation.MyCommand.Path
$sups = Get-CimInstance Win32_Process |
  Where-Object {
    $_.Name -eq 'node.exe' -and
    $_.CommandLine -match 'supervisor\.mjs' -and
    $_.CommandLine -like "*$par*"
  }

if (-not $sups) { Write-Host 'supervisor not running'; exit 0 }

foreach ($s in $sups) {
  cmd /c ("taskkill /PID " + $s.ProcessId + " /T /F") | Out-Null
  Write-Host ('stopped supervisor pid ' + $s.ProcessId + ' (with its workers)')
}
Write-Host 'done'
