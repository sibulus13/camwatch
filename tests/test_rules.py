"""Seam B: rule.v1 in rules.py. A fake camera, a fake clock, no alert sent, nothing written outside a temporary folder."""
from __future__ import annotations

import sys
from datetime import datetime
from types import SimpleNamespace

import numpy as np
import pytest

import rules
from camera import CameraError
from config import ConfigError

CAMERAS = {"garage": {}}
LIGHT = {"do": "light", "on": True}


class FakeCamera:
    name = "garage"

    def __init__(self, sound=(5000,), pictures=(), volume_error: Exception | None = None) -> None:
        self.sound, self.pictures, self.volume_error = sound, iter(pictures), volume_error
        self.did: list[tuple] = []

    def listen(self, seconds: float) -> np.ndarray:
        self.did.append(("listen", seconds))
        return np.array(self.sound, dtype=np.int16)

    def picture(self) -> np.ndarray:
        return next(self.pictures)

    def light(self, on: bool) -> bool:
        self.did.append(("light", on))
        return on

    def volume(self, level: int) -> int:
        if self.volume_error:
            raise self.volume_error
        self.did.append(("volume", str(level)))
        return level

    def play(self, pcm: np.ndarray) -> None:
        self.did.append(("play", len(pcm), int(np.abs(np.fft.rfft(pcm)).argmax() * 8000 / len(pcm))))


class Clock:
    """Stands in for the time module; the program is stopped by Ctrl+C after `rounds` rounds."""

    def __init__(self, rounds: int) -> None:
        self.now, self.rounds = 1000.0, rounds

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.rounds -= 1
        if not self.rounds:
            raise KeyboardInterrupt


@pytest.fixture(autouse=True)
def alerts(monkeypatch, tmp_path) -> list[tuple]:
    sent: list[tuple] = []
    monkeypatch.setattr(rules, "alert", lambda *args: sent.append(args))
    monkeypatch.setattr(rules, "HERE", tmp_path)
    return sent


def rule(**changes: object) -> dict:
    return {"name": "noise", "camera": "garage", "when": {"input": "sound_level", "above": 2000},
            "then": [LIGHT], **changes}


def without(key: str) -> dict:
    return {k: v for k, v in rule().items() if k != key}


def when(**changes: object) -> dict:
    return rule(when={"input": "sound_level", **changes})


def step(**keys: object) -> dict:
    return rule(then=[keys])


def grey_picture(*brightness: float) -> np.ndarray:
    """One row of grey pixels."""
    return np.repeat(np.array(brightness, dtype=np.float32)[None, :, None], 3, axis=2)


def run_rounds(monkeypatch, fake: FakeCamera, rounds: int, *rule_list: dict) -> Clock:
    clock = Clock(rounds)
    monkeypatch.setattr(rules, "time", clock)
    monkeypatch.setattr(rules, "Camera", lambda name: fake)
    with pytest.raises(KeyboardInterrupt):
        rules.run(list(rule_list), once=False)
    return clock


# --- camwatch-v1/AC-10: condition, cooldown, readings -------------------------------------------


@pytest.mark.parametrize("condition, value, expected", [
    ({"above": 10}, 9.9, False), ({"above": 10}, 10, False), ({"above": 10}, 10.1, True),
    ({"below": 10}, 9.9, True), ({"below": 10}, 10, False), ({"below": 10}, 10.1, False),
    ({"above": 10, "below": 20}, 15, True), ({"above": 10, "below": 20}, 25, False),
    ({"above": 10, "below": 20}, 5, False),
])
def test_equal_reading_does_not_match(condition, value, expected):
    """camwatch-v1/AC-10"""
    assert rules.matches(condition, value) is expected


@pytest.mark.parametrize("cooldown, rounds, times_fired", [
    ({"cooldown_s": 60}, 2, 1), ({"cooldown_s": 60}, 3, 2),  # rounds at 0, 30 and 60 s
    ({}, 10, 1), ({}, 11, 2),  # the default: quiet at 270 s, fires again at 300 s
])
def test_second_round_inside_the_cooldown_is_quiet(monkeypatch, cooldown, rounds, times_fired):
    """camwatch-v1/AC-10"""
    fake = FakeCamera()
    run_rounds(monkeypatch, fake, rounds, rule(**cooldown))
    assert fake.did.count(("light", True)) == times_fired


def test_cooldown_counts_from_before_the_first_output(monkeypatch):
    """camwatch-v1/AC-10: fired at 0 s, a 15 s output, next look at 45 s, cooldown 40 s."""
    fake = FakeCamera()
    monkeypatch.setitem(rules.OUTPUTS, "beep", lambda *args: setattr(rules.time, "now", rules.time.now + 15))
    run_rounds(monkeypatch, fake, 2, rule(then=[{"do": "beep"}, LIGHT], cooldown_s=40))
    assert fake.did.count(("light", True)) == 2


@pytest.mark.parametrize("name, fake, expected", [
    ("sound_level", FakeCamera(sound=(30000, -10000)), [22360.7, 22360.7, 22360.7]),
    ("brightness", FakeCamera(pictures=[grey_picture(0, 200), grey_picture(50, 50), np.full((1, 1, 3), (100, 0, 0))]),
     [100, 50, 29.9]),
    ("picture_change", FakeCamera(pictures=[grey_picture(100, 100), grey_picture(60, 140), grey_picture(60, 140)]),
     [0, 40, 0]),
])
def test_input_readings(name, fake, expected):
    """camwatch-v1/AC-10"""
    memory: dict = {}
    readings = [rules.INPUTS[name](fake, memory), rules.INPUTS[name](fake, memory), rules.INPUTS[name](fake, memory)]
    assert readings == pytest.approx(expected, abs=0.1)


def test_sound_level_listens_for_three_seconds():
    """camwatch-v1/AC-10"""
    fake = FakeCamera()
    rules.sound_level(fake, {})
    assert fake.did == [("listen", 3)]


def test_each_rule_compares_with_its_own_previous_picture(monkeypatch):
    """camwatch-v1/AC-10: both rules look for the first time, at different pictures."""
    fake = FakeCamera(pictures=[grey_picture(0), grey_picture(200)])
    change = {"input": "picture_change", "above": 10}
    run_rounds(monkeypatch, fake, 1, rule(name="one", when=change), rule(name="two", when=change))
    assert fake.did == []


def test_unreachable_camera_skips_the_rule_until_the_next_round(monkeypatch, capsys):
    """camwatch-v1/AC-10: rule.v1, input failure."""
    fake, answers = FakeCamera(), iter([CameraError("garage: away"), None])

    def picture() -> np.ndarray:
        if error := next(answers):
            raise error
        return grey_picture(0)

    fake.picture = picture
    dark = rule(name="dark", when={"input": "brightness", "below": 15}, then=[{"do": "volume", "level": 1}])
    run_rounds(monkeypatch, fake, 2, dark, rule())
    assert [d for d in fake.did if d[0] != "listen"] == [("light", True), ("volume", "1")]
    assert capsys.readouterr().out.count("garage: away") == 1


# --- camwatch-v1/AC-11: bad rules are refused ---------------------------------------------------


@pytest.mark.parametrize("bad, problem", [
    ("noise", "rule.*object"),
    (without("name"), "name"),
    (rule(name=""), "name"),
    (rule(name=["noise"]), "name"),
    (without("camera"), "'noise'.*camera"),
    (rule(camera="attic"), "'noise'.*camera 'attic'"),
    (rule(camera=["garage"]), "'noise'.*camera"),
    (without("when"), "'noise'.*'when'"),
    (rule(when="loud"), "'noise'.*'when'"),
    (when(input="smell", above=1), "'noise'.*input 'smell'"),
    (when(input=["brightness"], above=1), "'noise'.*input"),
    (when(), "'noise'.*'above' or 'below'"),
    (when(above="2000"), "'noise'.*'above'"),
    (when(above=True), "'noise'.*'above'"),
    (when(above=float("nan")), "'noise'.*'above'"),
    (when(above=1, below=float("inf")), "'noise'.*'below'"),
    (when(above=10 ** 400), "'noise'.*'above'"),
    (without("then"), "'noise'.*'then'"),
    (rule(then=LIGHT), "'noise'.*'then'"),
    (rule(then=[LIGHT, "beep"]), "'noise'.*step.*object"),
    (step(do="open_the_door"), "'noise'.*output 'open_the_door'"),
    (step(do=["light"]), "'noise'.*output"),
    (step(on=True), "'noise'.*output"),
    (step(do="light"), "'noise'.*'light'.*'on'"),
    (step(do="light", on=1), "'noise'.*'light'.*'on'"),
    (step(do="volume"), "'noise'.*'volume'.*'level'"),
    (step(do="volume", level=True), "'noise'.*'volume'.*'level'"),
    (step(do="volume", level=50.5), "'noise'.*'volume'.*'level'"),
    (step(do="volume", level=-1), "'noise'.*'volume'.*'level'"),
    (step(do="volume", level=101), "'noise'.*'volume'.*'level'"),
    (step(do="beep", seconds=0), "'noise'.*'beep'.*'seconds'"),
    (step(do="beep", seconds=61), "'noise'.*'beep'.*'seconds'"),
    (step(do="beep", seconds="2"), "'noise'.*'beep'.*'seconds'"),
    (step(do="beep", hz=0), "'noise'.*'beep'.*'hz'"),
    (step(do="beep", hz=4000), "'noise'.*'beep'.*'hz'"),
    (step(do="beep", hz=float("nan")), "'noise'.*'beep'.*'hz'"),
    (step(do="notify", title=5), "'noise'.*'notify'.*'title'"),
    (step(do="notify", title=None), "'noise'.*'notify'.*'title'"),
    (step(do="notify", loud="false"), "'noise'.*'notify'.*'loud'"),
    (step(do="notify", loud=1), "'noise'.*'notify'.*'loud'"),
    (rule(cooldown_s=-1), "'noise'.*'cooldown_s'"),
    (rule(cooldown_s="300"), "'noise'.*'cooldown_s'"),
    (rule(cooldown_s=None), "'noise'.*'cooldown_s'"),
    (rule(cooldown_s=float("inf")), "'noise'.*'cooldown_s'"),
])
def test_each_bad_rule_is_refused_by_name(bad, problem):
    """camwatch-v1/AC-11"""
    with pytest.raises(ConfigError, match=problem):
        rules.check_rule(bad, CAMERAS)


@pytest.mark.parametrize("good", [
    rule(then=[]), rule(cooldown_s=0), when(below=0.5),
    step(do="beep"), step(do="beep", seconds=60, hz=3999), step(do="beep", seconds=0.1, hz=0.5),
    step(do="volume", level=0), step(do="volume", level=100), step(do="light", on=False),
    step(do="notify"), step(do="notify", title="Noise heard", loud=False), step(do="snapshot"),
])
def test_rule_at_the_limits_is_accepted(good):
    """camwatch-v1/AC-11"""
    assert rules.check_rule(good, CAMERAS) is None


@pytest.mark.parametrize("settings, problem", [
    ({"rules": {"name": "noise"}}, "list"),
    ({"rules": "noise"}, "list"),
    ({"rules": None}, "list"),
    ({"rules": []}, "no rules"),
    ({}, "no rules"),
    ({"rules": [rule(), rule(name="two\nlines", camera="attic")]}, "attic"),
])
def test_rules_that_are_not_a_list_end_with_one_line(monkeypatch, capsys, settings, problem):
    """camwatch-v1/AC-11: main refuses bad rules before it opens a camera."""
    opened: list[str] = []
    monkeypatch.setattr(rules, "CONFIG", {"cameras": CAMERAS, **settings})
    monkeypatch.setattr(rules, "Camera", lambda name: opened.append(name) or FakeCamera())
    monkeypatch.setattr(sys, "argv", ["rules.py", "--once"])
    code = rules.main()
    lines = capsys.readouterr().out.splitlines()
    assert (code, len(lines), opened) == (1, 1, [])
    assert lines[0].startswith("config problem: ") and problem in lines[0]


# --- camwatch-v1/AC-12: outputs -----------------------------------------------------------------


@pytest.mark.parametrize("error", [CameraError("garage: speaker refused"), KeyError("LeftVolume")])
def test_failing_output_does_not_stop_later_outputs(monkeypatch, capsys, error):
    """camwatch-v1/AC-12: two rounds, the second inside the cooldown."""
    fake = FakeCamera(volume_error=error)
    run_rounds(monkeypatch, fake, 2, rule(then=[{"do": "volume", "level": 80}, LIGHT]))
    out = capsys.readouterr().out
    assert fake.did.count(("light", True)) == 1
    assert out.count(f"volume failed: {error}") == 1
    assert "did light" in out and "did volume" not in out


@pytest.mark.parametrize("error", ["the spool folder is missing", ""])
def test_failed_alert_is_logged_as_failed(monkeypatch, capsys, error):
    """camwatch-v1/AC-12: an error without a text is an error too."""
    fake = FakeCamera()
    monkeypatch.setattr(rules, "alert", lambda *args: error)
    run_rounds(monkeypatch, fake, 2, rule(then=[{"do": "notify"}, LIGHT]))
    out = capsys.readouterr().out
    assert fake.did.count(("light", True)) == 1
    assert out.count(f"notify failed: {error}") == 1
    assert "did notify" not in out


def test_outputs_run_in_order_with_their_defaults(monkeypatch, capsys, alerts, tmp_path):
    """camwatch-v1/AC-12: every output of rule.v1 once."""
    fake = FakeCamera(pictures=[grey_picture(10, 20)])
    run_rounds(monkeypatch, fake, 1, rule(then=[
        {"do": "light", "on": False}, {"do": "volume", "level": 80.0}, {"do": "beep"},
        {"do": "beep", "seconds": 1, "hz": 500}, {"do": "snapshot"}, {"do": "notify"},
        {"do": "notify", "title": "Noise heard", "loud": False}]))
    assert fake.did[1:] == [("light", False), ("volume", "80"), ("play", 16000, 1000), ("play", 8000, 500)]
    assert [(title, loud) for title, _, _, loud in alerts] == [("noise", True), ("Noise heard", False)]
    assert len(list((tmp_path / "run" / "snapshots").glob("*.jpg"))) == 1


def test_alert_key_differs_per_rule_and_per_minute(monkeypatch, alerts):
    """camwatch-v1/AC-12: notify.v1 drops a repeated key, so each rule and each later firing needs its own."""
    times = iter([datetime(2026, 1, 1, 12, 0), datetime(2026, 1, 1, 12, 0), datetime(2026, 1, 1, 12, 1)])
    monkeypatch.setattr(rules, "datetime", SimpleNamespace(now=lambda: next(times)))
    for name in ("noise", "dark", "noise"):
        rules.do_notify(FakeCamera(), {"do": "notify"}, rule(name=name), 5000)
    assert len({key for _, _, key, _ in alerts}) == 3


def test_backslash_in_a_rule_name_is_printed_once(monkeypatch, capsys):
    """config.v1: only control characters are escaped, as config.printable does for every other script."""
    run_rounds(monkeypatch, FakeCamera(), 1, rule(name="attic\\door", then=[]))
    assert "attic\\door:" in capsys.readouterr().out


def test_control_characters_in_a_rule_name_are_printed_escaped(monkeypatch, capsys):
    """config.v1: names taken from the config are printed with control characters escaped."""
    run_rounds(monkeypatch, FakeCamera(), 1, rule(name="noise\nat night", then=[]))
    assert "noise\\nat night" in capsys.readouterr().out
