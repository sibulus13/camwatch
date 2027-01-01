"""Read-only check of a running Home Assistant (robot-meet-v1/AC-7). Runs inside WSL, started by test_robot_meet.py.

Prints a JSON list of problems. A problem names a setting, never its value: the values are private.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import yaml

START_TIMEOUT_S = 30
GO_TO = "dreame_vacuum.vacuum_goto"


class Secret(str):
    """The key named by `!secret <key>`."""


class PackageLoader(yaml.SafeLoader):
    """Reads the package and keeps each `!secret` as a Secret."""


PackageLoader.add_constructor("!secret", lambda loader, node: Secret(node.value))


def wrong_settings(package, resolved, secrets: dict) -> set[str]:
    """The keys whose resolved value is not the one in secrets.yaml. Names only, never a value."""
    if isinstance(package, Secret):
        return set() if package in secrets and resolved == secrets[package] else {str(package)}
    if isinstance(package, dict):
        pairs = [(package[key], (resolved or {}).get(key)) for key in package]
    elif isinstance(package, list):
        pairs = list(zip(package, resolved or [None] * len(package)))
    else:
        return set()
    return set().union(*(wrong_settings(a, b, secrets) for a, b in pairs))


def running() -> dict[int, tuple[str, float]]:
    """Every Home Assistant process: pid -> (its program file, its start time)."""
    now, uptime = time.time(), float(Path("/proc/uptime").read_text().split()[0])
    found = {}
    for entry in Path("/proc").glob("[0-9]*"):
        try:
            argv = (entry / "cmdline").read_bytes().decode("utf-8", "replace").split("\0")
            ticks = int((entry / "stat").read_text().rpartition(")")[2].split()[19])
        except OSError:  # the process ended while it was being read
            continue
        program = next((a for a in argv[:2] if a.endswith("/hass")), None)
        if argv[1:3] == ["-m", "homeassistant"]:
            program = "homeassistant"
        if program and "--script" not in argv:
            found[int(entry.name)] = (program, round(now - uptime + ticks / os.sysconf("SC_CLK_TCK")))
    return found


def problems(folder: Path) -> list[str]:
    before = running()
    if len(before) != 1:  # first, and nothing after it: start.sh below would start a copy that is not there
        return [f"{len(before)} Home Assistant processes run, exactly 1 is needed"]
    [(program, started)] = before.values()
    if program != f"{folder}/venv/bin/hass":
        return ["the running Home Assistant is not the one in this folder"]

    from homeassistant.util.yaml import Secrets, load_yaml  # only there in Home Assistant's own Python

    config, found = folder / "config", []
    db = sqlite3.connect(f"file:{config}/home-assistant_v2.db?mode=ro", uri=True, timeout=10)
    row = db.execute(
        "SELECT s.state, s.last_updated_ts FROM states s JOIN states_meta m ON m.metadata_id = s.metadata_id "
        "WHERE m.entity_id = 'automation.robot_meet' ORDER BY s.state_id DESC LIMIT 1").fetchone()
    db.close()
    if row is None:
        found.append("automation.robot_meet has no recorded state")
    else:
        found += ["automation.robot_meet is not on"] * (row[0] != "on")
        found += ["the state of automation.robot_meet is older than the process"] * (row[1] <= started)

    installed, ours = config / "packages/robot_meet.yaml", Path("robot-meet/robot_meet.yaml").read_bytes()
    if not installed.is_file() or installed.read_bytes() != ours:
        return [*found, "the installed package is not the one in this folder"]
    secrets = load_yaml(config / "secrets.yaml")
    wrong = wrong_settings(yaml.load(ours, PackageLoader), load_yaml(installed, Secrets(config)), secrets)
    found += [f"{key} does not resolve to its value in secrets.yaml" for key in sorted(wrong)]

    main = load_yaml(config / "configuration.yaml", Secrets(config))
    parts = [main, *((main.get("homeassistant") or {}).get("packages") or {}).values()]
    automations = []
    for part in parts:
        for key, value in (part or {}).items():
            if key.split(" ")[0] == "automation":
                automations += value if isinstance(value, list) else [value]
    callers = sum(GO_TO in json.dumps(a, default=str) for a in automations)
    if callers != 1:
        found.append(f"{callers} automations call the go-to, exactly 1 is needed")

    second = subprocess.run(["bash", str(folder / "start.sh")], capture_output=True, text=True,
                            stdin=subprocess.DEVNULL, timeout=START_TIMEOUT_S)
    if second.returncode != 1 or not second.stdout.startswith("REFUSED"):
        found.append("start.sh did not refuse a second copy")
    if running().keys() != before.keys():
        found.append("start.sh changed the running process")
    return found


if __name__ == "__main__":
    try:
        result = problems(Path.home() / sys.argv[1])
    except Exception as e:  # boundary: an error text from the loader can quote a private line
        result = [f"the check itself failed: {type(e).__name__}"]
    print(json.dumps(result))
