# 注册 Windows 计划任务：每天 12:00:00 启动 auto_draw.py draw
# 脚本内部会精确等到 12:00:01 执行主抽奖，失败则 12:00:03 兜底重试
$ErrorActionPreference = "Stop"

# 优先用真实解释器路径（避免 WindowsApps 占位符在计划任务会话里失效）
$py = & python -c "import sys; print(sys.executable)" 2>$null
if (-not $py -or -not (Test-Path $py)) { $py = (Get-Command python).Source }
$script = Join-Path $PSScriptRoot "auto_draw.py"
$taskName = "BaiyeDailyDraw"

$action = New-ScheduledTaskAction -Execute $py `
    -Argument "`"$script`" draw" `
    -WorkingDirectory $PSScriptRoot

$trigger = New-ScheduledTaskTrigger -Daily -At "12:00:00"

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10)

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Host "已注册计划任务：$taskName（每天 12:00:00 触发 -> 12:00:01 抽奖，失败 12:00:03 兜底）"
Write-Host "查看任务：Get-ScheduledTask -TaskName $taskName"
Write-Host "取消任务：Unregister-ScheduledTask -TaskName $taskName -Confirm:`$false"
