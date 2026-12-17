param(
    [string]$TaskName = "AutoGameAgent",
    [string]$ProjectDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path,
    [switch]$Install,
    [switch]$Remove,
    [switch]$Status
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding

$ProjectDir = (Resolve-Path $ProjectDir).Path
$launcherVbs = Join-Path $ProjectDir "scripts\launch-agent.vbs"
$wscriptExe = Join-Path $env:SystemRoot "System32\wscript.exe"
if (-not (Test-Path -LiteralPath $wscriptExe)) {
    $wscriptExe = "wscript.exe"
}
$targetArgs = "//B //NoLogo `"$launcherVbs`""
$existing = Get-ScheduledTask -TaskName $TaskName -TaskPath '\' -ErrorAction SilentlyContinue

if ($Status -or (-not $Install -and -not $Remove)) {
    $installed = $null -ne $existing
    $enabled = $false
    $target = ""
    if ($installed) {
        $enabled = $existing.State -ne 'Disabled'
        if ($existing.Actions.Count -gt 0) {
            $target = ("{0} {1}" -f $existing.Actions[0].Execute, $existing.Actions[0].Arguments).Trim()
        }
    }
    $result = @{
        installed = $installed
        enabled   = $enabled
        task_name = $TaskName
        target    = $target
        message   = if ($installed -and $enabled) { "已开启开机静默自启" } elseif ($installed) { "开机自启任务已禁用" } else { "未开启开机静默自启" }
    }
    ConvertTo-Json -InputObject $result -Compress
    exit 0
}

if ($Remove) {
    if ($existing) {
        Unregister-ScheduledTask -TaskName $TaskName -TaskPath '\' -Confirm:$false
    }
    $result = @{
        installed = $false
        enabled   = $false
        task_name = $TaskName
        target    = ""
        message   = "已取消后台 Agent 开机静默自启"
    }
    ConvertTo-Json -InputObject $result -Compress
    exit 0
}

if ($Install) {
    if (-not (Test-Path -LiteralPath $launcherVbs -PathType Leaf)) {
        throw "未找到后台 Agent 启动脚本：$launcherVbs"
    }
    $currentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $currentUser
    $action = New-ScheduledTaskAction `
        -Execute $wscriptExe `
        -Argument $targetArgs `
        -WorkingDirectory $ProjectDir
    $settings = New-ScheduledTaskSettingsSet `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
        -RestartCount 3 `
        -RestartInterval (New-TimeSpan -Minutes 1) `
        -MultipleInstances IgnoreNew
    $principal = New-ScheduledTaskPrincipal `
        -UserId $currentUser `
        -LogonType Interactive `
        -RunLevel Limited

    if ($existing) {
        Set-ScheduledTask `
            -TaskName $TaskName `
            -TaskPath '\' `
            -Action $action `
            -Trigger $trigger `
            -Settings $settings | Out-Null
        Enable-ScheduledTask -TaskName $TaskName -TaskPath '\' | Out-Null
    } else {
        Register-ScheduledTask `
            -TaskName $TaskName `
            -TaskPath '\' `
            -Action $action `
            -Trigger $trigger `
            -Settings $settings `
            -Principal $principal `
            -Description "Run AutoGame lightweight background Agent silently at user logon." `
            -Force | Out-Null
    }

    $result = @{
        installed = $true
        enabled   = $true
        task_name = $TaskName
        target    = "$wscriptExe $targetArgs"
        message   = "已开启后台 Agent 开机静默自启"
    }
    ConvertTo-Json -InputObject $result -Compress
    exit 0
}
