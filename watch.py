"""Leak check: follow the paper towels from dry to wet, say where water arrived first, prove it on video.

  python watch.py               one run: judge the camera's recording since the last run, alert, save, end
  python watch.py --scheduled   the same, recorded as started by the schedule (scripts/register-task.ps1)
  python watch.py --reset       forget the state and wait for dry towels again, then one run
  python watch.py --test        silent rehearsal in run-test/: one run over the last 2 hours with a trigger of 0%

Exit code 0: done, or another run is at work; 1: failed, see the newest file in run/runs; 2: wrong arguments.

Phases, kept in run/state.json:
  waiting  two pictures in which every towel reads dry -> save the dry picture, go to armed
  armed    each run looks at the recording since `sampled_at` (scan.py says when), then at one live picture

A run moves `sampled_at` only past time that it judged or reported. No check of the light holds back an alert, because
light cannot be told from water (docs/work/watch-replay-v1). Rules: docs/work/leak-check-once-v1.

One run per folder at a time: it holds a lock on watch.lock there, and a second one ends at once.

shortcut: one camera, hand-marked towel zones, plain brightness against the dry picture, with a
wall patch correcting for room light. Re-mark the zones in config.json when towels or camera move.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import IO

import imageio_ffmpeg
import numpy as np
from PIL import Image

from camera import DARK_BRIGHTNESS, LIGHT_SETTLE_S, NO_WINDOW, Camera, CameraError, to_grey
from config import CONFIG, ConfigError, printable
from notify import alert
from runfile import RunFile, close_interrupted, latest, write_atomic
from scan import COARSE_STEP_S, CONFIRM_S, SEARCH_TO_S, TRIGGER, Arrival, Found, OutOfBudget, Reading, find_arrivals, scan, unseen
from towels import (SECTION_DAMP, SECTIONS, WALL_PATCH, ZONES, polygon_mask, render, section_shares, wet_in_one_picture,
                    wet_pixels, zone_masks)

if sys.platform == "win32":  # platform-only modules: each system has its own file lock
    import msvcrt
else:
    import fcntl

HERE = Path(__file__).resolve().parent
DRY_MAX = 0.15  # a towel under this wet share counts as dry
MIN_TOWEL_BRIGHTNESS = 100  # darker than this means no towel lies in the zone
DRY_PICTURES = 2  # in a row needed to arm
KEEP_LIGHT_ON = True  # the camera has no infrared, so a recording of a dark room shows nothing
REPEAT_S = 5 * 3600 + 50 * 60  # a towel that stays wet is named again after this; 10 minutes short of 6 hours, for an early start
RECORDING_END_S = 6 * 60  # the file still being recorded is not proven readable
MAX_PICTURES, SCAN_PICTURES = 300, 200  # stored pictures per run, and how many of them the scan may use
FETCH_LIMIT_S = 20 * 60  # of fetching per run
FETCH_COUNTS_S = 2 * 60  # one fetch uses up at most this much of the limit, so a sleep during it does not end the fetching
FETCH_FAILS = 5  # stored pictures failed in a row before the fetching is given up
FETCH_RETRY_S = 60  # the network is often away for a moment after a wake
LIVE_TRIES, CONFIRM_TRIES, LIVE_RETRY_S = 5, 2, 60
SEND_TRIES, SEND_RETRY_S = 3, 10
FAILED_RUNS_ALERT = 2  # one failed run is normal after a wake
RUN_LIMIT_S = 50 * 60  # of awake time; the limit of the scheduled task ends only its hidden starter
RUN_TICK_S = 5
LAST_WRITE_S = 10  # a run over its limit may take this long to close its file and delete its recorded video
SCRATCH = "scratch-"  # folders in the run folder that hold recorded video while it is turned into a picture
BEAT_S = 30  # between two writes of the run file inside a step: a reader that blocks it can cost 5 s per write
KEEP_FRAMES_DAYS, KEEP_RUN_FILES_DAYS = 30, 60
REHEARSAL_S = 2 * 3600
VIDEO_FPS = 4
VIDEO_MAX_FRAMES = 240  # a longer window is thinned to this many frames
VIDEO_LEAD_S, VIDEO_AFTER_S, VIDEO_STEP_S = 3600, 2 * 3600, 5 * 60  # around the first water: one picture per recorded file
VIDEO_TIMEOUT_S = 300
FRAME_NAME = "%Y%m%d-%H%M%S"
EPOCH = datetime(1970, 1, 1)
SITE = CONFIG["leak_watch"]
EDGE_HINTS: dict[str, str] = SITE.get("edge_hints", {})  # what lies beyond each side of the picture
STEPS = [
    ("recordings", "Ask what is recorded", "it is known how far back the camera's recording goes"),
    ("scan", "Look every 30 minutes", "the recording since the last check was looked at, or the rest is left to the next run"),
    ("live", "Look now", "one picture of now was judged, and a second one when it changes something"),
    ("search", "Find the first water", "each time a towel turned wet is known to the minute, or between two times"),
    ("alerts", "Send the alerts", "every alert was sent, or is kept for the next run"),
    ("save", "Save the state", "the next run starts where this one ended"),
]


def clock() -> datetime:
    return datetime.now().replace(microsecond=0)


def iso(at: datetime) -> str:
    return at.isoformat(timespec="seconds")


def minute(at: datetime | str) -> str:
    """A time as the alerts write it."""
    return f"{datetime.fromisoformat(at) if isinstance(at, str) else at:%Y-%m-%d %H:%M}"


def seconds_between(start: datetime, end: datetime) -> float:
    """Real seconds, also over a clock change."""
    return end.timestamp() - start.timestamp()


def shifted(at: datetime, seconds: float) -> datetime:
    return datetime.fromtimestamp(at.timestamp() + seconds)


def utc_offset(at: datetime) -> float:
    return (at - EPOCH).total_seconds() - at.timestamp()


def edge_of(row: int, col: int, hints: dict[str, str] = EDGE_HINTS) -> str:
    """Which towel edge a section touches; an inner section means the water did not come from an edge."""
    sides = [side for side, on in (("top", row == 0), ("bottom", row == SECTIONS - 1),
                                   ("left", col == 0), ("right", col == SECTIONS - 1)) if on]
    names = [f"{side} edge ({hints[side]})" if side in hints else f"{side} edge" for side in sides]
    return " and ".join(names) or "the middle (not an edge: a drip from above or a soak from below)"


def wet_against_dry(grey: np.ndarray, dry: np.ndarray, masks: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """Wet pixels of each towel against its dry picture, corrected for a brighter or darker room."""
    wall = polygon_mask(grey.shape, WALL_PATCH)
    light = float(np.median(grey[wall]) / np.median(dry[wall]))
    return {z: wet_pixels(grey, m, dry * light) for z, m in masks.items()}


def nothing_recorded(at: datetime) -> None:
    """A `look` for time that is not looked up in the recording."""


def agreed(first: Reading, second: Reading, wet: frozenset[str]) -> Reading:
    """Two live pictures as one reading: it shows a dry towel wet, or a wet one dry, only when both do."""
    def both(zone: str) -> list[list[float]]:
        pick = max if zone in wet else min
        return [[pick(a, b) for a, b in zip(*rows)] for rows in zip(first.shares[zone], second.shares[zone])]
    return Reading(first.at, {z: both(z) for z in first.shares}, {z: min(t, second.total[z]) for z, t in first.total.items()})


def log(run: Path, text: str) -> None:
    line = f"{datetime.now().isoformat(timespec='seconds')} {printable(text)}"
    print(line, flush=True)
    with (run / "watch.log").open("a", encoding="utf-8", newline="\n") as f:
        f.write(line + "\n")


def lock_folder(run: Path) -> IO[bytes] | None:
    """Hold the run folder until the returned file is closed or the process ends. None when another run holds it."""
    run.mkdir(parents=True, exist_ok=True)
    lock = (run / "watch.lock").open("ab")
    try:
        if sys.platform == "win32":
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return None
    return lock


def delete_scratch(run: Path) -> None:
    """Call it with the lock held: then every such folder is of a run that ended."""
    for folder in run.glob(f"{SCRATCH}*"):
        shutil.rmtree(folder, ignore_errors=True)  # what another program has open goes at the next run


@contextmanager
def scratch_folder(run: Path) -> Iterator[None]:
    """Every temporary file of this run, the camera's recorded video too, lies in the run folder, so that the next run
    finds and deletes it when this one is killed."""
    delete_scratch(run)
    before, tempfile.tempdir = tempfile.tempdir, tempfile.mkdtemp(prefix=SCRATCH, dir=run)
    try:
        yield
    finally:
        tempfile.tempdir = before
        delete_scratch(run)


def close_dead_run(run: Path) -> None:
    close_interrupted(run)
    delete_scratch(run)


def end_after_limit(run: Path, locked: threading.Event, ended: threading.Event) -> None:
    """End a run that hangs, whatever it hangs in: close its run file, delete its video, then end the process,
    which frees the lock. Ticks are counted instead of reading a clock, so a sleep of the computer does not count."""
    left = RUN_LIMIT_S
    while left > 0:
        if ended.wait(min(RUN_TICK_S, left)):
            return
        left -= RUN_TICK_S
    if locked.is_set():  # else the file at work belongs to another process
        closing = threading.Thread(target=close_dead_run, args=(run,), daemon=True)
        closing.start()
        closing.join(LAST_WRITE_S)
    os._exit(1)


class Check:
    """One run. `state` is watch-state.v3; only `commit` moves `sampled_at`, and with it what belongs to it."""

    def __init__(self, run: Path, test: bool, reset: bool, scheduled: bool) -> None:
        self.run, self.test, self.reset = run, test, reset
        self.frames, self.state_file, self.dry_file = run / "frames", run / "state.json", run / "dry.npy"
        self.frames.mkdir(parents=True, exist_ok=True)
        close_interrupted(run)
        self.last_class = (latest(run) or {}).get("failureClass")
        self.file = RunFile(run, "leak-check", "Leak check", STEPS,
                            [("camera-reachable", "the camera answers")], "schedule" if scheduled else "hand")
        self.state: dict = {}
        self.pictures = dict.fromkeys(("asked", "dark", "missing", "failed"), 0)
        self.details: dict = {"pictures": self.pictures, "towels": dict.fromkeys(ZONES)}  # as the run file shows them
        self.seen: dict[datetime, Reading | None] = {}  # every stored minute asked for in this run
        self.failed: set[datetime] = set()  # those among them that failed
        self.allowed = SCAN_PICTURES
        self.spent, self.fetch_fails = 0.0, 0
        self.beat_at = clock()
        self.reported: set[str] = set()  # sources of errors that are in the run file already
        self.undelivered = False  # an alert of this run, or of an earlier one, could not be sent
        self.resent: set[str] = set()  # towels named by a kept leak alert that went out in this run
        self.masks: dict[str, np.ndarray] = {}
        self.start: datetime | None = None  # the end of the last check; None: there was none
        self.scan_from: datetime | None = None  # None: the recording is not looked at
        self.unanswered = False  # the camera did not say what it has recorded
        self.why = "no readable recording"  # of time that was not seen
        self.readings: list[Reading] = []  # of the scan
        self.known: list[Reading] = []  # those of the finished part, after the last one of the run before
        self.live: Reading | None = None
        self.looked_to: datetime | None = None
        self.finished = True  # the scan reached its end
        self.summary = ""

    # --- records --------------------------------------------------------------------------------

    def log(self, text: str) -> None:
        log(self.run, text)

    def save(self) -> None:
        write_atomic(self.state_file, json.dumps(self.state, indent=1))

    def problem(self, source: str, error: Exception | str) -> None:
        """Every problem is logged; the run file gets the first of each source, so its writes stay few."""
        self.log(f"{source}: {error}")
        if source not in self.reported:
            self.reported.add(source)
            self.file.error(source, str(error))

    def beat(self, note: str = "", at_once: bool = False) -> None:
        if note or at_once or abs(seconds_between(self.beat_at, clock())) >= BEAT_S:
            self.beat_at = clock()
            self.file.beat(note, **self.details)

    def show_state(self) -> None:
        """The phase and the time this run has to check, as the state file gives them."""
        self.details["phase"] = self.state["phase"]
        self.details.pop("window", None)
        if "sampled_at" in self.state:
            since = datetime.fromisoformat(self.state["sampled_at"])
            self.details["window"] = {"from": since, "to": clock(), "checked_to": since}

    def last_beat(self) -> None:
        """What the run leaves behind: its phase, and `checked_to` as the time where the next run starts."""
        self.details["phase"] = self.state["phase"]
        if "window" in self.details:
            self.details["window"]["checked_to"] = datetime.fromisoformat(self.state["sampled_at"])
        self.beat(at_once=True)

    # --- alerts ---------------------------------------------------------------------------------

    def notify(self, title: str, insight: str, key: str, loud: bool = True, zones: list[str] | None = None,
               at: datetime | None = None, keep: bool = True) -> bool:
        """Phone alert through TeleFi; loud goes to Telegram at once, quiet to its file only. One that cannot be sent is
        kept for the next run. `zones` are the wet towels a leak alert names, `at` the picture that shows them.
        A rehearsal only logs it."""
        sent = self.state.setdefault("sent", [])
        if key in sent:
            return True
        self.log(f"notify{' (test, not sent)' if self.test else ''}: {title} | {insight}")
        delivered = self.test or self.deliver(title, insight, key, loud)
        self.file.effect(key, title, loud, delivered and not self.test)
        if delivered:
            sent.append(key)
            if zones:
                self.state.setdefault("leak_alerts", {}).update(dict.fromkeys(zones, iso(at)))
                self.state["fired_at"] = iso(at)
        elif keep:
            self.undelivered = True
            self.state.setdefault("unsent", []).append(
                {"title": title, "insight": insight, "key": key, "loud": loud} | ({"zones": zones} if zones else {}))
        self.save()
        return delivered

    def deliver(self, title: str, insight: str, key: str, loud: bool) -> bool:
        for number in range(SEND_TRIES):
            if number:
                time.sleep(SEND_RETRY_S)
            error = alert(title, insight, f"{key}-{self.state['started_at']}", loud)
            if not error:
                return True
            self.log(f"notify failed: {error}")
        self.problem("alert", "an alert could not be sent")
        return False

    def resend(self) -> None:
        """The alerts an earlier run could not send, oldest first, until one fails again."""
        unsent = self.state.setdefault("unsent", [])
        while unsent:
            at = datetime.fromisoformat(unsent[0]["key"].removeprefix("leak-")) if "zones" in unsent[0] else None
            if not self.notify(**unsent[0], at=at, keep=False):  # with its own time: what came after it is new water
                break
            self.resent.update(unsent[0].get("zones", []))
            del unsent[0]
        self.undelivered = bool(unsent)
        self.save()

    def warn(self, how_often: str, failure_class: str | None) -> None:
        """The check itself is failing: one loud alert a day, tried again by the next run when it could not be sent."""
        since = minute(self.state["sampled_at"]) if "sampled_at" in self.state else "the check was set up"
        self.notify("The leak check is failing",
                    f"The leak check failed {how_often}: {failure_class or 'unknown'}. Towels not checked since {since}.",
                    f"failing-{clock():%Y-%m-%d}", keep=False)

    # --- pictures -------------------------------------------------------------------------------

    def judge(self, picture: np.ndarray, at: datetime, source: str) -> Reading:
        """One picture taken at `at` against the dry picture; kept as a frame with the towels marked."""
        grey, dry = to_grey(picture), np.load(self.dry_file)
        if grey.shape != dry.shape:
            raise CameraError("the picture has another size than the dry one")
        self.masks = self.masks or zone_masks(grey.shape)
        wet = wet_against_dry(grey, dry, self.masks)
        share = {z: float(w.sum() / self.masks[z].sum()) for z, w in wet.items()}
        self.save_frame(picture, wet, f"{at:%Y-%m-%d %H:%M:%S}  +{self.after(at)} since dry", at)
        self.log(f"{source} {iso(at)}: " + ", ".join(f"{z[0]} {s:.0%}" for z, s in share.items()))
        shares = {z: section_shares(w, ZONES[z]) for z, w in wet.items()}
        if self.test:  # a trigger of 0%: every towel counts as wet, and never as dry again
            share = {z: max(s, TRIGGER) for z, s in share.items()}
            shares = {z: [[max(s, SECTION_DAMP) for s in row] for row in rows] for z, rows in shares.items()}
        return Reading(at, shares, share)

    def after(self, at: datetime) -> str:
        armed = datetime.fromisoformat(self.state.get("armed_at", self.state["started_at"]))
        return str(timedelta(seconds=max(0, int(seconds_between(armed, at)))))

    def save_frame(self, picture: np.ndarray, wet: dict[str, np.ndarray], caption: str, at: datetime) -> None:
        """The file's name and time are the picture's."""
        first = {z: tuple(v["section"]) for z, v in self.state["first_wet"].items()}
        frame = self.frames / f"{at:{FRAME_NAME}}.jpg"
        render(Image.fromarray(picture.astype(np.uint8)), wet, caption, first).save(frame, quality=85)
        os.utime(frame, (at.timestamp(), at.timestamp()))

    def look(self, at: datetime) -> Reading | None:
        """The stored picture of a minute, judged; asked for once per run. None: it cannot be read."""
        if at in self.seen:
            if at not in self.failed:
                self.fetch_fails = 0
            return self.seen[at]
        if self.pictures["asked"] >= self.allowed or self.spent >= FETCH_LIMIT_S or self.fetch_fails >= FETCH_FAILS:
            raise OutOfBudget
        began, reading, problem = clock(), None, ""
        try:
            picture = self.camera.stored_picture(at)
            if picture is None:
                problem = "missing"
            elif to_grey(picture).mean() < DARK_BRIGHTNESS:
                problem = "dark"
            else:
                reading = self.judge(picture, at, "recording")
        except CameraError as e:  # camera or network away
            problem = "failed"
            self.failed.add(at)
            self.problem("recording", e)
            time.sleep(FETCH_RETRY_S)
        self.fetch_fails = self.fetch_fails + 1 if problem == "failed" else 0
        self.spent += min(max(seconds_between(began, clock()), 0), FETCH_COUNTS_S)
        self.seen[at] = reading
        self.pictures["asked"] += 1
        if problem:
            self.pictures[problem] += 1
        elif self.allowed == SCAN_PICTURES and "window" in self.details:  # how far the scan is
            self.details["window"]["checked_to"] = max(at, self.details["window"]["checked_to"])
        self.beat()
        return reading

    def live_picture(self, tries: int) -> tuple[np.ndarray, datetime]:
        for left in reversed(range(tries)):
            try:
                picture = self.camera.picture()
                if to_grey(picture).mean() < DARK_BRIGHTNESS:  # without its light this camera sees nothing
                    self.log("picture too dark: switching the camera light on")
                    self.light_on()
                    picture = self.camera.picture()
                    if to_grey(picture).mean() < DARK_BRIGHTNESS:
                        raise CameraError("picture still dark with the camera light switched on")
                return picture, clock()
            except CameraError as e:  # camera or network away, e.g. just after a wake
                self.problem("live picture", e)
                if not left:
                    raise
                self.beat()
                time.sleep(LIVE_RETRY_S)
        raise AssertionError("tries is at least 1")

    def light_on(self) -> None:
        if not self.camera.light(True):
            raise CameraError("the camera took the light command, but its light is still off")
        time.sleep(LIGHT_SETTLE_S)

    def ensure_light(self) -> None:
        if self.test or not KEEP_LIGHT_ON:
            return
        try:
            if self.camera.light():
                return
            self.light_on()
        except CameraError as e:
            self.problem("light", f"the camera light could not be switched on, the check goes on without it: {e}")
            return
        self.log("the camera light was off: switched on")
        if self.state["phase"] == "armed":
            self.log("the dry picture may be from another light; --reset with dry towels takes a new one")

    # --- the steps ------------------------------------------------------------------------------

    def begin(self) -> None:
        """Read the state, count this run as failed until it ends well, and say what earlier runs could not."""
        fresh = {"phase": "waiting", "started_at": iso(clock()), "frames": 0, "first_wet": {}}
        known = json.loads(self.state_file.read_text(encoding="utf-8")) if self.state_file.exists() else {}
        self.state = fresh | known
        failed = self.state.get("failed_runs", 0)
        self.state["failed_runs"] = failed + 1
        self.show_state()
        self.save()
        self.resend()
        if failed >= FAILED_RUNS_ALERT:  # said now, so it is said even if every run hangs
            self.warn(f"{failed} times in a row", self.last_class)
        self.camera = Camera(SITE["camera"])  # before anything is deleted: a missing password deletes nothing
        if self.reset or self.test:
            for f in [*self.frames.glob("*.jpg"), self.dry_file]:
                f.unlink(missing_ok=True)
            self.state = fresh | {"failed_runs": failed + 1}
        self.state.pop("gap", None)
        if self.state["phase"] == "done":  # of an earlier version: no alarm ends the check
            self.state["phase"] = "armed"
        self.show_state()

    def work(self) -> str | None:
        """All six steps. The failure class, or None."""
        self.begin()
        self.beat(at_once=True)
        try:
            with self.file.step("recordings"):
                if self.test:
                    picture, at = self.live_picture(LIVE_TRIES)
                    self.arm(picture, at, shifted(at, -REHEARSAL_S))
                self.ask_recordings()
        except CameraError as e:
            if self.state["phase"] == "waiting":  # a rehearsal that got no dry picture
                self.file.met("camera-reachable", False)
                self.summary = "The camera did not answer."
                return "camera-unreachable"
            self.unanswered = True
            self.problem("list of recordings", e)
        with self.file.step("scan"):
            self.scan_recording()
            self.beat(f"{self.pictures['asked']} pictures" if self.pictures["asked"] else "nothing to look up")
        live, armed_now = None, False
        try:
            with self.file.step("live"):
                if self.state["phase"] == "waiting":
                    armed_now = self.wait_for_dry()
                else:
                    live = self.look_now()
            self.file.met("camera-reachable", True)
        except CameraError:
            self.file.met("camera-reachable", False)
            return self.without_live_picture()
        with self.file.step("search"):
            found = now = None
            if live:
                found, now = self.search(live)
                self.details |= {"towels": {z: round(s, 3) for z, s in live.total.items()},
                                 "wet": [z for z in live.total if z in now.wet],
                                 "window": {"from": self.start or live.at, "to": live.at, "checked_to": found.done_to}}
                self.beat(at_once=True)
            else:
                self.beat("nothing to search")
        with self.file.step("alerts"):
            if armed_now:
                self.notify("Leak watch armed", "All towels read dry. The counter has started.", "armed", loud=False)
            if live:
                self.tell(live, found, now)
        with self.file.step("save"):
            if live and not self.unanswered:
                self.commit(live, found)
            if not self.undelivered:
                self.state["failed_runs"] = 0
                self.state["sent"] = [key for key in self.state.get("sent", []) if not key.startswith("failing-")]
            self.save()
            self.delete_old()
        return "alert-not-sent" if self.undelivered else None

    def arm(self, picture: np.ndarray, at: datetime, since: datetime) -> None:
        grey = to_grey(picture)
        self.masks = zone_masks(grey.shape)
        np.save(self.dry_file, grey)
        self.state.update(phase="armed", armed_at=iso(since), sampled_at=iso(since))
        self.save_frame(picture, {z: np.zeros_like(m) for z, m in self.masks.items()}, "all dry: watch armed", at)

    def ask_recordings(self) -> None:
        """Where the scan starts: at the end of the last check, or where the recording starts."""
        if self.state["phase"] == "waiting" or "sampled_at" not in self.state:
            return
        self.start, now = datetime.fromisoformat(self.state["sampled_at"]), clock()
        if utc_offset(self.start) != utc_offset(now):  # an hour that exists twice, or not at all, cannot be told apart
            self.why = "clock change"
        elif seconds_between(self.start, now) < COARSE_STEP_S + RECORDING_END_S + CONFIRM_S:
            self.scan_from = self.start  # no look is due, but the search may ask for the minutes before the live picture
        else:
            self.why = "the camera did not say what it has recorded"
            since = self.camera.recorded_since()
            self.why = "no readable recording" if since else "the camera has no recording"
            self.scan_from = since and max(since, self.start)

    def scan_recording(self, before: datetime | None = None) -> None:
        """Every look up to 7 minutes ago that is not done yet. The one after the live picture (`before`) also covers the
        time that went by during the first, for example when the computer slept."""
        if self.scan_from and self.finished:
            end = shifted(clock(), -RECORDING_END_S - CONFIRM_S)
            end = min(end, before) if before else end
            self.readings, self.looked_to = scan(self.scan_from, end, self.look)
            self.finished = self.looked_to >= end

    def wait_for_dry(self) -> bool:
        """Two pictures in which every towel lies there and reads dry arm the check."""
        self.ensure_light()  # the dry picture must be taken in the light that stays on
        for number in range(DRY_PICTURES):
            if number:
                time.sleep(CONFIRM_S)
            picture, at = self.live_picture(LIVE_TRIES)
            grey = to_grey(picture)
            masks = zone_masks(grey.shape)
            share = {z: float(wet_in_one_picture(grey, m).sum() / m.sum()) for z, m in masks.items()}
            self.log("waiting for dry towels: " + ", ".join(f"{z[0]} {s:.0%}" for z, s in share.items()))
            self.summary = "Waiting for dry towels."
            if not all(share[z] < DRY_MAX and np.median(grey[m]) > MIN_TOWEL_BRIGHTNESS for z, m in masks.items()):
                return False
        self.arm(picture, at, at)
        self.details |= {"towels": {z: round(s, 3) for z, s in share.items()}, "wet": []}
        self.summary = "All towels read dry: armed."
        return True

    def look_now(self) -> Reading:
        """The live picture; a second one must agree before it changes anything."""
        self.ensure_light()
        live = self.judge(*self.live_picture(LIVE_TRIES), "live")
        wet = self.wet_at_start()
        change = find_arrivals([self.last_known(live), live], wet, nothing_recorded, live.at, live.at)
        if change.arrivals or change.dried or max(live.total.values()) >= TRIGGER:
            time.sleep(CONFIRM_S)
            try:
                live = agreed(live, self.judge(*self.live_picture(CONFIRM_TRIES), "live"), wet)
            except CameraError:
                self.log("no second live picture: the first one counts")  # silence is the worse error
        self.try_recording_again(live.at)
        self.live = live
        return live

    def try_recording_again(self, before: datetime) -> None:
        """The camera answers now: ask once more for what failed, and for what was recorded since."""
        if self.unanswered:
            try:
                self.ask_recordings()
                self.unanswered = False
            except CameraError as e:
                self.problem("list of recordings", e)
        for at in self.failed:
            del self.seen[at]
        if self.fetch_fails >= FETCH_FAILS:
            self.finished = True  # not out of budget: the scan may go on
        self.failed, self.fetch_fails = set(), 0
        self.scan_recording(before)

    def wet_at_start(self) -> frozenset[str]:
        """Towels that were wet at `sampled_at`. The earlier version kept one without a wet section in `leak_alerts` only."""
        alerted = {z for z, at in self.state.get("leak_alerts", {}).items() if at <= self.state.get("sampled_at", "")}
        return frozenset(self.state["first_wet"]) | alerted

    def last_known(self, live: Reading) -> Reading:
        keys = ["sampled_at", "armed_at", "started_at"]
        if self.state.get("seen_with", "") == self.state.get("sampled_at"):  # else the earlier version moved `sampled_at` alone
            keys.insert(0, "seen_at")
        known = next(self.state[key] for key in keys if key in self.state)
        at = min(datetime.fromisoformat(known), shifted(live.at, -SEARCH_TO_S))  # earlier also when the clock was set back
        return Reading(at, self.state.get("shares", {}), {})

    def search(self, live: Reading | None) -> tuple[Found, Found]:
        """What happened up to the end of the finished part, which is kept, and from there to the live picture, which the
        next run searches again. Without a live picture the finished part ends with the scan."""
        self.allowed, self.fetch_fails = MAX_PICTURES, self.fetch_fails if live is None else 0
        complete = live is not None and self.finished
        end = live.at if complete else self.looked_to
        look: Callable = self.look if self.scan_from else nothing_recorded
        readings = [self.last_known(live or Reading(clock(), {}, {})), *self.readings, *([live] if complete else [])]
        newest = min(shifted(clock(), -RECORDING_END_S), live.at if live else end)
        found = find_arrivals(readings, self.wet_at_start(), look, newest, end)
        self.known = [r for r in readings if r.at <= found.done_to]
        if live is None or found.done_to == live.at:
            return found, Found([], {}, found.wet, found.done_to)
        last = Reading(found.done_to, self.known[-1].shares, {})
        return found, find_arrivals([last, live], found.wet, nothing_recorded, live.at, live.at)

    def without_live_picture(self) -> str:
        """The camera is away. Recorded water still alerts; `sampled_at` stays, so the next run checks this time again."""
        self.summary = "The camera did not answer."
        with self.file.step("search"):
            found = self.search(None)[0] if self.readings else None
        with self.file.step("alerts"):
            if found:
                self.tell_arrivals(found.arrivals, None)
        with self.file.step("save"):
            self.save()
        return "camera-unreachable"

    # --- what a run tells -----------------------------------------------------------------------

    def entry(self, arrival: Arrival) -> dict:
        """One arrival as `first_wet` keeps it. The earlier version needs a section, also when none led."""
        section = arrival.section or max((share, (r, c)) for r, row in enumerate(self.shares_at(arrival))
                                         for c, share in enumerate(row))[1]
        edge = edge_of(*section) if arrival.section else "surface (no single section led)"
        unseen_from = {"unseen_from": iso(arrival.unseen_from)} if arrival.unseen_from else {}
        return {"section": list(section), "at": iso(arrival.at), "edge": edge, "after": self.after(arrival.at)} | unseen_from

    def shares_at(self, arrival: Arrival) -> list[list[float]]:
        reading = self.seen.get(arrival.at) or self.live
        return reading.shares[arrival.zone]

    def still_wet(self, first_wet: dict[str, dict], found: Found) -> dict[str, dict]:
        """`first_wet` after what was found: the latest water on each towel that is wet at its end."""
        return {z: v for z, v in first_wet.items() if z in found.wet} | {
            a.zone: self.entry(a) for a in found.arrivals if a.zone in found.wet}

    def tell(self, live: Reading, found: Found, now: Found) -> None:
        self.tell_arrivals(found.arrivals + now.arrivals, live)
        self.tell_leak(live, self.still_wet(self.still_wet(self.state["first_wet"], found), now))
        self.close(live, found, now)

    def told(self, arrival: Arrival) -> bool:
        """Whether an alert of this window already told this water. A live picture told it at a later time than the
        recording gives, and it can have been told by a run that did not finish."""
        keys = self.state.get("sent", []) + [u["key"] for u in self.state.get("unsent", [])]
        start = f"first-{arrival.zone}-"
        times = [key[len(start):] for key in keys if key.startswith(start) and len(key) == len(start) + len(iso(arrival.at))]
        return any(iso(arrival.last_dry) < at for at in times)

    def tell_arrivals(self, arrivals: list[Arrival], live: Reading | None) -> None:
        """One alert per towel. Its key has the time of the last arrival in it, so none of them is told again."""
        news = [a for a in arrivals if not self.told(a)]
        for zone in dict.fromkeys(a.zone for a in news):
            first, *later = own = [a for a in news if a.zone == zone]
            recorded = live is None or first.at != live.at
            text = self.arrival_text(first, recorded)
            text += "".join(" " + self.arrival_text(a, recorded, "Wet again") for a in later)
            if recorded:
                text += (" Found in the camera's recording, to be confirmed by live pictures."
                         " A change of light can look like water.")
            title = f"Water reached towel {zone}"
            self.notify(f"Seen in the recording: {title[0].lower()}{title[1:]}" if recorded else title, text,
                        f"first-{zone}-{iso(own[-1].at)}")

    def arrival_text(self, a: Arrival, recorded: bool, how: str = "First wet") -> str:
        edge = self.entry(a)["edge"]
        if a.unseen_from:
            text = (f"Wet at its {edge} when seen again at {minute(a.at)}. Not seen since {minute(a.unseen_from)}, "
                    "so the water came in that time and maybe at another place.")
        elif recorded and seconds_between(a.last_dry, a.at) > SEARCH_TO_S:
            text = f"{how} at its {edge} between {minute(a.last_dry)} and {minute(a.at)}, {self.after(a.at)} after dry."
        else:
            text = f"{how} at its {edge} at {minute(a.at)}, {self.after(a.at)} after dry."
        return text + self.dry_text(a)

    @staticmethod
    def dry_text(a: Arrival) -> str:
        return f" Dry again by {minute(a.dry_by)}." if a.dry_by else ""

    def tell_leak(self, live: Reading, first_wet: dict[str, dict]) -> None:
        """Alert for the towels past the trigger, unless each was named in the last REPEAT_S."""
        past = [z for z, share in live.total.items() if share >= TRIGGER]
        alerts = self.state.get("leak_alerts", {})

        def dry_before(zone: str) -> str:  # the water now on this towel came after this time
            first = first_wet.get(zone, {"at": ""})
            return first.get("unseen_from", first["at"])

        new = [z for z in past if z not in alerts or alerts[z] < dry_before(z)]
        due = new or [z for z in past if z not in self.resent
                      and not 0 <= seconds_between(datetime.fromisoformat(alerts[z]), live.at) < REPEAT_S]
        if not due:
            return
        named = max(due, key=live.total.get)
        arrivals = [datetime.fromisoformat(first_wet[z]["at"]) for z in past if z in first_wet]
        first = min(arrivals, default=live.at)
        if new and self.scan_from:
            self.fetch_around(first)
        video = self.timelapse(shifted(first, -VIDEO_LEAD_S), live.at)
        if video:
            self.state["video"] = str(video)
            self.file.artifact("video", video)
        proof = f"Video: {video}" if video else f"The video could not be built; the frames are in {self.frames}"
        order = sorted(first_wet.items(), key=lambda kv: kv[1]["at"])
        story = "; ".join(f"{z} at its {v['edge']} after {v['after']}"
                          + (f" (not seen since {minute(v['unseen_from'])})" if "unseen_from" in v else "")
                          for z, v in order) or "no single section led"
        others = ", ".join(f"{z} {live.total[z]:.0%} wet" for z in past if z != named)
        self.notify(f"{'Leak found' if named in new else 'Still wet'}: towel {named} is {live.total[named]:.0%} wet",
                    (f"Also: {others}. " if others else "") + f"Order of arrival: {story}. {proof}. "
                    "A change of light can look like water: check the video. "
                    "The next check runs at the next wake, sign-in or daily time.", f"leak-{iso(live.at)}",
                    zones=past, at=live.at)

    def fetch_around(self, first: datetime) -> None:
        """Frames for the video, from what is left of the budget: the scan leaves only one per 30 minutes."""
        newest = shifted(clock(), -RECORDING_END_S)
        try:
            for offset in range(-VIDEO_LEAD_S, VIDEO_AFTER_S + 1, VIDEO_STEP_S):
                if seconds_between(shifted(first, offset), newest) >= 0:
                    self.look(shifted(first, offset))
        except OutOfBudget:
            self.log("no more pictures in this run: the video has fewer frames")

    def timelapse(self, start: datetime, at: datetime) -> Path | None:
        """The frames since `start` as one mp4, thinned to VIDEO_MAX_FRAMES. None when it could not be built."""
        out = self.run / f"leak-timelapse-{at:%Y-%m-%d-%H%M}.mp4"
        frames = sorted(f for f in self.frames.glob("*-*.jpg") if f.stem >= f"{start:{FRAME_NAME}}")
        pictures = b"".join(f.read_bytes() for f in frames[::-(-len(frames) // VIDEO_MAX_FRAMES) or 1])
        self.beat("building the video")
        try:
            r = subprocess.run(
                [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-f", "image2pipe", "-framerate", str(VIDEO_FPS), "-c:v", "mjpeg",
                 "-i", "-", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out)],
                input=pictures, capture_output=True, timeout=VIDEO_TIMEOUT_S, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:  # boundary: the alert must still go out without the video
            self.problem("video", f"time-lapse failed: not finished in {VIDEO_TIMEOUT_S} s")
            return None
        if r.returncode or not out.exists():
            self.log(f"ffmpeg: {r.stderr[-300:].decode('utf-8', 'replace')}")
            self.problem("video", f"time-lapse failed (ffmpeg exit {r.returncode})")
            return None
        return out

    def close(self, live: Reading, found: Found, now: Found) -> None:
        """The one closing notice: what was checked, what was not, what was found, and every towel now."""
        start = self.start or live.at
        holes = [(start, live.at)] if self.why == "clock change" else unseen(self.known, start, found.done_to)
        rest = found.done_to != live.at
        for a, b in holes:
            self.file.deviation("not-seen", f"Not checked: {self.why}", a, b)
        if rest:
            self.file.deviation("carried-over", "Left for the next run", found.done_to, live.at)
        lines = [f"Not checked: from {minute(a)} to {minute(b)}, {self.why}." for a, b in holes]
        if holes:
            lines.append(f"Water that came and dried in that time was not noticed. {self.pictures['asked']} recorded pictures "
                         "were asked for.")
        else:
            lines.append(f"Checked from {minute(start)} to {minute(found.done_to)}: every {COARSE_STEP_S // 60} minutes, "
                         f"{self.pictures['asked']} pictures.")
        if self.unanswered:
            lines.append("The next run tries this time again.")
        if rest:
            lines.append(f"The next run goes on from {minute(found.done_to)}.")
        for a in found.arrivals + now.arrivals:
            how = "wet when seen again" if a.unseen_from else "first wet"
            lines.append(f"Towel {a.zone}: {how} at its {self.entry(a)['edge']} at {minute(a.at)}.{self.dry_text(a)}")
        lines += [f"Towel {z} was dry again by {minute(at)}." for z, at in {**found.dried, **now.dried}.items()]
        if not (found.arrivals or now.arrivals or holes):
            lines.append("No new water.")
        towels_now = "Now: " + ", ".join(f"{z} {s:.0%} wet" for z, s in live.total.items()) + "."
        title = "Leak check could not check part of the time" if holes else "Leak check done"
        self.summary = f"{title}. {towels_now}"
        self.notify(title, " ".join([*lines, towels_now]), f"check-{iso(start)}-{iso(live.at)}", loud=bool(holes))

    # --- the end --------------------------------------------------------------------------------

    def commit(self, live: Reading, found: Found) -> None:
        """Everything up to `found.done_to` was judged or reported: the next run starts there."""
        state, done_to, last = self.state, iso(found.done_to), self.known[-1]
        state["first_wet"] = self.still_wet(state["first_wet"], found)
        dried = found.dried | {a.zone: a.dry_by for a in found.arrivals if a.dry_by}
        state["leak_alerts"] = {z: at for z, at in state.get("leak_alerts", {}).items()
                                if z not in dried or at >= iso(dried[z])}
        for kept in state.get("unsent", []):  # a towel that dried since this alert is not wet because of it
            if "zones" in kept:
                kept["zones"] = [z for z in kept["zones"] if z not in dried or kept["key"].removeprefix("leak-") >= iso(dried[z])]
        # an alert about water after `done_to` stays, so the next run does not tell it again
        state["sent"] = [key for key in state.get("sent", [])
                         if key.startswith("failing-") or key.startswith("first-") and key[-len(done_to):] > done_to]
        state.update(sampled_at=done_to, seen_at=iso(last.at), seen_with=done_to, shares=last.shares)

    def delete_old(self) -> None:
        now = clock().timestamp()
        for folder, pattern, days in ((self.frames, "*.jpg", KEEP_FRAMES_DAYS),
                                      (self.run / "runs", "*.json", KEEP_RUN_FILES_DAYS)):
            for f in folder.glob(pattern):
                if f.stat().st_mtime < now - days * 24 * 3600:
                    try:
                        f.unlink()
                    except PermissionError:  # someone reads it: the next run deletes it
                        self.log(f"{f.name} is open and was not deleted")

    def go(self) -> int:
        """One whole run. The exit code."""
        try:
            failure = self.work()
        except ConfigError as e:
            failure, self.summary = "config", f"config problem: {e}"
        except Exception as e:  # boundary: whatever it was, the run file says so; the text of it can hold anything
            failure, self.summary = "internal", f"unexpected error: {type(e).__name__}"
        try:
            if failure:
                self.tell_failure(failure)
            if "phase" in self.details:  # else the state was never read
                self.last_beat()
            status = self.file.finish(self.summary, failure)
        except OSError as e:
            self.log(f"the result could not be written: {type(e).__name__}")
            return 1
        self.log(f"{status}: {self.summary}")
        return 1 if failure else 0

    def tell_failure(self, failure: str) -> None:
        if not self.state:  # nothing can be counted or saved then, so this is said at once; TeleFi drops a repeat of the day
            self.state = {"started_at": "unknown"}
            self.save = lambda: None
            self.warn("and cannot read its own state file", failure)
        elif self.state["failed_runs"] >= FAILED_RUNS_ALERT:
            self.warn(f"{self.state['failed_runs']} times in a row", failure)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--reset", action="store_true", help="forget the state, then one run")
    ap.add_argument("--test", action="store_true", help="silent rehearsal in run-test/")
    ap.add_argument("--scheduled", action="store_true", help="record the run as started by the schedule")
    args = ap.parse_args()
    run = HERE / ("run-test" if args.test else "run")
    locked, ended = threading.Event(), threading.Event()
    threading.Thread(target=end_after_limit, args=(run, locked, ended), daemon=True).start()
    try:
        lock = lock_folder(run)
        if lock is None:
            print(f"another run is at work in {run}: nothing changed")
            return 0
        with lock, scratch_folder(run):
            locked.set()
            return Check(run, args.test, args.reset, args.scheduled).go()
    finally:
        ended.set()


if __name__ == "__main__":
    sys.exit(main())
