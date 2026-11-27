<#
.SYNOPSIS
Installs (via winget if missing) or guides LibreHardwareMonitor setup for real CPU/GPU temperatures on Windows.
#>
$ErrorActionPreference = "Stop"

$lhmExe = @(
    "$env:ProgramFiles\LibreHardwareMonitor\LibreHardwareMonitor.exe",
    "$env:LOCALAPPDATA\Programs\LibreHardwareMonitor\LibreHardwareMonitor.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1

if (-not $lhmExe) {
    $cmd = Get-Command "LibreHardwareMonitor.exe" -ErrorAction SilentlyContinue
    if ($cmd) { $lhmExe = $cmd.Source }
}

if (-not $lhmExe) {
    Write-Host "LibreHardwareMonitor was not found. Installing via winget..." -ForegroundColor Cyan
    winget install --id LibreHardwareMonitor.LibreHardwareMonitor --accept-package-agreements --accept-source-agreements
}

Write-Host ""
Write-Host "Next steps:" -ForegroundColor Green
Write-Host "1. Launch LibreHardwareMonitor as Administrator."
Write-Host "2. In LibreHardwareMonitor, enable: Options -> Remote Web Server -> Run (port 8085)."
Write-Host "3. PhoneBox will automatically detect live CPU & GPU temperatures!"
