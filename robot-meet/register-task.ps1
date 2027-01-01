# Register the hidden logon task that starts Home Assistant in WSL, then prove it through the real path:
# stop Home Assistant, start it through the task, require exit code 0, an answering page and one copy.
# Run: powershell -ExecutionPolicy Bypass -File robot-meet/register-task.ps1 -Distro <name> -Folder <folder>
# <folder> is the Home Assistant folder, relative to your Linux home.
param(
    [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9._/-]+\z')][string]$Distro,
    [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9._/-]+\z')][string]$Folder
)
$ErrorActionPreference = 'Stop'
$TaskName = 'Camwatch_HomeAssistant'
$Page = 'http://localhost:8123'
$WaitRounds = 120  # longer than the 300 s start.sh itself waits
$RoundSeconds = 3

$vbs = Join-Path (Split-Path $PSScriptRoot -Parent) 'scripts\run-hidden.vbs'
$starter = Join-Path $PSScriptRoot 'start-ha.cmd'
$action = New-ScheduledTaskAction -Execute wscript.exe `
    -Argument "//B //Nologo `"$vbs`" `"$starter`" `"$Distro`" `"$Folder`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -Hidden -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force `
    -Description 'Starts Home Assistant in WSL at logon; the robot-meet schedule needs it.' | Out-Null

$ErrorActionPreference = 'Continue'  # PowerShell 5.1 turns a native program's stderr into a terminating error
wsl.exe -d $Distro --cd '~' --exec bash "$Folder/stop.sh"
if ($LASTEXITCODE -ne 0) { Write-Output "FAILED: stop.sh ended with exit code $LASTEXITCODE"; exit 1 }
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
