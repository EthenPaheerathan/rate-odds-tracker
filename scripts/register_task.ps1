# Registers a Windows Task Scheduler job: daily at 22:30 (machine local time; set Windows to UK time),
# runs if a start was missed (StartWhenAvailable). Run once from PowerShell:
#   powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1
param([string]$TaskName = "rate-odds-tracker daily", [string]$At = "22:30")
$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent $PSScriptRoot
$Script = Join-Path $Repo "scripts\run_daily.ps1"

$Action = New-ScheduledTaskAction -Execute "powershell.exe" `
  -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$Script`"" -WorkingDirectory $Repo
$Trigger = New-ScheduledTaskTrigger -Daily -At $At
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
  -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 1) -RunOnlyIfNetworkAvailable

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings `
  -Description "Measures prediction-market vs rates-market gaps for upcoming FOMC meetings." -Force
Write-Host "Registered '$TaskName' daily at $At (runs late if the machine was off)."
