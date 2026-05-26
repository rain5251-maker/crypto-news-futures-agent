param(
    [int]$Tail = 40
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$stateDir = Join-Path $root "workspace_results\\_binance_futures_bot"
$pidPath = Join-Path $stateDir "testnet_live_runner.pid"
$metaPath = Join-Path $stateDir "testnet_live_runner.json"

if (-not (Test-Path $metaPath)) {
    Write-Output "No runner metadata found."
    exit 0
}

$meta = Get-Content $metaPath -Raw | ConvertFrom-Json
$process = $null
if (Test-Path $pidPath) {
    $pidValue = (Get-Content $pidPath -Raw).Trim()
    if ($pidValue) {
        $process = Get-Process -Id ([int]$pidValue) -ErrorAction SilentlyContinue
    }
}

[ordered]@{
    pid = $meta.pid
    running = [bool]$process
    started_at = $meta.started_at
    interval_seconds = $meta.interval_seconds
    tickers = $meta.tickers
    stdout_log = $meta.stdout_log
    stderr_log = $meta.stderr_log
} | ConvertTo-Json -Depth 5 | Write-Output

if ($process -and (Test-Path $meta.stdout_log)) {
    Write-Output ""
    Write-Output "Last stdout lines:"
    Get-Content -Path $meta.stdout_log -Tail $Tail
}

if (Test-Path $meta.stderr_log) {
    $stderrText = Get-Content -Path $meta.stderr_log -Raw
    if ($stderrText -and $stderrText.Trim()) {
        Write-Output ""
        Write-Output "stderr:"
        Write-Output $stderrText
    }
}
