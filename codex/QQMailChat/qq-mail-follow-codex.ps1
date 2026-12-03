# Manage the current user's scheduled listener that follows the Codex desktop process.
param(
    [Parameter(Mandatory)]
    [ValidateSet('Enable', 'Disable', 'Status')]
    [string]$Action,

    [string]$Python = 'python.exe'
)

$ErrorActionPreference = 'Stop'
$runtime = [IO.Path]::GetFullPath($PSScriptRoot)
$listener = Join-Path $runtime 'codex_qq_inbox.py'
$flag = Join-Path $runtime 'inbox-follow-codex.enabled'

# Separate scheduled tasks for separate Codex profiles, without putting mailbox data in task metadata.
$identity = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$key = [Text.Encoding]::UTF8.GetBytes($identity + '|' + $runtime.ToLowerInvariant())
$sha = [Security.Cryptography.SHA256]::Create()
try { $suffix = [BitConverter]::ToString($sha.ComputeHash($key)).Replace('-', '').Substring(0, 12) }
finally { $sha.Dispose() }
$name = "QQMailChat-FollowCodex-$suffix"
$task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue

if ($Action -eq 'Status') {
    if ($task -and (Test-Path -LiteralPath $flag) -and $task.State -ne 'Disabled') {
        "跟随 Codex 桌面端收信已启用（计划任务状态：$($task.State)）。"
    } else {
        '跟随 Codex 桌面端收信已关闭。'
    }
    return
}

if ($Action -eq 'Disable') {
    if (Test-Path -LiteralPath $flag) { Remove-Item -LiteralPath $flag }
    if ($task) { Disable-ScheduledTask -TaskName $name | Out-Null }
    '已关闭跟随启动。正在处理的来信结束后，跟随监听会退出。'
    return
}

if (-not (Test-Path -LiteralPath $listener) -or -not (Test-Path -LiteralPath (Join-Path $runtime 'inbox-settings.json'))) {
    throw '请先安装 QQMailChat 并配置收信邮箱。'
}

if (-not $task -or $task.State -ne 'Running') {
    $pythonExe = (& $Python -I -B -X utf8 -c 'import sys; print(sys.executable)')
    if ($LASTEXITCODE -ne 0 -or -not $pythonExe) { throw '未找到可运行的 Python。' }
    $pythonWindowless = Join-Path (Split-Path -Parent $pythonExe) 'pythonw.exe'
    if (-not (Test-Path -LiteralPath $pythonWindowless -PathType Leaf)) { throw 'Python 安装中缺少 pythonw.exe。' }

    $arguments = '-I -X utf8 -u "' + $listener + '" run --follow-desktop'
    $codex = Get-Command -Name 'codex.exe' -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($codex) { $arguments += ' --codex-executable "' + $codex.Source + '"' }
    $taskAction = New-ScheduledTaskAction -Execute $pythonWindowless -Argument $arguments -WorkingDirectory $runtime
    $triggers = @(
        (New-ScheduledTaskTrigger -AtLogOn -User $identity),
        (New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 1))
    )
    $principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
    Register-ScheduledTask -TaskName $name -Action $taskAction -Trigger $triggers -Principal $principal `
        -Settings $settings -Description 'Only receive QQMailChat mail while the Codex desktop is running.' -Force | Out-Null
}

[IO.File]::WriteAllText($flag, 'enabled')
Start-ScheduledTask -TaskName $name
'已启用跟随 Codex 桌面端收信。'
