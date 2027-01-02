"""robot-run-record-v1: what one run of the recorder writes about the robot's last scheduled run.

Silent: Home Assistant is a loopback server that only knows GET and answers like the history and logbook API of
Home Assistant 2026.12 (the files in fixtures/home-assistant). No robot, no alert, no live Home Assistant.
"""
from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

import config
import robot_record
import runfile

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "tests/fixtures/home-assistant"
EXAMPLE = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
TOKEN = "made-up.token-0123456789"
AUTOMATION, ROBOT = "automation.robot_meet", "vacuum.my_robot"
DUE = datetime(2027, 1, 4, 10, tzinfo=timezone.utc)  # the start time in every case file
RUN_ID = "20270104T100000Z"
RUN_TIMEOUT_S = 60


def parsed(text: str) -> datetime:
    return datetime.fromisoformat(text)


class Fake(ThreadingHTTPServer):
    """Home Assistant with the rows of one case. A change to `states` or `logbook` changes the answers."""
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.states, self.logbook, self.asked, self.status, self.raw = {}, [], [], 200, None

    def use(self, name: str) -> None:
        case = json.loads((CASES / f"{name}.json").read_text(encoding="utf-8"))
        self.states, self.logbook = case["states"], case["logbook"]

    def history(self, start: datetime, query: dict) -> list:
        """As the recorder does it: the newest row before the start, moved to the start, then the rows in between."""
        [entity], [end] = query["filter_entity_id"], map(parsed, query["end_time"])
        rows = self.states.get(entity, [])
        before = [row for row in rows if parsed(row["last_updated"]) < start][-1:]
        found = [{**row, "last_changed": start.isoformat(), "last_updated": start.isoformat()} for row in before]
        found += [row for row in rows if start < parsed(row["last_updated"]) < end]
        if query.get("significant_changes_only") != ["0"]:
            found = [row for row in found if row["last_changed"] == row["last_updated"]]
        return [[{"entity_id": entity, "attributes": {}, **row} for row in found]] if found else []

    def entries(self, start: datetime, query: dict) -> list:
        [entity], [end] = query["entity"], map(parsed, query["end_time"])
        return [e for e in self.logbook if e["entity_id"] == entity and start < parsed(e["when"]) < end]


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        fake, url = self.server, urlsplit(self.path)
        fake.asked.append(url.path)
        query = parse_qs(url.query, keep_blank_values=True)
        status, answer = fake.status, None
        if self.headers["Authorization"] != f"Bearer {TOKEN}":
            status = 401
        elif status == 200:
            kind, start = re.fullmatch("/api/(history/period|logbook)/(.+)", unquote(url.path)).groups()
            answer = (fake.entries if kind == "logbook" else fake.history)(parsed(start), query)
        body = fake.raw if fake.raw is not None else json.dumps(answer).encode()
        self.send_response(status)
        if status == 302:
            self.send_header("Location", "/elsewhere")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args) -> None:
        pass


@pytest.fixture
def fake():
    server = Fake()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def settings(server_port: int, due: datetime, folder: Path) -> dict:
    """The public example with this server and a schedule that has `due` in it, in local time."""
    local = due.astimezone()
    return {**EXAMPLE, "robot_meet": {
        **EXAMPLE["robot_meet"], "home_assistant_url": f"http://127.0.0.1:{server_port}",
        "days": [robot_record.DAYS[local.weekday()]], "time": f"{local:%H:%M}", "run_folder": str(folder)}}


@pytest.fixture
def record(fake, tmp_path, monkeypatch):
    """Run the command in this process at DUE plus the given time: the exit code."""
    monkeypatch.setenv("HOME_ASSISTANT_TOKEN", TOKEN)
    monkeypatch.setattr(robot_record, "CONFIG", {**settings(fake.server_port, DUE, tmp_path / "robot"),
                                                 "_dir": str(tmp_path)})
    monkeypatch.setattr(robot_record, "PAUSE_S", 0)

    def run(after: timedelta = timedelta(minutes=20), *arguments: str) -> int:
        monkeypatch.setattr(robot_record, "now", lambda: DUE + after)
        return robot_record.main([*arguments])
    return run


def files(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "robot").rglob("*.*"))


def written(tmp_path: Path) -> dict:
    """The one record, valid by the contract's own check."""
    [path] = files(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    runfile.check(data)
    assert path.name == f"{RUN_ID}.json" and path.parent.name == "runs"
    assert (data["run_id"], data["started_at"]) == (RUN_ID, "2027-01-04T10:00:00Z")
    assert (data["job"], data["title"], data["started_by"]) == ("robot-meet", "Robot meet", "schedule")
    assert data["effects"] == []  # whether the phone got the alert is not visible here, so it is not claimed
    return data


def states(data: dict) -> dict[str, str]:
    return {step["id"]: step["state"] for step in data["steps"]}


def result(data: dict) -> tuple:
    return data["status"], data["failureClass"], data["summary"]


OK_ALL = {"wake": "ok", "start": "ok", "go": "ok", "alert": "ok"}


def test_a_run_that_arrived_is_ok(fake, record, tmp_path):
    """robot-run-record-v1/AC-1"""
    fake.use("arrived")
    assert record() == 0
    data = written(tmp_path)
    assert result(data) == ("ok", None, "The robot is at the meeting point.")
    assert states(data) == OK_ALL and data["requires"][0]["met"] is True
    times = {step["id"]: (step["started_at"][11:19], step["ended_at"][11:19]) for step in data["steps"]}
    assert times == {"wake": ("10:00:00", "10:00:00"), "start": ("10:00:00", "10:00:00"),
                     "go": ("10:00:00", "10:01:35"), "alert": ("10:01:35", "10:01:39")}  # observed, not written, times
    assert data["ended_at"] == "2027-01-04T10:01:39Z"


def test_a_robot_that_was_not_on_its_dock(fake, record, tmp_path):
    """robot-run-record-v1/AC-2"""
    fake.use("not-on-dock")
    assert record() == 0
    data = written(tmp_path)
    assert result(data) == ("failed", "precondition-not-met", "The robot was not on its dock, so it did not go.")
    assert states(data) == {**OK_ALL, "go": "failed"} and data["requires"][0]["met"] is False


def test_a_run_that_started_and_did_not_arrive(fake, record, tmp_path):
    """robot-run-record-v1/AC-3: it stands still somewhere else, which looks like an arrival but for the 5 minutes."""
    fake.use("not-arrived")
    assert record() == 0
    data = written(tmp_path)
    assert result(data) == ("failed", "not-completed", "The robot started but did not reach the meeting point.")
    assert states(data) == {**OK_ALL, "go": "failed"}


def test_a_robot_that_never_left_its_dock(fake, record, tmp_path):
    """robot-run-record-v1/AC-3"""
    fake.use("not-arrived")
    fake.states[ROBOT] = fake.states[ROBOT][:1]
    assert record() == 0
    assert result(written(tmp_path)) == ("failed", "not-completed", "The robot did not leave its dock.")


def test_a_run_that_ended_early_without_arriving_claims_no_alert(fake, record, tmp_path):
    """robot-run-record-v1/AC-3: an error in the automation ends it at once, before any alert."""
    fake.use("arrived")
    fake.states[ROBOT] = fake.states[ROBOT][:1]
    assert record() == 0
    data = written(tmp_path)
    assert (data["failureClass"], states(data)) == ("not-completed", {**OK_ALL, "go": "failed", "alert": "not-reached"})


@pytest.mark.parametrize("robot_rows, wake, note", [
    pytest.param(None, "ok", "", id="computer was up"),
    pytest.param(1, "failed", "Not known", id="nothing recorded around the start time"),
])
def test_a_run_that_never_started(fake, record, tmp_path, robot_rows, wake, note):
    """robot-run-record-v1/AC-4"""
    fake.use("never-triggered")
    fake.states[ROBOT] = fake.states[ROBOT][:robot_rows]
    assert record() == 0
    data = written(tmp_path)
    status, failure, summary = result(data)
    assert (status, failure) == ("failed", "precondition-not-met")
    assert summary.startswith("The automation did not start at its time.")
    assert ("not known whether the computer was on" in summary) == (wake == "failed")
    assert states(data) == {"wake": wake, "start": "failed", "go": "not-reached", "alert": "not-reached"}
    assert data["steps"][0]["note"].startswith(note) and data["requires"][0]["met"] is None


def test_a_start_by_hand_is_not_the_scheduled_run(fake, record, tmp_path):
    """robot-run-record-v1/AC-4"""
    fake.use("arrived")
    fake.logbook[0].update(message="triggered", source=None)
    assert record() == 0
    assert states(written(tmp_path))["start"] == "failed"


def test_a_later_start_by_hand_does_not_hide_the_scheduled_run(fake, record, tmp_path):
    """robot-run-record-v1/AC-1"""
    fake.use("arrived")
    changed = fake.states[AUTOMATION][0]["last_changed"]
    for at in ("10:15:00", "10:15:02"):
        fake.states[AUTOMATION].append({"state": "on", "last_changed": changed, "last_updated": f"2027-01-04T{at}+00:00"})
    assert record() == 0
    assert written(tmp_path)["status"] == "ok"


@pytest.mark.parametrize("rows", [pytest.param(None, id="stopped in order"), pytest.param(2, id="nothing after the start"),
                                  pytest.param("no end row", id="killed")])
def test_a_run_that_was_cut_off(fake, record, tmp_path, rows):
    """robot-run-record-v1/AC-5"""
    fake.use("cut-off")
    if rows == "no end row":
        del fake.states[AUTOMATION][2]
    else:
        del fake.states[AUTOMATION][rows or 99:]
    assert record() == 0
    data = written(tmp_path)
    assert (data["status"], data["failureClass"]) == ("failed", "interrupted")
    assert states(data) == {**OK_ALL, "go": "failed", "alert": "not-reached"}


def test_the_same_run_is_recorded_once(fake, record, tmp_path):
    """robot-run-record-v1/AC-6"""
    fake.use("arrived")
    assert record() == 0
    [path] = files(tmp_path)
    before, asked = (path.read_bytes(), path.stat().st_mtime_ns), len(fake.asked)
    fake.use("not-arrived")
    for after in (timedelta(minutes=21), timedelta(days=3)):
        assert record(after) == 0
    fake.status = 500  # not even asked
    assert record(timedelta(days=6)) == 0
    assert files(tmp_path) == [path] and (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert len(fake.asked) == asked


@pytest.mark.parametrize("left", [pytest.param(None, id="still running"), pytest.param("{", id="not readable")])
def test_a_record_that_was_cut_off_is_written_again(fake, record, tmp_path, left):
    """robot-run-record-v1/AC-6"""
    fake.use("arrived")
    robot_record.RunFile(tmp_path / "robot", "robot-meet", "Robot meet", robot_record.STEPS, [], "schedule", lambda: DUE)
    if left:
        files(tmp_path)[0].write_text(left)
    assert record() == 0
    assert written(tmp_path)["status"] == "ok"


def test_nothing_is_written_when_no_run_is_due(fake, record, tmp_path, capsys):
    """robot-run-record-v1/AC-6: the run may still be at work, or the automation was not there yet."""
    fake.use("arrived")
    assert record(timedelta(minutes=5)) == 0  # the run of the week before is the last one, and nothing was there
    assert "was not set up yet" in capsys.readouterr().out
    fake.states[AUTOMATION] = [{"state": "on", "last_changed": "2027-01-04T10:12:00+00:00",
                                "last_updated": "2027-01-04T10:12:00+00:00"}]
    assert record() == 0
    assert files(tmp_path) == []


def refused(fake: Fake) -> None:
    fake.shutdown()
    fake.server_close()


def change(**values):
    return lambda fake: [setattr(fake, name, value) for name, value in values.items()]


@pytest.mark.parametrize("fault, name", [
    pytest.param(refused, "home-assistant-unreachable", id="unreachable"),
    pytest.param(change(status=401), "token-refused", id="token refused"),
    pytest.param(change(status=503), "home-assistant-error", id="not ready"),
    pytest.param(change(status=302), "home-assistant-error", id="sent elsewhere"),
    pytest.param(change(raw=b"<html>"), "home-assistant-error", id="not JSON"),
    pytest.param(change(raw=b'[[{"state": 1}]]'), "home-assistant-error", id="another shape"),
    pytest.param(change(states={}), "no-history", id="no automation"),
    pytest.param(lambda fake: fake.states.pop(ROBOT), "no-history", id="no such robot"),
])
def test_what_cannot_be_known_now_writes_nothing(fake, record, tmp_path, capsys, fault, name):
    """robot-run-record-v1/AC-7"""
    fake.use("arrived")
    fault(fake)
    assert record() == 1
    out, err = capsys.readouterr()
    assert out.startswith(f"FAILED: {name}: ") and len(out.splitlines()) == 1 and not err
    assert TOKEN not in out and "127.0.0.1" not in out and ROBOT not in out
    assert files(tmp_path) == [] and "/elsewhere" not in fake.asked


@pytest.mark.parametrize("token", ["", "two words", "line\nbreak"])
def test_a_missing_or_broken_token_is_named_and_not_shown(fake, record, tmp_path, monkeypatch, capsys, token):
    """robot-run-record-v1/AC-7"""
    monkeypatch.setenv("HOME_ASSISTANT_TOKEN", token)
    assert record() == 1
    out = capsys.readouterr().out
    assert out.startswith("FAILED: config: ") and "token_var" in out
    assert not token or token not in out
    assert fake.asked == [] and files(tmp_path) == []


def test_settings_without_this_part_are_named(record, monkeypatch, capsys):
    """robot-run-record-v1/AC-7"""
    monkeypatch.setattr(robot_record, "CONFIG", {**config.CONFIG, "robot_meet": None} | {"cameras": {}})
    monkeypatch.delitem(robot_record.CONFIG, "robot_meet")
    assert record() == 1
    assert capsys.readouterr().out.startswith("FAILED: config: ")


def test_every_wait_ends(fake, record, tmp_path, monkeypatch):
    """robot-run-record-v1/AC-7: each call has its timeout, and the whole command a limit."""
    class Ended(BaseException):
        pass

    timeouts, ended = [], threading.Event()
    opened = robot_record.OPENER.open

    def slow(request, timeout):
        timeouts.append(timeout)
        assert ended.wait(10)  # as an answer that never comes to its end
        return opened(request, timeout=timeout)
    monkeypatch.setattr(robot_record, "LIMIT_S", 0.1)
    monkeypatch.setattr(robot_record.os, "_exit", lambda code: (timeouts.append(f"exit {code}"), ended.set()))
    monkeypatch.setattr(robot_record.OPENER, "open", slow)
    fake.use("arrived")
    record()
    assert timeouts[:2] == [robot_record.TIMEOUT_S, "exit 1"]
    assert 3 * robot_record.TRIES * robot_record.TIMEOUT_S <= 300


def test_the_command_itself(fake, tmp_path):
    """robot-run-record-v1/AC-1 and AC-7: the real entry point, its settings from a file, the real clock."""
    due = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    case = copy.deepcopy(json.loads((CASES / "arrived.json").read_text(encoding="utf-8")))
    moved = re.sub(r"2027-01-0\dT[^\"]+", lambda m: (parsed(m[0]) + (due - DUE)).isoformat(), json.dumps(case))
    fake.states, fake.logbook = json.loads(moved)["states"], json.loads(moved)["logbook"]
    file = tmp_path / "config.json"
    data = settings(fake.server_port, due, tmp_path / "x")
    data["robot_meet"]["run_folder"] = "robot"  # below the folder of the settings
    file.write_text(json.dumps(data), encoding="utf-8")
    (tmp_path / ".env").write_text(f"HOME_ASSISTANT_TOKEN={TOKEN}\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "HOME_ASSISTANT_TOKEN"} | {"CAMWATCH_CONFIG": str(file)}

    def run(*arguments: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(ROOT / "robot_record.py"), *arguments], env=env, cwd=tmp_path,
                              capture_output=True, text=True, timeout=RUN_TIMEOUT_S)
    where = run("--folder")
    assert (where.returncode, where.stdout.strip()) == (0, str(tmp_path / "robot")), where.stderr
    assert fake.asked == [] and files(tmp_path) == []
    for said in ("is recorded ok: ", "already recorded"):
        done = run()
        assert done.returncode == 0 and said in done.stdout, done.stdout + done.stderr
        assert TOKEN not in done.stdout + done.stderr
        [path] = files(tmp_path)
        text = path.read_text(encoding="utf-8")
        runfile.check(json.loads(text))
        assert json.loads(text)["run_id"] == f"{due:%Y%m%dT%H%M%SZ}"
        assert TOKEN not in text and "127.0.0.1" not in text and ROBOT not in text


def test_the_latest_due_run_over_a_week():
    """robot-run-record-v1/AC-6"""
    plan = {"days": ["mon", "thu"], "time": "10:00:00"}

    def last(*at: int, plan: dict = plan) -> datetime:
        return robot_record.last_due(plan, datetime(*at).astimezone())
    assert last(2027, 1, 7, 10, 20) == datetime(2027, 1, 7, 10).astimezone()
    assert last(2027, 1, 7, 10, 9) == datetime(2027, 1, 4, 10).astimezone()  # today's run may still be at work
    assert last(2027, 1, 11, 9, 59) == datetime(2027, 1, 7, 10).astimezone()
    once_a_week = {"days": ["thu"], "time": "10:00"}
    assert last(2027, 1, 7, 10, 1, plan=once_a_week) == datetime(2026, 12, 31, 10).astimezone()


def test_the_wait_is_the_one_of_the_automation():
    """robot-run-record-v1/AC-3: the recorder tells an arrival from a lost robot by this time."""
    package = (ROOT / "robot-meet/robot_meet.yaml").read_text(encoding="utf-8")
    [wait] = re.findall(r'timeout: "00:(\d\d):00"', package)
    assert int(wait) * 60 == robot_record.WAIT_S
    assert "alias: Robot meet " in package and robot_record.AUTOMATION == AUTOMATION


@pytest.mark.parametrize("key, value", [
    ("home_assistant_url", "http://user:word@host"), ("home_assistant_url", "http://host/path"),
    ("home_assistant_url", "http://host\n"), ("robot", "camera.my_robot"), ("days", []), ("days", ["monday"]),
    ("time", "25:00"), ("time", 1000), ("token", "never in this file"),
])
def test_bad_settings_are_refused_by_name_only(key, value):
    """robot-run-record-v1/AC-7"""
    assert config.find_problem(EXAMPLE) is None
    where, why = config.find_problem({**EXAMPLE, "robot_meet": {**EXAMPLE["robot_meet"], key: value}})
    assert where[0] == "robot_meet" and str(value) not in why
