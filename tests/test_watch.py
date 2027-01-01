"""Seam A of docs/work/camwatch-v1 and track B of docs/work/watch-replay-v1: zones, watch and replay after a sleep.
Fakes only: no camera, no alert, no real run folder."""
from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, NamedTuple

import numpy as np
import pytest
from PIL import Image

import towels
import watch
from camera import LIGHT_SETTLE_S, CameraError
from config import ConfigError

ROOT = Path(__file__).resolve().parents[1]
HEIGHT, WIDTH = 400, 600
PAPER, WET_PAPER, NIGHT = 200, 100, 2  # brightness
SCRIPT_TIMEOUT_S = 60
TIME = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d"
WAITING_FIELDS = {"phase": str, "started_at": str, "frames": int, "first_wet": dict}
ARMED_FIELDS = {**WAITING_FIELDS, "armed_at": str, "sampled_at": str}
SAMPLED_FIELDS = {**ARMED_FIELDS, "shares": dict}
LEAK_FIELDS = {**SAMPLED_FIELDS, "leak_alerts": dict, "video": str, "fired_at": str}
DONE_FIELDS = LEAK_FIELDS
GAP_FIELDS = {"from": str, "to": str, "handled_to": str, "asked": int, "dark": int, "missing": int, "failed": int,
              "seen_at": str, "unseen": list}


class Finished(Exception):
    """The fake camera has shown all its pictures."""


class FakeCamera:
    def __init__(self, looks: list[np.ndarray], failing_lights: int = 0, light_reads_off: bool = False,
                 at_look: Callable[[], None] = lambda: None, at_end: Callable[[], None] = lambda: None) -> None:
        self.looks, self.failing_lights = iter(looks), failing_lights
        self.light_reads_off = light_reads_off  # a failing light: the command is accepted, but the light stays off
        self.at_look, self.at_end = at_look, at_end
        self.light_calls: list[bool] = []

    def picture(self) -> np.ndarray:
        self.at_look()
        look = next(self.looks, None)
        if look is None:
            self.at_end()
            raise Finished
        return look

    def light(self, on: bool | None = None) -> bool:
        if on is None:  # only reads: in these tests the light is on already
            return True
        self.light_calls.append(on)
        if len(self.light_calls) <= self.failing_lights:
            if self.light_reads_off:
                return False
            raise CameraError("garage: control port unreachable")
        return on


def look(brightness: float = PAPER) -> np.ndarray:
    return np.full((HEIGHT, WIDTH, 3), brightness, dtype=np.float32)


def look_with_wet_a(percent: int) -> np.ndarray:
    picture = look()
    picture[150:251, 100:100 + percent] = WET_PAPER  # zone A of the example config is x 100-200, y 150-250
    return picture


def look_with_wet_left_half_of_a() -> np.ndarray:
    return look_with_wet_a(51)


@pytest.fixture(autouse=True)
def sleeps(monkeypatch, tmp_path) -> list[float]:
    """No real waiting, and main() works in a temporary folder."""
    waited: list[float] = []
    monkeypatch.setattr(watch.time, "sleep", waited.append)
    monkeypatch.setattr(watch, "HERE", tmp_path)
    return waited


@pytest.fixture(autouse=True)
def alert_keys(monkeypatch) -> list[str]:
    keys: list[str] = []
    monkeypatch.setattr(watch, "alert", lambda title, insight, key, loud=True: keys.append(key))
    return keys


def start(monkeypatch, *arguments: str) -> int:
    monkeypatch.setattr(sys, "argv", ["watch.py", *arguments])
    return watch.main()


def phase_after(monkeypatch, run: Path, looks: list[np.ndarray], *arguments: str) -> str:
    """Start the watch as the command line does, let it see these looks, and read the phase it saved."""
    monkeypatch.setattr(watch, "Camera", lambda name: FakeCamera(looks))
    with contextlib.suppress(Finished):
        start(monkeypatch, *arguments)
    return json.loads((run / "state.json").read_text(encoding="utf-8"))["phase"]


def rectangle(left: float, top: float, right: float, bottom: float) -> list[tuple[float, float]]:
    return [(left, top), (right, top), (right, bottom), (left, bottom)]


PARTLY_OUTSIDE = rectangle(550, 10, WIDTH + 1, 60)
FULLY_OUTSIDE = rectangle(700, 10, 800, 60)
ON_THE_RIGHT_BORDER = rectangle(WIDTH, 10, WIDTH, 60)  # allowed corners, but no pixel inside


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


def test_bad_zone_ends_the_watch_with_a_logged_message(monkeypatch, tmp_path, capsys):
    """camwatch-v1/AC-2"""
    monkeypatch.setitem(towels.ZONES, "by the drain", PARTLY_OUTSIDE)
    monkeypatch.setattr(watch, "Camera", lambda name: FakeCamera([look()]))
    assert start(monkeypatch) == 1
    printed = capsys.readouterr().out
    assert "config problem: zone 'by the drain'" in printed
    assert (tmp_path / "run" / "watch.log").read_text(encoding="utf-8") == printed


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


@pytest.mark.parametrize("light_reads_off", [False, True])
def test_failed_light_command_is_sent_again(tmp_path, sleeps, light_reads_off):
    """camwatch-v1/AC-3"""
    camera = FakeCamera([look(NIGHT), look(NIGHT), look(NIGHT), look()], failing_lights=2, light_reads_off=light_reads_off)
    with pytest.raises(Finished):
        watch.Watch(camera, tmp_path, test=False).loop(watch.INTERVAL_S, watch.TRIGGER)
    assert camera.light_calls == [True, True, True]
    assert sleeps == [watch.INTERVAL_S, watch.INTERVAL_S, LIGHT_SETTLE_S, watch.INTERVAL_S]
    assert (tmp_path / "state.json").exists()  # written only after a picture was judged


@pytest.mark.parametrize("light_reads_off", [False, True])
def test_light_that_keeps_failing_alerts_once(tmp_path, alert_keys, light_reads_off):
    """camwatch-v1/AC-3"""
    nights = watch.FAILS_BEFORE_ALERT + 5
    camera = FakeCamera([look(NIGHT)] * nights, failing_lights=nights, light_reads_off=light_reads_off)
    with pytest.raises(Finished):
        watch.Watch(camera, tmp_path, test=False).loop(watch.INTERVAL_S, watch.TRIGGER)
    assert len(camera.light_calls) == nights
    assert len(alert_keys) == 1


def test_first_wet_alert_keys_use_the_whole_zone_name(monkeypatch, tmp_path, alert_keys):
    """camwatch-v1/AC-4"""
    monkeypatch.setitem(towels.ZONES, "A north", towels.ZONES["A"])
    wet = look_with_wet_left_half_of_a()
    w = watch.Watch(FakeCamera([look(), look(), wet, wet]), tmp_path, test=False)
    with pytest.raises(Finished):  # watch-replay-v1: a leak alert no longer ends the watch
        w.loop(watch.INTERVAL_S, watch.TRIGGER)
    ends = {zone: f"{first['at']}-{w.state['started_at']}" for zone, first in w.state["first_wet"].items()}
    assert [k for k in alert_keys if k.startswith("first-")] == [f"first-A-{ends['A']}", f"first-A north-{ends['A north']}"]


def test_watch_goes_from_waiting_to_done_across_a_restart(tmp_path):
    """camwatch-v1/AC-5, watch-replay-v1/AC-8: a normal watch stays armed after live water; only the rehearsal is done."""
    saved: list[dict] = []  # state.json as it was at each look, then at the end

    def read_state() -> None:
        if (tmp_path / "state.json").exists():
            saved.append(json.loads((tmp_path / "state.json").read_text(encoding="utf-8")))

    with pytest.raises(Finished):
        watch.Watch(FakeCamera([look(), look()], at_look=read_state), tmp_path, test=False).loop(
            watch.INTERVAL_S, watch.TRIGGER)
    wet = look_with_wet_left_half_of_a()
    rebuilt = watch.Watch(FakeCamera([wet, wet], at_look=read_state), tmp_path, test=False)
    assert rebuilt.state["phase"] == "armed"
    with pytest.raises(Finished):
        rebuilt.loop(watch.INTERVAL_S, watch.TRIGGER)
    run = tmp_path / "rehearsal"
    rehearsal = watch.Watch(FakeCamera([look(), wet, wet]), run, test=True)
    assert rehearsal.loop(watch.INTERVAL_S, watch.TRIGGER) == 0
    saved.append(json.loads((run / "state.json").read_text(encoding="utf-8")))

    assert [s["phase"] for s in saved] == ["waiting", "armed", "armed", "armed", "armed", "done"]
    fields = [{key: type(value) for key, value in s.items()} for s in saved]
    assert fields == [WAITING_FIELDS, ARMED_FIELDS, ARMED_FIELDS, SAMPLED_FIELDS, LEAK_FIELDS, DONE_FIELDS]
    done = saved[-1]
    first = done["first_wet"]["A"]
    assert {key: type(value) for key, value in first.items()} == {"section": list, "at": str, "edge": str, "after": str}
    assert (list(done["first_wet"]), first["section"]) == (["A"], [3, 1])  # a tie: highest row, then highest column
    times = "|".join([done["started_at"], done["armed_at"], done["fired_at"], first["at"]])
    assert re.fullmatch(rf"{TIME}\|{TIME}\|{TIME}\|{TIME}", times)
    assert sorted(f.name for f in (run / "frames").iterdir())[-1] == f"{done['frames']:06d}.jpg"
    assert Path(done["video"]).stat().st_size > 0
    dry = np.load(run / "dry.npy")
    assert (dry.dtype, dry.shape) == (np.float32, (HEIGHT, WIDTH))


@pytest.mark.parametrize("first, second", [([], []), ([], ["--reset"]), (["--test"], ["--test"])])
def test_second_watch_on_the_same_folder_changes_nothing(monkeypatch, tmp_path, capsys, first, second):
    """camwatch-v1/AC-5: the second watch starts while the first one is looking at its camera."""
    def files() -> dict[str, tuple[int, int]]:
        return {str(f): (f.stat().st_mtime_ns, f.stat().st_size) for f in tmp_path.rglob("*")}

    seen: dict = {}

    def start_a_second_watch() -> None:
        capsys.readouterr()
        before = files()
        seen["code"] = start(monkeypatch, *second)
        seen["lines"] = capsys.readouterr().out.splitlines()
        seen["unchanged"] = files() == before

    cameras = iter([FakeCamera([look(), look()], at_end=start_a_second_watch), FakeCamera([]), FakeCamera([])])
    monkeypatch.setattr(watch, "Camera", lambda name: next(cameras))
    with pytest.raises(Finished):
        start(monkeypatch, *first)
    assert (seen["code"], len(seen["lines"]), seen["unchanged"]) == (0, 1, True)
    with pytest.raises(Finished):  # the lock is free again: this one reaches its camera
        start(monkeypatch, *first)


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


def test_missing_password_ends_the_watch_with_one_line(monkeypatch, tmp_path, capsys):
    """camwatch-v1/AC-8: also with --reset, which must not delete anything first."""
    monkeypatch.delenv("CAMERA_PASSWORD")
    monkeypatch.setitem(watch.CONFIG, "_dir", str(tmp_path))  # no .env there
    (tmp_path / "run").mkdir()
    (tmp_path / "run" / "state.json").write_text("{}", encoding="utf-8")
    assert start(monkeypatch, "--reset") == 1
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1 and lines[0].startswith("config problem: ")
    assert [f.name for f in (tmp_path / "run").iterdir()] == ["state.json"]


def test_control_characters_in_a_name_stay_on_one_log_line(tmp_path):
    """camwatch-v1/AC-8: names from the config are printed with control characters escaped."""
    watch.Watch(FakeCamera([]), tmp_path, test=False).log("Water reached towel A\nB\x1b[2J")
    assert (tmp_path / "watch.log").read_text(encoding="utf-8").endswith("towel A\\nB\\x1b[2J\n")


def test_rehearsal_logs_its_alerts_and_sends_none(monkeypatch, tmp_path, alert_keys):
    """camwatch-v1, build amendment: --test never sends a real alert."""
    wet = look_with_wet_left_half_of_a()
    monkeypatch.setattr(watch, "Camera", lambda name: FakeCamera([look(), wet, wet]))
    assert start(monkeypatch, "--test") == 0
    log = (tmp_path / "run-test" / "watch.log").read_text(encoding="utf-8")
    assert alert_keys == []
    assert re.search(r"^\S+ notify \(test, not sent\): .*Leak watch armed.*All towels read dry", log, re.M)
    assert re.search(r"^\S+ notify \(test, not sent\): .*Leak found: towel A.*Order of arrival", log, re.M)


def test_normal_watch_sends_its_alerts(monkeypatch, alert_keys):
    """camwatch-v1, build amendment: only --test is silent."""
    wet = look_with_wet_left_half_of_a()
    monkeypatch.setattr(watch, "Camera", lambda name: FakeCamera([look(), look(), wet, wet]))
    with pytest.raises(Finished):  # watch-replay-v1: a leak alert no longer ends the watch
        start(monkeypatch)
    assert [key.split("-")[0] for key in alert_keys] == ["armed", "first", "leak"]


@pytest.mark.parametrize("towels_seen, phase", [
    (look_with_wet_a(14), "armed"), (look_with_wet_a(17), "waiting"),  # limit: 15% wet
    (look(110), "armed"), (look(90), "waiting"),  # limit: brightness 100; a bare floor is evenly dark, so it reads 0% wet
])
def test_wet_or_missing_towels_keep_the_watch_waiting(monkeypatch, tmp_path, towels_seen, phase):
    """camwatch-v1, watch-state.v1: waiting ends only when every towel is there and dry."""
    assert phase_after(monkeypatch, tmp_path / "run", [towels_seen] * 2) == phase


@pytest.mark.parametrize("percent, leak_alerts", [(34, 0), (36, 1)])
def test_watch_fires_from_35_percent_wet(monkeypatch, tmp_path, alert_keys, percent, leak_alerts):
    """camwatch-v1, watch-state.v1; watch-replay-v1: it alerts, and stays armed."""
    wet = look_with_wet_a(percent)
    assert phase_after(monkeypatch, tmp_path / "run", [look(), look(), wet, wet]) == "armed"
    assert sum(key.startswith("leak-") for key in alert_keys) == leak_alerts


def test_rehearsal_fires_on_a_slightly_wet_towel(monkeypatch):
    """camwatch-v1, watch-state.v1: --test arms at the first look and fires at any wetness after two."""
    monkeypatch.setattr(watch, "Camera", lambda name: FakeCamera([look(), look_with_wet_a(5), look_with_wet_a(5)]))
    assert start(monkeypatch, "--test") == 0


def start_a_watch_of_age(monkeypatch, run: Path, age: timedelta) -> int:
    run.mkdir()
    state = {"phase": "waiting", "started_at": (datetime.now() - age).isoformat(timespec="seconds"),
             "frames": 0, "first_wet": {}}
    (run / "state.json").write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(watch, "Camera", lambda name: FakeCamera([]))
    return start(monkeypatch)


def test_watch_expires_after_14_days_with_an_alert(monkeypatch, tmp_path, alert_keys):
    """camwatch-v1, watch-state.v1"""
    assert start_a_watch_of_age(monkeypatch, tmp_path / "run", timedelta(days=14, minutes=1)) == 1
    assert [key.split("-")[0] for key in alert_keys] == ["expired"]


def test_watch_still_looks_just_before_14_days(monkeypatch, tmp_path):
    """camwatch-v1, watch-state.v1"""
    with pytest.raises(Finished):  # it reached its camera
        start_a_watch_of_age(monkeypatch, tmp_path / "run", timedelta(days=14, minutes=-1))


def test_reset_goes_back_to_waiting_and_forgets_the_last_run(monkeypatch, tmp_path):
    """camwatch-v1, watch-state.v1"""
    run = tmp_path / "run"
    assert phase_after(monkeypatch, run, [look(), look()]) == "armed"
    assert phase_after(monkeypatch, run, [look_with_wet_a(50)], "--reset") == "waiting"
    assert [*run.glob("frames/*"), *run.glob("dry.npy")] == []


def test_light_that_goes_off_again_is_switched_on_again(tmp_path):
    """camwatch-v1/AC-3, regression: "light on" was never sent again while the pictures stayed dark."""
    camera = FakeCamera([look(NIGHT), look(NIGHT), look(NIGHT), look()])
    with pytest.raises(Finished):
        watch.Watch(camera, tmp_path, test=False).loop(watch.INTERVAL_S, watch.TRIGGER)
    assert camera.light_calls == [True, True]


@pytest.mark.parametrize("failed_grabs, alerts", [(29, 0), (30, 1), (35, 1)])
def test_dark_pictures_with_the_light_on_alert_once_at_30(tmp_path, alert_keys, failed_grabs, alerts):
    """camwatch-v1/AC-3: each failed grab is two dark looks, one before the light command and one after it."""
    camera = FakeCamera([look(NIGHT)] * 2 * failed_grabs)
    with pytest.raises(Finished):
        watch.Watch(camera, tmp_path, test=False).loop(watch.INTERVAL_S, watch.TRIGGER)
    assert len(alert_keys) == alerts


def test_good_picture_resets_the_failure_count(tmp_path, alert_keys):
    """camwatch-v1/AC-3: only 30 failed grabs in a row alert."""
    nights = [look(NIGHT)] * 29
    with pytest.raises(Finished):
        watch.Watch(FakeCamera([*nights, look(), *nights], failing_lights=58), tmp_path, test=False).loop(
            watch.INTERVAL_S, watch.TRIGGER)
    assert alert_keys == []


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


# ---- docs/work/watch-replay-v1, track B: a fake clock, a camera that records, and a PC that sleeps ----

EVENING = datetime(2027, 1, 1, 22, 45)
NIGHT_START, MORNING = datetime(2027, 1, 1, 23, 0), datetime(2027, 1, 2, 7, 0)  # the PC sleeps in between
SOON = datetime(2027, 1, 2, 1, 0)  # the end of a shorter sleep, where its length proves nothing
FETCH_S = 2
RIGHT_SECTION_OF_A = (slice(200, 226), slice(175, 201))  # third row, last column: the right edge only
ALL_OF_A = (slice(150, 251), slice(100, 201))
ALL_OF_B = (slice(150, 251), slice(300, 501))


class Clock:
    """The PC's clock. Waiting and fetching move it; a nap is a time the PC sleeps; back_at is when its summer time ends."""

    def __init__(self) -> None:
        self.back_at, self.naps = None, []
        self.set(EVENING)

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


@pytest.fixture
def clock(monkeypatch, sleeps) -> Clock:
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
    return fake


class Alert(NamedTuple):
    title: str
    text: str
    key: str
    loud: bool


@pytest.fixture
def sent(monkeypatch, alert_keys) -> list[Alert]:
    """Every alert that left the watch. Nothing is really sent."""
    alerts: list[Alert] = []
    monkeypatch.setattr(watch, "alert", lambda *alert: alerts.append(Alert(*alert)))
    return alerts


def of_kind(sent: list[Alert], kind: str) -> list[Alert]:
    return [a for a in sent if a.key.startswith(f"{kind}-")]


class RoomCamera:
    """camera.v1 as frozen in the work item: stored_picture(at) gives a picture, None, or CameraError.
    `live` and `stored` say what the camera shows at a time; an error among them is raised."""

    def __init__(self, clock: Clock, live: Callable, until: datetime, stored: Callable | None = None,
                 fetch_s: float = FETCH_S, light_is_on: bool = True, light_works: bool = True) -> None:
        self.clock, self.live, self.stored, self.until, self.fetch_s = clock, live, stored or live, until, fetch_s
        self.light_is_on, self.light_works = light_is_on, light_works
        self.looks = 0
        self.asked: list[datetime] = []
        self.light_calls: list[bool] = []
        self.on_fetch: Callable[[], None] = lambda: None

    def picture(self) -> np.ndarray:
        self.looks += 1
        assert self.looks < 1000, "the watch looks again and again without ever judging"
        now = watch.datetime.now()
        if now >= self.until:
            raise Finished
        return self._shown(self.live(now))

    def stored_picture(self, at: datetime) -> np.ndarray | None:
        self.on_fetch()
        self.asked.append(at)
        self.clock.advance(self.fetch_s)
        return self._shown(self.stored(at))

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


def wet_look(*areas: tuple[slice, slice]) -> np.ndarray:
    picture = look()
    for area in areas:
        picture[area] = WET_PAPER
    return picture


def always_dry(at: datetime) -> np.ndarray:
    return look()


def always(shown) -> Callable:
    return lambda at: shown


def between(start: datetime, end: datetime, inside, outside: Callable = always_dry) -> Callable:
    return lambda at: inside if start <= at < end else outside(at)


def run_watch(camera: RoomCamera, run: Path, interval: float = watch.INTERVAL_S, test: bool = False) -> watch.Watch:
    """One process of the watch, until the camera's `until`."""
    w = watch.Watch(camera, run, test)
    with pytest.raises(Finished):
        w.loop(interval, watch.TRIGGER)
    return w


def saved_state(run: Path) -> dict:
    return json.loads((run / "state.json").read_text(encoding="utf-8"))


def minutes(span: timedelta) -> float:
    return span.total_seconds() / 60


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("pause, asks", [(15, False), (16, True)])
def test_only_a_pause_over_15_minutes_is_a_gap(clock, tmp_path, restart, pause, asks):
    """watch-replay-v1/AC-1"""
    camera = RoomCamera(clock, always_dry, until=NIGHT_START)
    w = run_watch(camera, tmp_path)
    last = w.state["sampled_at"]
    judged_before: list[str] = []
    camera.on_fetch = lambda: judged_before.append(saved_state(tmp_path)["sampled_at"])
    clock.set(datetime.fromisoformat(last) + timedelta(minutes=pause))
    camera.until = watch.datetime.now() + timedelta(seconds=30)
    w = watch.Watch(camera, tmp_path, test=False) if restart else w
    with pytest.raises(Finished):
        w.loop(watch.INTERVAL_S, watch.TRIGGER)
    assert judged_before[:1] == ([last] if asks else [])  # asked for before the next live picture is judged
    assert w.state["sampled_at"] > last


def test_a_waiting_watch_replays_nothing(clock, tmp_path):
    """watch-replay-v1/AC-1"""
    clock.sleeps_from(NIGHT_START, MORNING)
    camera = RoomCamera(clock, always(look_with_wet_a(50)), until=MORNING + timedelta(minutes=5))
    assert run_watch(camera, tmp_path).state["phase"] == "waiting"
    assert camera.asked == []


def test_water_that_arrived_in_the_gap_is_found_with_its_edge_and_time(monkeypatch, clock, tmp_path, sent):
    """watch-replay-v1/AC-2"""
    arrival = datetime(2027, 1, 2, 3, 4, 30)
    everywhere = between(arrival + timedelta(minutes=5), datetime.max, wet_look(ALL_OF_A))
    captions: list[str] = []
    real_render = watch.render
    monkeypatch.setattr(watch, "render", lambda *a: captions.append(a[2]) or real_render(*a))
    clock.sleeps_from(NIGHT_START, MORNING)
    camera = RoomCamera(clock, between(arrival, arrival + timedelta(minutes=5), wet_look(RIGHT_SECTION_OF_A), everywhere),
                        until=MORNING + timedelta(minutes=20))
    state = run_watch(camera, tmp_path).state

    first = state["first_wet"]["A"]
    assert first["edge"] == "right edge (toward the window)"
    assert 0 <= minutes(datetime.fromisoformat(first["at"]) - arrival) <= 2
    assert [a.key.split("-")[0] for a in sent if a.loud] == ["first", "seen", "gap", "leak"]
    assert all("to be confirmed" in a.text for a in sent if a.key.startswith(("first-", "seen-")))
    (leak,) = of_kind(sent, "leak")
    assert state["fired_at"] > state["gap"]["to"]  # the second live picture, not the recording
    assert "(from the recording)" in leak.text and state["video"] in leak.text and Path(state["video"]).stat().st_size > 0
    assert state["phase"] == "armed"
    times = [c[:19] for c in captions[1:]]  # the first frame says "all dry"
    assert times == sorted(set(times))


def test_water_that_came_and_dried_in_the_gap_is_reported(clock, tmp_path, sent):
    """watch-replay-v1/AC-3"""
    came, later = datetime(2027, 1, 2, 2, 0), MORNING + timedelta(minutes=30)
    clock.sleeps_from(NIGHT_START, MORNING)
    live_water = between(later, datetime.max, look_with_wet_a(51))
    camera = RoomCamera(clock, between(came, came + timedelta(hours=1), look_with_wet_a(51), live_water),
                        until=later + timedelta(minutes=3))
    run_watch(camera, tmp_path)
    first, again = of_kind(sent, "first")
    assert "2027-01-02 02:0" in first.text and "recording" in first.title
    (notice,) = of_kind(sent, "gap")
    assert notice.loud and "towel A has no wet section now" in notice.text.replace("Towel", "towel")
    assert "recording" not in again.title and len(of_kind(sent, "leak")) == 1


def test_a_dry_gap_sends_one_quiet_notice(clock, tmp_path, sent):
    """watch-replay-v1/AC-4"""
    clock.sleeps_from(NIGHT_START, MORNING)
    camera = RoomCamera(clock, always_dry, until=MORNING + timedelta(minutes=10))
    frames_before = (NIGHT_START - EVENING) // timedelta(minutes=1)
    state = run_watch(camera, tmp_path).state
    assert [(a.key.split("-")[0], a.loud) for a in sent] == [("armed", False), ("gap", False)]
    assert {b - a for a, b in zip(camera.asked, camera.asked[1:])} == {timedelta(minutes=5)}
    assert len(camera.asked) == state["gap"]["asked"] == 95  # 8 hours, and the minutes the replay itself took
    assert state["frames"] >= frames_before + 95


@pytest.mark.parametrize("after_the_gap, wet_before", [(look(), False), (look_with_wet_a(51), False), (look_with_wet_a(30), True)])
def test_a_dark_recording_is_reported_as_not_checked(clock, tmp_path, sent, after_the_gap, wet_before):
    """watch-replay-v1/AC-5: also when a section was wet in the last sample before the gap."""
    clock.sleeps_from(NIGHT_START, SOON)
    last_minute = NIGHT_START - timedelta(seconds=90)
    before = between(last_minute, NIGHT_START, look_with_wet_a(30) if wet_before else look())
    camera = RoomCamera(clock, between(SOON, datetime.max, after_the_gap, before), stored=always(look(NIGHT)),
                        until=SOON + timedelta(minutes=10))
    state = run_watch(camera, tmp_path).state
    (notice,) = of_kind(sent, "gap")
    gap = state["gap"]
    assert notice.loud and f"{gap['dark']} were too dark" in notice.text and "Not seen: 2027-01-01 22:59" in notice.text
    assert (gap["dark"], len(gap["unseen"]), camera.light_calls) == (gap["asked"], 1, [])
    assert state["frames"] < 40  # no dark picture became a frame
    firsts = of_kind(sent, "first")
    assert len(firsts) == int(after_the_gap[200, 110, 0] == WET_PAPER)
    assert all("Not seen since 2027-01-01 22:59" in a.text and "first wet at" not in a.text.lower() for a in firsts)
    assert all(f["unseen_from"] == gap["from"] for f in state["first_wet"].values())


def test_only_the_dark_middle_of_a_gap_is_named(clock, tmp_path, sent):
    """watch-replay-v1/AC-5"""
    clock.sleeps_from(NIGHT_START, MORNING)
    dark_from = datetime(2027, 1, 2, 2, 0)
    camera = RoomCamera(clock, always_dry, stored=between(dark_from, dark_from + timedelta(hours=2), look(NIGHT)),
                        until=MORNING + timedelta(minutes=10))
    ((start, end),) = run_watch(camera, tmp_path).state["gap"]["unseen"]
    assert 120 <= minutes(datetime.fromisoformat(end) - datetime.fromisoformat(start)) <= 130
    (notice,) = of_kind(sent, "gap")
    assert notice.loud and "24 were too dark" in notice.text


SMALL = np.full((HEIGHT // 2, WIDTH, 3), PAPER, dtype=np.float32)


@pytest.mark.parametrize("answers, calls, count, unseen_minutes", [
    ([None], 23, "23 were missing", None),
    ([CameraError("garage: unreachable")], 5, "5 failed", None),
    ([SMALL], 5, "5 failed", None),
    ([CameraError("garage: unreachable")] * 4 + [look()], 23, "4 failed", 25),
])
def test_a_gap_that_cannot_be_replayed_is_reported_and_watching_goes_on(clock, tmp_path, sent, answers, calls, count,
                                                                        unseen_minutes):
    """watch-replay-v1/AC-6"""
    clock.sleeps_from(NIGHT_START, SOON)
    left = iter(answers)
    wet_later = between(SOON + timedelta(minutes=30), datetime.max, look_with_wet_a(51))
    camera = RoomCamera(clock, wet_later, stored=lambda at: next(left, answers[-1]), until=SOON + timedelta(minutes=40))
    state = run_watch(camera, tmp_path).state
    (notice,) = of_kind(sent, "gap")
    assert notice.loud and count in notice.text
    assert calls <= len(camera.asked) <= calls + 1
    ((start, end),) = state["gap"]["unseen"]
    assert unseen_minutes in (None, minutes(datetime.fromisoformat(end) - datetime.fromisoformat(start)))
    assert len(of_kind(sent, "leak")) == 1


def test_replay_stays_within_its_limits(clock, tmp_path, sent):
    """watch-replay-v1/AC-7: three days away."""
    wake = NIGHT_START + timedelta(days=3)
    clock.sleeps_from(NIGHT_START, wake)
    camera = RoomCamera(clock, always_dry, until=wake + timedelta(minutes=30))
    state = run_watch(camera, tmp_path).state
    assert timedelta(hours=23, minutes=55) <= wake - camera.asked[0] <= timedelta(hours=24)
    ((start, end),) = state["gap"]["unseen"]
    assert (start, end) == (state["gap"]["from"], camera.asked[0].isoformat(timespec="seconds"))
    assert of_kind(sent, "gap")[0].loud


def test_a_slow_camera_ends_the_replay_after_20_minutes(clock, tmp_path, sent):
    """watch-replay-v1/AC-7"""
    clock.sleeps_from(NIGHT_START, MORNING)
    camera = RoomCamera(clock, always_dry, fetch_s=60, until=MORNING + timedelta(minutes=30))
    state = run_watch(camera, tmp_path).state
    assert len(camera.asked) == 20
    assert state["sampled_at"] > state["gap"]["to"] and of_kind(sent, "gap")[0].loud


def test_a_sleep_during_the_replay_is_replayed_too(clock, tmp_path, sent):
    """watch-replay-v1/AC-7: a jump of 6 hours during one fetch uses up 2 of the 20 minutes."""
    clock.sleeps_from(NIGHT_START, MORNING)
    asleep_again = MORNING + timedelta(minutes=1)
    clock.sleeps_from(asleep_again, asleep_again + timedelta(hours=6))
    camera = RoomCamera(clock, always_dry, until=MORNING + timedelta(hours=6, minutes=30))
    state = run_watch(camera, tmp_path).state
    assert minutes(datetime.fromisoformat(state["gap"]["to"]) - camera.asked[-1]) < 15
    assert (len(of_kind(sent, "gap")), state["gap"]["unseen"]) == (1, [])


@pytest.mark.parametrize("wake", [datetime(2027, 1, 2, 7, 0), datetime(2027, 1, 2, 1, 20, fold=1)])
def test_a_clock_change_is_not_reported_as_checked(clock, tmp_path, sent, wake):
    """watch-replay-v1/AC-7: also when the PC wakes inside the hour that exists twice, which must not give a second notice."""
    clock.back_at = clock.timestamp(datetime(2027, 1, 2, 1, 0))  # 02:00 summer time becomes 01:00
    clock.set(EVENING)
    clock.sleeps_from(NIGHT_START, wake)
    camera = RoomCamera(clock, always_dry, until=wake.replace(fold=0) + timedelta(hours=1))
    state = run_watch(camera, tmp_path).state
    assert camera.asked == []
    (notice,) = of_kind(sent, "gap")
    assert notice.loud and "clock change" in notice.text
    assert state["gap"]["unseen"] == [[state["gap"]["from"], state["gap"]["to"]]]


@pytest.mark.parametrize("phase", ["waiting", "armed", "done"])
def test_an_old_state_file_resumes(monkeypatch, clock, tmp_path, phase):
    """watch-replay-v1/AC-8: a state file of watch-state.v1, last written 8 hours ago."""
    np.save(tmp_path / "dry.npy", np.full((HEIGHT, WIDTH), PAPER, dtype=np.float32))
    old = {"phase": phase, "started_at": "2027-01-01T20:00:00", "frames": 0, "first_wet": {}}
    old |= {} if phase == "waiting" else {"armed_at": "2027-01-01T20:02:00"}
    old |= {"video": "", "fired_at": "2027-01-01T21:00:00"} if phase == "done" else {}
    (tmp_path / "state.json").write_text(json.dumps(old), encoding="utf-8")
    camera = RoomCamera(clock, always(look_with_wet_a(17)), until=EVENING + timedelta(seconds=30))
    w = watch.Watch(camera, tmp_path, test=False)
    with contextlib.suppress(Finished):
        assert w.loop(watch.INTERVAL_S, watch.TRIGGER) == 0
    assert (w.state["phase"], camera.asked, "sampled_at" in w.state) == (phase, [], phase == "armed")


def test_state_after_a_gap_and_a_leak_has_exactly_the_contract_fields(clock, tmp_path):
    """watch-replay-v1/AC-8"""
    clock.sleeps_from(NIGHT_START, SOON)
    camera = RoomCamera(clock, between(datetime(2027, 1, 1, 23, 30), datetime.max, look_with_wet_a(51)),
                        until=SOON + timedelta(minutes=20))
    run_watch(camera, tmp_path)
    state = saved_state(tmp_path)
    assert {key: type(value) for key, value in state.items()} == {**LEAK_FIELDS, "gap": dict}
    assert {key: type(value) for key, value in state["gap"].items()} == GAP_FIELDS
    assert np.shape(state["shares"]["A"]) == (towels.SECTIONS, towels.SECTIONS)


def test_restart_during_a_replay_does_not_alert_twice(clock, tmp_path, sent):
    """watch-replay-v1/AC-9"""
    clock.sleeps_from(NIGHT_START, SOON)
    camera = RoomCamera(clock, between(datetime(2027, 1, 1, 23, 30), datetime.max, look_with_wet_a(51)),
                        until=SOON + timedelta(minutes=20))

    def process_ends_after_the_first_alert() -> None:
        if of_kind(sent, "first") and saved_state(tmp_path)["first_wet"]:
            raise Finished

    camera.on_fetch = process_ends_after_the_first_alert
    run_watch(camera, tmp_path)
    reached, frames, asked = saved_state(tmp_path)["sampled_at"], saved_state(tmp_path)["frames"], len(camera.asked)
    camera.on_fetch = lambda: None
    state = run_watch(camera, tmp_path).state
    assert camera.asked[asked].isoformat() > reached and state["frames"] > frames
    assert len({a.key for a in sent}) == len(sent)
    assert [len(of_kind(sent, kind)) for kind in ("first", "seen", "gap", "leak")] == [1, 1, 1, 1]


def test_the_next_sleep_is_never_skipped(clock, tmp_path, sent):
    """watch-replay-v1/AC-9: a replay ends, the camera is away, and the PC sleeps again; then a whole second night."""
    clock.sleeps_from(NIGHT_START, MORNING)
    evening, next_night = MORNING + timedelta(hours=8), MORNING + timedelta(hours=10)
    away = MORNING + timedelta(minutes=2), evening  # the replay itself takes about 3 minutes
    clock.sleeps_from(MORNING + timedelta(minutes=5), evening)
    clock.sleeps_from(next_night, next_night + timedelta(hours=8))
    camera = RoomCamera(clock, between(*away, CameraError("garage: unreachable")), stored=always_dry,
                        until=next_night + timedelta(hours=8, minutes=20))
    run_watch(camera, tmp_path)
    longest_hole = max(b - a for a, b in zip(camera.asked, camera.asked[1:]) if b < next_night)
    assert longest_hole <= timedelta(minutes=15)
    notices = of_kind(sent, "gap")
    assert ["Away from 2027-01-01 22:59" in n.text for n in notices] == [True, False]
    assert camera.asked[-1] > next_night + timedelta(hours=7)


def test_restart_keeps_the_previous_sample(clock, tmp_path):
    """watch-replay-v1/AC-10"""
    wet_from = NIGHT_START - timedelta(seconds=90)
    camera = RoomCamera(clock, between(wet_from, datetime.max, look_with_wet_a(30)), until=NIGHT_START - timedelta(seconds=30))
    assert run_watch(camera, tmp_path).state["first_wet"] == {}
    camera.until = NIGHT_START + timedelta(seconds=30)
    assert list(run_watch(camera, tmp_path).state["first_wet"]) == ["A"]


@pytest.mark.parametrize("light_is_on, light_works, commands, logged", [
    (False, True, [True], False), (True, True, [], False), (False, None, [], True), (False, False, [True], True)])
def test_the_watch_arms_with_the_light_on(clock, tmp_path, light_is_on, light_works, commands, logged):
    """watch-replay-v1/AC-13: light_works None is a camera without a light, False one whose light stays off."""
    camera = RoomCamera(clock, lambda at: look(PAPER if camera.light_is_on else PAPER - 10), light_is_on=light_is_on,
                        light_works=light_works, until=EVENING + timedelta(minutes=10))
    state = run_watch(camera, tmp_path).state
    assert (state["phase"], camera.light_calls) == ("armed", commands)
    assert np.load(tmp_path / "dry.npy").mean() == (PAPER if camera.light_is_on else PAPER - 10)
    assert ("camera light" in (tmp_path / "watch.log").read_text(encoding="utf-8")) == (logged or bool(commands))


def test_an_armed_watch_switches_the_light_on(clock, tmp_path):
    """watch-replay-v1/AC-13: then dark pictures switch it on again, and nothing ever switches it off."""
    camera = RoomCamera(clock, always_dry, until=NIGHT_START)
    run_watch(camera, tmp_path)
    camera.light_is_on, camera.until = False, NIGHT_START + timedelta(minutes=5)
    run_watch(camera, tmp_path)
    assert camera.light_calls == [True]
    assert "--reset" in (tmp_path / "watch.log").read_text(encoding="utf-8")
    camera.live = between(NIGHT_START, NIGHT_START + timedelta(minutes=7), look(NIGHT))
    camera.until = NIGHT_START + timedelta(minutes=10)
    run_watch(camera, tmp_path)
    assert len(camera.light_calls) > 1 and all(camera.light_calls)


def test_the_rehearsal_leaves_the_light_alone_and_still_replays(clock, tmp_path, sent):
    """watch-replay-v1/AC-13 and rule 13"""
    clock.sleeps_from(NIGHT_START, SOON)
    camera = RoomCamera(clock, always_dry, light_is_on=False, until=SOON + timedelta(minutes=10))
    run_watch(camera, tmp_path, test=True)
    assert (camera.light_calls, sent) == ([], [])
    assert "notify (test, not sent): Leak watch caught up" in (tmp_path / "watch.log").read_text(encoding="utf-8")


def sloped(picture: np.ndarray, darker: float, down: float) -> np.ndarray:
    """Light that gets weaker across the picture: `darker` at the far side, or corner when it also goes down."""
    y, x = np.mgrid[0:HEIGHT, 0:WIDTH]
    return (picture * (1 - darker * (x / WIDTH + down * y / HEIGHT) / (1 + down))[..., None]).astype(np.float32)


STRAIGHT, DIAGONAL = (0.30, 0.0, 0.45), (0.35, 1.0, 0.63)  # darker, down, and the wet share dry towel B then reads


@pytest.mark.parametrize("darker, down, reads", [STRAIGHT, DIAGONAL])
@pytest.mark.parametrize("light_returns", [True, False])
def test_no_light_and_no_earlier_alarm_silences_a_leak(clock, tmp_path, sent, darker, down, reads, light_returns):
    """watch-replay-v1/AC-15 (a) and (b): a slope of light that reads over 35% wet on a dry towel, then real water."""
    masks = towels.zone_masks((HEIGHT, WIDTH))
    slope = sloped(look(), darker, down)
    wet = watch.wet_against_dry(watch.to_grey(slope), watch.to_grey(look()), masks)
    assert wet["B"].sum() / masks["B"].sum() == pytest.approx(reads, abs=0.02) and reads >= watch.TRIGGER
    assert not wet["A"].any()

    begins, water = EVENING + timedelta(minutes=10), EVENING + timedelta(hours=2)
    light = (lambda p: p) if light_returns else (lambda p: sloped(p, darker, down))
    after = between(water, datetime.max, light(wet_look(ALL_OF_A, ALL_OF_B)), always(light(look())))
    camera = RoomCamera(clock, between(begins, begins + timedelta(hours=1), slope, lambda at: look() if at < begins else after(at)),
                        until=water + timedelta(hours=5))
    state = run_watch(camera, tmp_path, interval=300).state
    alarms = of_kind(sent, "leak")
    assert alarms[0].title.startswith("Leak found: towel B") and "light can look like water" in alarms[0].text
    times = [datetime.fromisoformat(a.key[5:24]) for a in alarms]
    assert 0 <= minutes(times[1] - water) <= 10
    assert state["phase"] == "armed"
    if light_returns:  # both towels were dry again, so one alert names both at once
        assert len(alarms) == 2 and "Also: B 100% wet" in alarms[1].text
    else:  # towel A is new; B never stopped reading wet, and is named again with it
        assert alarms[1].title.startswith("Leak found: towel A") and "B 100% wet" in alarms[1].text


@pytest.mark.parametrize("floor, darker", [(WIDTH, 1.0), (WIDTH, 0.9), (WIDTH // 2, 0.7)])
@pytest.mark.parametrize("after_a_false_alarm", [False, True])
def test_water_on_the_floor_does_not_hold_back_the_alert(clock, tmp_path, sent, floor, darker, after_a_false_alarm):
    """watch-replay-v1/AC-15 (c)"""
    leak = wet_look(ALL_OF_A)
    on_towels = sum(towels.zone_masks((HEIGHT, WIDTH)).values()).astype(bool)
    below_the_wall = np.zeros((HEIGHT, WIDTH), dtype=bool)
    below_the_wall[100:, :floor] = True
    leak[below_the_wall & ~on_towels] *= darker
    false_alarm = between(EVENING + timedelta(minutes=5), EVENING + timedelta(minutes=10), sloped(look(), *STRAIGHT[:2]))
    water = EVENING + timedelta(minutes=20)
    camera = RoomCamera(clock, between(water, datetime.max, leak, false_alarm if after_a_false_alarm else always_dry),
                        until=water + timedelta(minutes=3))
    run_watch(camera, tmp_path)
    alarms = of_kind(sent, "leak")
    assert len(alarms) == 1 + after_a_false_alarm
    assert alarms[-1].title == "Leak found: towel A is 100% wet"


def test_a_wet_towel_is_named_again_every_6_hours(clock, tmp_path, sent):
    """watch-replay-v1/AC-15 (b) and rule 6"""
    camera = RoomCamera(clock, between(EVENING + timedelta(hours=1), datetime.max, look_with_wet_a(51)),
                        until=EVENING + timedelta(hours=14))
    run_watch(camera, tmp_path, interval=600)
    alarms = of_kind(sent, "leak")
    assert [a.title.split(":")[0] for a in alarms] == ["Leak found", "Still wet", "Still wet"]
    times = [datetime.fromisoformat(a.key[5:24]) for a in alarms]
    assert [b - a for a, b in zip(times, times[1:])] == [timedelta(hours=6)] * 2


def test_the_title_names_the_towel_that_is_new(clock, tmp_path, sent):
    """watch-replay-v1, design finding 6: towel B gets wet while A, the wetter one, was already named."""
    half_of_b = (slice(150, 251), slice(300, 401))
    both = between(EVENING + timedelta(hours=1), datetime.max, wet_look(ALL_OF_A, half_of_b), always(wet_look(ALL_OF_A)))
    camera = RoomCamera(clock, lambda at: look() if at < EVENING + timedelta(minutes=10) else both(at),
                        until=EVENING + timedelta(hours=2))
    run_watch(camera, tmp_path)
    first, second = of_kind(sent, "leak")
    assert first.title.startswith("Leak found: towel A") and second.title.startswith("Leak found: towel B is 5")
    assert "A 100% wet" in second.text


def test_a_share_hovering_at_the_section_limit_alerts_once(clock, tmp_path, sent):
    """watch-replay-v1, design finding 1: two wet samples, then two just under the limit, for half an hour, then really dry."""
    def hovering(at: datetime) -> np.ndarray:
        sample = int(minutes(at - EVENING))
        return look_with_wet_a(0 if sample < 10 or sample > 40 else 14 if sample // 2 % 2 else 11)

    water = EVENING + timedelta(hours=1)
    camera = RoomCamera(clock, between(water, datetime.max, look_with_wet_a(30), hovering), until=water - timedelta(minutes=5))
    run_watch(camera, tmp_path)
    assert len(of_kind(sent, "first")) == 1
    camera.until = water + timedelta(minutes=5)
    run_watch(camera, tmp_path)
    assert len(of_kind(sent, "first")) == 2  # it was dry in between, so the next water is new


@pytest.mark.parametrize("kind, gap_first", [("leak", False), ("first", False), ("seen", True), ("gap", True)])
def test_a_failed_send_is_tried_again(monkeypatch, clock, tmp_path, kind, gap_first):
    """watch-replay-v1, design finding 4: the sender fails the first three times for this kind of alert."""
    tried: list[str] = []
    delivered: list[str] = []

    def failing(title: str, text: str, key: str, loud: bool) -> str | None:
        if key.startswith(f"{kind}-"):
            tried.append(key)
            if len(tried) <= 3:
                return "no spool folder"
        delivered.append(key)
        return None

    monkeypatch.setattr(watch, "alert", failing)
    water = datetime(2027, 1, 1, 23, 30) if gap_first else SOON
    if gap_first:
        clock.sleeps_from(NIGHT_START, SOON)
    else:
        clock.set(SOON - timedelta(minutes=10))
    camera = RoomCamera(clock, between(water, datetime.max, look_with_wet_a(51)), until=SOON + timedelta(minutes=20))
    state = run_watch(camera, tmp_path).state
    assert len(tried) == 4 and sum(key.startswith(f"{kind}-") for key in delivered) == 1
    assert list(state["leak_alerts"]) == ["A"]


def test_the_time_lapse_shows_the_hours_around_the_event(monkeypatch, clock, tmp_path, sent):
    """watch-replay-v1, design finding 2: after days of dry pictures the video still shows the arrival closely."""
    water = EVENING + timedelta(days=2)
    camera = RoomCamera(clock, between(water, datetime.max, look_with_wet_a(51)), until=water + timedelta(minutes=5))
    commands: list[list[str]] = []
    real_run = watch.subprocess.run
    monkeypatch.setattr(watch.subprocess, "run", lambda command, **k: commands.append(command) or real_run(command, **k))
    state = run_watch(camera, tmp_path, interval=840).state
    camera.until = water + timedelta(hours=1)
    state = run_watch(camera, tmp_path, interval=60).state
    command = commands[0]
    shown = state["frames"] - int(command[command.index("-start_number") + 1])
    assert 0 < shown < 100 and "not(mod(n,1))" in " ".join(command)


def test_an_expired_watch_names_its_last_leak_alert(clock, tmp_path, sent):
    """watch-replay-v1, alerts"""
    camera = RoomCamera(clock, between(EVENING + timedelta(hours=1), datetime.max, look_with_wet_a(51)), until=datetime.max)
    w = watch.Watch(camera, tmp_path, test=False)
    with pytest.raises(Finished):
        camera.until = EVENING + timedelta(hours=2)
        w.loop(600, watch.TRIGGER)
    clock.set(EVENING + timedelta(days=15))
    assert w.loop(600, watch.TRIGGER) == 1
    assert f"Last leak alert: {w.state['fired_at'][:10]}" in of_kind(sent, "expired")[0].text
