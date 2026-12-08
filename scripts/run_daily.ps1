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
$DailyExit = $LASTEXITCODE
# Analysis extras: a failure here is logged but does not mark the daily run as failed.
$ErrorActionPreference = "Continue"
& $Python -m rate_odds score *>&1 | Tee-Object -FilePath $Log -Append
& $Python -m rate_odds leadlag --days 10 *>&1 | Tee-Object -FilePath $Log -Append
exit $DailyExit
