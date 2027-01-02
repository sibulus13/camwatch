"""Robot meet record: writes down how the robot's last scheduled run went, as one run file. It only watches.

  python robot_record.py            one look: ask Home Assistant, write at most one file, end
  python robot_record.py --folder   check the settings, print the run folder, end

Exit code 0: recorded, already recorded, or no run to record; 1: nothing was written, see the FAILED line;
2: wrong arguments. A robot that did not arrive is a good record of a failed run, so that is 0 too.

It reads Home Assistant's history and logbook with GET requests and never calls an action. How a run went shows in
the times (docs/work/robot-run-record-v1): the automation leaves one row in its history when it starts and one when it
ends. It waits WAIT_S for the robot and ends right after its alert, so a shorter run with a robot that left and
stands still has arrived, and a longer one has not.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from pathlib import Path
from typing import Any, NamedTuple
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from config import CONFIG, ConfigError, home_assistant_token
from runfile import RunFile, now, read_run, stamp

AUTOMATION = "automation.robot_meet"  # named after the alias in robot-meet/robot_meet.yaml
WAIT_S = 300  # how long that automation waits for the robot
START_S = 120  # a later start is not the scheduled one
SETTLE_S = 600  # after this a run is over: the wait, the alert and a margin
RESTART_S = 180  # Home Assistant that restarts this soon after the end of a run was what ended it
DEFAULT_URL = "http://localhost:8123"
DEFAULT_FOLDER = "run/robot-meet"
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]  # as datetime.weekday() counts
TIMEOUT_S = 10
TRIES = 3  # the computer may have woken up a moment ago
PAUSE_S = 20
LIMIT_S = 300  # for the whole command, also when an answer never comes to its end

STEPS = [("wake", "Computer awake", "Home Assistant recorded something around the start time"),
         ("start", "Automation starts", "the schedule started the automation within 2 minutes of its time"),
         ("go", "Robot drives to the point", "the robot left its dock and the automation saw it at the meeting point"),
         ("alert", "Alert step", "the automation ran its alert step; whether the phone got it is not visible here")]
REQUIRES = [("on-dock", "The robot is on its dock at the start time")]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args) -> None:
        """Following one would send the token to another address."""


OPENER = build_opener(ProxyHandler({}), NoRedirect)  # no proxy either, for the same reason


class CannotKnow(RuntimeError):
    """What happened cannot be found out now. The text starts with a name and holds no setting."""


class Missed(Exception):
    """A step of the run did not do what it should."""


class Row(NamedTuple):
    """One row of Home Assistant's history. `changed` is earlier than `at` when only an attribute changed."""
    state: str | None
    changed: datetime
    at: datetime


class Step(NamedTuple):
    ok: bool
    ended: datetime
    note: str = ""


class Outcome(NamedTuple):
    steps: list[Step]  # in the order of STEPS; the ones that are missing were not reached
    on_dock: bool | None
    failure: str | None
    summary: str


def last_due(plan: dict, at: datetime) -> datetime:
    """The last start time whose run is over by now."""
    start = datetime.strptime(plan["time"][:5], "%H:%M").time()
    for back in range(9):  # 8 days back is the same weekday again, when today's run is not over yet
        day = at.astimezone().date() - timedelta(days=back)
        due = datetime.combine(day, start).astimezone()
        if DAYS[day.weekday()] in plan["days"] and due <= at - timedelta(seconds=SETTLE_S):
            return due
    raise ValueError("a plan without a day")


class HomeAssistant:
    """The read-only side of Home Assistant's HTTP API."""

    def __init__(self, url: str, token: str) -> None:
        self.url, self.headers = url, {"Authorization": f"Bearer {token}"}

    def ask(self, path: str, start: datetime, **query: str) -> Any:
        request = Request(f"{self.url}/api/{path}/{quote(stamp(start))}?{urlencode(query)}", headers=self.headers)
        for tries_left in reversed(range(TRIES)):
            try:
                with OPENER.open(request, timeout=TIMEOUT_S) as response:
                    return json.loads(response.read())
            except HTTPError as e:  # no error text goes on: it can hold the address
                if e.code in (401, 403):
                    raise CannotKnow("token-refused: Home Assistant does not accept the token") from None
                raise CannotKnow(f"home-assistant-error: it answered with status {e.code}") from None
            except ValueError:
                raise CannotKnow("home-assistant-error: its answer is not JSON") from None
            except (OSError, HTTPException):
                if tries_left:
                    time.sleep(PAUSE_S)
        raise CannotKnow("home-assistant-unreachable: no answer, so what happened is not known")

    def history(self, entity: str, start: datetime, end: datetime) -> list[Row]:
        """The state at the start, when there was one, and every row until the end."""
        answer = self.ask("history/period", start, filter_entity_id=entity, end_time=stamp(end),
                          significant_changes_only="0", no_attributes="")
        return [Row(row["state"], datetime.fromisoformat(row["last_changed"]), datetime.fromisoformat(row["last_updated"]))
                for row in (answer[0] if answer else [])]

    def scheduled_start(self, due: datetime) -> datetime | None:
        """When the schedule, not a person, started the automation."""
        entries = self.ask("logbook", due, entity=AUTOMATION, end_time=stamp(due + timedelta(seconds=START_S)))
        return next((datetime.fromisoformat(entry["when"]) for entry in entries
                     if entry.get("message", "").startswith("triggered by time")), None)


def observe(home: HomeAssistant, robot_entity: str, due: datetime, at: datetime) -> Outcome | None:
    """How the run of `due` went. None when the automation did not exist then."""
    around = timedelta(seconds=START_S)
    automation = home.history(AUTOMATION, due - around, at)
    if not automation:
        raise CannotKnow("no-history: Home Assistant shows none for the automation; is robot-meet installed?")
    if automation[0].at > due:
        return None
    robot = home.history(robot_entity, due - around, due + timedelta(seconds=SETTLE_S))
    if not robot:
        raise CannotKnow("no-history: Home Assistant shows none for the robot; check `robot_meet.robot`")
    started = home.scheduled_start(due)
    if started is None:
        was_up = any(due - around < row.at <= due + around for row in automation + robot)
        return not_started(due, was_up)
    return judge(due, started, [row for row in automation if row.at >= started], robot)


def not_started(due: datetime, was_up: bool) -> Outcome:
    summary = "The automation did not start at its time."
    if not was_up:
        summary += " It is not known whether the computer was on."
    awake = Step(was_up, due, "" if was_up else "Not known: nothing was recorded around the start time.")
    return Outcome([awake, Step(False, due + timedelta(seconds=START_S), "It did not start.")],
                   None, "precondition-not-met", summary)


def end_of(automation: list[Row]) -> datetime | None:
    """When a run ended by itself. `automation` begins with the row of its start."""
    if len(automation) < 2 or automation[1].changed == automation[1].at:  # the state itself changed: switched off, restarted
        return None
    end = automation[1].at
    restarted = any(row.changed == row.at and row.at <= end + timedelta(seconds=RESTART_S) for row in automation[2:])
    return None if restarted else end


def judge(due: datetime, started: datetime, automation: list[Row], robot: list[Row]) -> Outcome:
    """The result of a run that the schedule started."""
    end = end_of(automation)
    until = end or max(started, robot[-1].at)
    before = [row for row in robot if row.at <= started]
    moves = [row for row in robot if started < row.at <= until]
    on_dock = bool(before) and before[-1].state == "docked"
    begun = [Step(True, due), Step(True, started)]

    def failed(failure: str, summary: str, note: str = "") -> Outcome:
        """The robot is not at the point. The alert step ran unless the run ended too early for it."""
        alert = [Step(True, end)] if end and (not on_dock or end - started >= timedelta(seconds=WAIT_S)) else []
        return Outcome([*begun, Step(False, until, note), *alert], on_dock, failure, summary)

    if not on_dock:
        state = before[-1].state if before else None
        return failed("precondition-not-met", "The robot was not on its dock, so it did not go.",
                      f"Its state was {state or 'not known'}.")
    if end is None:
        return failed("interrupted", "The run was cut off, so it is not known whether the robot arrived.")
    if all(row.state == "docked" for row in moves):
        return failed("not-completed", "The robot did not leave its dock.")
    if moves[-1].state == "idle" and end - started < timedelta(seconds=WAIT_S):
        return Outcome([*begun, Step(True, max(moves[-1].changed, started)), Step(True, end)], on_dock, None,
                       "The robot is at the meeting point.")
    return failed("not-completed", "The robot started but did not reach the meeting point.",
                  f"Its state at the end was {moves[-1].state or 'not known'}.")


def write(folder: Path, due: datetime, outcome: Outcome) -> str:
    """The run file, with the times at which things happened. The status."""
    at = due
    file = RunFile(folder, "robot-meet", "Robot meet", STEPS, REQUIRES, "schedule", lambda: at)
    if outcome.on_dock is not None:
        file.met("on-dock", outcome.on_dock)
    for (step_id, _, _), step in zip(STEPS, outcome.steps):
        try:
            with file.step(step_id):
                file.beat(step.note)
                at = step.ended
                if not step.ok:
                    raise Missed
        except Missed:
            pass
    return file.finish(outcome.summary, outcome.failure)


def record(folder: Path, home: HomeAssistant, plan: dict) -> str:
    """One look. What to tell the person who started it."""
    at = now()
    due = last_due(plan, at)
    shown = f"the run of {due:%Y-%m-%d %H:%M}"
    path = folder / "runs" / f"{due.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}.json"  # as RunFile names it
    earlier = read_run(path)
    if earlier and earlier["status"] != "running":
        return f"{shown} is already recorded"
    try:
        outcome = observe(home, plan["robot"], due, at)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        raise CannotKnow("home-assistant-error: its answer has another shape than expected") from None
    if outcome is None:
        return f"nothing to record: the automation was not set up yet at {due:%Y-%m-%d %H:%M}"
    path.unlink(missing_ok=True)  # left by a recorder that was ended while it wrote
    return f"{shown} is recorded {write(folder, due, outcome)}: {outcome.summary}"


def give_up() -> None:
    print(f"FAILED: timeout: not finished in {LIMIT_S} s", flush=True)
    os._exit(1)  # the main thread hangs in a call, so nothing softer ends it


def main(arguments: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--folder", action="store_true", help="check the settings and print the run folder; asks nothing")
    args = ap.parse_args(arguments)
    limit = threading.Timer(LIMIT_S, give_up)
    limit.daemon = True
    limit.start()
    try:
        if "robot_meet" not in CONFIG:
            raise ConfigError("there is no `robot_meet` part; see config.example.json")
        plan = CONFIG["robot_meet"]
        folder = Path(CONFIG["_dir"]) / plan.get("run_folder", DEFAULT_FOLDER)
        home = HomeAssistant(plan.get("home_assistant_url", DEFAULT_URL), home_assistant_token(CONFIG))
        print(folder if args.folder else record(folder, home, plan))
    except ConfigError as e:
        print(f"FAILED: config: {e}")
        return 1
    except CannotKnow as e:
        print(f"FAILED: {e}")
        return 1
    except OSError as e:
        print(f"FAILED: not-written: the run file could not be read or written ({type(e).__name__})")
        return 1
    finally:
        limit.cancel()
    return 0


if __name__ == "__main__":
    sys.exit(main())
