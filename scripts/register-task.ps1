# Registers the leak check as a hidden scheduled task, then proves it with one real run. Every run looks at the
# camera's recording since the last run, alerts, and ends. It starts after the computer wakes, at sign-in and daily.
# Run: powershell -ExecutionPolicy Bypass -File scripts/register-task.ps1 [-At <HH:mm,HH:mm>] [-Wake]
#      powershell -ExecutionPolicy Bypass -File scripts/register-task.ps1 -Remove
# -Wake lets the daily times wake the computer. -Remove ends a check that is running and removes the task.
param(
    # With -File, "05:00,17:00" arrives as one text.
    [ValidatePattern('^(([01][0-9]|2[0-3]):[0-5][0-9](,\b|\z))+\z')][string[]]$At = '17:00',
    [switch]$Wake,
    [switch]$Remove
)
$ErrorActionPreference = 'Stop'
trap { Write-Output "FAILED: $_"; exit 1 }
$TaskName = 'Camwatch_LeakWatch'
$WaitMinutes = 15
$RoundSeconds = 2
$EndRounds = 15  # half a minute for an ended check to be gone
$PythonLimitMs = 60000
$AwakeSeconds = 1200  # a daily check with its catch-up takes a few minutes; 20 leave room
$WakeQuery = "<QueryList><Query Id='0' Path='System'><Select Path='System'>*[System[Provider[" +
    "@Name='Microsoft-Windows-Power-Troubleshooter'] and EventID=1]]</Select></Query></QueryList>"

$repo = Split-Path $PSScriptRoot -Parent
$watch = Join-Path $repo 'watch.py'
$runs = Join-Path $repo 'run\runs'

function Get-CheckProcess {
    # By the full path, so a check in another folder is never touched. One started by hand with a short path is not seen.
    Get-CimInstance Win32_Process -Filter "Name LIKE 'python%' OR Name = 'wscript.exe'" |
        Where-Object { "$($_.CommandLine)".IndexOf($watch, [StringComparison]::OrdinalIgnoreCase) -ge 0 }
}

function Stop-Check {
    # Ending the task ends only its hidden starter, not Python.
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Get-CheckProcess | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    foreach ($i in 1..$EndRounds) {
        $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        if (-not (Get-CheckProcess) -and $task.State -ne 'Running') { return }
        Start-Sleep -Seconds $RoundSeconds
    }
    throw 'the earlier leak check did not end'
}

function Test-Python([string]$Arguments) {
    $process = Start-Process $python $Arguments -WorkingDirectory $repo -WindowStyle Hidden -PassThru
    $null = $process.Handle  # without this, ExitCode stays empty
    if (-not $process.WaitForExit($PythonLimitMs)) { $process.Kill(); return $false }
    $process.ExitCode -eq 0
}

function Get-AcSetting([string]$Name) {
    # The last two values are the present AC and battery settings; the words around them depend on the language.
    # /qh instead of /q: the second setting read here is a hidden one.
    $values = [regex]::Matches((powercfg /qh SCHEME_CURRENT SUB_SLEEP $Name | Out-String), '0x[0-9a-fA-F]{8}')
    if ($values.Count -ge 2) { [Convert]::ToInt64($values[$values.Count - 2].Value, 16) }
}

if ($Remove) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) { throw 'the task could not be removed' }
    Stop-Check
    Write-Output 'REMOVED: no leak check runs any more. The camera light stays as it is; to switch it off:'
    Write-Output '    python camera.py light off'
    exit 0
}

$python = (Get-Command python -CommandType Application | Select-Object -First 1).Source
if (-not (Test-Python "`"$watch`" --help")) { throw 'python watch.py --help does not end with 0; nothing was changed' }

$action = New-ScheduledTaskAction -Execute wscript.exe -WorkingDirectory $repo `
    -Argument "//B //Nologo `"$PSScriptRoot\run-hidden.vbs`" `"$python`" `"$watch`" --scheduled"
# The cmdlets have no event trigger, so this one is built from its class.
$onWake = Get-CimClass -Namespace Root/Microsoft/Windows/TaskScheduler -ClassName MSFT_TaskEventTrigger |
    New-CimInstance -ClientOnly -Property @{ Enabled = $true; Subscription = $WakeQuery; Delay = 'PT1M' }
$onSignIn = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$onSignIn.Delay = 'PT1M'
$triggers = @($onWake, $onSignIn) + @($At -split ',' | ForEach-Object {
    $daily = New-ScheduledTaskTrigger -Daily -At $_
    $daily.StartBoundary = ([datetime]$_).ToString('s')  # the cmdlet stores UTC, an hour off after a clock change
    $daily
})
# The time limit ends only the hidden starter; watch.py has its own limit, which is shorter.
$settings = New-ScheduledTaskSettingsSet -Hidden -MultipleInstances IgnoreNew -StartWhenAvailable -WakeToRun:$Wake `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $triggers -Settings $settings -Force `
    -Description 'Checks the camera recording since the last check for water, alerts, and ends.' | Out-Null

if (-not (Get-WinEvent -FilterXml $WakeQuery -MaxEvents 1 -ErrorAction SilentlyContinue)) {
    Write-Output 'WARNING: the System log holds no wake event, so a start after a wake is not certain on this computer'
}
if ($Wake) {
    if ((Get-AcSetting RTCWAKE) -ne 1) {
        Write-Output 'WARNING: wake timers are not enabled for this power plan on AC, so the task cannot wake the computer'
    }
    $unattended = Get-AcSetting UNATTENDSLEEP
    if ($unattended -gt 0 -and $unattended -lt $AwakeSeconds) {
        Write-Output "WARNING: after a wake Windows sleeps again in $unattended s, maybe before the check ends"
    }
}

Stop-Check
$before = @(Get-ChildItem $runs -Filter *.json -ErrorAction SilentlyContinue | ForEach-Object Name)
Start-ScheduledTask -TaskName $TaskName
$finished = $false
$window = $false
foreach ($i in 1..($WaitMinutes * 60 / $RoundSeconds)) {
    Start-Sleep -Seconds $RoundSeconds
    foreach ($process in Get-CheckProcess) {
        $shown = Get-Process -Id $process.ProcessId -ErrorAction SilentlyContinue
        if ($shown -and $shown.MainWindowHandle -ne 0) { $window = $true }
    }
    if ((Get-ScheduledTask -TaskName $TaskName).State -ne 'Running') { $finished = $true; break }
}
if (-not $finished) { throw "the run did not end within $WaitMinutes minutes; it goes on, see the newest file in run/runs" }
if ($window) { throw 'a window was visible during the run' }

$result = (Get-ScheduledTaskInfo -TaskName $TaskName).LastTaskResult
$file = Get-ChildItem $runs -Filter *.json -ErrorAction SilentlyContinue | Where-Object Name -notin $before |
    Sort-Object Name | Select-Object -Last 1
if (-not $file) { throw "no new run file, task result $result; a check started by hand may be at work" }
$valid = "import json, sys, jsonschema; run, schema = (json.load(open(p, encoding='utf-8')) for p in sys.argv[1:]); " +
    "jsonschema.validate(run, schema)"
if (-not (Test-Python "-c `"$valid`" `"$($file.FullName)`" `"$repo\contracts\run.v1.json`"")) {
    throw "the run file is not valid: $($file.Name)"
}
$run = Get-Content -Raw -Encoding UTF8 $file.FullName | ConvertFrom-Json
if ($run.status -notin 'ok', 'deviated' -or $run.started_by -ne 'schedule') {
    throw "the run file says $($run.status), started by $($run.started_by): $($file.Name)"
}
if ($result -ne 0) { throw "task result $result" }

$wanted = @('MSFT_TaskEventTrigger', 'MSFT_TaskLogonTrigger') + @('MSFT_TaskDailyTrigger') * ($triggers.Count - 2)
$found = @((Get-ScheduledTask -TaskName $TaskName).Triggers | ForEach-Object { $_.CimClass.CimClassName })
if (Compare-Object $wanted $found) { throw "the registered task has $($found.Count) of $($wanted.Count) triggers" }
if (Get-CheckProcess) { throw 'a leak check process is left' }
Write-Output "PASS: task result 0, run file $($file.Name) says $($run.status), $($found.Count) triggers, no window, no process left"
exit 0
