"""The run record: one public JSON file per run with its steps and its result, so any page can draw it.

`contracts/run.v1.json` is the contract; `check` adds the rules a schema cannot hold. Only this module writes
run files (`<run folder>/runs/<run_id>.json`). Every write replaces the whole file, so a reader never sees half
of one. Addresses, passwords and paths are taken out of every text before it is written.
"""
from __future__ import annotations

import copy
import json
import os
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, TypeVar

from jsonschema import Draft202012Validator

RETRY_TRIES = 50  # counted, not timed, so it ends whatever the clock does
RETRY_EVERY_S = 0.1  # 50 tries: 5 s at most
NOTE_MAX, SUMMARY_MAX, MESSAGE_MAX = 200, 300, 300  # as in the schema
DETAILS = {"phase", "window", "pictures", "towels", "wet"}  # the contract names these; a new job adds its own here
SCHEMA_FILE = Path(__file__).resolve().parent / "contracts" / "run.v1.json"
VALIDATOR = Draft202012Validator(json.loads(SCHEMA_FILE.read_text(encoding="utf-8")))
STEP_ORDER = {True: re.compile("(ok |failed )*(running )?(waiting )*"), False: re.compile("(ok |failed )*(not-reached )*")}
PRIVATE = re.compile(
    r"\S*://\S*"  # a stream address
    r"|\S*\\\S*"  # a Windows path or share
    r"|(?<!\w)[A-Za-z]:/\S*"
    r"|(?<![\w/])~?/{1,2}\w\S*"
    r"|%[A-Za-z_]\w*%\S*"
    r"|\S+@\S+"
    r"|\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?"
    r"|\S*(?:::|(?::[0-9A-Fa-f]+){3})\S*"  # IPv6; a time of day has only two colons
    r"|\b(?:password|passwd|pwd|secret|token)\s*[=:]\s*\S+"
    r"|\S+\.h26[45]\S*",  # a camera file name; no pattern looks at what follows, so a cut text stays clean
    re.IGNORECASE)
T = TypeVar("T")


def now() -> datetime:
    return datetime.now(timezone.utc)


def stamp(at: datetime) -> str:
    """A time as the file holds it. A time without a zone is local."""
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def clean(value: Any) -> Any:
    """The value as the file may hold it, at any depth: times as UTC, texts without an address, a password or a path."""
    if isinstance(value, datetime):
        return stamp(value)
    if isinstance(value, str):
        while (cleaned := PRIVATE.sub("[removed]", value)) != value:  # what is left can look private only now
            value = cleaned
        return value
    if isinstance(value, dict):
        return {clean(key): clean(item) for key, item in value.items()}
    if isinstance(value, list):
        return [clean(item) for item in value]
    return value


def check(data: Any) -> None:
    """ValueError when this is not a valid run.v1 file. The message starts with the field and never quotes a value."""
    error = next(VALIDATOR.iter_errors(data), None)
    if error:
        raise ValueError(f"{'.'.join(map(str, error.absolute_path)) or 'top level'}: {error.validator}")
    status, running = data["status"], data["status"] == "running"
    if (data["ended_at"] is None) != running:
        raise ValueError("ended_at: null exactly while the run is running")
    if (data["failureClass"] is not None) != (status == "failed"):
        raise ValueError("failureClass: set exactly when the run failed")
    if status in ("ok", "deviated") and (status == "deviated") != bool(data["deviations"]):
        raise ValueError("status: deviated exactly with deviations, unless the run failed")
    if not STEP_ORDER[running].fullmatch("".join(step["state"] + " " for step in data["steps"])):
        raise ValueError("steps: out of order")
    for step in data["steps"]:
        started, ended = step["state"] in ("running", "ok", "failed"), step["state"] in ("ok", "failed")
        if (step["started_at"] is not None, step["ended_at"] is not None) != (started, ended):
            raise ValueError("steps: a time does not fit the state")
    if any("\n" in artifact["path"] for artifact in data["artifacts"]):  # `$` in a pattern lets one pass at the end
        raise ValueError("artifacts: a line break in a path")
    texts = {key: value for key, value in data.items() if key != "artifacts"}
    if clean(texts) != texts:
        raise ValueError("a text holds an address, a password or a path")


def patient(action: Callable[[], T]) -> T:
    """On Windows a file that another program has open cannot be replaced, so try again for a while."""
    for _ in range(RETRY_TRIES - 1):
        try:
            return action()
        except PermissionError:
            time.sleep(RETRY_EVERY_S)
    return action()


def write_atomic(path: Path, text: str) -> None:
    """Replace the whole file. PermissionError when a reader holds it for longer than the retry."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    patient(lambda: os.replace(tmp, path))


def write_run(path: Path, data: dict) -> None:
    write_atomic(path, json.dumps(data, indent=1, allow_nan=False))


def read_run(path: Path) -> dict | None:
    """None when the file is gone or not a valid run file, as a power cut can leave it."""
    try:
        data = json.loads(patient(lambda: path.read_text(encoding="utf-8")))
        check(data)
    except (FileNotFoundError, ValueError):
        return None
    return data


def end_run(data: dict, status: str, failure_class: str | None, summary: str, at: str) -> None:
    for step in data["steps"]:
        if step["state"] == "running":
            step.update(state="failed", ended_at=at)
        elif step["state"] == "waiting":
            step["state"] = "not-reached"
    data.update(status=status, failureClass=failure_class, summary=summary, ended_at=at)


def named(items: list[dict], item_id: str) -> dict:
    for item in items:
        if item["id"] == item_id:
            return item
    raise ValueError("no step or requirement with this id")


class RunFile:
    """The record of one run. A wrong call raises ValueError and changes nothing.

    `clock` is for a run that is written down after it happened: it gives the time of each start and end, and only
    `updated_at` is the time of writing.
    """

    def __init__(self, folder: Path, job: str, title: str, steps: list[tuple[str, str, str]],
                 requires: list[tuple[str, str]], started_by: str, clock: Callable[[], datetime] | None = None) -> None:
        self.folder, runs = folder, folder / "runs"
        self.clock = clock or now
        runs.mkdir(parents=True, exist_ok=True)
        started = self.clock()
        named_at = started.astimezone(timezone.utc)
        while (runs / f"{named_at:%Y%m%dT%H%M%SZ}.json").exists():  # two runs within one second
            named_at += timedelta(seconds=1)
        run_id = f"{named_at:%Y%m%dT%H%M%SZ}"
        self.path = runs / f"{run_id}.json"
        self.data: dict[str, Any] = {
            "schema": "run.v1", "job": job, "title": title, "run_id": run_id, "started_by": started_by,
            "started_at": stamp(started), "updated_at": stamp(now()), "ended_at": None, "status": "running",
            "summary": "", "failureClass": None,
            "requires": [{"id": i, "text": clean(text), "met": None} for i, text in requires],
            "steps": [{"id": i, "title": clean(name), "done_when": clean(done_when), "state": "waiting",
                       "started_at": None, "ended_at": None, "note": ""} for i, name, done_when in steps],
            "deviations": [], "errors": [], "artifacts": [], "effects": [], "details": {}}
        with self._change():
            pass

    @contextmanager
    def _change(self, must_write: bool = False) -> Iterator[dict]:
        """Change a copy, keep it only when it is valid, then write it. A write that fails is made good by the next one."""
        data = copy.deepcopy(self.data)
        yield data
        data["updated_at"] = stamp(now())
        check(data)
        json.dumps(data, allow_nan=False)  # a value JSON cannot hold is refused before it is kept
        self.data = data
        try:
            write_run(self.path, data)
        except OSError:
            if must_write:
                raise

    @contextmanager
    def step(self, step_id: str) -> Iterator[None]:
        """Running, then ok, or failed when the body raises. Steps run in the order of the list and none is skipped."""
        with self._change() as data:
            named(data["steps"], step_id).update(state="running", started_at=stamp(self.clock()))
        state = "failed"
        try:
            yield
            state = "ok"
        finally:
            with self._change() as data:
                named(data["steps"], step_id).update(state=state, ended_at=stamp(self.clock()))

    def beat(self, note: str = "", **details: object) -> None:
        """Progress of the running step. Without a note the last one stays; `details` are merged by name."""
        if not DETAILS.issuperset(details):
            raise ValueError("details: a name that is not in the contract")
        with self._change() as data:
            if note:
                running = [step for step in data["steps"] if step["state"] == "running"]
                if not running:
                    raise ValueError("steps: none is running, so a note has no place")
                running[0]["note"] = clean(note)[:NOTE_MAX]
            data["details"].update(clean(details))

    def met(self, requirement_id: str, met: bool) -> None:
        with self._change() as data:
            named(data["requires"], requirement_id)["met"] = met

    def deviation(self, kind: str, text: str, start: datetime, end: datetime) -> None:
        with self._change() as data:
            data["deviations"].append({"kind": kind, "text": clean(text), "from": stamp(start), "to": stamp(end)})

    def error(self, source: str, message: str) -> None:
        with self._change() as data:
            data["errors"].append({"source": clean(source), "message": clean(message)[:MESSAGE_MAX]})

    def effect(self, key: str, title: str, loud: bool, sent: bool) -> None:
        with self._change() as data:
            data["effects"].append({"kind": "alert", "key": clean(key), "title": clean(title), "loud": loud, "sent": sent})

    def artifact(self, kind: str, path: Path) -> None:
        """A file in the run folder, recorded by its name below that folder."""
        root, target = self.folder.resolve(), path.resolve()
        if not target.is_relative_to(root):
            raise ValueError("artifacts: not in the run folder")
        with self._change() as data:
            data["artifacts"].append({"kind": kind, "path": target.relative_to(root).as_posix()})

    def finish(self, summary: str, failure_class: str | None = None) -> str:
        """End the run, outside any step. The status; OSError when the file could not be written."""
        if any(step["state"] == "running" for step in self.data["steps"]):
            raise ValueError("steps: one is still running")
        status = "failed" if failure_class is not None else "deviated" if self.data["deviations"] else "ok"
        with self._change(must_write=True) as data:
            end_run(data, status, failure_class, clean(summary)[:SUMMARY_MAX], stamp(self.clock()))
        return status


def latest(folder: Path) -> dict | None:
    """The newest valid run file of this run folder. It only reads; the age rule is at `updated_at` in the schema."""
    newest_first = sorted((folder / "runs").glob("*.json"), reverse=True)
    return next((data for data in map(read_run, newest_first) if data), None)


def close_interrupted(folder: Path) -> bool:
    """End every file a dead run left `running`. Call it with the lock held and before the new RunFile."""
    closed = False
    for path in (folder / "runs").glob("*.json"):
        try:
            data = read_run(path)
            if data and data["status"] == "running":
                end_run(data, "failed", "interrupted", "The run ended before it was finished.", data["updated_at"])
                write_run(path, data)
                closed = True
        except PermissionError:  # a reader holds it: the next run closes it
            continue
    return closed
