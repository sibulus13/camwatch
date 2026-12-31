"""If-this-then-that for one camera: read an input, test a condition, run outputs.

  python rules.py            run every rule in config.json until stopped (Ctrl+C)
  python rules.py --once     read each rule's input once, print it, and run the outputs of rules that match

A rule in config.json (`rules`):
  {"name": "noise at night", "camera": "garage",
   "when": {"input": "sound_level", "above": 2000},
   "then": [{"do": "notify", "title": "Noise heard"}, {"do": "light", "on": true}, {"do": "beep", "seconds": 2}],
   "cooldown_s": 300}

Inputs (INPUTS): sound_level, brightness, picture_change. Outputs (OUTPUTS): notify, light, beep, volume, snapshot.
A new input or output is one function added to its table.
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

import numpy as np
from PIL import Image

from camera import AUDIO_RATE, Camera, CameraError, to_grey, tone
from config import CONFIG, ConfigError, printable
from notify import alert

HERE = Path(__file__).resolve().parent
INTERVAL_S = 30
DEFAULT_COOLDOWN_S = 300  # a rule that fired stays quiet this long
LISTEN_S = 3
BEEP_HZ, BEEP_S = 1000, 2
BEEP_HZ_LIMIT = AUDIO_RATE // 2  # the camera's sound cannot carry this pitch or a higher one
MAX_BEEP_S = 60
MAX_VOLUME = 100


def sound_level(camera: Camera, memory: dict) -> float:
    """Loudness of the microphone over LISTEN_S seconds (root mean square, 0-32767)."""
    return float(np.sqrt((camera.listen(LISTEN_S).astype(np.float32) ** 2).mean()))


def brightness(camera: Camera, memory: dict) -> float:
    """Mean brightness of the picture, 0-255."""
    return float(to_grey(camera.picture()).mean())


def picture_change(camera: Camera, memory: dict) -> float:
    """Mean brightness change since this rule's previous picture, 0-255 (0 on the first look)."""
    grey = to_grey(camera.picture())
    before = memory.get("picture", grey)
    memory["picture"] = grey
    return float(np.abs(grey - before).mean())


def do_notify(camera: Camera, step: dict, rule: dict, value: float) -> None:
    error = alert(step.get("title", rule["name"]), f"{rule['when']['input']} read {value:.0f} on {camera.name}.",
                  f"{rule['name']}-{datetime.now():%Y%m%d%H%M}", step.get("loud", True))
    if error is not None:  # an error may have an empty text
        raise RuntimeError(error)


def do_snapshot(camera: Camera, step: dict, rule: dict, value: float) -> None:
    folder = HERE / "run" / "snapshots"
    folder.mkdir(parents=True, exist_ok=True)
    Image.fromarray(camera.picture().astype(np.uint8)).save(folder / f"{datetime.now():%Y-%m-%d-%H%M%S}.jpg")


INPUTS: dict[str, Callable[[Camera, dict], float]] = {
    "sound_level": sound_level, "brightness": brightness, "picture_change": picture_change,
}
OUTPUTS: dict[str, Callable[[Camera, dict, dict, float], object]] = {
    "notify": do_notify,
    "snapshot": do_snapshot,
    "light": lambda camera, step, rule, value: camera.light(step["on"]),
    "volume": lambda camera, step, rule, value: camera.volume(int(step["level"])),
    "beep": lambda camera, step, rule, value: camera.play(tone(step.get("hz", BEEP_HZ), step.get("seconds", BEEP_S))),
}


def is_number(value: object, low: float = -sys.float_info.max, high: float = sys.float_info.max) -> bool:
    """Whether a config value is a finite number from low to high (true and false are not numbers)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and low <= value <= high


def step_problems(step: object) -> list[str]:
    """What is wrong with one output step of a rule."""
    if not isinstance(step, dict):
        return ["each step in 'then' must be an object"]
    do = step.get("do")
    if not isinstance(do, str) or do not in OUTPUTS:
        return [f"unknown output {do!r}"]
    problems = []
    if do == "notify" and not isinstance(step.get("title", ""), str):
        problems.append("'notify' needs 'title' to be text")
    if do == "notify" and not isinstance(step.get("loud", True), bool):
        problems.append("'notify' needs 'loud' to be true or false")
    if do == "light" and not isinstance(step.get("on"), bool):
        problems.append("'light' needs 'on': true or false")
    if do == "volume" and not (is_number(step.get("level"), 0, MAX_VOLUME) and step["level"] == int(step["level"])):
        problems.append(f"'volume' needs 'level': a whole number from 0 to {MAX_VOLUME}")
    if do == "beep":
        seconds, hz = step.get("seconds", BEEP_S), step.get("hz", BEEP_HZ)
        if not is_number(seconds, 0, MAX_BEEP_S) or seconds == 0:
            problems.append(f"'beep' needs 'seconds' over 0 and at most {MAX_BEEP_S}")
        if not is_number(hz, 0, BEEP_HZ_LIMIT) or hz in (0, BEEP_HZ_LIMIT):
            problems.append(f"'beep' needs 'hz' over 0 and under {BEEP_HZ_LIMIT}")
    return problems


def check_rule(rule: object, cameras: dict) -> None:
    """Refuse a rule that is not shaped like rule.v1 or names something unknown, before anything runs."""
    if not isinstance(rule, dict):
        raise ConfigError("each rule must be an object")
    name, camera, when, then = (rule.get(key) for key in ("name", "camera", "when", "then"))
    problems = []
    if not isinstance(name, str) or not name:
        problems.append("it needs a name")
    if not isinstance(camera, str) or camera not in cameras:
        problems.append(f"unknown camera {camera!r}")
    if not isinstance(when, dict):
        problems.append("'when' must be an object")
    else:
        if not isinstance(when.get("input"), str) or when["input"] not in INPUTS:
            problems.append(f"unknown input {when.get('input')!r}")
        limits = [key for key in ("above", "below") if key in when]
        if not limits:
            problems.append("it needs a condition ('above' or 'below')")
        problems += [f"{key!r} must be a finite number" for key in limits if not is_number(when[key])]
    if not isinstance(then, list):
        problems.append("'then' must be a list of steps")
    else:
        problems += [problem for step in then for problem in step_problems(step)]
    if not is_number(rule.get("cooldown_s", DEFAULT_COOLDOWN_S), low=0):
        problems.append("'cooldown_s' must be a finite number, 0 or more")
    if problems:
        raise ConfigError(f"rule {name or '(no name)'!r}: " + "; ".join(problems))


def matches(when: dict, value: float) -> bool:
    """Whether a reading meets the rule's condition."""
    return ("above" not in when or value > when["above"]) and ("below" not in when or value < when["below"])


def due(rule: dict, last_fired: float | None, now: float) -> bool:
    """Whether the rule's quiet time since it last fired is over."""
    return last_fired is None or now - last_fired >= rule.get("cooldown_s", DEFAULT_COOLDOWN_S)


def run(rule_list: list[dict], once: bool) -> int:
    cameras = {name: Camera(name) for name in {rule["camera"] for rule in rule_list}}
    memory: dict[str, dict] = {rule["name"]: {} for rule in rule_list}
    fired: dict[str, float] = {}
    while True:
        for rule in rule_list:
            camera, name = cameras[rule["camera"]], rule["name"]
            shown = printable(name)  # control characters escaped, so one reading stays one line
            try:
                value = INPUTS[rule["when"]["input"]](camera, memory[name])
                hit = matches(rule["when"], value)
                print(f"{datetime.now():%H:%M:%S} {shown}: {rule['when']['input']} = {value:.1f}"
                      f"{' -> match' if hit else ''}", flush=True)
                if hit and due(rule, fired.get(name), time.monotonic()):
                    fired[name] = time.monotonic()
                    for step in rule["then"]:
                        try:
                            OUTPUTS[step["do"]](camera, step, rule, value)
                        except Exception as e:  # boundary: one failed output must never stop the later ones
                            print(f"         {step['do']} failed: {e}", flush=True)
                        else:
                            print(f"         did {step['do']}", flush=True)
            except CameraError as e:  # boundary: the camera is away; the next round tries again
                print(f"{datetime.now():%H:%M:%S} {shown}: {e}", flush=True)
        if once:
            return 0
        time.sleep(INTERVAL_S)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--once", action="store_true", help="one round, then exit")
    args = ap.parse_args()
    rule_list = CONFIG.get("rules", [])
    try:
        if not isinstance(rule_list, list):
            raise ConfigError("'rules' must be a list (see config.example.json)")
        for rule in rule_list:
            check_rule(rule, CONFIG["cameras"])
        if not rule_list:
            raise ConfigError("no rules in the config: add a `rules` list (see config.example.json)")
        return run(rule_list, args.once)
    except ConfigError as e:
        print("config problem:", e)
        return 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
