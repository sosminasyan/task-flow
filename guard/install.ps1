#Requires -Version 5.1
<#
.SYNOPSIS
  Installs TaskFlow Guard (backup guard) for all users. Self-elevates via UAC.
.PARAMETER BackupRoot
  Root folder for "<Name> backups" folders (default C:\TaskFlowBackups).
  A folder on a different disk than your projects is recommended.
#>
[CmdletBinding()]
param(
    [string]$BackupRoot = 'C:\TaskFlowBackups',
    [string]$OriginalUserSid = '',
    [switch]$Elevated,
    [switch]$NoPause
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

$TaskName = 'TaskFlowGuard'
$WatchdogName = 'TaskFlowGuard Watchdog'
$NotifyStartName = 'TaskFlowGuard Notify Start'
$RunValueName = 'TaskFlowGuardNotify'
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProgDir = Join-Path $env:ProgramFiles 'TaskFlowGuard'
$DataDir = Join-Path $env:ProgramData 'TaskFlowGuard'
$Icacls = Join-Path $env:SystemRoot 'System32\icacls.exe'

function Test-Admin {
    $p = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Invoke-Icacls {
    param([string[]]$IcaclsArgs)
    & $Icacls @IcaclsArgs | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "icacls $($IcaclsArgs -join ' ') failed with exit code $LASTEXITCODE" }
}

function Find-SystemPython {
    $cands = New-Object System.Collections.Generic.List[string]
    $cands.Add((Join-Path $env:ProgramFiles 'Python311\python.exe'))
    foreach ($root in @('HKLM:\SOFTWARE\Python\PythonCore', 'HKLM:\SOFTWARE\WOW6432Node\Python\PythonCore')) {
        if (Test-Path $root) {
            foreach ($k in Get-ChildItem $root) {
                $ip = Join-Path $k.PSPath 'InstallPath'
                if (Test-Path $ip) {
                    $v = (Get-Item $ip).GetValue('')
                    if ($v) { $cands.Add((Join-Path $v 'python.exe')) }
                }
            }
        }
    }
    foreach ($c in @(Get-Command python.exe -All -ErrorAction SilentlyContinue)) { $cands.Add($c.Source) }
    $trusted = @($env:ProgramFiles)
    if (${env:ProgramFiles(x86)}) { $trusted += ${env:ProgramFiles(x86)} }
    foreach ($c in $cands) {
        if (-not $c -or -not (Test-Path -LiteralPath $c)) { continue }
        $full = (Resolve-Path -LiteralPath $c).Path
        if ($full -like '*\WindowsApps\*') { continue }
        # The guard runs as SYSTEM: the interpreter must live where only administrators can write.
        $ok = $false
        foreach ($t in $trusted) { if ($full.StartsWith($t + '\', [StringComparison]::OrdinalIgnoreCase)) { $ok = $true } }
        if (-not $ok) { Write-Warning "Skipping $full (not in Program Files - unsafe to run as SYSTEM)"; continue }
        $ver = & $full -E -s -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $ver -and ([version]$ver -ge [version]'3.11')) { return $full }
    }
    return $null
}

# ------------------------------------------------------------------ self-elevation
if (-not (Test-Admin)) {
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $argList = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"",
                 '-BackupRoot', "`"$BackupRoot`"", '-OriginalUserSid', $sid, '-Elevated')
    if ($NoPause) { $argList += '-NoPause' }
    Write-Host 'Administrator rights are required - please confirm the UAC prompt...'
    $ps = Join-Path $PSHOME 'powershell.exe'
    $proc = Start-Process -FilePath $ps -Verb RunAs -ArgumentList $argList -Wait -PassThru
    if ($proc.ExitCode -ne 0) {
        Write-Host "Installation failed (exit code $($proc.ExitCode))."
        exit $proc.ExitCode
    }
    Write-Host 'Installation complete.'
    exit 0
}

$exitCode = 0
$LogFile = Join-Path $env:ProgramData 'TaskFlowGuard-install.log'
try { Start-Transcript -Path $LogFile -Force | Out-Null } catch { }
try {
    if (-not $OriginalUserSid) { $OriginalUserSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value }
    Write-Host '=== Installing the TaskFlow Guard backup guard ==='

    # 1. system python
    $Python = Find-SystemPython
    if (-not $Python) { throw 'No system-wide Python 3.11+ found in Program Files. Install it for all users.' }
    $Pythonw = Join-Path (Split-Path $Python) 'pythonw.exe'
    if (-not (Test-Path $Pythonw)) { throw "$Pythonw not found" }
    Write-Host "Python: $Python"

    foreach ($f in @('tfguard\__main__.py', 'notify.pyw', 'restore.py')) {
        if (-not (Test-Path (Join-Path $ScriptDir $f))) { throw "$f is missing from the installer folder" }
    }

    # stop a running guard (upgrade)
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 2
    }

    # 2. program files
    New-Item -ItemType Directory -Force -Path $ProgDir | Out-Null
    $pkgDst = Join-Path $ProgDir 'tfguard'
    if (Test-Path $pkgDst) { Remove-Item -LiteralPath $pkgDst -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $pkgDst | Out-Null
    Get-ChildItem -LiteralPath (Join-Path $ScriptDir 'tfguard') -Filter '*.py' -File |
        Copy-Item -Destination $pkgDst -Force
    Copy-Item -LiteralPath (Join-Path $ScriptDir 'notify.pyw') -Destination $ProgDir -Force
    Copy-Item -LiteralPath (Join-Path $ScriptDir 'restore.py') -Destination $ProgDir -Force
    Invoke-Icacls @($ProgDir, '/reset', '/T', '/C', '/Q')
    Write-Host "Program: $ProgDir"

    # 3. state dir + ACL
    if (Test-Path -LiteralPath $DataDir) {
        $item = Get-Item -LiteralPath $DataDir -Force
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "$DataDir is a link (reparse point) - installation aborted" }
    }
    foreach ($d in @('', 'requests', 'requests\done', 'requests\rejected', 'status', 'alerts', 'logs')) {
        New-Item -ItemType Directory -Force -Path (Join-Path $DataDir $d) | Out-Null
    }
    Invoke-Icacls @($DataDir, '/setowner', '*S-1-5-32-544', '/T', '/C', '/Q')
    Invoke-Icacls @($DataDir, '/inheritance:r', '/grant:r', '*S-1-5-18:(OI)(CI)F', '*S-1-5-32-544:(OI)(CI)F',
                    '*S-1-5-32-545:(OI)(CI)RX', '/Q')
    Invoke-Icacls @((Join-Path $DataDir '*'), '/reset', '/T', '/C', '/Q')
    # requests: Users may only add files; the creator gets Modify on its own files only.
    Invoke-Icacls @((Join-Path $DataDir 'requests'), '/grant', '*S-1-5-32-545:(WD)', '*S-1-3-0:(OI)(IO)(M)', '/Q')
    Write-Host "State: $DataDir"

    # 4. config.json
    $cfgPath = Join-Path $DataDir 'config.json'
    if (-not (Test-Path -LiteralPath $cfgPath)) {
        # Watches on other backup folders can be added to config.json later (see README).
        $watches = @()
        $cfg = [ordered]@{ backup_root = $BackupRoot; watches = $watches; replicas = @(); notifiers = @() }
        $json = ConvertTo-Json -InputObject $cfg -Depth 5
        [IO.File]::WriteAllText($cfgPath, $json, (New-Object Text.UTF8Encoding($false)))
        Write-Host "Created config.json (backup_root = $BackupRoot, watches: $($watches.Count))"
    } else {
        Write-Host 'config.json already exists - leaving it unchanged.'
    }

    # 5. scheduled tasks (SYSTEM, highest)
    $principal = New-ScheduledTaskPrincipal -UserId 'S-1-5-18' -LogonType ServiceAccount -RunLevel Highest
    $action = New-ScheduledTaskAction -Execute $Python -Argument '-E -s -m tfguard run' -WorkingDirectory $ProgDir
    $tBoot = New-ScheduledTaskTrigger -AtStartup
    $tRep = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
    try { $tRep.Repetition.Duration = '' } catch { }   # '' = repeat indefinitely
    $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -RestartCount 3 `
        -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger @($tBoot, $tRep) -Settings $settings `
        -Principal $principal -Description 'TaskFlow Guard: project backups' -Force | Out-Null

    $wAction = New-ScheduledTaskAction -Execute $Python -Argument '-E -s -m tfguard watchdog' -WorkingDirectory $ProgDir
    $wTrig = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) -RepetitionInterval (New-TimeSpan -Minutes 15)
    try { $wTrig.Repetition.Duration = '' } catch { }
    $wSettings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 5) `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
    Register-ScheduledTask -TaskName $WatchdogName -Action $wAction -Trigger $wTrig -Settings $wSettings `
        -Principal $principal -Description 'TaskFlow Guard: restarts a hung backup guard' -Force | Out-Null
    Write-Host "Scheduled tasks: '$TaskName', '$WatchdogName'"

    # 6. notifier autostart for the user who started the installation
    $notifyCmd = "`"$Pythonw`" `"$(Join-Path $ProgDir 'notify.pyw')`""
    $hku = "Registry::HKEY_USERS\$OriginalUserSid"
    if (Test-Path $hku) {
        $runKey = "$hku\Software\Microsoft\Windows\CurrentVersion\Run"
        if (-not (Test-Path $runKey)) { New-Item -Path $runKey | Out-Null }   # never -Force: it would wipe values
        New-ItemProperty -Path $runKey -Name $RunValueName -Value $notifyCmd -PropertyType String -Force | Out-Null
        Write-Host 'Notification autostart added (HKCU\...\Run).'
    } else {
        Write-Warning "User profile $OriginalUserSid is not loaded - notification autostart was not added."
    }
    try {
        $acct = (New-Object Security.Principal.SecurityIdentifier($OriginalUserSid)).Translate([Security.Principal.NTAccount]).Value
        $nAction = New-ScheduledTaskAction -Execute $Pythonw -Argument "`"$(Join-Path $ProgDir 'notify.pyw')`"" -WorkingDirectory $ProgDir
        $nPrincipal = New-ScheduledTaskPrincipal -UserId $acct -LogonType Interactive -RunLevel Limited
        $nSettings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        Register-ScheduledTask -TaskName $NotifyStartName -Action $nAction -Principal $nPrincipal -Settings $nSettings -Force | Out-Null
        Start-ScheduledTask -TaskName $NotifyStartName
        Write-Host "Notifications started for $acct."
    } catch {
        Write-Warning "Could not start notifications now ($($_.Exception.Message)); they will start at the next sign-in."
    }

    # 7. start and wait for a fresh health.json
    $health = Join-Path $DataDir 'status\health.json'
    $t0 = Get-Date
    Start-ScheduledTask -TaskName $TaskName
    Write-Host 'Starting the backup guard and waiting for its first report (up to 3 minutes)...'
    $fresh = $false
    for ($i = 0; $i -lt 90; $i++) {
        Start-Sleep -Seconds 2
        if ((Test-Path -LiteralPath $health) -and ((Get-Item -LiteralPath $health).LastWriteTime -gt $t0)) { $fresh = $true; break }
    }
    Write-Host ''
    if ($fresh) {
        Push-Location $ProgDir
        try { & $Python -E -s -m tfguard status } finally { Pop-Location }
        Write-Host ''
        Write-Host 'RESULT: the backup guard is installed and running.'
    } else {
        Write-Host 'RESULT: the backup guard is installed, but health.json has not appeared yet.'
        Write-Host "Check the log $(Join-Path $DataDir 'logs\guard.log') and the '$TaskName' task in Task Scheduler."
        $exitCode = 2
    }
    Write-Host 'To register a project, put a request into' (Join-Path $DataDir 'requests') '(see README).'
} catch {
    Write-Host ''
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    $exitCode = 1
}
try { Stop-Transcript | Out-Null } catch { }
if ($Elevated -and -not $NoPause) { Read-Host 'Press Enter to close this window' | Out-Null }
exit $exitCode
