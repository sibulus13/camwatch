"""leak-check-once-v1/AC-14: the scheduled task of the leak check.

Nothing is registered, started or stopped here. The script runs from a copy in a temporary folder, with a stand-in
for every command that reaches the system and for `watch.py`. What only the real system can show (a start on a real
wake) is the script's own proof and the pilot.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/register-task.ps1"
RUN_TIMEOUT_S = 120
TASK = "Camwatch_LeakWatch"
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")

# The module is loaded first: loaded later, its own functions would replace the stand-ins and register a real task.
HARNESS = r"""
param($Case, $Script)
$ErrorActionPreference = 'Stop'
Import-Module ScheduledTasks, CimCmdlets
$case = Get-Content -Raw $Case | ConvertFrom-Json
$repo = Split-Path (Split-Path $Script)
$global:old = @($case.running)
$global:started = $false
function Say($Text) { [Console]::WriteLine($Text) }
function Register-ScheduledTask { param($TaskName, $Action, $Trigger, $Settings, [switch]$Force, $Description, $RunLevel)
    $global:triggers = @($Trigger | Select-Object -First ($Trigger.Count - $case.lost_triggers))
    Say ("TASK " + (ConvertTo-Json -Compress -Depth 4 @{
        name = $TaskName; run = $Action.Execute; arguments = $Action.Arguments; folder = $Action.WorkingDirectory
        triggers = @($Trigger | ForEach-Object { @{ kind = $_.CimClass.CimClassName; delay = $_.Delay
            enabled = $_.Enabled; start = $_.StartBoundary; query = $_.Subscription; user = $_.UserId } })
        hidden = $Settings.Hidden; late = $Settings.StartWhenAvailable; wake = $Settings.WakeToRun
        limit = $Settings.ExecutionTimeLimit; instances = "$($Settings.MultipleInstances)"
        not_on_battery = $Settings.DisallowStartIfOnBatteries; stop_on_battery = $Settings.StopIfGoingOnBatteries
        restarts = $Settings.RestartCount; level = "$RunLevel" })) }
function Unregister-ScheduledTask { [CmdletBinding(SupportsShouldProcess)] param($TaskName) Say "UNREGISTER $TaskName" }
function Stop-ScheduledTask { [CmdletBinding()] param($TaskName) Say "STOP $TaskName" }
function Start-ScheduledTask { param($TaskName) Say "START $TaskName"
    $global:started = $true
    if ($case.run) {
        New-Item -ItemType Directory -Force "$repo\run\runs" | Out-Null
        $text = ConvertTo-Json -Depth 9 $case.run
        [IO.File]::WriteAllText("$repo\run\runs\$($case.run.run_id).json", $text) } }
function Get-ScheduledTask { [CmdletBinding()] param($TaskName)
    if ($case.registered) { @{ State = $(if ($global:started -and $case.hangs) { 'Running' } else { 'Ready' }); Triggers = $global:triggers } } }
function Get-ScheduledTaskInfo { param($TaskName) @{ LastTaskResult = $case.result } }
function Start-Sleep { param($Seconds) }
function Get-CimInstance { param($ClassName, $Filter)
    foreach ($p in $global:old) { [pscustomobject]@{ ProcessId = $p.id; CommandLine = $p.line.Replace('REPO', $repo) } }
    if ($global:started -and $case.left) { [pscustomobject]@{ ProcessId = 99; CommandLine = "python `"$repo\watch.py`"" } } }
function Stop-Process { [CmdletBinding()] param($Id, [switch]$Force) Say "KILL $Id"
    $global:old = @($global:old | Where-Object id -ne $Id) }
function Get-Process { [CmdletBinding()] param($Id) @{ MainWindowHandle = $case.window } }
function Get-WinEvent { [CmdletBinding()] param($FilterXml, $MaxEvents) if ($case.wake_event) { 'event' } }
function powercfg { $value = if ($args -contains 'RTCWAKE') { $case.timers } else { $case.unattended }
    "    Current AC Power Setting Index: $value"; "    Current DC Power Setting Index: 0x00000000" }
foreach ($name in 'Register-ScheduledTask', 'Unregister-ScheduledTask', 'Stop-ScheduledTask', 'Start-ScheduledTask',
                  'Stop-Process', 'powercfg') {
    $found = Get-Command $name
    if ($found.CommandType -ne 'Function' -or $found.Module) { throw "no stand-in for $name" } }
$given = @{}
foreach ($p in $case.given.PSObject.Properties) { $given[$p.Name] = $p.Value }
& $Script @given
exit $LASTEXITCODE
"""

T = "2027-01-02T16:00:00Z"
RUN = {
    "schema": "run.v1", "job": "leak-check", "title": "Leak check", "run_id": "20270102T160000Z",
    "started_by": "schedule", "started_at": T, "updated_at": T, "ended_at": T, "status": "ok", "summary": "dry",
    "failureClass": None, "requires": [], "deviations": [], "errors": [], "artifacts": [], "effects": [], "details": {},
    "steps": [{"id": "live", "title": "Look now", "done_when": "one picture is judged", "state": "ok",
               "started_at": T, "ended_at": T, "note": ""}]}


def register(tmp_path: Path, help_code: int = 0, **change) -> subprocess.CompletedProcess:
    repo = tmp_path / "a repo"  # a space: the launcher line must quote it
    (repo / "scripts").mkdir(parents=True)
    (repo / "contracts").mkdir()
    shutil.copy(SCRIPT, repo / "scripts")
    shutil.copy(ROOT / "contracts/run.v1.json", repo / "contracts")
    (repo / "watch.py").write_text(f"import sys\nsys.exit({help_code} if '--help' in sys.argv else 9)\n")
    earlier = repo / "run/runs/20270101T160000Z.json"
    earlier.parent.mkdir(parents=True)
    earlier.write_text(json.dumps({**RUN, "run_id": "20270101T160000Z"}))
    case = {"given": {}, "running": [], "run": RUN, "result": 0, "registered": True, "hangs": False, "left": False,
            "window": 0, "wake_event": True, "timers": "0x00000001", "unattended": "0x00000000", "lost_triggers": 0,
            **change}
    (tmp_path / "case.json").write_text(json.dumps(case))
    (tmp_path / "harness.ps1").write_text(HARNESS, encoding="ascii")
    return subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                           str(tmp_path / "harness.ps1"), str(tmp_path / "case.json"),
                           str(repo / "scripts/register-task.ps1")],
                          capture_output=True, text=True, timeout=RUN_TIMEOUT_S)


def task_of(done: subprocess.CompletedProcess) -> dict:
    [line] = [line for line in done.stdout.splitlines() if line.startswith("TASK ")]
    return json.loads(line[5:])


def test_the_task_has_its_triggers_and_limits(tmp_path):
    """leak-check-once-v1/AC-14"""
    done = register(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.splitlines()[-1].startswith("PASS: ") and "WARNING" not in done.stdout
    task = task_of(done)
    assert (task["name"], task["run"]) == (TASK, "wscript.exe")
    assert re.fullmatch(r'//B //Nologo "[^"]+\\a repo\\scripts\\run-hidden\.vbs" "[^"]+python[^"]*\.exe" '
                        r'"[^"]+\\a repo\\watch\.py" --scheduled', task["arguments"])

    wake, sign_in, daily = task["triggers"]
    assert (wake["kind"], wake["delay"], wake["enabled"]) == ("MSFT_TaskEventTrigger", "PT1M", True)
    select = ET.fromstring(wake["query"]).find("Query/Select")
    assert select.get("Path") == "System"
    assert select.text == "*[System[Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] and EventID=1]]"
    assert (sign_in["kind"], sign_in["delay"]) == ("MSFT_TaskLogonTrigger", "PT1M") and sign_in["user"]
    assert daily["kind"] == "MSFT_TaskDailyTrigger"
    # No zone at the end: with one, the task keeps its UTC time and is an hour off after a clock change.
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT17:00:00", daily["start"])

    assert task["hidden"] and task["late"] and not task["wake"]
    assert not task["not_on_battery"] and not task["stop_on_battery"]
    assert (task["limit"], task["instances"], task["restarts"]) == ("PT1H", "IgnoreNew", 0)
    assert task["level"] == "" and "Highest" not in SCRIPT.read_text(encoding="utf-8")


def test_no_path_is_typed_in():
    """leak-check-once-v1/AC-14"""
    assert not re.search(r"\b[A-Za-z]:[\\/]", SCRIPT.read_text(encoding="utf-8"))


def test_more_times_and_waking(tmp_path):
    """leak-check-once-v1/AC-14: with -File, several times arrive as one text."""
    task = task_of(register(tmp_path, given={"At": "05:00,11:00,17:00,23:00", "Wake": True}))
    daily = [t["start"][11:] for t in task["triggers"] if t["kind"] == "MSFT_TaskDailyTrigger"]
    assert daily == ["05:00:00", "11:00:00", "17:00:00", "23:00:00"] and task["wake"]


@pytest.mark.parametrize("at", ["9:50", "24:00", "17:00:00", "17:00;18:00", "17:00,"])
def test_bad_times_are_refused(tmp_path, at):
    """leak-check-once-v1/AC-14"""
    done = register(tmp_path, given={"At": at})
    assert done.returncode != 0 and "'At'" in done.stderr and "TASK" not in done.stdout


OLD_LOOP = [{"id": 7, "line": '"python.exe" "REPO\\watch.py"'},
            {"id": 8, "line": '"python.exe" "REPO-other\\watch.py"'},
            {"id": 9, "line": '"python.exe" "REPO\\view.py"'}]


def test_the_old_check_of_this_folder_is_ended_between_register_and_start(tmp_path):
    """leak-check-once-v1/AC-14"""
    done = register(tmp_path, running=OLD_LOOP)
    steps = re.findall(r"^(TASK|STOP|KILL \d+|START)\b", done.stdout, re.M)
    assert steps == ["TASK", "STOP", "KILL 7", "START"], done.stdout + done.stderr


@pytest.mark.parametrize("change, expected", [
    pytest.param({"result": 1}, "FAILED: task result 1", id="task failed"),
    pytest.param({"hangs": True}, "FAILED: the run did not end within 15 minutes", id="still running"),
    pytest.param({"run": None}, "FAILED: no new run file", id="no run file"),
    pytest.param({"run": {**RUN, "status": "failed", "failureClass": "config"}}, "FAILED: the run file says failed",
                 id="failed run"),
    pytest.param({"run": {**RUN, "started_by": "hand"}}, "FAILED: the run file says ok, started by hand",
                 id="not by the schedule"),
    pytest.param({"run": {**RUN, "job": "No Job"}}, "FAILED: the run file is not valid", id="invalid run file"),
    pytest.param({"lost_triggers": 1}, "FAILED: the registered task has 2 of 3 triggers", id="trigger lost"),
    pytest.param({"left": True}, "FAILED: a leak check process is left", id="process left"),
    pytest.param({"left": True, "window": 5}, "FAILED: a window was visible", id="visible window"),
])
def test_pass_needs_a_whole_run(tmp_path, change, expected):
    """leak-check-once-v1/AC-14"""
    done = register(tmp_path, **change)
    assert expected in done.stdout, done.stdout + done.stderr
    assert done.returncode == 1 and "PASS" not in done.stdout


def test_nothing_is_changed_when_the_check_cannot_start(tmp_path):
    """leak-check-once-v1/AC-14"""
    done = register(tmp_path, help_code=3, running=OLD_LOOP)
    assert done.returncode == 1 and done.stdout.startswith("FAILED: ")
    assert not re.search("TASK|STOP|KILL|START", done.stdout)


@pytest.mark.parametrize("change, expected", [
    pytest.param({"wake_event": False}, "WARNING: the System log holds no wake event", id="no wake event"),
    pytest.param({"given": {"Wake": True}, "timers": "0x00000000"}, "WARNING: wake timers", id="wake timers off"),
    pytest.param({"given": {"Wake": True}, "unattended": "0x00000078"},
                 "WARNING: after a wake Windows sleeps again in 120 s", id="sleeps again"),
])
def test_warnings_do_not_fail_the_script(tmp_path, change, expected):
    """leak-check-once-v1/AC-14"""
    done = register(tmp_path, **change)
    assert expected in done.stdout and done.returncode == 0, done.stdout + done.stderr


def test_remove_ends_the_check_and_names_the_light(tmp_path):
    """leak-check-once-v1/AC-14"""
    done = register(tmp_path, given={"Remove": True}, running=OLD_LOOP, registered=False)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "KILL 7" in done.stdout and "KILL 8" not in done.stdout and "TASK" not in done.stdout
    assert "START" not in done.stdout and "python camera.py light off" in done.stdout
    assert done.stdout.index(f"UNREGISTER {TASK}") < done.stdout.index("KILL 7")
    stuck = register(tmp_path / "stuck", given={"Remove": True})  # the task is still there afterwards
    assert stuck.returncode == 1 and "FAILED: " in stuck.stdout
