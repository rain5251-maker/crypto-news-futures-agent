param(
    [int]$IntervalSeconds = 300,
    [string[]]$Tickers = @("BTC-USD", "ETH-USD", "SOL-USD")
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$logsDir = Join-Path $root "workspace_results\\_binance_futures_bot\\runner_logs"
$stateDir = Join-Path $root "workspace_results\\_binance_futures_bot"
$pidPath = Join-Path $stateDir "testnet_live_runner.pid"
$metaPath = Join-Path $stateDir "testnet_live_runner.json"

New-Item -ItemType Directory -Force -Path $logsDir | Out-Null
New-Item -ItemType Directory -Force -Path $stateDir | Out-Null

if (Test-Path $pidPath) {
    $existingPid = (Get-Content $pidPath -Raw).Trim()
    if ($existingPid) {
        $existing = Get-Process -Id ([int]$existingPid) -ErrorAction SilentlyContinue
        if ($existing) {
            Write-Output "Runner already active with PID $existingPid"
            exit 0
        }
    }
}

$timestamp = Get-Date -Format "yyyyMMdd-HHmmss"
$stdoutPath = Join-Path $logsDir "live-bot-$timestamp.out.log"
$stderrPath = Join-Path $logsDir "live-bot-$timestamp.err.log"

$pythonExe = if (Test-Path (Join-Path $root ".venv\\Scripts\\python.exe")) {
    Join-Path $root ".venv\\Scripts\\python.exe"
} else {
    "python"
}

$argumentList = @(
    "-u",
    "futures_agent_workbench.py",
    "bot",
    "--tickers"
) + $Tickers + @(
    "--decision-mode", "aihf",
    "--mode", "live",
    "--network", "testnet",
    "--cooldown-minutes", "5",
    "--interval-seconds", $IntervalSeconds.ToString()
)

$process = Start-Process `
    -FilePath $pythonExe `
    -ArgumentList $argumentList `
    -WorkingDirectory $root `
    -RedirectStandardOutput $stdoutPath `
    -RedirectStandardError $stderrPath `
    -PassThru `
    -WindowStyle Hidden

Set-Content -Path $pidPath -Value $process.Id -NoNewline

$metadata = [ordered]@{
    pid = $process.Id
    started_at = (Get-Date).ToString("s")
    interval_seconds = $IntervalSeconds
    tickers = $Tickers
    stdout_log = $stdoutPath
    stderr_log = $stderrPath
    working_directory = $root
}

$metadata | ConvertTo-Json -Depth 5 | Set-Content -Path $metaPath -Encoding UTF8

Write-Output "Started testnet live bot with PID $($process.Id)"
Write-Output "stdout: $stdoutPath"
Write-Output "stderr: $stderrPath"
