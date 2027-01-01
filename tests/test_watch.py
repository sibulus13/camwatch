"""The leak check: zones, one run at a time, and what it tells the phone and the run file.
docs/work/leak-check-once-v1 (track E), and what is left of camwatch-v1 and watch-replay-v1.
Fakes only: no camera, no alert, no real run folder. Only test_live_rehearsal uses a real camera, behind a switch."""
from __future__ import annotations

import copy
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import numpy as np
import pytest
from PIL import Image

import runfile
import scan
import towels
import watch
from camera import CameraError
from config import ConfigError

ROOT = Path(__file__).resolve().parents[1]
HEIGHT, WIDTH = 400, 600
PAPER, WET_PAPER, NIGHT = 200, 100, 2  # brightness
SCRIPT_TIMEOUT_S = 60
LIVE_TIMEOUT_S = 600
NOW = datetime(2027, 1, 8, 7, 0)
FETCH_S = 2
AWAY = CameraError("garage: control port failed (TimeoutError)")
RIGHT_SECTION_OF_A = (slice(200, 226), slice(175, 201))  # third row, last column: the right edge only
ALL_OF_A = (slice(150, 251), slice(100, 201))
ALL_OF_B = (slice(150, 251), slice(300, 501))
STEPS = ["recordings", "scan", "live", "search", "alerts", "save"]
V2_TYPES = {"phase": str, "started_at": str, "frames": int, "first_wet": dict, "armed_at": str, "sampled_at": str,
            "shares": dict, "leak_alerts": dict, "video": str, "fired_at": str}
V3_TYPES = V2_TYPES | {"seen_at": str, "sent": list, "unsent": list, "failed_runs": int, "seen_with": str}


# ---- what the tests are made of: a clock, a room with a camera, and everything that leaves a run ----

def look(brightness: float = PAPER) -> np.ndarray:
    return np.full((HEIGHT, WIDTH, 3), brightness, dtype=np.float32)


def wet_look(*areas: tuple[slice, slice]) -> np.ndarray:
    picture = look()
    for area in areas:
        picture[area] = WET_PAPER
    return picture


def look_with_wet_a(percent: int) -> np.ndarray:
    return wet_look((slice(150, 251), slice(100, 100 + percent)))  # zone A of the example config is x 100-200, y 150-250


def always(shown) -> Callable:
    return lambda at: shown


always_dry = always(look())


def between(start: datetime, end: datetime, inside, outside: Callable = always_dry) -> Callable:
    return lambda at: inside if start <= at < end else outside(at)


def minutes(span: timedelta) -> float:
    return span.total_seconds() / 60


def iso(at: datetime) -> str:
    return at.isoformat(timespec="seconds")


class Clock:
    """The PC's clock. Waiting and fetching move it; a nap is a time the PC sleeps; back_at is when its summer time ends."""

    def __init__(self) -> None:
        self.back_at, self.naps = None, []
        self.set(NOW)

    def offset(self, seconds: float) -> int:
        return 3600 if self.back_at is not None and seconds < self.back_at else 0

    def set(self, at: datetime) -> None:
        self.seconds = self.timestamp(at)

    def timestamp(self, at: datetime) -> float:
        local = (at.replace(fold=0) - datetime(1970, 1, 1)).total_seconds()
        summer = self.back_at is not None and local - 3600 < self.back_at
        repeated = self.back_at is not None and self.back_at <= local < self.back_at + 3600
        return local - 3600 if summer and not (repeated and at.fold) else local

    def sleeps_from(self, start: datetime, end: datetime) -> None:
        self.naps.append((self.timestamp(start), self.timestamp(end) - self.timestamp(start)))

    def advance(self, seconds: float) -> None:
        self.seconds += seconds
        for nap in [n for n in self.naps if n[0] <= self.seconds]:
            self.naps.remove(nap)
            self.seconds += nap[1]


@pytest.fixture(autouse=True)
def clock(monkeypatch, tmp_path) -> Clock:
    """No real waiting, and main() works in a temporary folder."""
    fake = Clock()

    class FakeDatetime(datetime):
        @classmethod
        def fromtimestamp(cls, seconds, tz=None):
            local = datetime(1970, 1, 1) + timedelta(seconds=seconds + fake.offset(seconds))
            repeated = fake.back_at is not None and fake.back_at <= seconds < fake.back_at + 3600
            return cls(local.year, local.month, local.day, local.hour, local.minute, local.second, local.microsecond,
                       fold=int(repeated))

        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(fake.seconds)

        def timestamp(self):
            return fake.timestamp(datetime(self.year, self.month, self.day, self.hour, self.minute, self.second,
                                           self.microsecond, fold=self.fold))

    masks: dict[tuple, np.ndarray] = {}  # the same masks as ever, drawn once: these tests judge thousands of pictures
    draw = towels.polygon_mask

    def drawn_once(shape: tuple[int, int], corners: list[tuple[float, float]]) -> np.ndarray:
        key = (shape, tuple(corners))
        if key not in masks:
            masks[key] = draw(shape, corners)
        return masks[key]

    monkeypatch.setattr(towels, "polygon_mask", drawn_once)
    monkeypatch.setattr(watch, "datetime", FakeDatetime)
    monkeypatch.setattr(watch.time, "sleep", fake.advance)
    monkeypatch.setattr(watch, "HERE", tmp_path)
    return fake


class Alert(NamedTuple):
    title: str
    text: str
    key: str
    loud: bool


@pytest.fixture(autouse=True)
def sent(monkeypatch) -> list[Alert]:
    """Every alert that left a run. Nothing is really sent."""
    alerts: list[Alert] = []
    monkeypatch.setattr(watch, "alert", lambda *alert: alerts.append(Alert(*alert)))
    return alerts


def of_kind(sent: list[Alert], kind: str) -> list[Alert]:
    return [a for a in sent if a.key.startswith(f"{kind}-")]


def loud(sent: list[Alert]) -> list[str]:
    return [a.key.split("-")[0] for a in sent if a.loud]


@pytest.fixture(autouse=True)
def versions(monkeypatch) -> list[dict]:
    """leak-check-once-v1/AC-11 (a): every version of every run file that any test here writes is valid, its steps
    only move forward, and it holds neither the password nor the camera's address."""
    written: list[dict] = []
    real = runfile.write_run
    monkeypatch.setattr(runfile, "write_run", lambda path, data: written.append(copy.deepcopy(data)) or real(path, data))
    yield written
    reached: dict[tuple, int] = {}
    order = ["waiting", "running", "ok", "failed", "not-reached"]
    for data in written:
        runfile.check(data)
        text = json.dumps(data)
        assert "test-password" not in text and "192.168.0.50" not in text
        for step in data["steps"]:
            key = data["run_id"], step["id"]
            assert order.index(step["state"]) >= reached.get(key, 0)
            reached[key] = order.index(step["state"])


class RoomCamera:
    """camera.v1: `live` and `stored` say what the camera shows at a time; an error among them is raised."""

    def __init__(self, clock: Clock, live: Callable, stored: Callable | None = None, since=datetime(2026, 12, 1),
                 fetch_s: float = FETCH_S, light_is_on: bool = True, light_works: bool | None = True) -> None:
        self.clock, self.live, self.stored, self.since, self.fetch_s = clock, live, stored or live, since, fetch_s
        self.light_is_on, self.light_works = light_is_on, light_works
        self.looks, self.asked, self.asked_since = 0, [], 0
        self.light_calls: list[bool] = []
        self.on_look: Callable[[], None] = lambda: None

    def picture(self) -> np.ndarray:
        self.looks += 1
        assert self.looks < 50, "one run looks again and again"
        self.on_look()
        return self._shown(self.live(watch.datetime.now()))

    def stored_picture(self, at: datetime) -> np.ndarray | None:
        self.asked.append(at)
        self.clock.advance(self.fetch_s)
        return self._shown(self.stored(at))

    def recorded_since(self) -> datetime | None:
        self.asked_since += 1
        return self._shown(self.since() if callable(self.since) else self.since)

    def light(self, on: bool | None = None) -> bool:
        if self.light_works is None:
            raise CameraError("garage: no light")
        if on is not None:
            self.light_calls.append(on)
            self.light_is_on = on and self.light_works
        return self.light_is_on

    @staticmethod
    def _shown(shown):
        if isinstance(shown, CameraError):
            raise shown
        return shown


@pytest.fixture
def run(tmp_path) -> Path:
    return tmp_path / "run"


@pytest.fixture
def check(monkeypatch) -> Callable:
    """One run, started as the command line does. Its exit code."""
    def start(camera, *arguments: str) -> int:
        monkeypatch.setattr(watch, "Camera", lambda name: camera)
        monkeypatch.setattr(sys, "argv", ["watch.py", *arguments])
        return watch.main()
    return start


def saved_state(run: Path) -> dict:
    return json.loads((run / "state.json").read_text(encoding="utf-8"))


def result(run: Path) -> dict:
    return runfile.latest(run)


def write_state(run: Path, **fields) -> None:
    run.mkdir(parents=True, exist_ok=True)
    np.save(run / "dry.npy", np.full((HEIGHT, WIDTH), PAPER, dtype=np.float32))
    (run / "state.json").write_text(json.dumps(fields), encoding="utf-8")


def armed_since(run: Path, sampled: datetime, **more) -> None:
    """The state file of the earlier version (watch-state.v2): armed, last sample at `sampled`."""
    dry = [[0.0] * towels.SECTIONS] * towels.SECTIONS
    write_state(run, **{"phase": "armed", "started_at": "2027-01-01T09:00:00", "frames": 7, "first_wet": {},
                        "armed_at": "2027-01-01T09:02:00", "sampled_at": iso(sampled), "shares": {"A": dry, "B": dry}} | more)


def deviations(run: Path) -> list[tuple[str, str, str]]:
    return [(d["kind"], d["from"], d["to"]) for d in result(run)["deviations"]]


def utc(at: str | datetime) -> str:
    return runfile.stamp(datetime.fromisoformat(at) if isinstance(at, str) else at)


def rectangle(left: float, top: float, right: float, bottom: float) -> list[tuple[float, float]]:
    return [(left, top), (right, top), (right, bottom), (left, bottom)]


PARTLY_OUTSIDE = rectangle(550, 10, WIDTH + 1, 60)
FULLY_OUTSIDE = rectangle(700, 10, 800, 60)
ON_THE_RIGHT_BORDER = rectangle(WIDTH, 10, WIDTH, 60)  # allowed corners, but no pixel inside


# ---- zones and wetness (camwatch-v1) ----

def test_every_zone_gets_a_mask_in_config_order(monkeypatch):
    """camwatch-v1/AC-2: a corner exactly on the border is allowed."""
    monkeypatch.setitem(towels.ZONES, "corner", rectangle(500, 300, WIDTH, HEIGHT))
    masks = towels.zone_masks((HEIGHT, WIDTH))
    assert list(masks) == ["A", "B", "corner"]
    assert all(m.shape == (HEIGHT, WIDTH) and m.dtype == bool and m.any() for m in masks.values())


@pytest.mark.parametrize("corners", [PARTLY_OUTSIDE, FULLY_OUTSIDE, ON_THE_RIGHT_BORDER, rectangle(10, -1, 60, 40)])
def test_zone_outside_or_empty_is_a_named_config_error(monkeypatch, corners):
    """camwatch-v1/AC-2"""
    monkeypatch.setitem(towels.ZONES, "by the drain", corners)
    with pytest.raises(ConfigError, match="by the drain.*600x400"):
        towels.zone_masks((HEIGHT, WIDTH))


@pytest.mark.parametrize("corners", [PARTLY_OUTSIDE, FULLY_OUTSIDE, ON_THE_RIGHT_BORDER])
def test_reference_patch_outside_is_a_named_config_error(monkeypatch, corners):
    """camwatch-v1/AC-2"""
    monkeypatch.setattr(towels, "WALL_PATCH", corners, raising=False)
    with pytest.raises(ConfigError, match="reference_patch.*600x400"):
        towels.zone_masks((HEIGHT, WIDTH))


def test_bad_zone_ends_the_one_picture_proof_with_one_line(tmp_path):
    """camwatch-v1/AC-2: zone B of the example config reaches x = 500."""
    Image.new("L", (400, 300), PAPER).save(tmp_path / "in.jpg")
    ended = run_towels(str(tmp_path / "in.jpg"), str(tmp_path / "out.jpg"))
    lines = (ended.stdout + ended.stderr).splitlines()
    assert (ended.returncode, len(lines)) == (1, 1)
    assert lines[0].startswith("config problem: zone 'B'")
    assert not (tmp_path / "out.jpg").exists()


@pytest.mark.parametrize("room, wet_share_of_a", [(0.7, 0.0), (1.3, 1.0)])
def test_light_correction_in_a_darker_and_a_brighter_room(room, wet_share_of_a):
    """camwatch-v1/AC-1: dry towels in a 30% darker room; towel A at half in a 30% brighter one."""
    masks = towels.zone_masks((HEIGHT, WIDTH))
    dry = np.full((HEIGHT, WIDTH), 150, dtype=np.float32)
    now = dry * room
    now[masks["A"]] *= 1 - wet_share_of_a / 2
    wet = watch.wet_against_dry(now, dry, masks)
    assert wet["A"].sum() == wet_share_of_a * masks["A"].sum()
    assert wet["B"].sum() == 0


@pytest.mark.parametrize("module", ["towels", "watch", "view"])
def test_missing_leak_watch_or_password_ends_with_one_line(tmp_path, module):
    """camwatch-v1/AC-8: loading any of the three without leak_watch ends the process, before any camera or port."""
    site = tmp_path / "config.json"
    site.write_text(json.dumps({"cameras": {"garage": {"host": "127.0.0.1"}}}), encoding="utf-8")
    ended = subprocess.run([sys.executable, "-c", f"import {module}"], cwd=ROOT, capture_output=True, text=True,
                           timeout=SCRIPT_TIMEOUT_S, env={**os.environ, "CAMWATCH_CONFIG": str(site)})
    lines = (ended.stdout + ended.stderr).splitlines()
    assert (ended.returncode, len(lines)) == (1, 1)
    assert lines[0].startswith("config problem: ") and "leak_watch" in lines[0]


@pytest.mark.parametrize("brightest, share_of_brightest, rest, wet_share", [
    (200, 0.50, 170, 0.50), (200, 0.50, 174, 0.0),  # wet is darker than 86% of dry paper, here 172
    (200, 0.06, 100, 0.94),  # 6% dry paper is enough to judge the rest
    (255, 0.04, 200, 0.0),  # 4% glare is not taken for dry paper
])
def test_wetness_limits_in_one_picture(brightest, share_of_brightest, rest, wet_share):
    """camwatch-v1/AC-1"""
    grey = np.full((100, 100), rest, dtype=np.float32)
    grey[:round(100 * share_of_brightest)] = brightest
    assert towels.wet_in_one_picture(grey, np.ones((100, 100), dtype=bool)).mean() == pytest.approx(wet_share)


def run_towels(*arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(ROOT / "towels.py"), *arguments], capture_output=True, text=True,
                          timeout=SCRIPT_TIMEOUT_S)


def test_one_picture_proof_without_arguments_shows_its_usage():
    """camwatch-v1, build amendment"""
    ended = run_towels()
    assert ended.returncode == 2 and ended.stderr.startswith("usage: ")


@pytest.mark.parametrize("kind", ["missing", "not a picture", "cut off"])
def test_unreadable_picture_ends_the_one_picture_proof_with_one_line(tmp_path, kind):
    """camwatch-v1, build amendment"""
    whole = tmp_path / "whole.jpg"
    Image.effect_noise((WIDTH, HEIGHT), 50).save(whole)
    (tmp_path / "not a picture.jpg").write_text("hello", encoding="utf-8")
    (tmp_path / "cut off.jpg").write_bytes(whole.read_bytes()[:5000])
    ended = run_towels(str(tmp_path / f"{kind}.jpg"), str(tmp_path / "out.jpg"))
    lines = (ended.stdout + ended.stderr).splitlines()
    assert (ended.returncode, len(lines)) == (1, 1)
    assert f"{kind}.jpg" in lines[0]


# ---- one run (leak-check-once-v1) ----

def test_a_cap_leaves_the_rest_to_the_next_run(clock, run, check, sent):
    """leak-check-once-v1/AC-3: 6 days, with water on day 1 that dries, and water on day 6 that stays."""
    start = NOW - timedelta(days=6)
    day_1, day_6 = start + timedelta(hours=10, minutes=4), NOW - timedelta(hours=3)
    armed_since(run, start)
    room = between(day_1, day_1 + timedelta(hours=3), look_with_wet_a(51), between(day_6, datetime.max, look_with_wet_a(60)))
    camera = RoomCamera(clock, room)
    assert check(camera) == 0
    state = saved_state(run)
    done_to = datetime.fromisoformat(state["sampled_at"])
    assert timedelta(days=4) < done_to - start < timedelta(days=4.2)
    on_the_grid = [t for t in camera.asked if (t - start) % timedelta(minutes=30) == timedelta(0)]
    assert len(on_the_grid) <= 200 and len(camera.asked) <= 300
    assert deviations(run) == [("carried-over", utc(done_to), utc(result(run)["details"]["window"]["to"]))]
    (first,) = of_kind(sent, "first")
    assert watch.minute(day_1) in first.text and "Dry again by" in first.text and "Not seen since" in first.text
    assert loud(sent) == ["first", "leak"]  # the water of now is alerted too
    assert state["first_wet"] == {}  # what is wet now lies after the finished part

    clock.advance(600)
    camera.asked.clear()
    assert check(camera) == 0
    assert min(camera.asked) > done_to
    assert saved_state(run)["first_wet"]["A"]["at"] == iso(day_6)
    assert loud(sent) == ["first", "leak"]  # no false "dry again", no second alert for the same water
    assert result(run)["status"] == "ok"


def test_a_slow_camera_leaves_the_rest_to_the_next_run(clock, run, check):
    """leak-check-once-v1/AC-3: the 20 minutes are used up."""
    armed_since(run, NOW - timedelta(days=1))
    camera = RoomCamera(clock, always_dry, fetch_s=60)
    assert check(camera) == 0
    assert len(camera.asked) == 20
    assert [d[0] for d in deviations(run)] == ["carried-over"]
    assert saved_state(run)["sampled_at"] == iso(NOW - timedelta(hours=14))


@pytest.mark.parametrize("since, seen_from", [(NOW - timedelta(days=1), NOW - timedelta(hours=23, minutes=30)), (None, None)])
def test_time_without_a_recording_is_named_and_passed(clock, run, check, sent, since, seen_from):
    """leak-check-once-v1/AC-4 (a) and (b): the card reaches back 1 of 3 days, or there is none; water comes live."""
    start = NOW - timedelta(days=3)
    armed_since(run, start)
    camera = RoomCamera(clock, between(NOW, datetime.max, look_with_wet_a(51)),
                        stored=lambda at: look() if since and at >= since else None, since=since)
    assert check(camera) == 0
    live_at = saved_state(run)["sampled_at"]
    assert deviations(run) == [("not-seen", utc(start), utc(seen_from or live_at))]
    assert loud(sent) == ["first", "leak", "check"]
    assert f"from {watch.minute(start)} to {watch.minute(seen_from or live_at)}" in of_kind(sent, "check")[0].text
    assert bool(camera.asked) == bool(since)


def test_a_card_that_does_not_answer_keeps_the_window(clock, run, check, sent):
    """leak-check-once-v1/AC-4 (c), as amended: the window is named loudly, live water alerts, and the next run checks it."""
    start, water = NOW - timedelta(days=1), NOW - timedelta(hours=5)
    armed_since(run, start)
    camera = RoomCamera(clock, between(water, datetime.max, look_with_wet_a(51)), since=AWAY)
    for _ in range(2):
        assert check(camera) == 0
        assert (camera.asked, [d[0] for d in deviations(run)]) == ([], ["not-seen"])
        assert saved_state(run)["sampled_at"] == iso(start)
        clock.advance(3600)
    assert loud(sent) == ["first", "leak", "check", "check"]  # the water once, the unchecked time each time
    camera.since = datetime(2026, 12, 1)
    assert check(camera) == 0
    assert saved_state(run)["first_wet"]["A"]["at"] == iso(water)
    assert loud(sent) == ["first", "leak", "check", "check"] and result(run)["status"] == "ok"


def test_one_failed_answer_of_the_card_loses_nothing(clock, run, check):
    """leak-check-once-v1, design verify: it is asked again once the live picture worked."""
    armed_since(run, NOW - timedelta(days=1))
    answers = iter([AWAY, datetime(2026, 12, 1)])
    camera = RoomCamera(clock, always_dry, since=lambda: next(answers))
    assert check(camera) == 0
    assert (len(camera.asked), result(run)["status"]) == (47, "ok")


def test_a_hole_of_days_is_passed_in_two_runs(clock, run, check, sent):
    """leak-check-once-v1/AC-4 (d)"""
    start = NOW - timedelta(days=6)
    back, water = start + timedelta(days=5), start + timedelta(days=5, hours=6)
    armed_since(run, start)
    room = between(water, datetime.max, look_with_wet_a(30))
    camera = RoomCamera(clock, room, stored=lambda at: room(at) if at >= back else None)
    assert check(camera) == 0
    state, (notice,) = saved_state(run), of_kind(sent, "check")
    reached = datetime.fromisoformat(state["sampled_at"])
    assert reached - start >= timedelta(days=4) and state["seen_at"] == iso(start)
    assert notice.loud and f"from {watch.minute(start)} to {watch.minute(reached)}" in notice.text
    assert deviations(run)[0] == ("not-seen", utc(start), utc(reached))
    assert check(camera) == 0
    assert deviations(run) == [("not-seen", utc(reached), utc(back))]
    assert saved_state(run)["first_wet"]["A"]["at"] == iso(water)
    assert len(set(camera.asked)) == len(camera.asked)


def test_stored_pictures_that_all_fail_are_passed_loudly(clock, run, check, sent):
    """leak-check-once-v1/AC-4 (e)"""
    start = NOW - timedelta(days=1)
    armed_since(run, start)
    assert check(RoomCamera(clock, always_dry, stored=always(AWAY))) == 0
    reached = saved_state(run)["sampled_at"]
    assert reached == iso(start + timedelta(minutes=90))
    assert [d[:2] for d in deviations(run)] == [("not-seen", utc(start)), ("carried-over", utc(reached))]
    assert loud(sent) == ["check"]


@pytest.mark.parametrize("failures", [1, 5])
def test_failures_that_pass_do_not_lose_readable_minutes(clock, run, check, sent, failures):
    """leak-check-once-v1, design verify: after a live picture that worked, the failed minutes are asked for again."""
    armed_since(run, NOW - timedelta(hours=12))
    answers = iter([AWAY] * failures)
    camera = RoomCamera(clock, always_dry, stored=lambda at: next(answers, look()))
    assert check(camera) == 0
    assert (result(run)["status"], loud(sent)) == ("ok", [])
    assert camera.asked[0] in camera.asked[failures:]


def test_one_run_tells_the_whole_story_of_a_leak(monkeypatch, clock, run, check, sent):
    """leak-check-once-v1/AC-5: a night with water, then the runs after it."""
    water, dried, again = NOW - timedelta(hours=4, minutes=-4), NOW + timedelta(hours=7), NOW + timedelta(hours=9)
    armed_since(run, NOW - timedelta(hours=9))
    films: list[list[bool]] = []
    real = watch.subprocess.run

    def film(command, **options):
        frames = [np.asarray(Image.open(io.BytesIO(b"\xff\xd8" + part)))[212, 112].mean() > 150
                  for part in options["input"].split(b"\xff\xd8")[1:]]
        films.append(frames)
        return real(command, **options)

    monkeypatch.setattr(watch.subprocess, "run", film)
    everywhere = between(water + timedelta(minutes=5), dried, wet_look(ALL_OF_A),
                         between(again, datetime.max, wet_look(ALL_OF_A)))
    camera = RoomCamera(clock, between(water, water + timedelta(minutes=5), wet_look(RIGHT_SECTION_OF_A), everywhere))
    assert check(camera) == 0
    assert loud(sent) == ["first", "leak"] and len(of_kind(sent, "check")) == 1
    first, leak = of_kind(sent, "first")[0], of_kind(sent, "leak")[0]
    assert "right edge (toward the window)" in first.text and watch.minute(water) in first.text
    assert leak.title.startswith("Leak found: towel A") and "The next check runs at" in leak.text
    (frames,) = films
    assert frames[0] and not frames[-1] and frames == sorted(frames, reverse=True)  # dry first, then wet to the end
    (video,) = result(run)["artifacts"]
    assert (run / video["path"]).stat().st_size > 0

    heard = []
    for at in (NOW + timedelta(hours=2), NOW + timedelta(hours=5, minutes=55),
               dried + timedelta(minutes=30), again + timedelta(minutes=30)):
        clock.set(at)
        sent.clear()
        assert check(camera) == 0
        heard.append([a.title.split(":")[0] for a in sent if a.loud])
    assert heard == [[], ["Still wet"], [], ["Seen in the recording", "Leak found"]]


def test_a_dry_night_is_one_quiet_notice(clock, run, check, sent):
    """leak-check-once-v1/AC-5"""
    armed_since(run, NOW - timedelta(hours=9))
    camera = RoomCamera(clock, always_dry)
    assert check(camera) == 0
    assert [(a.key[:5], a.loud) for a in sent] == [("check", False)]
    assert (len(camera.asked), camera.looks) == (17, 1)


def test_overlapping_triggers_check_once_and_alert_once(clock, tmp_path, run, check, sent, capsys):
    """leak-check-once-v1/AC-6"""
    def files() -> dict[str, tuple[int, int]]:
        return {str(f): (f.stat().st_mtime_ns, f.stat().st_size) for f in tmp_path.rglob("*")}

    armed_since(run, NOW - timedelta(hours=9))
    camera = RoomCamera(clock, between(NOW - timedelta(hours=4), datetime.max, look_with_wet_a(51)))
    seen: dict = {}

    def start_a_second_run() -> None:
        camera.on_look = lambda: None
        capsys.readouterr()
        before = files()
        seen.update(code=check(None, "--reset"), lines=len(capsys.readouterr().out.splitlines()), unchanged=files() == before)

    camera.on_look = start_a_second_run
    assert check(camera) == 0
    assert seen == {"code": 0, "lines": 1, "unchanged": True}
    clock.advance(600)
    camera.asked.clear()
    sent.clear()
    assert check(camera, "--scheduled") == 0
    assert (camera.asked, loud(sent), result(run)["started_by"]) == ([], [], "schedule")


class Died(BaseException):
    """The process ends here."""


@pytest.mark.parametrize("dies_at, heard", [("leak", ["first", "leak"]), ("check", ["first", "leak"])])
def test_a_run_that_died_is_closed_and_finished_by_the_next(monkeypatch, clock, run, check, sent, dies_at, heard):
    """leak-check-once-v1/AC-7"""
    armed_since(run, NOW - timedelta(hours=9))
    room = between(NOW - timedelta(hours=4), datetime.max, look_with_wet_a(51))
    deliver = watch.alert

    def dies(title: str, text: str, key: str, is_loud: bool) -> None:
        if key.startswith(dies_at):
            raise Died
        deliver(title, text, key, is_loud)

    monkeypatch.setattr(watch, "alert", dies)
    first_camera, camera = RoomCamera(clock, room), RoomCamera(clock, room)
    with pytest.raises(Died):
        check(first_camera)
    dead = result(run)
    assert dead["status"] == "running"
    monkeypatch.setattr(watch, "alert", deliver)
    clock.advance(1800)
    assert check(camera) == 0
    closed = json.loads((run / "runs" / f"{dead['run_id']}.json").read_text(encoding="utf-8"))
    assert (closed["status"], closed["failureClass"]) == ("failed", "interrupted")
    assert min(camera.asked) == min(first_camera.asked)
    assert loud(sent) == heard and len(of_kind(sent, "check")) == 1
    assert saved_state(run)["failed_runs"] == 0


def test_failed_runs_are_visible_and_alert_at_the_second(clock, run, check, sent):
    """leak-check-once-v1/AC-8: the camera's recording answers, its live picture does not."""
    start = NOW - timedelta(hours=9)
    armed_since(run, start)
    camera = RoomCamera(clock, always(AWAY), stored=between(NOW - timedelta(hours=4), datetime.max, look_with_wet_a(51)))
    heard = []
    for _ in range(3):
        sent.clear()
        camera.looks = 0
        assert check(camera) == 1
        assert (result(run)["failureClass"], camera.looks) == ("camera-unreachable", 5)
        assert saved_state(run)["sampled_at"] == iso(start)
        heard.append(loud(sent))
        clock.advance(600)
    assert heard == [["first"], ["failing"], []]
    clock.advance(24 * 3600)
    sent.clear()
    camera.live = always_dry
    assert check(camera) == 0
    (failing,) = of_kind(sent, "failing")  # the next day, at the start: it does not depend on how this run ends
    assert "3 times in a row: camera-unreachable" in failing.text and watch.minute(start) in failing.text
    assert saved_state(run)["failed_runs"] == 0


@pytest.mark.parametrize("breaks, failure_class", [
    (lambda patch: patch.setitem(towels.ZONES, "by the drain", PARTLY_OUTSIDE), "config"),
    (lambda patch: patch.setattr(watch, "render", lambda *_: 1 / 0), "internal"),
    (lambda patch: patch.setattr(watch, "find_arrivals", lambda *_: json.loads("private words")), "internal"),
])
def test_a_problem_of_its_own_fails_the_run_and_is_named(monkeypatch, clock, run, check, sent, breaks, failure_class):
    """leak-check-once-v1/AC-8: a config problem, and two unexpected errors whose text is written nowhere."""
    armed_since(run, NOW - timedelta(hours=2))
    breaks(monkeypatch)
    for _ in range(2):
        assert check(RoomCamera(clock, always_dry)) == 1
        assert (result(run)["status"], result(run)["failureClass"]) == ("failed", failure_class)
    assert loud(sent) == ["failing"]
    everything = "".join(f.read_text(encoding="utf-8") for f in [run / "watch.log", *run.rglob("*.json")])
    assert "division by zero" not in everything and "Expecting value" not in everything


def test_a_state_file_that_cannot_be_read_is_loud_and_kept(clock, run, check, sent):
    """leak-check-once-v1/AC-8: no count can be read or saved then, so the first such run already alerts."""
    run.mkdir()
    (run / "state.json").write_text("{", encoding="utf-8")
    assert check(RoomCamera(clock, always_dry)) == 1
    assert (result(run)["failureClass"], loud(sent)) == ("internal", ["failing"])
    assert (run / "state.json").read_text(encoding="utf-8") == "{"


HUNG = """
import sys, tempfile, threading
from pathlib import Path
import watch

class Camera:
    def light(self, on=None): return True
    def picture(self):
        Path(tempfile.mkdtemp(), "stored.h264").write_bytes(b"video")
        threading.Event().wait()

watch.HERE, watch.RUN_LIMIT_S = Path(sys.argv[1]), 3
watch.Camera = lambda name: Camera()
watch.alert = lambda *alert: print("ALERT", alert[2])
sys.argv[1:] = []
sys.exit(watch.main())
"""


def test_a_hung_run_ends_itself(clock, tmp_path, run, check, sent):
    """leak-check-once-v1/AC-9: two processes whose camera never returns; the limit is 3 s here."""
    (tmp_path / "temp").mkdir()
    own = os.environ | dict.fromkeys(("TMP", "TEMP", "TMPDIR"), str(tmp_path / "temp"))
    for _ in range(2):
        ended = subprocess.run([sys.executable, "-c", HUNG, str(tmp_path)], cwd=ROOT, capture_output=True, text=True,
                               timeout=SCRIPT_TIMEOUT_S, env=own)
        assert ended.returncode == 1 and "ALERT" not in ended.stdout
        hung = result(run)
        assert (hung["status"], hung["failureClass"]) == ("failed", "interrupted")  # written before the process ended
        took = datetime.fromisoformat(hung["updated_at"]) - datetime.fromisoformat(hung["started_at"])
        assert took <= timedelta(seconds=10)
        assert not [*tmp_path.rglob("stored.h264")]
    assert check(RoomCamera(clock, always_dry)) == 0
    assert loud(sent) == ["failing"] and "2 times in a row: interrupted" in sent[0].text
    assert result(run)["status"] == "ok"


def test_recorded_video_of_a_killed_run_is_deleted(clock, run, check):
    """leak-check-once-v1, code review: pictures are unpacked in a folder of this run folder, and only such folders go."""
    armed_since(run, NOW - timedelta(hours=2))
    killed, other = run / f"{watch.SCRATCH}killed", run / "other"
    for folder in (killed, other):
        folder.mkdir()
        (folder / "stored.h264").write_bytes(b"video")
    before, places = tempfile.gettempdir(), set()
    assert check(RoomCamera(clock, always_dry, stored=lambda at: places.add((tempfile.gettempdir(), killed.exists())) or look())) == 0
    ((used, killed_was_there),) = places
    assert Path(used).parent == run and not Path(used).exists() and not killed_was_there
    assert (other / "stored.h264").exists() and tempfile.gettempdir() == before


def test_a_sleep_during_a_run_does_not_end_it(clock, run, check):
    """leak-check-once-v1/AC-9 and rule 2: the clock jumps 8 hours during the scan, and that night is checked too."""
    armed_since(run, NOW - timedelta(hours=9))
    clock.sleeps_from(NOW + timedelta(seconds=10), NOW + timedelta(hours=8))
    camera = RoomCamera(clock, always_dry)
    assert check(camera) == 0
    assert result(run)["status"] == "ok"
    assert datetime.fromisoformat(saved_state(run)["sampled_at"]) - camera.asked[-1] < timedelta(minutes=40)


@pytest.mark.parametrize("kind", ["first", "leak", "check"])
def test_an_alert_that_could_not_be_sent_goes_out_next_run(monkeypatch, clock, run, check, sent, kind):
    """leak-check-once-v1/AC-10"""
    armed_since(run, NOW - timedelta(hours=9))
    camera = RoomCamera(clock, between(NOW - timedelta(hours=4), datetime.max, look_with_wet_a(51)))
    deliver, tried = watch.alert, []

    def refuses(title: str, text: str, key: str, is_loud: bool) -> str | None:
        if key.startswith(kind):
            tried.append(key)
            return "no spool folder"
        return deliver(title, text, key, is_loud)

    monkeypatch.setattr(watch, "alert", refuses)
    assert check(camera) == 1
    assert (len(tried), result(run)["failureClass"]) == (3, "alert-not-sent")
    state = saved_state(run)
    assert [u["key"].split("-")[0] for u in state["unsent"]] == [kind]
    assert ("A" in state.get("leak_alerts", {})) == (kind != "leak")
    monkeypatch.setattr(watch, "alert", deliver)
    sent.clear()
    clock.advance(1800)
    assert check(camera) == 0
    assert sent[0].key == tried[0]
    assert loud(sent) == ([kind] if kind != "check" else []) and saved_state(run)["unsent"] == []


@pytest.mark.parametrize("tries_it_fails, runs", [(3, (0, 2)), (6, (0, 2))])
def test_new_water_after_a_resent_alert_is_new(monkeypatch, clock, run, check, sent, tries_it_fails, runs):
    """leak-check-once-v1/AC-10, code review: the alert cannot be sent, the towel dries, a later run sends the kept alert,
    and water comes again before the next look. The kept alert must not make that water an old one."""
    armed_since(run, NOW - timedelta(hours=2))
    dried, again = NOW + timedelta(minutes=10), NOW + timedelta(hours=runs[-1], minutes=10)
    camera = RoomCamera(clock, between(NOW - timedelta(hours=1), dried, look_with_wet_a(60),
                                       between(again, datetime.max, look_with_wet_a(60))))
    deliver, tried = watch.alert, []

    def refuses(title: str, text: str, key: str, is_loud: bool) -> str | None:
        if key.startswith("leak-") and len(tried) < tries_it_fails:
            tried.append(key)
            return "no spool folder"
        return deliver(title, text, key, is_loud)

    monkeypatch.setattr(watch, "alert", refuses)
    for hours in runs:
        clock.set(NOW + timedelta(hours=hours))
        check(camera)
    sent.clear()
    clock.set(again + timedelta(minutes=10))
    assert check(camera) == 0
    assert loud(sent)[-2:] == ["first", "leak"]  # after the kept alert, when this is the run that sends it


def test_a_resent_alert_is_not_followed_by_a_reminder_in_the_same_run(monkeypatch, clock, run, check, sent):
    """leak-check-once-v1/AC-10: a day later the repeat is due too, but the phone hears of this water once per run."""
    armed_since(run, NOW - timedelta(hours=2))
    camera = RoomCamera(clock, between(NOW - timedelta(hours=1), datetime.max, look_with_wet_a(60)))
    deliver = watch.alert
    monkeypatch.setattr(watch, "alert", lambda *a: "no spool folder" if a[2].startswith("leak-") else deliver(*a))
    check(camera)
    monkeypatch.setattr(watch, "alert", deliver)
    sent.clear()
    clock.set(NOW + timedelta(days=1))
    assert check(camera) == 0
    assert loud(sent) == ["leak"]


def test_a_run_file_says_what_it_knows_as_soon_as_it_does(clock, run, check, versions):
    """leak-check-once-v1, run.v1: a run that is at work, and one without a live picture."""
    start = NOW - timedelta(hours=9)
    armed_since(run, start)
    assert check(RoomCamera(clock, always(AWAY), stored=always_dry)) == 1
    scanning = next(v for v in versions if v["details"].get("pictures", {}).get("asked"))
    for data in (scanning, result(run)):
        assert data["details"]["window"]["from"] == utc(start) and data["details"]["towels"] == {"A": None, "B": None}
        assert "wet" not in data["details"]
    assert scanning["details"]["window"]["checked_to"] > utc(start)
    assert result(run)["details"]["window"]["checked_to"] == utc(start)  # the next run starts there


@pytest.mark.parametrize("live, wet", [(look(), []), (look_with_wet_a(51), ["A"]), (wet_look(ALL_OF_A, ALL_OF_B), ["A", "B"])])
def test_a_run_file_names_the_wet_towels(clock, run, check, live, wet):
    """leak-check-once-v1, run.v1: `details.wet`, so that no reader has to read a sentence."""
    armed_since(run, NOW - timedelta(hours=2))
    assert check(RoomCamera(clock, between(NOW - timedelta(hours=1), datetime.max, live))) == 0
    assert result(run)["details"]["wet"] == wet


@pytest.mark.parametrize("camera_shows, recorded, status, failure_class", [
    (always_dry, always_dry, "ok", None),
    (always_dry, always(None), "deviated", None),
    (always(AWAY), always_dry, "failed", "camera-unreachable"),
])
def test_every_outcome_gives_a_valid_run_file(clock, run, check, versions, camera_shows, recorded, status, failure_class):
    """leak-check-once-v1/AC-11 (a): the `versions` fixture also judges every version written by every test here."""
    armed_since(run, NOW - timedelta(days=1))
    check(RoomCamera(clock, camera_shows, stored=recorded))
    data = result(run)
    assert (data["status"], data["failureClass"]) == (status, failure_class)
    assert [step["id"] for step in data["steps"]] == STEPS
    assert {v["status"] for v in versions} == {"running", status} and len(versions) < 100
    assert data["details"]["pictures"]["asked"] > 0


@pytest.mark.parametrize("old, phase", [
    ({"phase": "done", "armed_at": "2027-01-01T20:02:00", "video": "", "fired_at": "2027-01-01T21:00:00"}, "armed"),
    ({"phase": "armed", "armed_at": "2027-01-01T20:02:00"}, "armed"),
    ({"phase": "waiting"}, "armed"),
])
def test_an_old_state_file_goes_on(clock, run, check, sent, old, phase):
    """leak-check-once-v1/AC-12: files of the first version, without `sampled_at`; towels dry."""
    write_state(run, started_at="2027-01-01T20:00:00", frames=3, first_wet={}, **old)
    camera = RoomCamera(clock, always_dry)
    assert check(camera) == 0
    assert (saved_state(run)["phase"], camera.asked, loud(sent)) == (phase, [], [])


def test_an_old_file_with_an_open_gap_after_40_days_goes_on(clock, run, check, sent):
    """leak-check-once-v1/AC-12: a towel is wet since before the last sample; nothing expires and nothing alerts twice.
    Every field the earlier version reads keeps its type."""
    sampled = NOW - timedelta(hours=10)
    wet = [[1.0] * towels.SECTIONS] * towels.SECTIONS
    armed_since(run, sampled, started_at="2026-11-29T09:00:00", armed_at="2026-11-29T09:02:00", shares={"A": wet},
                first_wet={"A": {"section": [2, 3], "at": "2027-01-07T20:00:00", "edge": "right edge", "after": "1:00:00"}},
                leak_alerts={"A": iso(NOW - timedelta(hours=2))}, video="", fired_at=iso(NOW - timedelta(hours=2)),
                gap={"from": iso(sampled), "asked": 1, "dark": 0, "missing": 0, "failed": 0, "unseen": []})
    assert check(RoomCamera(clock, always(look_with_wet_a(51)))) == 0
    state = saved_state(run)
    assert (loud(sent), result(run)["status"]) == ([], "ok")
    assert {key: type(value) for key, value in state.items()} == V3_TYPES
    assert np.shape(state["shares"]["A"]) == (towels.SECTIONS, towels.SECTIONS) and state["frames"] == 7
    assert {key: type(value) for key, value in state["first_wet"]["A"].items()} == {
        "section": list, "at": str, "edge": str, "after": str}


def test_a_towel_the_earlier_version_kept_only_as_alerted_is_not_new_water(clock, run, check, sent):
    """leak-check-once-v1/AC-12: no section led, so that version wrote no `first_wet`."""
    sampled = NOW - timedelta(hours=2)
    armed_since(run, sampled, leak_alerts={"A": iso(sampled)}, fired_at=iso(sampled), video="")
    assert check(RoomCamera(clock, always(look_with_wet_a(51)))) == 0
    assert loud(sent) == []


def test_water_without_a_leading_section_keeps_a_section_for_the_earlier_version(clock, run, check, sent):
    """leak-check-once-v1/AC-12: 40% of every section is wet, so only the whole towel is over its limit."""
    armed_since(run, NOW - timedelta(hours=2))
    striped = look()
    striped[150:251, 100:201][:, np.arange(101) % 5 < 2] = WET_PAPER
    assert check(RoomCamera(clock, between(NOW - timedelta(hours=1), datetime.max, striped))) == 0
    assert np.shape(saved_state(run)["first_wet"]["A"]["section"]) == (2,)
    assert "no single section" in of_kind(sent, "first")[0].text


def test_the_time_of_the_last_reading_is_ignored_after_a_rollback(clock, run, check, sent):
    """leak-check-once-v1, code review: the earlier version moved `sampled_at` and left the `seen_at` of a run before it."""
    armed_since(run, NOW - timedelta(hours=1), seen_at=iso(NOW - timedelta(days=2)), seen_with=iso(NOW - timedelta(days=1)))
    assert check(RoomCamera(clock, always(look_with_wet_a(51)))) == 0
    assert (result(run)["status"], [a for a in sent if "ot seen since" in a.text]) == ("ok", [])


REHEARSAL = """
import sys
from datetime import datetime, timedelta
from pathlib import Path
import numpy as np
import watch

class Camera:
    def __init__(self, name): pass
    def light(self, on=None): return True
    def picture(self): return np.full((400, 600, 3), 200, dtype=np.float32)
    def stored_picture(self, at): return self.picture()
    def recorded_since(self): return datetime.now() - timedelta(days=10)

watch.HERE, watch.Camera = Path(sys.argv[1]), Camera
watch.time.sleep = lambda seconds: None
watch.alert = lambda *alert: sys.exit("sent")
sys.argv[1:] = ["--test"]
sys.exit(watch.main())
"""


def test_the_rehearsal_works_in_a_fresh_checkout(tmp_path):
    """leak-check-once-v1, command: a process of its own with the example settings and a made-up camera."""
    ended = subprocess.run([sys.executable, "-c", REHEARSAL, str(tmp_path)], cwd=ROOT, capture_output=True, text=True,
                           timeout=SCRIPT_TIMEOUT_S, env=os.environ | {"CAMWATCH_CONFIG": str(ROOT / "config.example.json")})
    assert ended.returncode == 0, ended.stderr
    assert {step["state"] for step in result(tmp_path / "run-test")["steps"]} == {"ok"}


SITE_SETTINGS = Path(os.environ.get("HOMECUE_CAMERA_CONFIG", ROOT / "config.json"))  # git-ignored, so not in a fresh checkout


@pytest.mark.skipif(os.environ.get("HOMECUE_CAMERA_LIVE") != "1" or not SITE_SETTINGS.exists(),
                    reason="needs the real camera: HOMECUE_CAMERA_LIVE=1, and config.json or HOMECUE_CAMERA_CONFIG")
def test_live_rehearsal():
    """leak-check-once-v1/AC-15"""
    own = {k: v for k, v in os.environ.items() if k != "CAMERA_PASSWORD"} | {"CAMWATCH_CONFIG": str(SITE_SETTINGS)}
    ended = subprocess.run([sys.executable, str(ROOT / "watch.py"), "--test"], capture_output=True, text=True,
                           timeout=LIVE_TIMEOUT_S, env=own)
    data = result(ROOT / "run-test")
    assert ended.returncode == 0
    assert {step["state"] for step in data["steps"]} == {"ok"}
    assert not any(effect["sent"] for effect in data["effects"])


# ---- kept from camwatch-v1 and watch-replay-v1, driven by single runs ----

def test_a_bad_zone_ends_the_run_with_a_logged_message(monkeypatch, clock, run, check, capsys):
    """camwatch-v1/AC-2"""
    monkeypatch.setitem(towels.ZONES, "by the drain", PARTLY_OUTSIDE)
    assert check(RoomCamera(clock, always_dry)) == 1
    printed = capsys.readouterr().out
    assert "config problem: zone 'by the drain'" in printed
    assert (run / "watch.log").read_text(encoding="utf-8") == printed


@pytest.mark.parametrize("light_works", [True, False])
def test_dark_pictures_switch_the_light_on_again(clock, run, check, light_works):
    """camwatch-v1/AC-3: a light that reads on while the picture is dark. Five tries, each with its own command."""
    camera = RoomCamera(clock, lambda at: look(PAPER if len(camera.light_calls) > 2 and light_works else NIGHT))
    assert check(camera) == (0 if light_works else 1)
    assert camera.light_calls == [True] * (3 if light_works else 5)


def test_first_wet_alert_keys_use_the_whole_zone_name(monkeypatch, clock, run, check, sent):
    """camwatch-v1/AC-4"""
    monkeypatch.setitem(towels.ZONES, "A north", towels.ZONES["A"])
    armed_since(run, NOW - timedelta(hours=2), shares={})
    water = NOW - timedelta(hours=1)
    check(RoomCamera(clock, between(water, datetime.max, look_with_wet_a(51))))
    assert [effect["key"] for effect in result(run)["effects"] if effect["key"].startswith("first-")] == [
        f"first-A-{iso(water)}", f"first-A north-{iso(water)}"]


def test_missing_password_deletes_nothing_and_is_a_failed_run(monkeypatch, tmp_path, run, capsys):
    """camwatch-v1/AC-8, leak-check-once-v1/AC-8: also with --reset."""
    monkeypatch.delenv("CAMERA_PASSWORD")
    monkeypatch.setitem(watch.CONFIG, "_dir", str(tmp_path))  # no .env there
    armed_since(run, NOW)
    monkeypatch.setattr(sys, "argv", ["watch.py", "--reset"])
    assert watch.main() == 1
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1 and "config problem: " in lines[0]
    assert saved_state(run)["phase"] == "armed" and (run / "dry.npy").exists()
    assert result(run)["failureClass"] == "config" and result(run)["details"]["window"]["from"] == utc(NOW)


def test_control_characters_in_a_name_stay_on_one_log_line(run):
    """camwatch-v1/AC-8: names from the config are printed with control characters escaped."""
    run.mkdir()
    watch.log(run, "Water reached towel A\nB\x1b[2J")
    assert (run / "watch.log").read_text(encoding="utf-8").endswith("towel A\\nB\\x1b[2J\n")


def test_rehearsal_logs_its_alerts_and_sends_none(clock, tmp_path, check, sent):
    """camwatch-v1, build amendment; leak-check-once-v1, command: dry towels, a trigger of 0%, the last 2 hours. The
    light is left alone (watch-replay-v1, rule 13)."""
    camera = RoomCamera(clock, always_dry, light_is_on=False)
    assert check(camera, "--test") == 0
    log, data = (tmp_path / "run-test" / "watch.log").read_text(encoding="utf-8"), result(tmp_path / "run-test")
    assert (sent, camera.light_calls, (tmp_path / "run").exists()) == ([], [], False)
    assert re.search(r"^\S+ notify \(test, not sent\): .*Leak found: towel .*Order of arrival: A at its", log, re.M)
    assert [step["state"] for step in data["steps"]] == ["ok"] * 6
    assert min(camera.asked) < NOW - timedelta(minutes=90) and not any(e["sent"] for e in data["effects"])


def test_a_rehearsal_without_a_camera_fails_after_five_tries(clock, tmp_path, check):
    """leak-check-once-v1/AC-15: there is no dry picture then, so nothing else can be rehearsed."""
    camera = RoomCamera(clock, always(AWAY), since=AWAY)
    assert check(camera, "--test") == 1
    assert (camera.looks, result(tmp_path / "run-test")["failureClass"]) == (5, "camera-unreachable")


@pytest.mark.parametrize("towels_seen, phase", [
    (look_with_wet_a(14), "armed"), (look_with_wet_a(17), "waiting"),  # limit: 15% wet
    (look(110), "armed"), (look(90), "waiting"),  # limit: brightness 100; a bare floor is evenly dark, so it reads 0% wet
])
def test_wet_or_missing_towels_keep_the_check_waiting(clock, run, check, sent, towels_seen, phase):
    """camwatch-v1, watch-state.v1, leak-check-once-v1/AC-12: waiting ends only when every towel is there and dry."""
    camera = RoomCamera(clock, always(towels_seen))
    assert check(camera) == 0
    assert (saved_state(run)["phase"], camera.asked) == (phase, [])
    assert [a.key.split("-")[0] for a in sent] == (["armed"] if phase == "armed" else [])
    assert result(run)["details"]["phase"] == phase


def test_one_dry_picture_does_not_arm(clock, run, check):
    """leak-check-once-v1, rule 7"""
    looks = iter([look(), look_with_wet_a(50)])
    check(RoomCamera(clock, lambda at: next(looks)))
    assert saved_state(run)["phase"] == "waiting" and not (run / "dry.npy").exists()


@pytest.mark.parametrize("percent, leaks", [(34, 0), (36, 1)])
def test_a_leak_alert_needs_35_percent(clock, run, check, sent, percent, leaks):
    """camwatch-v1, watch-state.v1"""
    armed_since(run, NOW - timedelta(minutes=10))
    check(RoomCamera(clock, always(look_with_wet_a(percent))))
    assert len(of_kind(sent, "leak")) == leaks


def test_a_passer_by_in_the_live_picture_is_not_a_leak(clock, run, check, sent):
    """leak-check-once-v1, rule 7: the second live picture must agree."""
    armed_since(run, NOW - timedelta(minutes=10))
    looks = iter([look_with_wet_a(80), look()])
    assert check(RoomCamera(clock, lambda at: next(looks), stored=always_dry)) == 0
    assert loud(sent) == [] and saved_state(run)["first_wet"] == {}


def test_reset_goes_back_to_waiting_and_forgets_the_last_run(clock, run, check):
    """camwatch-v1, watch-state.v1"""
    armed_since(run, NOW - timedelta(hours=1))
    assert check(RoomCamera(clock, always(look_with_wet_a(50))), "--reset") == 0
    assert saved_state(run)["phase"] == "waiting" and not (run / "dry.npy").exists()


def test_a_clock_change_is_not_reported_as_checked(clock, run, check, sent):
    """watch-replay-v1/AC-7, leak-check-once-v1, rule 10: 02:00 summer time becomes 01:00 inside the window."""
    clock.back_at = clock.timestamp(NOW.replace(hour=1))
    clock.set(NOW)
    armed_since(run, NOW - timedelta(hours=9))
    camera = RoomCamera(clock, always(look_with_wet_a(51)))
    assert check(camera) == 0
    assert camera.asked == [] and loud(sent) == ["first", "leak", "check"]
    assert "clock change" in of_kind(sent, "check")[0].text and [d[0] for d in deviations(run)] == ["not-seen"]


@pytest.mark.parametrize("light_is_on, light_works, commands, logged", [
    (False, True, [True], False), (True, True, [], False), (False, None, [], True), (False, False, [True], True)])
def test_the_check_arms_with_the_light_on(clock, run, check, light_is_on, light_works, commands, logged):
    """watch-replay-v1/AC-13: light_works None is a camera without a light, False one whose light stays off."""
    camera = RoomCamera(clock, lambda at: look(PAPER if camera.light_is_on else PAPER - 10), light_is_on=light_is_on,
                        light_works=light_works)
    assert check(camera) == 0
    assert (saved_state(run)["phase"], camera.light_calls) == ("armed", commands)
    assert np.load(run / "dry.npy").mean() == (PAPER if camera.light_is_on else PAPER - 10)
    assert ("camera light" in (run / "watch.log").read_text(encoding="utf-8")) == (logged or bool(commands))


def test_an_armed_check_switches_the_light_on(clock, run, check):
    """watch-replay-v1/AC-13"""
    armed_since(run, NOW - timedelta(minutes=10))
    camera = RoomCamera(clock, always_dry, light_is_on=False)
    check(camera)
    assert camera.light_calls == [True] and "--reset" in (run / "watch.log").read_text(encoding="utf-8")


def sloped(picture: np.ndarray, darker: float, down: float) -> np.ndarray:
    """Light that gets weaker across the picture: `darker` at the far side, or corner when it also goes down."""
    y, x = np.mgrid[0:HEIGHT, 0:WIDTH]
    return (picture * (1 - darker * (x / WIDTH + down * y / HEIGHT) / (1 + down))[..., None]).astype(np.float32)


STRAIGHT, DIAGONAL = (0.30, 0.0, 0.45), (0.35, 1.0, 0.63)  # darker, down, and the wet share dry towel B then reads


@pytest.mark.parametrize("darker, down, reads", [STRAIGHT, DIAGONAL])
@pytest.mark.parametrize("light_returns", [True, False])
def test_no_light_and_no_earlier_alarm_silences_a_leak(clock, run, check, sent, darker, down, reads, light_returns):
    """watch-replay-v1/AC-15 (a) and (b): a slope of light that reads over 35% wet on a dry towel, then real water."""
    masks = towels.zone_masks((HEIGHT, WIDTH))
    slope = sloped(look(), darker, down)
    wet = watch.wet_against_dry(watch.to_grey(slope), watch.to_grey(look()), masks)
    assert wet["B"].sum() / masks["B"].sum() == pytest.approx(reads, abs=0.02) and reads >= scan.TRIGGER
    assert not wet["A"].any()

    begins, water = NOW - timedelta(hours=1), NOW + timedelta(hours=2)
    light = (lambda p: p) if light_returns else (lambda p: sloped(p, darker, down))
    after = between(water, datetime.max, light(wet_look(ALL_OF_A, ALL_OF_B)), always(light(look())))
    camera = RoomCamera(clock, between(begins, NOW + timedelta(hours=1), slope, lambda at: look() if at < begins else after(at)))
    armed_since(run, NOW - timedelta(hours=2))
    check(camera)
    clock.set(water + timedelta(minutes=30))
    check(camera)
    alarms = of_kind(sent, "leak")
    assert len(alarms) == 2 and alarms[0].title.startswith("Leak found: towel B")
    assert "light can look like water" in alarms[0].text
    if light_returns:  # both towels were dry again, so one alert names both at once
        assert "Also: B 100% wet" in alarms[1].text
    else:  # towel A is new; B never stopped reading wet, and is named again with it
        assert alarms[1].title.startswith("Leak found: towel A") and "B 100% wet" in alarms[1].text


@pytest.mark.parametrize("floor, darker", [(WIDTH, 1.0), (WIDTH, 0.9), (WIDTH // 2, 0.7)])
def test_water_on_the_floor_does_not_hold_back_the_alert(clock, run, check, sent, floor, darker):
    """watch-replay-v1/AC-15 (c)"""
    leak = wet_look(ALL_OF_A)
    on_towels = sum(towels.zone_masks((HEIGHT, WIDTH)).values()).astype(bool)
    below_the_wall = np.zeros((HEIGHT, WIDTH), dtype=bool)
    below_the_wall[100:, :floor] = True
    leak[below_the_wall & ~on_towels] *= darker
    armed_since(run, NOW - timedelta(hours=2))
    check(RoomCamera(clock, between(NOW - timedelta(hours=1), datetime.max, leak)))
    assert [a.title for a in of_kind(sent, "leak")] == ["Leak found: towel A is 100% wet"]


def test_a_wet_towel_is_named_again_every_6_hours(clock, run, check, sent):
    """watch-replay-v1/AC-15 (b) and rule 6: runs every 6 hours, each a minute early."""
    armed_since(run, NOW - timedelta(hours=2))
    camera = RoomCamera(clock, between(NOW - timedelta(hours=1), datetime.max, look_with_wet_a(51)))
    for number in range(3):
        clock.set(NOW + number * timedelta(hours=5, minutes=59))
        check(camera)
    assert [a.title.split(":")[0] for a in of_kind(sent, "leak")] == ["Leak found", "Still wet", "Still wet"]


def test_the_title_names_the_towel_that_is_new(clock, run, check, sent):
    """watch-replay-v1, design finding 6: towel B gets wet while A, the wetter one, was already named."""
    half_of_b = (slice(150, 251), slice(300, 401))
    armed_since(run, NOW - timedelta(hours=2))
    later = NOW + timedelta(hours=1)
    camera = RoomCamera(clock, between(NOW - timedelta(hours=1), later, wet_look(ALL_OF_A),
                                       between(later, datetime.max, wet_look(ALL_OF_A, half_of_b))))
    check(camera)
    clock.set(NOW + timedelta(hours=2))
    check(camera)
    first, second = of_kind(sent, "leak")
    assert first.title.startswith("Leak found: towel A") and second.title.startswith("Leak found: towel B is 5")
    assert "A 100% wet" in second.text


def test_a_share_hovering_at_the_section_limit_alerts_once(clock, run, check, sent):
    """watch-replay-v1, design finding 1: wet, then just under the limit in turns, then really dry, then water again."""
    armed_since(run, NOW - timedelta(hours=1))
    shown = {0: 14, 1: 11, 2: 14, 3: 11, 4: 0, 5: 14}
    counts = []
    for number, percent in shown.items():
        clock.set(NOW + timedelta(minutes=10 * number))
        check(RoomCamera(clock, always(look_with_wet_a(percent)), stored=always(None)))
        counts.append(len(of_kind(sent, "first")))
    assert counts == [1, 1, 1, 1, 1, 2]


def test_the_video_reaches_back_to_dry_paper_after_days(monkeypatch, clock, run, check, sent):
    """watch-replay-v1, design finding 2: after days of frames the video still starts an hour before the water."""
    armed_since(run, NOW - timedelta(days=2))
    water = NOW - timedelta(hours=20)
    commands: list[int] = []
    real = watch.subprocess.run
    monkeypatch.setattr(watch.subprocess, "run",
                        lambda command, **k: commands.append(k["input"].count(b"\xff\xd8")) or real(command, **k))
    check(RoomCamera(clock, between(water, datetime.max, look_with_wet_a(51))))
    frames = sorted(f.stem for f in (run / "frames").iterdir())
    shown = [f for f in frames if f >= f"{water - timedelta(hours=1):%Y%m%d-%H%M%S}"]
    assert commands == [len(shown)] and 60 < len(shown) < len(frames)


def test_old_frames_and_run_files_are_deleted(clock, run, check):
    """leak-check-once-v1, rule 13 and run.v1: 30 and 60 days."""
    armed_since(run, NOW - timedelta(minutes=10))
    for folder, name, days in (("frames", "000001.jpg", 31), ("frames", "000002.jpg", 29),
                               ("runs", "20261101T000000Z.json", 61), ("runs", "20261201T000000Z.json", 59)):
        (run / folder).mkdir(exist_ok=True)
        (run / folder / name).write_text("{}", encoding="utf-8")
        os.utime(run / folder / name, (clock.seconds - days * 86400,) * 2)
    check(RoomCamera(clock, always_dry))
    left = {f.name for folder in ("frames", "runs") for f in (run / folder).iterdir()}
    assert "000002.jpg" in left and "20261201T000000Z.json" in left
    assert not {"000001.jpg", "20261101T000000Z.json"} & left
