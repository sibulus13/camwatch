# Registers the leak watch as a hidden scheduled task: starts at logon, one instance, restarts if it stops.
# The watch itself resumes from run/state.json, and after a reboot or a sleep
# an armed watch first judges the camera's own recording of the time it missed.
$repo = Split-Path $PSScriptRoot -Parent
$python = (Get-Command python).Source
$taskName = 'Camwatch_LeakWatch'

$action = New-ScheduledTaskAction -Execute 'wscript.exe' `
    -Argument "//B //Nologo `"$PSScriptRoot\run-hidden.vbs`" `"$python`" `"$repo\watch.py`"" `
    -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -Hidden -MultipleInstances IgnoreNew -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5) `
    -ExecutionTimeLimit (New-TimeSpan -Days 15)

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force |
    Select-Object TaskName, State
