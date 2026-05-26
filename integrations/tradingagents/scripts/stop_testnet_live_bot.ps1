$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$stateDir = Join-Path $root "workspace_results\\_binance_futures_bot"
$pidPath = Join-Path $stateDir "testnet_live_runner.pid"
$metaPath = Join-Path $stateDir "testnet_live_runner.json"

if (-not (Test-Path $pidPath)) {
    Write-Output "No runner PID file found."
    exit 0
}

$pidValue = (Get-Content $pidPath -Raw).Trim()
if (-not $pidValue) {
    Write-Output "Runner PID file is empty."
    exit 0
}

$process = Get-Process -Id ([int]$pidValue) -ErrorAction SilentlyContinue
if ($process) {
    Stop-Process -Id $process.Id -Force
    Write-Output "Stopped runner PID $($process.Id)"
} else {
    Write-Output "Runner PID $pidValue is not active."
}

Remove-Item -LiteralPath $pidPath -Force -ErrorAction SilentlyContinue
if (Test-Path $metaPath) {
    Write-Output "Runner metadata preserved at $metaPath"
}
