"""Seam A of docs/work/camwatch-v1: zones and watch. Fakes only: no camera, no alert, no real run folder."""
from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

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
ARMED_FIELDS = {**WAITING_FIELDS, "armed_at": str}
DONE_FIELDS = {**ARMED_FIELDS, "video": str, "fired_at": str}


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

    def light(self, on: bool) -> bool:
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
    w.loop(watch.INTERVAL_S, watch.TRIGGER)
    started = w.state["started_at"]
    assert [k for k in alert_keys if k.startswith("first-")] == [f"first-A-{started}", f"first-A north-{started}"]


def test_watch_goes_from_waiting_to_done_across_a_restart(tmp_path):
    """camwatch-v1/AC-5"""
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
    assert rebuilt.loop(watch.INTERVAL_S, watch.TRIGGER) == 0
    read_state()

    assert [s["phase"] for s in saved] == ["waiting", "armed", "armed", "armed", "done"]
    fields = [{key: type(value) for key, value in s.items()} for s in saved]
    assert fields == [WAITING_FIELDS, ARMED_FIELDS, ARMED_FIELDS, ARMED_FIELDS, DONE_FIELDS]
    done = saved[-1]
    first = done["first_wet"]["A"]
    assert {key: type(value) for key, value in first.items()} == {"section": list, "at": str, "edge": str, "after": str}
    assert (list(done["first_wet"]), first["section"]) == (["A"], [3, 1])  # a tie: highest row, then highest column
    times = "|".join([done["started_at"], done["armed_at"], done["fired_at"], first["at"]])
    assert re.fullmatch(rf"{TIME}\|{TIME}\|{TIME}\|{TIME}", times)
    assert sorted(f.name for f in (tmp_path / "frames").iterdir())[-1] == f"{done['frames']:06d}.jpg"
    assert Path(done["video"]).stat().st_size > 0
    dry = np.load(tmp_path / "dry.npy")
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
    assert start(monkeypatch) == 0
    assert [key.split("-")[0] for key in alert_keys] == ["armed", "first", "fired"]


@pytest.mark.parametrize("towels_seen, phase", [
    (look_with_wet_a(14), "armed"), (look_with_wet_a(17), "waiting"),  # limit: 15% wet
    (look(110), "armed"), (look(90), "waiting"),  # limit: brightness 100; a bare floor is evenly dark, so it reads 0% wet
])
def test_wet_or_missing_towels_keep_the_watch_waiting(monkeypatch, tmp_path, towels_seen, phase):
    """camwatch-v1, watch-state.v1: waiting ends only when every towel is there and dry."""
    assert phase_after(monkeypatch, tmp_path / "run", [towels_seen] * 2) == phase


@pytest.mark.parametrize("percent, phase", [(34, "armed"), (36, "done")])
def test_watch_fires_from_35_percent_wet(monkeypatch, tmp_path, percent, phase):
    """camwatch-v1, watch-state.v1"""
    wet = look_with_wet_a(percent)
    assert phase_after(monkeypatch, tmp_path / "run", [look(), look(), wet, wet]) == phase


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
