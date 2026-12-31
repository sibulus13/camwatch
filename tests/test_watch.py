"""Seam A of docs/work/camwatch-v1: zones and watch. Fakes only: no camera, no alert, no real run folder."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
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


def look_with_wet_left_half_of_a() -> np.ndarray:
    picture = look()
    picture[150:251, 100:151] = WET_PAPER  # zone A of the example config is x 100-200, y 150-250
    return picture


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
    ended = subprocess.run([sys.executable, str(ROOT / "towels.py"), str(tmp_path / "in.jpg"), str(tmp_path / "out.jpg")],
                           capture_output=True, text=True, timeout=SCRIPT_TIMEOUT_S)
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
