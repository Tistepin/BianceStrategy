<#
.SYNOPSIS
    注册 / 卸载 Windows 计划任务，让信号扫描每天自动跑。

.DESCRIPTION
    默认每天 08:00 跑一次 python -m live.run_daily。
    任务装在你自己的账户下，不需要管理员权限。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File install_task.ps1
    powershell -ExecutionPolicy Bypass -File install_task.ps1 -RunAt 08:05
    powershell -ExecutionPolicy Bypass -File install_task.ps1 -Uninstall

.NOTES
    本文件必须保持纯 ASCII —— Windows PowerShell 5.1 读 UTF-8 无 BOM 的中文会乱码报错。
#>

param(
    [string]$TaskName = "BianceDailySignal",   # 任务名，卸载时也用它
    [string]$RunAt = "08:00",                  # 每天几点跑
    [switch]$Uninstall                         # 加上就是卸载
)

$ErrorActionPreference = "Stop"

# ---- 1. 定位项目根（本脚本在 live\ 下，上一级就是项目根）----
$projectRoot = Split-Path -Parent $PSScriptRoot

# ---- 2. 找 python.exe：先看 PATH，找不到用写死的绝对路径 ----
$python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $python) { $python = "C:\Users\Tistben\AppData\Local\Programs\Python\Python311\python.exe" }
if (-not (Test-Path $python)) { throw "python.exe not found. Fix the path in this script." }

if ($Uninstall) {
    # 卸载：删掉任务即可（不会删任何数据文件）
    cmd /c "schtasks /Delete /TN $TaskName /F >nul 2>&1"
    Write-Host "Removed task: $TaskName" -ForegroundColor Yellow
    exit 0
}

Write-Host "Python   : $python"
Write-Host "Work dir : $projectRoot"
Write-Host "Schedule : every day at $RunAt" -ForegroundColor Cyan

# ---- 3. 组装任务三要素：动作 / 触发器 / 设置 ----
# 动作关键：必须指定 WorkingDirectory，否则 "-m live.run_daily" 找不到 live 包
$action = New-ScheduledTaskAction -Execute $python -Argument "-m live.run_daily" `
    -WorkingDirectory $projectRoot

# 触发器：每天到点
$trigger = New-ScheduledTaskTrigger -Daily -At $RunAt

# 设置：
#   StartWhenAvailable        错过时间点（比如关机）后，开机补跑一次
#   AllowStartIfOnBatteries   笔记本用电池也跑
#   ExecutionTimeLimit        超过 30 分钟强制结束，防止卡死
#   MultipleInstances         已经在跑就不重复启动
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 30) `
    -MultipleInstances IgnoreNew

# 以当前用户身份、交互模式运行（锁屏也能跑；注销后不跑）
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

# ---- 4. 注册（-Force 表示已存在就覆盖）----
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal -Force | Out-Null

Write-Host ""
Write-Host "Task created: $TaskName" -ForegroundColor Green

# ---- 5. 回显状态，确认真的装上了 ----
schtasks /Query /TN $TaskName /FO LIST | Select-String -Pattern "TaskName|Next Run|Status"
Write-Host ""
Write-Host "Run it now: schtasks /Run /TN $TaskName" -ForegroundColor Cyan
Write-Host ('Or directly: cd "' + $projectRoot + '"; python -m live.run_daily') -ForegroundColor Cyan
