"""Track B of docs/work/leak-check-once-v1: the run file, its schema and its fixtures. Files in temporary folders only.

Paths that the public-data scan refuses are put together in code, so they stand in no file.
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

import runfile
from runfile import RunFile, check, close_interrupted, latest, stamp, write_atomic

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "contracts" / "run.v1.json").read_text(encoding="utf-8"))
FIXTURES = ROOT / "tests" / "fixtures" / "run.v1"
VALID = sorted((FIXTURES / "valid").glob("*.json"))
BACK = chr(92)
START = datetime(2027, 1, 2, 17, 0, 0, tzinfo=timezone.utc)
STEPS = [("scan", "Look every 30 minutes", "every half hour was looked at"),
         ("live", "Look now", "one picture of now was judged"),
         ("save", "Save the state", "the state file is written")]
BAD_FILES = {  # file name -> where the refusal must point
    "unknown-version": "schema", "unknown-status": "status", "steps-out-of-order": "steps",
    "finished-without-an-end-time": "ended_at", "artifact-absolute-path": "artifacts", "artifact-parent-folder": "artifacts",
}
BAD_PATHS = {
    "drive letter": "C" + ":/video/a.mp4",
    "drive letter, backslash": "C" + ":" + BACK + "a.mp4",
    "user folder": "/Users" + "/sam/a.mp4",
    "network share": BACK * 2 + "nas" + BACK + "a.mp4",
    "network share, slash": "/" + "/nas/media/a.mp4",
    "home": "~/a.mp4",
    "variable": "%TEMP%/a.mp4",
    "leading slash": "/a.mp4",
    "parent": "video/../../a.mp4",
    "backslash": "video" + BACK + "a.mp4",
    "line break at the end": "video/a.mp4\n",
}
PRIVATE_TEXTS = {
    "stream address": "rtsp://sam:hunter2" + chr(64) + "camera.example/live",
    "camera address": "192.168.0.50",
    "camera address with port": "192.168.0.50:554",
    "password": "password=hunter2",
    "password in a query": "user=sam&password=hunter2&channel=1",
    "drive path": "D" + ":/work/hunter2",
    "backslash path": "D" + ":" + BACK + "work" + BACK + "hunter2",
    "folder": "/srv/hunter2",
    "network share": BACK * 2 + "nas" + BACK + "hunter2",
    "camera file name": "12.00.00-12.05.00[M][@hunter2][0].h264",
}


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def valid(name: str) -> dict:
    return read(FIXTURES / "valid" / f"{name}.json")


def states(data: dict) -> list[str]:
    return [step["state"] for step in data["steps"]]


@pytest.fixture
def at(monkeypatch) -> list[datetime]:
    """The clock: set at[0] to move it."""
    times = [START]
    monkeypatch.setattr(runfile, "now", lambda: times[0])
    return times


@pytest.fixture
def run(tmp_path, at) -> RunFile:
    return RunFile(tmp_path, "leak-check", "Leak check", STEPS, [("camera-reachable", "The camera answers")], "hand")


def on_disk(folder: Path) -> dict:
    """The one run file there, checked as an outside reader would and by the writer's own rules."""
    [path] = (folder / "runs").glob("*.json")
    data = read(path)
    Draft202012Validator(SCHEMA).validate(data)
    check(data)
    return data


def test_the_schema_is_the_one_in_the_work_item():
    """leak-check-once-v1/AC-11"""
    page = (ROOT / "docs/work/leak-check-once-v1/README.md").read_text(encoding="utf-8")
    frozen = json.loads(re.search(r"```json\n(.*?)```", page, re.S)[1])
    ours = json.loads(json.dumps(SCHEMA))
    del ours["properties"]["updated_at"]["description"]
    Draft202012Validator.check_schema(SCHEMA)
    assert ours == frozen


@pytest.mark.parametrize("path", VALID, ids=lambda path: path.stem)
def test_valid_fixtures_are_accepted(path):
    """leak-check-once-v1/AC-11"""
    data = read(path)
    Draft202012Validator(SCHEMA).validate(data)
    check(data)


def test_the_valid_fixtures_show_every_kind_of_run():
    """leak-check-once-v1/AC-11"""
    seen = {path.stem: read(path) for path in VALID}
    assert {name: data["status"] for name, data in seen.items()} == {
        "running": "running", "ok-dry": "ok", "ok-leak": "ok", "deviated-not-seen": "deviated",
        "deviated-carried-over": "deviated", "failed": "failed"}
    assert [e["loud"] for e in seen["ok-dry"]["effects"]] == [False] and seen["ok-leak"]["artifacts"]
    assert [seen[f"deviated-{kind}"]["deviations"][0]["kind"] for kind in ("not-seen", "carried-over")] == [
        "not-seen", "carried-over"]


@pytest.mark.parametrize("name, where", BAD_FILES.items())
def test_bad_run_files_are_refused(name, where):
    """leak-check-once-v1/AC-11"""
    with pytest.raises(ValueError, match=rf"^{where}\b"):
        check(read(FIXTURES / "invalid" / f"{name}.json"))


def test_every_invalid_fixture_is_tried():
    """leak-check-once-v1/AC-11"""
    assert {path.stem for path in (FIXTURES / "invalid").iterdir()} == set(BAD_FILES)


@pytest.mark.parametrize("path", BAD_PATHS.values(), ids=BAD_PATHS)
def test_bad_artifact_paths_are_refused(path):
    """leak-check-once-v1/AC-11"""
    data = valid("ok-leak")
    data["artifacts"][0]["path"] = path
    with pytest.raises(ValueError, match="^artifacts") as refused:
        check(data)
    assert path not in str(refused.value)


@pytest.mark.parametrize("name, change, where", [
    ("running", {"ended_at": "2027-01-02T17:00:00Z"}, "ended_at"),
    ("failed", {"failureClass": None}, "failureClass"),
    ("ok-dry", {"failureClass": "internal"}, "failureClass"),
    ("ok-dry", {"status": "deviated"}, "status"),
    ("deviated-not-seen", {"status": "ok"}, "status"),
    ("ok-dry", {"summary": "see 192.168.0.50"}, "a text"),
    ("ok-dry", {"password": "x"}, "top level"),
])
def test_rules_beyond_the_schema(name, change, where):
    """leak-check-once-v1/AC-11"""
    with pytest.raises(ValueError, match=f"^{where}"):
        check({**valid(name), **change})


@pytest.mark.parametrize("name, step, change", [
    ("running", -1, {"state": "running", "started_at": "2027-01-02T17:00:00Z"}),  # two at once, or one skipped
    ("running", -1, {"state": "not-reached"}),
    ("ok-dry", -1, {"state": "waiting", "started_at": None, "ended_at": None}),
    ("ok-dry", 0, {"ended_at": None}),
    ("ok-dry", 0, {"started_at": None}),
])
def test_step_states_that_cannot_be(name, step, change):
    """leak-check-once-v1/AC-11"""
    data = valid(name)
    data["steps"][step].update(change)
    with pytest.raises(ValueError, match="^steps"):
        check(data)


def test_a_run_from_start_to_end(run, tmp_path, at):
    """leak-check-once-v1/AC-11"""
    first = on_disk(tmp_path)
    assert (tmp_path / "runs" / "20270102T170000Z.json").exists()
    assert (first["status"], first["ended_at"], states(first)) == ("running", None, ["waiting"] * 3)
    assert first["requires"] == [{"id": "camera-reachable", "text": "The camera answers", "met": None}]
    run.met("camera-reachable", True)
    with run.step("scan"):
        at[0] += timedelta(minutes=2)
        run.beat("3 of 9 pictures", phase="armed", pictures={"asked": 3, "dark": 0, "missing": 0, "failed": 0})
        run.beat(window={"from": START, "to": START, "checked_to": START}, towels={"left": 0.25, "right": None})
        middle = on_disk(tmp_path)
    assert states(middle) == ["running", "waiting", "waiting"] and middle["requires"][0]["met"] is True
    assert middle["steps"][0]["note"] == "3 of 9 pictures" and middle["updated_at"] == "2027-01-02T17:02:00Z"
    assert middle["details"]["phase"] == "armed" and middle["details"]["window"]["from"] == "2027-01-02T17:00:00Z"
    with pytest.raises(OSError), run.step("live"):
        raise OSError
    with run.step("save"):  # the run goes on after a failed step
        run.effect("check-1", "Checked", loud=False, sent=True)
        run.error("live", "no picture")
        (tmp_path / "video").mkdir()
        run.artifact("video", tmp_path / "video" / "20270102.mp4")
        run.deviation("not-seen", "No recording", START.astimezone().replace(tzinfo=None), START)  # local, without a zone
    assert run.finish("Part of the time was not seen.") == "deviated"
    last = on_disk(tmp_path)
    assert states(last) == ["ok", "failed", "ok"] and last["ended_at"] == "2027-01-02T17:02:00Z"
    assert last["artifacts"] == [{"kind": "video", "path": "video/20270102.mp4"}]
    assert last["deviations"][0]["from"] == last["deviations"][0]["to"] == "2027-01-02T17:00:00Z"
    assert last["effects"] == [{"kind": "alert", "key": "check-1", "title": "Checked", "loud": False, "sent": True}]
    assert latest(tmp_path) == last


def test_a_failed_run_names_its_class_and_the_steps_not_reached(run, tmp_path):
    """leak-check-once-v1/AC-11"""
    with pytest.raises(OSError), run.step("scan"):
        raise OSError
    run.deviation("not-seen", "No recording", START, START)
    assert run.finish("The camera did not answer.", "camera-unreachable") == "failed"
    data = on_disk(tmp_path)
    assert data["failureClass"] == "camera-unreachable" and states(data) == ["failed", "not-reached", "not-reached"]


def test_artifact_refuses_a_file_outside_the_run_folder(run, tmp_path):
    """leak-check-once-v1/AC-11"""
    for path in (tmp_path.parent / "a.mp4", tmp_path / ".." / "a.mp4", Path("a.mp4"), tmp_path):
        with pytest.raises(ValueError) as refused:
            run.artifact("video", path)
        assert tmp_path.name not in str(refused.value)
    assert on_disk(tmp_path)["artifacts"] == []


def test_wrong_use_is_refused_and_leaves_the_run_intact(run, tmp_path):
    """leak-check-once-v1/AC-11"""
    wrong = [lambda: run.step("live").__enter__(), lambda: run.step("nothing").__enter__(), lambda: run.beat("no step runs"),
             lambda: run.met("nothing", True), lambda: run.deviation("late", "x", START, START),
             lambda: run.beat(password="x"), lambda: run.beat(towels={"left": float("nan")}), lambda: run.finish("x", "tired")]
    for call in wrong:
        with pytest.raises(ValueError):
            call()
    with run.step("scan"), pytest.raises(ValueError):
        run.finish("too early")
    with pytest.raises(ValueError):  # a step runs once
        run.step("scan").__enter__()
    assert run.finish("done") == "ok"
    assert on_disk(tmp_path)["summary"] == "done"


@pytest.mark.parametrize("private", PRIVATE_TEXTS.values(), ids=PRIVATE_TEXTS)
def test_no_address_password_or_path_reaches_the_file(run, tmp_path, private):
    """leak-check-once-v1/AC-11"""
    text = f"failed: {private} at 17:00:00, left 60% wet, on/off"
    with run.step("scan"):
        run.beat(text, phase=text, towels={text: 0.5})
    run.error(text, text)
    run.effect(text, text, loud=True, sent=False)
    run.deviation("not-seen", text, START, START)
    run.finish(text)
    raw = json.dumps(on_disk(tmp_path))
    for part in ("hunter2", "192.168", "rtsp", "554", "nas"):
        assert part not in raw
    assert raw.count("at 17:00:00, left 60% wet, on/off") == 9


@pytest.mark.parametrize("text", ["1.2.3.4//token", "x" * 295 + ".h264abc"])
def test_a_cleaned_text_is_never_refused_by_the_writer(run, tmp_path, text):
    """leak-check-once-v1/AC-11: a rest that looks private only after cleaning or cutting must not cost the result"""
    assert run.finish(text) == "ok"
    assert on_disk(tmp_path)["status"] == "ok"


def test_long_texts_are_cut_to_the_limit_of_the_schema(run, tmp_path):
    """leak-check-once-v1/AC-11"""
    with run.step("scan"):
        run.beat("x" * 999)
    run.error("scan", "x" * 999)
    run.finish("x" * 999)
    data = on_disk(tmp_path)
    assert [len(t) for t in (data["steps"][0]["note"], data["errors"][0]["message"], data["summary"])] == [200, 300, 300]


def test_a_reader_does_not_break_the_writer(run, tmp_path, monkeypatch):
    """leak-check-once-v1/AC-11"""
    with run.step("scan"):
        reader = run.path.open("rb")
        threading.Timer(1, reader.close).start()
        run.beat("written after the reader closed")
        assert on_disk(tmp_path)["steps"][0]["note"] == "written after the reader closed"

        monkeypatch.setattr(runfile, "RETRY_TRIES", 3)
        with run.path.open("rb"):
            run.beat("lost on Windows")
        run.beat(phase="armed")
        data = on_disk(tmp_path)
        assert data["steps"][0]["note"] == "lost on Windows" and data["details"] == {"phase": "armed"}
    assert run.finish("done") == "ok" and on_disk(tmp_path)["status"] == "ok"


def test_the_retry_is_bounded_and_only_finish_reports_it(run, tmp_path, monkeypatch):
    """leak-check-once-v1/AC-11"""
    waits: list[float] = []

    def held(*_):
        raise PermissionError
    monkeypatch.setattr(runfile.time, "sleep", waits.append)
    monkeypatch.setattr(runfile.os, "replace", held)
    before = on_disk(tmp_path)
    with pytest.raises(PermissionError):
        write_atomic(run.path, "{}")
    assert set(waits) == {0.1} and 4.5 <= sum(waits) <= 5
    with run.step("scan"):
        run.beat("goes on")
    with pytest.raises(PermissionError):
        run.finish("done")
    assert on_disk(tmp_path) == before  # never half written


def test_a_dead_run_is_closed_for_good(run, tmp_path, at):
    """leak-check-once-v1/AC-11"""
    with run.step("scan"):
        pass
    dead = run.step("live")  # kept in a name, so nothing ends the step
    dead.__enter__()  # and the process ends here
    assert states(on_disk(tmp_path)) == ["ok", "running", "waiting"]
    at[0] += timedelta(days=1)
    assert close_interrupted(tmp_path) is True
    data = on_disk(tmp_path)
    assert (data["status"], data["failureClass"]) == ("failed", "interrupted")
    assert data["ended_at"] == data["updated_at"] == data["steps"][1]["ended_at"] == "2027-01-02T17:00:00Z"
    assert states(data) == ["ok", "failed", "not-reached"]
    assert close_interrupted(tmp_path) is False and on_disk(tmp_path) == data


def test_latest_is_the_newest_readable_run(tmp_path, at):
    """leak-check-once-v1/AC-11"""
    assert latest(tmp_path) is None and close_interrupted(tmp_path) is False
    for _ in range(2):  # both start within one second: the second keeps its own file
        newest = RunFile(tmp_path, "leak-check", "Leak check", STEPS, [], "schedule")
        newest.finish("done")
    assert len(list((tmp_path / "runs").iterdir())) == 2
    (tmp_path / "runs" / "20280101T000000Z.json").write_bytes(b"\0" * 40)  # as a power cut can leave it
    assert latest(tmp_path)["run_id"] == newest.data["run_id"] == "20270102T170001Z"
    assert close_interrupted(tmp_path) is False


def test_a_reader_can_tell_a_dead_run_from_the_file_alone():
    """leak-check-once-v1/AC-11"""
    rule = SCHEMA["properties"]["updated_at"]["description"]
    assert "`status` is `running`" in rule and "interrupted" in rule
    limit = timedelta(minutes=int(re.search(r"more than (\d+) minutes old", rule)[1]))
    assert limit == timedelta(minutes=30)
    data = valid("running")
    written = datetime.fromisoformat(data["updated_at"])
    dead = [data["status"] == "running" and written + age - written > limit for age in (limit, limit + timedelta(seconds=1))]
    assert dead == [False, True]


@pytest.mark.parametrize("name, wet", [("ok-dry", []), ("ok-leak", ["left"]), ("failed", None)])
def test_the_wet_towels_are_a_field_of_their_own(name, wet):
    """leak-check-once-v1, contract addition: absent while unknown, so a file without it stays valid."""
    data = valid(name)
    assert data["details"].get("wet") == wet
    data["details"]["wet"] = "left"
    with pytest.raises(ValueError, match="details.wet"):
        check(data)


def test_a_run_that_is_written_afterwards_has_the_times_it_happened(tmp_path, at):
    """robot-run-record-v1/AC-1: only `updated_at` is the time of writing."""
    happened = [START - timedelta(hours=1)]
    run = RunFile(tmp_path, "robot-meet", "Robot meet", [("go", "Go there", "the robot is there")], [], "schedule",
                  lambda: happened[0])
    with run.step("go"):
        happened[0] += timedelta(minutes=2)
    run.finish("It is there.")
    data = on_disk(tmp_path)
    began, ended = (stamp(START - timedelta(minutes=m)) for m in (60, 58))
    assert (data["started_at"], data["ended_at"], data["updated_at"]) == (began, ended, stamp(START))
    assert (data["steps"][0]["started_at"], data["steps"][0]["ended_at"]) == (began, ended)
    assert data["run_id"] == f"{START - timedelta(hours=1):%Y%m%dT%H%M%SZ}"
