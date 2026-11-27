$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    Write-Host "Creating Python virtual environment..." -ForegroundColor Cyan
    python -m venv .venv
    & (Join-Path $PSScriptRoot ".venv\Scripts\pip.exe") install -r requirements.txt
}

$port = 8765
$busy = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if ($busy) {
    $port = 8787
}
$env:PULSELINK_PORT = "$port"

$lanIp = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object {
    $_.InterfaceAlias -notlike "*Loopback*" -and $_.IPAddress -ne "127.0.0.1" -and $_.IPAddress -notlike "169.254.*"
} | Select-Object -First 1 -ExpandProperty IPAddress)
if (-not $lanIp) { $lanIp = "127.0.0.1" }

Write-Host ""
Write-Host "===============================================" -ForegroundColor Cyan
Write-Host "  PhoneBox Web Agent is starting on port $port" -ForegroundColor Green
Write-Host "  Laptop Editor : http://127.0.0.1:${port}/"
Write-Host "  Mobile (USB)  : http://localhost:${port}/panel/"
Write-Host "  Mobile (Wi-Fi): http://${lanIp}:${port}/panel/"
Write-Host "===============================================" -ForegroundColor Cyan
Write-Host ""

Start-Job -ScriptBlock {
    param($p)
    Start-Sleep -Seconds 2
    Start-Process "http://127.0.0.1:${p}/"
} -ArgumentList $port | Out-Null

& $py -m uvicorn backend.main:app --host 0.0.0.0 --port $port
