param(
    [string]$TaskName = "AutoGameAgent",
    [string]$ProjectDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path,
    [switch]$RemoveLegacyTimerTask
)

$ErrorActionPreference = "Stop"

if ($RemoveLegacyTimerTask) {
    if (Get-ScheduledTask -TaskName "AutoGame" -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName "AutoGame" -Confirm:$false
        Write-Host "已移除旧版定时计划任务: AutoGame"
    }
}

$uv = (Get-Command uv -ErrorAction Stop).Source
$action = New-ScheduledTaskAction `
    -Execute $uv `
    -Argument "run python -m pc.agent" `
    -WorkingDirectory $ProjectDir

# 登录桌面后自动拉起常驻 Agent（运行在当前用户交互式桌面 Session，不再由 Windows 定时调度）
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

$currentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal `
    -UserId $currentUser `
    -LogonType Interactive `
    -RunLevel Limited

$task = New-ScheduledTask `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Description "Start AutoGame PC interactive HTTP Agent at user logon (scheduled centrally by Hub)."

Register-ScheduledTask `
    -TaskName $TaskName `
    -InputObject $task `
    -Force

Write-Host "已注册登录自启任务: $TaskName（定时调度权已完全收口至 NAS 中枢端）"
