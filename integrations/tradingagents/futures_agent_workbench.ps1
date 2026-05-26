param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$ArgsList
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (Test-Path ".venv\Scripts\python.exe") {
    & ".venv\Scripts\python.exe" ".\futures_agent_workbench.py" @ArgsList
} else {
    python ".\futures_agent_workbench.py" @ArgsList
}
