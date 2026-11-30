param(
    [string]$TaskName = "AutoGame",
    [string]$ProjectDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path,
    [string]$TimesCsv = "",
    [string]$ConfigPath = "",
    [string]$UvPath = "",
    [switch]$List,
    [switch]$ListConfig,
    [switch]$Remove
)

$ErrorActionPreference = "Stop"
# Python 按 UTF-8 解码 stdout/stderr；显式设置以免使用系统默认代码页。
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding

$ProjectDir = (Resolve-Path $ProjectDir).Path
$existing = Get-ScheduledTask -TaskName $TaskName -TaskPath '\' -ErrorAction SilentlyContinue
if ($Remove) {
    if ($existing) { Unregister-ScheduledTask -TaskName $TaskName -TaskPath '\' -Confirm:$false }
    Write-Output '计划任务已移除。'
    exit 0
}
if ($List) {
    $times = @()
    if ($null -ne $existing) {
        $times = @($existing.Triggers | ForEach-Object {
            if ($_.StartBoundary) { ([datetime]$_.StartBoundary).ToString("HH:mm") }
        } | Where-Object { $_ } | Sort-Object -Unique)
    }
    ConvertTo-Json -InputObject @($times) -Compress
    exit 0
}

if ($ListConfig) {
    $result = @{
        enabled = $false; times = @(); program = ''; arguments = ''; working_directory = $ProjectDir
        wake_to_run = $true; run_on_battery = $true; execution_limit_hours = 2; multiple_instances = 'IgnoreNew'
    }
    if ($existing) {
        $result.enabled = $existing.State -ne 'Disabled'
        $result.times = @($existing.Triggers | ForEach-Object { if ($_.StartBoundary) { ([datetime]$_.StartBoundary).ToString('HH:mm') } } | Where-Object { $_ } | Sort-Object -Unique)
        if ($existing.Actions.Count -gt 0) {
            $result.program = [string]$existing.Actions[0].Execute
            $result.arguments = [string]$existing.Actions[0].Arguments
            $result.working_directory = [string]$existing.Actions[0].WorkingDirectory
        }
        if ($existing.Settings) {
            $result.wake_to_run = [bool]$existing.Settings.WakeToRun
            $result.run_on_battery = -not [bool]$existing.Settings.DisallowStartIfOnBatteries
            $result.execution_limit_hours = [Math]::Max(1, [int][Math]::Ceiling(([TimeSpan]$existing.Settings.ExecutionTimeLimit).TotalHours))
            $result.multiple_instances = [string]$existing.Settings.MultipleInstances
        }
    }
    ConvertTo-Json -InputObject $result -Compress
    exit 0
}

if ($ConfigPath) {
    $config = Get-Content -Raw -LiteralPath $ConfigPath -Encoding UTF8 | ConvertFrom-Json
    $times = @($config.times | Sort-Object -Unique)
    if ($times.Count -eq 0 -or @($times | Where-Object { $_ -notmatch '^(?:[01]\d|2[0-3]):[0-5]\d$' }).Count -gt 0) { throw 'Invalid daily trigger time.' }
    $exe = [string]$config.program
    if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { throw "Program or script does not exist: $exe" }
    $workingDirectory = [string]$config.working_directory
    if (-not (Test-Path -LiteralPath $workingDirectory -PathType Container)) { throw "Working directory does not exist: $workingDirectory" }
    $triggers = @($times | ForEach-Object {
        $hour, $minute = $_ -split ':'
        New-ScheduledTaskTrigger -Daily -At (Get-Date -Hour ([int]$hour) -Minute ([int]$minute) -Second 0)
    })
    $action = New-ScheduledTaskAction -Execute $exe -Argument ([string]$config.arguments) -WorkingDirectory $workingDirectory
    $limit = [int]$config.execution_limit_hours
    if ($limit -lt 1 -or $limit -gt 168) { throw 'Execution limit must be between 1 and 168 hours.' }
    $multiple = [string]$config.multiple_instances
    if ($multiple -notin @('IgnoreNew','StopExisting','Queue','Parallel')) { throw 'Invalid multiple-instance policy.' }
    $settings = New-ScheduledTaskSettingsSet `
        -WakeToRun:([bool]$config.wake_to_run) `
        -AllowStartIfOnBatteries:([bool]$config.run_on_battery) `
        -DontStopIfGoingOnBatteries:([bool]$config.run_on_battery) `
        -ExecutionTimeLimit (New-TimeSpan -Hours $limit) `
        -MultipleInstances $multiple
    if ($existing) {
        Set-ScheduledTask -TaskName $TaskName -TaskPath '\' -Action $action -Trigger $triggers -Settings $settings | Out-Null
    } else {
        $principal = New-ScheduledTaskPrincipal -UserId ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
        Register-ScheduledTask -TaskName $TaskName -TaskPath '\' -Action $action -Trigger $triggers -Settings $settings -Principal $principal | Out-Null
    }
    if ([bool]$config.enabled) { Enable-ScheduledTask -TaskName $TaskName -TaskPath '\' | Out-Null }
    else { Disable-ScheduledTask -TaskName $TaskName -TaskPath '\' | Out-Null }
    Write-Output '计划任务配置已更新。'
    exit 0
}

$uv = if ($UvPath -and (Test-Path $UvPath)) {
    $UvPath
} elseif ($env:MY_ENV -and (Test-Path (Join-Path $env:MY_ENV 'uv\uv.exe'))) {
    (Join-Path $env:MY_ENV 'uv\uv.exe')
} else {
    (Get-Command uv -ErrorAction Stop).Source
}

if ($existing -and [string]::IsNullOrWhiteSpace($TimesCsv)) {
    # 未从图形界面传入时间时，保留现有任务的全部触发器。
    $triggers = @($existing.Triggers)
    $times = @($triggers | ForEach-Object {
        if ($_.StartBoundary) { ([datetime]$_.StartBoundary).ToString("HH:mm") }
    } | Where-Object { $_ } | Sort-Object -Unique)
} else {
    if ([string]::IsNullOrWhiteSpace($TimesCsv)) { $TimesCsv = "07:00,19:00" }
    $times = @($TimesCsv -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    if ($times.Count -eq 0 -or @($times | Where-Object { $_ -notmatch '^(?:[01]\d|2[0-3]):[0-5]\d$' }).Count -gt 0) {
        throw "TimesCsv must contain one or more valid HH:mm values."
    }
    $times = @($times | Sort-Object -Unique)
    $triggers = @($times | ForEach-Object {
        $hour, $minute = $_ -split ':'
        New-ScheduledTaskTrigger -Daily -At (Get-Date -Hour ([int]$hour) -Minute ([int]$minute) -Second 0)
    })
}

$action = New-ScheduledTaskAction `
    -Execute $uv `
    -Argument "run python main.py -a -f -s" `
    -WorkingDirectory $ProjectDir

if ($null -ne $existing) {
    # 已存在任务时更新执行入口和触发时间，保留账户和其他设置。
    Set-ScheduledTask -TaskName $TaskName -TaskPath '\' -Action $action -Trigger $triggers | Out-Null
    Write-Output ("已更新 {0}：每日 {1} 执行 python main.py -a -f -s。" -f $TaskName, ($times -join ', '))
    exit 0
}

# 新电脑没有任务时，按页面提交的全部时间创建触发器。
$settings = New-ScheduledTaskSettingsSet `
    -WakeToRun `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2) `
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
    -Trigger $triggers `
    -Settings $settings `
    -Principal $principal `
    -Description ("Run AutoGame daily at {0}, waking the computer if asleep." -f ($times -join ', '))
$xml = $task | Export-ScheduledTask
$xml = $xml -replace '<MultipleInstancesPolicy>[^<]+</MultipleInstancesPolicy>', '<MultipleInstancesPolicy>StopExisting</MultipleInstancesPolicy>'
Register-ScheduledTask -TaskName $TaskName -TaskPath '\' -Xml $xml -Force | Out-Null
Write-Output ("已创建 {0}：每日 {1} 执行 python main.py -a -f -s。" -f $TaskName, ($times -join ', '))
