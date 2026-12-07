# Daily run: fetch, derive, write gaps. Logs to data\logs\. Called by Task Scheduler.
$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Repo ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { $Python = Join-Path $Repo "venv\Scripts\python.exe" }
if (-not (Test-Path $Python)) { throw "No virtualenv found at .venv or venv in $Repo" }

$LogDir = Join-Path $Repo "data\logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$Log = Join-Path $LogDir ("daily_{0}.log" -f (Get-Date -Format "yyyy-MM-dd"))

Set-Location $Repo
& $Python -m rate_odds daily *>&1 | Tee-Object -FilePath $Log -Append
exit $LASTEXITCODE
