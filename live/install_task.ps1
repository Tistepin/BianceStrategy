# Register / remove a Windows scheduled task that runs the scan every day at 08:00.
#
#   powershell -ExecutionPolicy Bypass -File install_task.ps1
#   powershell -ExecutionPolicy Bypass -File install_task.ps1 -Uninstall
#
# No administrator rights needed (task is created for the current user).
# NOTE: keep this file ASCII-only - Windows PowerShell 5.1 misreads UTF-8 without BOM.

param(
    [string]$TaskName = "BianceDailySignal",
    [string]$RunAt = "08:00",
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot      # D:\Python\BianceStrategy
$python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $python) { $python = "C:\Users\Tistben\AppData\Local\Programs\Python\Python311\python.exe" }
if (-not (Test-Path $python)) { throw "python.exe not found. Fix the path in this script." }

if ($Uninstall) {
    cmd /c "schtasks /Delete /TN $TaskName /F >nul 2>&1"
    Write-Host "Removed task: $TaskName" -ForegroundColor Yellow
    exit 0
}

Write-Host "Python   : $python"
Write-Host "Work dir : $projectRoot"
Write-Host "Schedule : every day at $RunAt" -ForegroundColor Cyan


# WorkingDirectory matters: "-m live.run_daily" only resolves from the project root.
$action = New-ScheduledTaskAction -Execute $python -Argument "-m live.run_daily" -WorkingDirectory $projectRoot
$trigger = New-ScheduledTaskTrigger -Daily -At $RunAt
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 30) `
    -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal -Force | Out-Null

Write-Host ""
Write-Host "Task created: $TaskName" -ForegroundColor Green
schtasks /Query /TN $TaskName /FO LIST | Select-String -Pattern "TaskName|Next Run|Status"
Write-Host ""
Write-Host "Run it now: schtasks /Run /TN $TaskName" -ForegroundColor Cyan
Write-Host ('Or directly: cd "' + $projectRoot + '"; python -m live.run_daily') -ForegroundColor Cyan
