# Registers the hidden weekly task that writes down how the robot's scheduled run went, then proves it with one real
# run. It only reads Home Assistant: no robot moves and no alert is sent.
# Run: powershell -ExecutionPolicy Bypass -File robot-meet/register-record-task.ps1 -Days <day,day> -At <HH:mm>
#      powershell -ExecutionPolicy Bypass -File robot-meet/register-record-task.ps1 -Remove
# Give the days of the robot's schedule as full English names, and a time 20 minutes after its start time.
param(
    # With -File, "Monday,Sunday" arrives as one text.
    [Parameter(Mandatory, ParameterSetName = 'Add')]
    [ValidatePattern('^((Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day(,\b|\z))+\z')][string[]]$Days,
    [Parameter(Mandatory, ParameterSetName = 'Add')]
    [ValidatePattern('^([01][0-9]|2[0-3]):[0-5][0-9]\z')][string]$At,
    [Parameter(Mandatory, ParameterSetName = 'Remove')][switch]$Remove
)
$ErrorActionPreference = 'Stop'
trap { Write-Output "FAILED: $_"; exit 1 }
$TaskName = 'Camwatch_RobotMeetRecord'
$WaitRounds = 180  # longer than the 300 s after which robot_record.py ends itself
$RoundSeconds = 2
$PythonLimitMs = 60000

$repo = Split-Path $PSScriptRoot -Parent
$recorder = Join-Path $repo 'robot_record.py'

if ($Remove) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) { throw 'the task could not be removed' }
    Write-Output 'REMOVED: the robot runs are no longer written down. A recorder at work ends by itself.'
    exit 0
}

function Get-Recorder {
    Get-CimInstance Win32_Process -Filter "Name LIKE 'python%' OR Name = 'wscript.exe'" |
        Where-Object { "$($_.CommandLine)".IndexOf($recorder, [StringComparison]::OrdinalIgnoreCase) -ge 0 }
}

function Test-Python([string]$Arguments) {
    $process = Start-Process $python $Arguments -WorkingDirectory $repo -WindowStyle Hidden -PassThru
    $null = $process.Handle  # without this, ExitCode stays empty
    if (-not $process.WaitForExit($PythonLimitMs)) { $process.Kill(); return $false }
    $process.ExitCode -eq 0
}

$python = (Get-Command python -CommandType Application | Select-Object -First 1).Source
$folder = "$(& $python $recorder --folder)"  # it asks nothing over the network
if ($LASTEXITCODE -ne 0) { throw "python robot_record.py --folder says: $folder; nothing was changed" }
$runs = Join-Path $folder 'runs'

$action = New-ScheduledTaskAction -Execute wscript.exe -WorkingDirectory $repo `
    -Argument "//B //Nologo `"$repo\scripts\run-hidden.vbs`" `"$python`" `"$recorder`""
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek ($Days -split ',') -At $At
$trigger.StartBoundary = ([datetime]$At).ToString('s')  # the cmdlet stores UTC, an hour off after a clock change
$settings = New-ScheduledTaskSettingsSet -Hidden -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force `
    -Description 'Writes down how the last scheduled robot run went. Reads Home Assistant, changes nothing.' | Out-Null

$before = @(Get-ChildItem $runs -Filter *.json -ErrorAction SilentlyContinue | ForEach-Object Name)
Start-ScheduledTask -TaskName $TaskName
$finished = $false
$window = $false
foreach ($i in 1..$WaitRounds) {
    Start-Sleep -Seconds $RoundSeconds
    foreach ($process in Get-Recorder) {
        $shown = Get-Process -Id $process.ProcessId -ErrorAction SilentlyContinue
        if ($shown -and $shown.MainWindowHandle -ne 0) { $window = $true }
    }
    if ((Get-ScheduledTask -TaskName $TaskName).State -ne 'Running') { $finished = $true; break }
}
if (-not $finished) { throw "the run did not end within $($WaitRounds * $RoundSeconds) s" }
if ($window) { throw 'a window was visible during the run' }
$result = (Get-ScheduledTaskInfo -TaskName $TaskName).LastTaskResult
if ($result -ne 0) { throw "task result $result; python robot_record.py says why" }
if (Get-Recorder) { throw 'a recorder process is left' }

$file = Get-ChildItem $runs -Filter *.json -ErrorAction SilentlyContinue | Where-Object Name -notin $before |
    Sort-Object Name | Select-Object -Last 1
if (-not $file) {
    Write-Output 'PASS: task result 0, nothing new to record, no window, no process left'
    exit 0
}
$valid = "import json, sys, runfile; runfile.check(json.load(open(sys.argv[1], encoding='utf-8')))"
if (-not (Test-Python "-c `"$valid`" `"$($file.FullName)`"")) { throw "the run file is not valid: $($file.Name)" }
$run = Get-Content -Raw -Encoding UTF8 $file.FullName | ConvertFrom-Json
Write-Output "PASS: task result 0, run file $($file.Name) says $($run.status), no window, no process left"
exit 0
