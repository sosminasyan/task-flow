#Requires -Version 5.1
<#
.SYNOPSIS
  Removes TaskFlow Guard: scheduled tasks, notifier autostart, program files.
  Backups and C:\ProgramData\TaskFlowGuard are NOT touched.
#>
[CmdletBinding()]
param(
    [string]$OriginalUserSid = '',
    [switch]$Elevated
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

$ProgDir = Join-Path $env:ProgramFiles 'TaskFlowGuard'
$DataDir = Join-Path $env:ProgramData 'TaskFlowGuard'
$RunValueName = 'TaskFlowGuardNotify'
$Tasks = @('TaskFlowGuard', 'TaskFlowGuard Watchdog', 'TaskFlowGuard Notify Start')

function Test-Admin {
    $p = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

if (-not (Test-Admin)) {
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $argList = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"",
                 '-OriginalUserSid', $sid, '-Elevated')
    Write-Host 'Administrator rights are required - please confirm the UAC prompt...'
    $proc = Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -Verb RunAs -ArgumentList $argList -Wait -PassThru
    exit $proc.ExitCode
}

$exitCode = 0
try {
    if (-not $OriginalUserSid) { $OriginalUserSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value }
    Write-Host '=== Removing the TaskFlow Guard backup guard ==='

    foreach ($t in $Tasks) {
        if (Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue) {
            Stop-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue
            Unregister-ScheduledTask -TaskName $t -Confirm:$false
            Write-Host "Task '$t' removed."
        }
    }

    # stop remaining guard / notifier processes (matched precisely by command line)
    $procs = @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" | Where-Object {
        $_.CommandLine -and (
            $_.CommandLine -like '*-m tfguard run*' -or
            $_.CommandLine -like '*-m tfguard watchdog*' -or
            $_.CommandLine -like '*\TaskFlowGuard\notify.pyw*')
    })
    foreach ($p in $procs) {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Host "Stopped process $($p.ProcessId)."
    }

    foreach ($root in @("Registry::HKEY_USERS\$OriginalUserSid", 'HKCU:')) {
        $runKey = "$root\Software\Microsoft\Windows\CurrentVersion\Run"
        if (Test-Path $runKey) {
            $val = (Get-Item $runKey).GetValue($RunValueName)
            if ($null -ne $val) {
                Remove-ItemProperty -Path $runKey -Name $RunValueName
                Write-Host 'Notification autostart removed.'
            }
        }
    }

    if (Test-Path -LiteralPath $ProgDir) {
        Start-Sleep -Seconds 1
        Remove-Item -LiteralPath $ProgDir -Recurse -Force
        Write-Host "Program removed: $ProgDir"
    }

    Write-Host ''
    Write-Host "RESULT: the backup guard is removed. Backups and state are kept ($DataDir and the '<Name> backups' folders)."
} catch {
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    $exitCode = 1
}
if ($Elevated) { Read-Host 'Press Enter to close this window' | Out-Null }
exit $exitCode
