"""robot-meet-v1: the Home Assistant package, its settings, its installer and its hidden starter.

Silent: nothing here moves a robot, sends an alert or touches a live Home Assistant. Tests marked `live` need
ROBOT_MEET_LIVE=<distro>:<folder> and only read there.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import telefi
import yaml
from telefi import schema

from live_check import GO_TO, PackageLoader, Secret, wrong_settings

ROOT = Path(__file__).resolve().parents[1]
PART = ROOT / "robot-meet"
SPEC = ROOT / "docs/work/robot-meet-v1/README.md"
RUN_TIMEOUT_S = 60
LIVE_TIMEOUT_S = 240
LIVE = os.environ.get("ROBOT_MEET_LIVE", "")
live = pytest.mark.skipif(not LIVE, reason="needs ROBOT_MEET_LIVE=<distro>:<folder>")
BAD_WORDS = re.compile("Failed config|Incorrect config|ERROR")
PACKAGES_LINE = "packages: !include_dir_named packages"


def package() -> dict:
    return yaml.load((PART / "robot_meet.yaml").read_text(encoding="utf-8"), PackageLoader)


def automation() -> dict:
    [only] = package()["automation"]
    return only


def alerts(steps: list) -> list[dict]:
    """The data of every alert among these steps, without looking into their branches."""
    return [s["data"] for s in steps if s.get("service") == "shell_command.robot_meet_alert"]


# ---- AC-1: the settings contract


def test_package_example_and_contract_name_the_same_keys():
    """robot-meet-v1/AC-1"""
    text = (PART / "robot_meet.yaml").read_text(encoding="utf-8")
    example = yaml.safe_load((PART / "secrets.example.yaml").read_text(encoding="utf-8"))
    contract = SPEC.read_text(encoding="utf-8").split("### robot-meet.secrets.v1\n", 1)[1].split("\n### ", 1)[0]
    rows = [line.split("|")[1] for line in contract.splitlines() if line.startswith("| `")]
    keys = set(re.findall(r"`(\w+)`", " ".join(rows)))
    assert len(keys) == 14
    assert set(re.findall(r"!secret (\w+)", text)) == keys
    assert set(example) == keys

    a = automation()
    assert (a["id"], a["alias"]) == ("robot_meet", "Robot meet")  # the entity is named after the alias
    skipped, _, _, end = a["action"]
    sent = alerts(skipped["then"]) + alerts(end["then"]) + alerts(end["else"])
    values = [a["trigger"][0]["at"], a["condition"][0]["weekday"], *a["variables"].values(),
              *(value for data in sent for value in data.values())]
    assert len(values) == 2 + 5 + 9
    assert all(isinstance(value, Secret) for value in values)
    assert not re.search(r"\b(?:vacuum|camera)\.(?!my_)\w+|\d{3,}", re.sub(r"dreame_vacuum\.\w+", "", text))


# ---- AC-5: one alert for every outcome


def test_every_outcome_sends_one_alert(monkeypatch):
    """robot-meet-v1/AC-5"""
    skipped, go, wait, end = automation()["action"]
    for steps, name in ((skipped["then"], "skipped"), (end["then"], "ready"), (end["else"], "lost")):
        [data] = alerts(steps)
        assert data == {"python": "robot_meet_alert_python", "title": f"robot_meet_{name}_title",
                        "insight": f"robot_meet_{name}_text"}
    assert "not is_state(robot, 'docked')" in skipped["if"][0]["value_template"]
    assert "stop" in skipped["then"][-1]  # or a skipped run would go on to the go-to
    assert go["service"] == GO_TO and go["continue_on_error"] is True
    assert wait["timeout"] == "00:05:00" and wait["continue_on_timeout"] is True
    assert end["if"][0]["value_template"] == "{{ wait.completed }}"

    title, insight = "🤖 It's here", "I'm at the door ⬆️"
    command = package()["shell_command"]["robot_meet_alert"]
    assert "{" not in command.split()[0]  # Home Assistant never fills in a template in the first word
    for template, value in {"{{ python }}": "my python", "{{ title }}": title, "{{ insight }}": insight,
                            "{{ now().strftime('%Y%m%d%H%M%S') }}": "20270102100000"}.items():
        assert template in command
        command = command.replace(template, value)
    env, python, option, code, *arguments = shlex.split(command)  # as Home Assistant splits it
    assert (env, python, option) == ("env", "my python", "-c")
    sent = []
    monkeypatch.setattr(telefi, "publish", sent.append)
    monkeypatch.setattr(sys, "argv", ["-c", *arguments])
    exec(code, {})
    [envelope] = sent
    assert schema.validate(envelope, "envelope.v1") == []
    assert {key: envelope[key] for key in ("source", "kind", "severity", "title", "insight", "dedup_key")} == {
        "source": "robot-meet", "kind": "result", "severity": "critical", "title": title, "insight": insight,
        "dedup_key": "robot-meet-20270102100000"}


# ---- AC-3 and AC-4: apply.sh, with a fake `hass`

# The list holds the user's own texts too: a word in there is no fault.
ACCEPTED = ("Testing configuration at x\nSuccessful config (partial)\n  automation:\n      alias: tell me about an ERROR\n"
            "      id: robot_meet [source x]\n")
# What Home Assistant 2026.12.4 prints, with its colour codes. Both end with exit code 0.
INCORRECT = ("\x1b[1;37mIncorrect config\x1b[0m\n  \x1b[1;33mhomeassistant.packages.robot_meet.shell_command:\x1b[0m\n"
             "    - Setup of package 'robot_meet' failed: integration 'shell_command' has duplicate key "
             "'robot_meet_alert'\n" + "    - one of your settings\n" * 30)
ERROR = ("ERROR:homeassistant.components.automation:Automation with alias 'Robot meet' failed to setup triggers "
         "and has been disabled: Expected HH:MM, HH:MM:SS\n")
# Records what it was given and what is installed while it runs, then answers as the test says.
FAKE_HASS = """#!/usr/bin/env bash
cp "$HOME/ha/config/packages/robot_meet.yaml" "$HOME/installed-during" 2>/dev/null
cp "$4/packages/robot_meet.yaml" "$HOME/checked"
ls -A "$4" > "$HOME/linked"
cat "$HOME/answer"
exit "$(cat "$HOME/code")"
"""


def bash() -> str:
    """Git's own Bash on Windows, where plain `bash` can be the one of WSL."""
    if sys.platform != "win32":
        return shutil.which("bash")
    path = subprocess.run(["git", "--exec-path"], capture_output=True, text=True, check=True, timeout=30).stdout
    return str(Path(path.strip()).parents[2] / "bin/bash.exe")


def put(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


@pytest.fixture
def home(tmp_path) -> Path:
    """A Linux home with a Home Assistant folder `ha` that accepts everything."""
    ha = tmp_path / "ha"
    example = (PART / "secrets.example.yaml").read_text(encoding="utf-8")
    put(ha / "config/secrets.yaml", example + "other: kept\n")
    put(ha / "config/configuration.yaml", f"homeassistant:\n  {PACKAGES_LINE}\nautomation: !include automations.yaml\n")
    put(ha / "config/automations.yaml", "- id: someone_elses\n")
    put(ha / "config/.storage/tokens", "private")
    put(ha / "venv/bin/hass", FAKE_HASS)
    (ha / "venv/bin/hass").chmod(0o755)
    put(tmp_path / "answer", ACCEPTED)
    put(tmp_path / "code", "0")
    return tmp_path


def apply(home: Path, *arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run([bash(), (PART / "apply.sh").as_posix(), *arguments], env={**os.environ, "HOME": str(home)},
                          capture_output=True, text=True, encoding="utf-8", timeout=RUN_TIMEOUT_S)


def files(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_apply_keeps_the_users_files(home):
    """robot-meet-v1/AC-3"""
    before = files(home / "ha")
    for _ in range(2):
        done = apply(home, "ha", "--no-restart")
        assert done.returncode == 0, done.stdout + done.stderr
        assert files(home / "ha") == {**before, **{
            name: (PART / source).read_bytes() for name, source in (
                ("config/packages/robot_meet.yaml", "robot_meet.yaml"), ("start.sh", "start.sh"), ("stop.sh", "stop.sh"))}}
    assert (home / "checked").read_bytes() == (PART / "robot_meet.yaml").read_bytes()
    assert ".storage" not in (home / "linked").read_text().split()


def edit(name: str, old: str, new: str):
    def change(home: Path) -> None:
        path = home / "ha/config" / name
        text = path.read_text(encoding="utf-8")
        assert old in text
        put(path, text.replace(old, new))
    return change


def answer(text: str, code: int = 0):
    def change(home: Path) -> None:
        put(home / "answer", text)
        put(home / "code", str(code))
    return change


@pytest.mark.parametrize("fault, reason", [
    pytest.param(edit("configuration.yaml", f"  {PACKAGES_LINE}\n", ""), "packages line", id="no packages line"),
    pytest.param(edit("configuration.yaml", PACKAGES_LINE, f"# {PACKAGES_LINE}"), "packages line",
                 id="packages line commented out"),
    pytest.param(edit("secrets.yaml", "robot_meet_x: 1000", "robot_meet_x: abc"), "robot_meet_x", id="x is text"),
    pytest.param(edit("secrets.yaml", "robot_meet_tolerance_mm: 500\n", ""), "robot_meet_tolerance_mm",
                 id="no tolerance"),
    pytest.param(answer("Failed config\n", 1), "exit code 1", id="hass exits 1"),
    pytest.param(answer(INCORRECT + ACCEPTED), "Incorrect config", id="hass says Incorrect config"),
    pytest.param(answer(ERROR + ACCEPTED), "ERROR", id="hass says ERROR"),
    pytest.param(answer(ACCEPTED.replace("robot_meet", "robot_meet_2")), "automation robot_meet",
                 id="hass does not see the automation"),
    pytest.param(lambda home: shutil.rmtree(home / "ha/venv"), "venv", id="no venv"),
])
def test_apply_refuses_and_changes_nothing(home, fault, reason):
    """robot-meet-v1/AC-4"""
    earlier = "# the earlier package\n"
    for name in ("config/packages/robot_meet.yaml", "start.sh", "stop.sh"):
        put(home / "ha" / name, earlier)
    fault(home)
    before = files(home / "ha")
    done = apply(home, "ha")  # without --no-restart: a refusal must come before the restart
    refusals = [line for line in done.stdout.splitlines() if line.startswith("REFUSED: ")]
    assert done.returncode == 1, done.stdout + done.stderr
    assert len(refusals) == 1 and reason in refusals[0]
    assert files(home / "ha") == before
    if reason == "Incorrect config":
        assert "has duplicate key" in done.stdout  # the cause is shown, not only the end of a long output
    if (home / "checked").exists():
        assert (home / "installed-during").read_text() == earlier


@pytest.mark.parametrize("arguments", [(), ("ha folder",), ("ha", "--norestart")])
def test_apply_refuses_a_wrong_call(home, arguments):
    """robot-meet-v1/AC-4"""
    before = files(home / "ha")
    done = apply(home, *arguments)
    assert done.returncode == 1 and done.stdout.startswith("REFUSED: ")
    assert files(home / "ha") == before


# ---- AC-6: nothing personal


@pytest.mark.skipif(not (ROOT / ".git").exists(), reason="not a git checkout")
def test_private_settings_stay_out_of_git():
    """robot-meet-v1/AC-6"""
    ignored = subprocess.run(["git", "check-ignore", "-q", "robot-meet/secrets.yaml"], cwd=ROOT, timeout=30)
    assert ignored.returncode == 0


# ---- The commands


def test_scripts_have_the_line_endings_their_shell_needs():
    """robot-meet-v1, Commands: Bash stops at a CR, cmd.exe can misread a file without one."""
    for path in PART.iterdir():
        data = path.read_bytes()
        crlf = path.suffix in (".ps1", ".cmd")
        assert data.count(b"\r\n") == (data.count(b"\n") if crlf else 0), path.name


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Script Host")
def test_hidden_starter_passes_the_folder_and_the_exit_code(tmp_path):
    """robot-meet-v1, Commands: the path of the logon task, with a recorder in the place of wsl.exe."""
    starter = (PART / "start-ha.cmd").read_bytes()
    assert starter.count(b"\nwsl.exe ") == 1
    (tmp_path / "start-ha.cmd").write_bytes(starter.replace(b"\nwsl.exe ", b'\ncall "%~dp0recorder.cmd" '))
    (tmp_path / "recorder.cmd").write_bytes(b'@echo off\r\n>"%~dp0got.txt" echo %*\r\nexit /b 3\r\n')
    done = subprocess.run(["wscript.exe", "//B", "//Nologo", str(ROOT / "scripts/run-hidden.vbs"),
                           str(tmp_path / "start-ha.cmd"), "My-Distro", "my/folder"], timeout=RUN_TIMEOUT_S)
    assert (tmp_path / "got.txt").read_text().split() == "-d My-Distro --cd ~ bash my/folder/start.sh".split()
    assert done.returncode == 3


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Script Host")
@pytest.mark.parametrize("line, code, expected", [
    pytest.param("REFUSED: already running, pid 7", 1, 0, id="already running"),
    pytest.param("STARTED: pid 7, http://localhost:8123", 0, 0, id="started"),
    pytest.param("REFUSED: a hass process from x runs without a pid file: 7", 1, 1, id="no pid file"),
    pytest.param("FAILED: process 7 exited", 2, 2, id="start failed"),
    pytest.param("REFUSED: already running, pid 7", 3, 3, id="another exit code"),
])
def test_wake_starter_accepts_only_a_running_copy(tmp_path, line, code, expected):
    """robot-meet-v1/AC-8: the path of the wake task, with a stand-in that answers for wsl.exe."""
    assert 'echo "REFUSED: already running, pid ' in (PART / "start.sh").read_text(encoding="utf-8")
    shutil.copy(PART / "ensure-ha.cmd", tmp_path)
    starter = (PART / "start-ha.cmd").read_bytes()
    (tmp_path / "start-ha.cmd").write_bytes(starter.replace(b"\nwsl.exe ", b'\ncall "%~dp0answer.cmd" '))
    (tmp_path / "answer.cmd").write_bytes(
        f'@echo off\r\n>"%~dp0got.txt" echo %*\r\necho {line}\r\nexit /b {code}\r\n'.encode())
    done = subprocess.run(["wscript.exe", "//B", "//Nologo", str(ROOT / "scripts/run-hidden.vbs"),
                           str(tmp_path / "ensure-ha.cmd"), "My-Distro", "my/folder"],
                          env={**os.environ, "TEMP": str(tmp_path)}, timeout=RUN_TIMEOUT_S)
    assert (tmp_path / "got.txt").read_text().split() == "-d My-Distro --cd ~ bash my/folder/start.sh".split()
    assert done.returncode == expected
    assert list(tmp_path.glob("robot-meet-*")) == []  # its temporary file is gone


# Runs register-wake-task.ps1 with a stand-in for everything that reaches the system. The module is loaded first:
# loaded later, its own functions would replace the stand-ins and register a real task.
WAKE_HARNESS = r"""
param($Script, $Days, $At, $Result, $Status, $Copies, $Timers, $Unattended)
$ErrorActionPreference = 'Stop'
Import-Module ScheduledTasks
function Register-ScheduledTask { param($TaskName, $Action, $Trigger, $Settings, [switch]$Force, $Description)
    [Console]::WriteLine("TASK " + (ConvertTo-Json -Compress @{
        name = $TaskName; run = $Action.Execute; arguments = $Action.Arguments
        days = $Trigger.DaysOfWeek; start = $Trigger.StartBoundary; wake = $Settings.WakeToRun
        hidden = $Settings.Hidden; late = $Settings.StartWhenAvailable; limit = $Settings.ExecutionTimeLimit
        instances = "$($Settings.MultipleInstances)" })) }
function Start-ScheduledTask { param($TaskName) [Console]::WriteLine("RUN $TaskName") }
function Get-ScheduledTask { param($TaskName) @{ State = 'Ready' } }
function Get-ScheduledTaskInfo { param($TaskName) @{ LastTaskResult = [int]$Result } }
function Start-Sleep { param($Seconds) }
function Invoke-WebRequest { param($Uri, [switch]$UseBasicParsing, $TimeoutSec) @{ StatusCode = [int]$Status } }
function wsl.exe { [Console]::WriteLine("WSL $args"); $Copies }
function powercfg { $value = if ($args -contains 'RTCWAKE') { $Timers } else { $Unattended }
    "    Current AC Power Setting Index: $value"; "    Current DC Power Setting Index: 0x00000000" }
foreach ($name in 'Register-ScheduledTask', 'Start-ScheduledTask', 'wsl.exe', 'powercfg') {
    $found = Get-Command $name
    if ($found.CommandType -ne 'Function' -or $found.Module) { throw "no stand-in for $name" } }
& $Script -Distro 'My-Distro' -Folder 'my/folder' -Days $Days -At $At
exit $LASTEXITCODE
"""


def register_wake(tmp_path: Path, days="Monday,Sunday", at="09:50", result="0", status="200", copies="1",
                  timers="0x00000001", unattended="0x00000000") -> subprocess.CompletedProcess:
    harness = tmp_path / "harness.ps1"
    harness.write_text(WAKE_HARNESS, encoding="ascii")
    return subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(harness),
                           str(PART / "register-wake-task.ps1"), days, at, result, status, copies, timers, unattended],
                          capture_output=True, text=True, timeout=RUN_TIMEOUT_S)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")
def test_wake_task_wakes_the_computer_and_leaves_home_assistant_alone(tmp_path):
    """robot-meet-v1/AC-8"""
    done = register_wake(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    lines = done.stdout.splitlines()
    [task] = [json.loads(line[5:]) for line in lines if line.startswith("TASK ")]
    assert task["name"] == "Camwatch_RobotMeetWake" and task["run"] == "wscript.exe"
    assert re.fullmatch(r'//B //Nologo ".+.scripts.run-hidden\.vbs" ".+.robot-meet.ensure-ha\.cmd" '
                        r'"My-Distro" "my/folder"', task["arguments"])
    assert task["days"] == 2 + 1  # Monday and Sunday
    # No zone at the end: with one, the task keeps its UTC time and is an hour off after a clock change.
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT09:50:00", task["start"])
    assert task["wake"] and task["hidden"] and task["late"]
    assert (task["limit"], task["instances"]) == ("PT10M", "IgnoreNew")
    assert lines.count("RUN Camwatch_RobotMeetWake") == 1
    assert [line for line in lines if line.startswith("WSL ")] == [
        "WSL -d My-Distro --exec pgrep -fc my/folder/venv/bin/hass"]  # it only counts: no stop, no start
    assert lines[-1].startswith("PASS: ") and "WARNING" not in done.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")
@pytest.mark.parametrize("change, expected, code", [
    pytest.param({"result": "2"}, "FAILED: task finished=True result=2", 1, id="task failed"),
    pytest.param({"status": "503"}, "FAILED: page status 503", 1, id="page does not answer"),
    pytest.param({"copies": "2"}, "FAILED: page status 200, copies 2", 1, id="two copies"),
    pytest.param({"timers": "0x00000000"}, "WARNING: wake timers", 0, id="wake timers off"),
    pytest.param({"timers": "0x00000002"}, "WARNING: wake timers", 0, id="important wake timers only"),
    pytest.param({"unattended": "0x00000078"}, "WARNING: after a wake Windows sleeps again in 120 s", 0,
                 id="sleeps again before the run"),
])
def test_wake_task_says_what_is_wrong(tmp_path, change, expected, code):
    """robot-meet-v1/AC-8"""
    done = register_wake(tmp_path, **change)
    assert expected in done.stdout, done.stdout + done.stderr
    assert done.returncode == code


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")
@pytest.mark.parametrize("change, name", [
    ({"days": "Mon"}, "Days"), ({"days": "Monday,Someday"}, "Days"), ({"days": "Monday;Sunday"}, "Days"),
    ({"at": "9:50"}, "At"), ({"at": "24:00"}, "At"), ({"at": "09:50:00"}, "At"),
])
def test_wake_task_refuses_bad_days_and_times(tmp_path, change, name):
    """robot-meet-v1/AC-8"""
    done = register_wake(tmp_path, **change)
    assert done.returncode != 0 and f"'{name}'" in done.stderr, done.stdout + done.stderr
    assert "TASK" not in done.stdout and "RUN" not in done.stdout


# ---- AC-2 and AC-7: a real Home Assistant


def in_wsl(script: str) -> tuple[int, str]:
    """Run a Bash script in the live distro, in this repository's folder; its $1 is the Home Assistant folder."""
    distro, folder = LIVE.split(":")
    done = subprocess.run(["wsl.exe", "-d", distro, "--exec", "bash", "-s", "--", folder], cwd=ROOT,
                          input=script.encode("utf-8"),  # bytes: text would get Windows line endings
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=LIVE_TIMEOUT_S)
    return done.returncode, done.stdout.decode("utf-8", "replace")


FIND_THE_FOLDER = """
set -eu
folder="$(cd && cd "$1" && pwd)"
"""
CHECK_THE_EXAMPLE = FIND_THE_FOLDER + f"""
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/packages"
cp robot-meet/robot_meet.yaml "$tmp/packages/"
cp robot-meet/secrets.example.yaml "$tmp/secrets.yaml"
printf 'homeassistant:\\n  {PACKAGES_LINE}\\n' > "$tmp/configuration.yaml"
export PATH="$folder/venv/bin:$PATH" XDG_CACHE_HOME="$tmp/cache"
timeout -k 10 180 "$folder/venv/bin/hass" --script check_config -c "$tmp" --info automation 2>&1
"""


@live
def test_home_assistant_accepts_the_example():
    """robot-meet-v1/AC-2"""
    code, out = in_wsl(CHECK_THE_EXAMPLE)
    assert code == 0, out
    assert not BAD_WORDS.search(out), out
    assert re.search(r"\sid: robot_meet\s", out), out


def test_a_wrong_live_value_is_reported_by_name_only():
    """robot-meet-v1/AC-7: the comparison the live test uses, on made-up values."""
    settings = yaml.safe_load((PART / "secrets.example.yaml").read_text(encoding="utf-8"))

    def resolve(node, values):
        if isinstance(node, Secret):
            return values[node]
        if isinstance(node, dict):
            return {key: resolve(value, values) for key, value in node.items()}
        return [resolve(value, values) for value in node] if isinstance(node, list) else node

    assert wrong_settings(package(), resolve(package(), settings), settings) == set()
    other = resolve(package(), {**settings, "robot_meet_x": 4711})
    assert wrong_settings(package(), other, settings) == {"robot_meet_x"}
    assert len(wrong_settings(package(), None, settings)) == 14


@live
def test_live_copy_runs_this_package_once():
    """robot-meet-v1/AC-7. Only names and counts come back from the live copy, so a failure prints no private value."""
    code, out = in_wsl(FIND_THE_FOLDER + '"$folder/venv/bin/python" -B tests/live_check.py "$1" < /dev/null\n')
    assert code == 0, "the live check did not run"
    assert json.loads(out) == []
