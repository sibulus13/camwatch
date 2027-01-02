"""robot-run-record-v1/AC-8: the scheduled task of the robot's run recorder.

Nothing is registered or started here. The script runs from a copy in a temporary folder, with a stand-in for every
command that reaches the system and for `robot_record.py`, as in test_register_task.py.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "robot-meet/register-record-task.ps1"
RUN_TIMEOUT_S = 120
TASK = "Camwatch_RobotMeetRecord"
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")

# The module is loaded first: loaded later, its own functions would replace the stand-ins and register a real task.
HARNESS = r"""
param($Case, $Script)
$ErrorActionPreference = 'Stop'
Import-Module ScheduledTasks, CimCmdlets
$case = Get-Content -Raw $Case | ConvertFrom-Json
$repo = Split-Path (Split-Path $Script)
$global:started = $false
function Say($Text) { [Console]::WriteLine($Text) }
function Register-ScheduledTask { param($TaskName, $Action, $Trigger, $Settings, [switch]$Force, $Description, $RunLevel)
    $global:triggers = @($Trigger)
    Say ("TASK " + (ConvertTo-Json -Compress -Depth 4 @{
        name = $TaskName; run = $Action.Execute; arguments = $Action.Arguments; folder = $Action.WorkingDirectory
        triggers = @($Trigger | ForEach-Object { @{ kind = $_.CimClass.CimClassName; start = $_.StartBoundary
            days = $_.DaysOfWeek; weeks = $_.WeeksInterval } })
        hidden = $Settings.Hidden; late = $Settings.StartWhenAvailable; wake = $Settings.WakeToRun
        limit = $Settings.ExecutionTimeLimit; instances = "$($Settings.MultipleInstances)"
        not_on_battery = $Settings.DisallowStartIfOnBatteries; stop_on_battery = $Settings.StopIfGoingOnBatteries
        level = "$RunLevel" })) }
function Unregister-ScheduledTask { [CmdletBinding(SupportsShouldProcess)] param($TaskName) Say "UNREGISTER $TaskName" }
function Start-ScheduledTask { param($TaskName) Say "START $TaskName"
    $global:started = $true
    if ($case.run) {
        New-Item -ItemType Directory -Force "$repo\out\runs" | Out-Null
        [IO.File]::WriteAllText("$repo\out\runs\$($case.run.run_id).json", (ConvertTo-Json -Depth 9 $case.run)) } }
function Get-ScheduledTask { [CmdletBinding()] param($TaskName)
    if ($case.registered) { @{ State = $(if ($global:started -and $case.hangs) { 'Running' } else { 'Ready' })
        Triggers = $global:triggers } } }
function Get-ScheduledTaskInfo { param($TaskName) @{ LastTaskResult = $case.result } }
function Start-Sleep { param($Seconds) }
function Get-CimInstance { param($ClassName, $Filter)
    if ($global:started -and $case.left) {
        [pscustomobject]@{ ProcessId = 99; CommandLine = "python `"$repo\robot_record.py`"" } } }
function Get-Process { [CmdletBinding()] param($Id) @{ MainWindowHandle = $case.window } }
foreach ($name in 'Register-ScheduledTask', 'Unregister-ScheduledTask', 'Start-ScheduledTask', 'Get-ScheduledTask') {
    $found = Get-Command $name
    if ($found.CommandType -ne 'Function' -or $found.Module) { throw "no stand-in for $name" } }
$given = @{}
foreach ($p in $case.given.PSObject.Properties) { $given[$p.Name] = $p.Value }
& $Script @given
exit $LASTEXITCODE
"""

T = "2027-01-04T10:00:00Z"
RUN = {
    "schema": "run.v1", "job": "robot-meet", "title": "Robot meet", "run_id": "20270104T100000Z",
    "started_by": "schedule", "started_at": T, "updated_at": T, "ended_at": T, "status": "ok", "summary": "there",
    "failureClass": None, "requires": [], "deviations": [], "errors": [], "artifacts": [], "effects": [], "details": {},
    "steps": [{"id": "go", "title": "Go there", "done_when": "the robot is there", "state": "ok",
               "started_at": T, "ended_at": T, "note": ""}]}
GIVEN = {"Days": "Monday,Thursday", "At": "10:20"}


def register(tmp_path: Path, settings_code: int = 0, **change) -> subprocess.CompletedProcess:
    repo = tmp_path / "a repo"  # a space: the launcher line must quote it
    (repo / "robot-meet").mkdir(parents=True)
    (repo / "contracts").mkdir()
    shutil.copy(SCRIPT, repo / "robot-meet")
    shutil.copy(ROOT / "runfile.py", repo)
    shutil.copy(ROOT / "contracts/run.v1.json", repo / "contracts")
    (repo / "robot_record.py").write_text(
        "import pathlib, sys\n"
        "assert sys.argv[1:] == ['--folder']\n"
        f"print('FAILED: config: no token' if {settings_code} else pathlib.Path(__file__).parent / 'out')\n"
        f"sys.exit({settings_code})\n")
    case = {"given": GIVEN, "run": RUN, "result": 0, "registered": True, "hangs": False, "left": False, "window": 0,
            **change}
    (tmp_path / "case.json").write_text(json.dumps(case))
    (tmp_path / "harness.ps1").write_text(HARNESS, encoding="ascii")
    return subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                           str(tmp_path / "harness.ps1"), str(tmp_path / "case.json"),
                           str(repo / "robot-meet/register-record-task.ps1")],
                          capture_output=True, text=True, timeout=RUN_TIMEOUT_S)


def test_the_task_is_weekly_hidden_and_starts_late_when_missed(tmp_path):
    """robot-run-record-v1/AC-8"""
    done = register(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.splitlines()[-1].startswith("PASS: ") and "says ok" in done.stdout
    [line] = [line for line in done.stdout.splitlines() if line.startswith("TASK ")]
    task = json.loads(line[5:])
    assert (task["name"], task["run"]) == (TASK, "wscript.exe")
    assert re.fullmatch(r'//B //Nologo "[^"]+\\a repo\\scripts\\run-hidden\.vbs" "[^"]+python[^"]*\.exe" '
                        r'"[^"]+\\a repo\\robot_record\.py"', task["arguments"])
    [weekly] = task["triggers"]
    assert (weekly["kind"], weekly["weeks"]) == ("MSFT_TaskWeeklyTrigger", 1)
    assert weekly["days"] == 2 ** 1 + 2 ** 4  # Sunday is bit 0
    # No zone at the end: with one, the task keeps its UTC time and is an hour off after a clock change.
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT10:20:00", weekly["start"])
    assert task["hidden"] and task["late"] and not task["wake"]
    assert not task["not_on_battery"] and not task["stop_on_battery"]
    assert (task["limit"], task["instances"], task["level"]) == ("PT10M", "IgnoreNew", "")
    text = SCRIPT.read_text(encoding="utf-8")
    assert "Highest" not in text and not re.search(r"\b[A-Za-z]:[\\/]", text)


def test_a_failed_robot_run_is_a_good_record(tmp_path):
    """robot-run-record-v1/AC-8"""
    done = register(tmp_path, run={**RUN, "status": "failed", "failureClass": "not-completed"})
    assert done.returncode == 0 and "PASS: " in done.stdout and "says failed" in done.stdout, done.stdout + done.stderr


def test_pass_says_when_there_was_nothing_to_record(tmp_path):
    """robot-run-record-v1/AC-8: before the first scheduled run, or when it is recorded already."""
    done = register(tmp_path, run=None)
    assert done.returncode == 0 and "PASS: " in done.stdout and "nothing new to record" in done.stdout


@pytest.mark.parametrize("change, expected", [
    pytest.param({"result": 1}, "FAILED: task result 1", id="task failed"),
    pytest.param({"hangs": True}, "FAILED: the run did not end", id="still running"),
    pytest.param({"run": {**RUN, "job": "No Job"}}, "FAILED: the run file is not valid", id="invalid run file"),
    pytest.param({"left": True}, "FAILED: a recorder process is left", id="process left"),
    pytest.param({"left": True, "window": 5}, "FAILED: a window was visible", id="visible window"),
])
def test_pass_needs_a_whole_run(tmp_path, change, expected):
    """robot-run-record-v1/AC-8"""
    done = register(tmp_path, **change)
    assert expected in done.stdout, done.stdout + done.stderr
    assert done.returncode == 1 and "PASS" not in done.stdout


@pytest.mark.parametrize("change", [
    pytest.param({"settings_code": 1}, id="no token"),
    pytest.param({"given": {**GIVEN, "Days": "Mon,Thu"}}, id="short day names"),
    pytest.param({"given": {**GIVEN, "At": "10:20:00"}}, id="seconds"),
])
def test_nothing_is_registered_from_bad_settings(tmp_path, change):
    """robot-run-record-v1/AC-8"""
    done = register(tmp_path, **change)
    assert done.returncode != 0 and not re.search("TASK|START", done.stdout)
    if "settings_code" in change:
        assert "FAILED: " in done.stdout and "no token" in done.stdout


def test_remove(tmp_path):
    """robot-run-record-v1/AC-8"""
    done = register(tmp_path, given={"Remove": True}, registered=False)
    assert done.returncode == 0 and f"UNREGISTER {TASK}" in done.stdout, done.stdout + done.stderr
    assert "TASK {" not in done.stdout and "START" not in done.stdout
    stuck = register(tmp_path / "stuck", given={"Remove": True})
    assert stuck.returncode == 1 and "FAILED: " in stuck.stdout
