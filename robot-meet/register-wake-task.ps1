# Register the hidden weekly task that wakes the computer before the robot's start time and makes sure Home
# Assistant runs, then prove it: run the task once, require exit code 0, an answering page and one copy.
# Nothing is stopped. A Home Assistant that already runs keeps running.
# Run: powershell -ExecutionPolicy Bypass -File robot-meet/register-wake-task.ps1 -Distro <name> -Folder <folder> -Days <day,day> -At <HH:mm>
# <folder> is the Home Assistant folder, relative to your Linux home. Days are full English names.
param(
    [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9._/-]+\z')][string]$Distro,
    [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9._/-]+\z')][string]$Folder,
    # With -File, "Monday,Sunday" arrives as one text.
    [Parameter(Mandatory)][ValidatePattern('^((Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day(,\b|\z))+\z')][string[]]$Days,
    [Parameter(Mandatory)][ValidatePattern('^([01][0-9]|2[0-3]):[0-5][0-9]\z')][string]$At
)
$ErrorActionPreference = 'Stop'
$TaskName = 'Camwatch_RobotMeetWake'
$Page = 'http://localhost:8123'
$WaitRounds = 120  # longer than the 300 s start.sh itself waits
$RoundSeconds = 3
$AwakeSeconds = 900  # 10 minutes before the start time plus the 5 minutes of a run

function Get-AcSetting([string]$Name) {
    # The last two values are the present AC and battery settings; the words around them depend on the language.
    # /qh instead of /q: the second setting read here is a hidden one.
    $values = [regex]::Matches((powercfg /qh SCHEME_CURRENT SUB_SLEEP $Name | Out-String), '0x[0-9a-fA-F]{8}')
    if ($values.Count -ge 2) { [Convert]::ToInt64($values[$values.Count - 2].Value, 16) }
}

$vbs = Join-Path (Split-Path $PSScriptRoot -Parent) 'scripts\run-hidden.vbs'
$starter = Join-Path $PSScriptRoot 'ensure-ha.cmd'
$action = New-ScheduledTaskAction -Execute wscript.exe `
    -Argument "//B //Nologo `"$vbs`" `"$starter`" `"$Distro`" `"$Folder`""
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek ($Days -split ',') -At $At
$trigger.StartBoundary = ([datetime]$At).ToString('s')  # the cmdlet stores UTC, an hour off after a clock change
$settings = New-ScheduledTaskSettingsSet -WakeToRun -Hidden -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force `
    -Description 'Wakes the computer before the robot-meet start time and makes sure Home Assistant runs.' | Out-Null

$ErrorActionPreference = 'Continue'  # PowerShell 5.1 turns a native program's stderr into a terminating error
if ((Get-AcSetting RTCWAKE) -ne 1) {
    Write-Output 'WARNING: wake timers are not enabled for this power plan on AC, so the task cannot wake the computer'
}
$unattended = Get-AcSetting UNATTENDSLEEP
if ($unattended -gt 0 -and $unattended -lt $AwakeSeconds) {
    Write-Output "WARNING: after a wake Windows sleeps again in $unattended s, before the robot's run ends; see README.md"
}

Start-ScheduledTask -TaskName $TaskName
$finished = $false
foreach ($i in 1..$WaitRounds) {
    Start-Sleep -Seconds $RoundSeconds
    if ((Get-ScheduledTask -TaskName $TaskName).State -ne 'Running') { $finished = $true; break }
}
$result = (Get-ScheduledTaskInfo -TaskName $TaskName).LastTaskResult
if (-not $finished -or $result -ne 0) { Write-Output "FAILED: task finished=$finished result=$result"; exit 1 }
try { $status = (Invoke-WebRequest -Uri $Page -UseBasicParsing -TimeoutSec 15).StatusCode } catch { $status = 'none' }
$copies = "$(wsl.exe -d $Distro --exec pgrep -fc "$Folder/venv/bin/hass")".Trim()
if ($status -ne 200 -or $copies -ne '1') { Write-Output "FAILED: page status $status, copies $copies"; exit 1 }
Write-Output "PASS: task result 0, page status 200, 1 copy running"
exit 0
