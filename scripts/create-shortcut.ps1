param(
    [string]$ShortcutName = "游伴",
    [string]$ProjectDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path,
    [ValidateSet("Desktop", "StartMenu", "Project", "All")]
    [string]$Location = "Desktop",
    [string]$OutputPath = "",
    [switch]$Remove
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding

$ProjectDir = (Resolve-Path -LiteralPath $ProjectDir).Path
$mainScript = Join-Path $ProjectDir "main.py"
$launcherScript = Join-Path $ProjectDir "scripts\launch-desktop.vbs"
$iconPath = Join-Path $ProjectDir "autogame\desktop\ui\assets\autogame.ico"

function Resolve-TargetPaths {
    if ($OutputPath) {
        $resolved = $OutputPath
        if (-not $resolved.EndsWith(".lnk", [System.StringComparison]::OrdinalIgnoreCase)) {
            $resolved = "$resolved.lnk"
        }
        return @($resolved)
    }

    $desktopDir = [Environment]::GetFolderPath("Desktop")
    $startMenuDir = Join-Path ([Environment]::GetFolderPath("Programs")) "AutoGame"
    $fileName = "$ShortcutName.lnk"

    switch ($Location) {
        "Desktop"   { return @(Join-Path $desktopDir $fileName) }
        "StartMenu" { return @(Join-Path $startMenuDir $fileName) }
        "Project"   { return @(Join-Path $ProjectDir $fileName) }
        "All"       { return @((Join-Path $desktopDir $fileName), (Join-Path $startMenuDir $fileName)) }
    }
}

$targetPaths = @(Resolve-TargetPaths)

if ($Remove) {
    foreach ($lnkPath in $targetPaths) {
        if (Test-Path -LiteralPath $lnkPath) {
            Remove-Item -LiteralPath $lnkPath -Force
            Write-Output "已移除快捷方式：$lnkPath"
        }
    }
    exit 0
}

if (-not (Test-Path -LiteralPath $mainScript -PathType Leaf)) {
    throw "未找到入口脚本：$mainScript"
}
if (-not (Test-Path -LiteralPath $launcherScript -PathType Leaf)) {
    throw "未找到静默启动脚本：$launcherScript"
}

$pythonw = Join-Path $ProjectDir ".venv\Scripts\pythonw.exe"
if (-not (Test-Path -LiteralPath $pythonw -PathType Leaf)) {
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if (-not $cmd) {
        throw "未找到 .venv\Scripts\pythonw.exe，请先在项目目录执行 uv sync。"
    }
}

$wscriptPath = Join-Path $env:SystemRoot "System32\wscript.exe"
if (-not (Test-Path -LiteralPath $wscriptPath -PathType Leaf)) {
    throw "未找到系统组件：$wscriptPath"
}

function Invoke-ShellIconRefresh {
    try {
        if (-not ("AutoGame.ShellNotify" -as [type])) {
            Add-Type -Namespace "AutoGame" -Name "ShellNotify" -MemberDefinition @"
[System.Runtime.InteropServices.DllImport("shell32.dll", CharSet = System.Runtime.InteropServices.CharSet.Auto, SetLastError = true)]
public static extern void SHChangeNotify(uint wEventId, uint uFlags, System.IntPtr dwItem1, System.IntPtr dwItem2);
"@
        }
        [AutoGame.ShellNotify]::SHChangeNotify(0x08000000, 0x0000, [System.IntPtr]::Zero, [System.IntPtr]::Zero)
    } catch {
        # 刷新失败不影响快捷方式本身生效
    }
}

$shell = New-Object -ComObject WScript.Shell
try {
    foreach ($lnkPath in $targetPaths) {
        $parentDir = Split-Path -Parent $lnkPath
        if ($parentDir -and -not (Test-Path -LiteralPath $parentDir)) {
            New-Item -ItemType Directory -Path $parentDir -Force | Out-Null
        }

        $shortcut = $shell.CreateShortcut($lnkPath)
        $shortcut.TargetPath = $wscriptPath
        $shortcut.Arguments = "//B //NoLogo `"$launcherScript`""
        $shortcut.WorkingDirectory = $ProjectDir
        $shortcut.WindowStyle = 1
        $shortcut.Description = "游伴（AutoGame 桌面管理）"
        if (Test-Path -LiteralPath $iconPath -PathType Leaf) {
            $shortcut.IconLocation = "$iconPath,0"
        } else {
            Write-Warning "未找到应用图标：$iconPath"
        }
        $shortcut.Save()
        Write-Output "已创建快捷方式：$lnkPath"
    }
    Invoke-ShellIconRefresh
} finally {
    [System.Runtime.InteropServices.Marshal]::ReleaseComObject($shell) | Out-Null
}
