"""Leak watch: follow the paper towels from dry to wet, say where water arrived first, prove it on video.

  python watch.py            run or resume the watch (safe to start again after a reboot)
  python watch.py --reset    forget the last run and wait for dry towels again
  python watch.py --test     short live rehearsal: arms at once, fires after two samples; alerts are logged, not sent

Phases, kept in run/state.json so a sleeping or restarted PC resumes where it stopped:
  waiting  every towel reads dry in CONFIRM samples in a row -> save the dry picture, go to armed
  armed    each sample is compared with the dry picture; the first wet section of each towel is
           recorded with its edge; one towel past TRIGGER -> time-lapse video + alert, go to done
  done     nothing to do; exits

One watch per run folder: it holds a lock on watch.lock there, and a second copy ends at once.

shortcut: one camera, hand-marked towel zones, plain brightness against the dry picture, with a
wall patch correcting for room light. Re-mark the zones in config.json when towels or camera move.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import IO

import imageio_ffmpeg
import numpy as np
from PIL import Image

from camera import DARK_BRIGHTNESS, LIGHT_SETTLE_S, NO_WINDOW, Camera, CameraError, to_grey
from config import CONFIG, ConfigError, printable
from notify import alert
from towels import (SECTION_WET, SECTIONS, WALL_PATCH, ZONES, polygon_mask, render, section_shares, wet_in_one_picture,
                    wet_pixels, zone_masks)

if sys.platform == "win32":  # platform-only modules: each system has its own file lock
    import msvcrt
else:
    import fcntl

HERE = Path(__file__).resolve().parent
INTERVAL_S = 60
TEST_INTERVAL_S = 5
DRY_MAX = 0.15  # a towel under this wet share counts as dry
MIN_TOWEL_BRIGHTNESS = 100  # darker than this means no towel lies in the zone
TRIGGER = 0.35  # wet share of one towel that ends the watch
CONFIRM = 2  # samples in a row needed, so a person walking past is not a leak
MAX_RUN_DAYS = 14  # the watch gives up after this
FAILS_BEFORE_ALERT = 30  # camera grabs failed in a row before one alert
VIDEO_FPS = 4
VIDEO_MAX_FRAMES = 240  # longer watches are thinned to this many frames
VIDEO_TIMEOUT_S = 300
SITE = CONFIG["leak_watch"]
EDGE_HINTS: dict[str, str] = SITE.get("edge_hints", {})  # what lies beyond each side of the picture


def edge_of(row: int, col: int, hints: dict[str, str] = EDGE_HINTS) -> str:
    """Which towel edge a section touches; an inner section means the water did not come from an edge."""
    sides = [side for side, on in (("top", row == 0), ("bottom", row == SECTIONS - 1),
                                   ("left", col == 0), ("right", col == SECTIONS - 1)) if on]
    names = [f"{side} edge ({hints[side]})" if side in hints else f"{side} edge" for side in sides]
    return " and ".join(names) or "the middle (not an edge: a drip from above or a soak from below)"


def wettest_new_section(shares: list[list[float]], previous: list[list[float]]) -> tuple[int, int] | None:
    """The wettest section that is wet in this sample and was wet in the one before."""
    both = [(shares[r][c], r, c) for r in range(SECTIONS) for c in range(SECTIONS)
            if shares[r][c] > SECTION_WET and previous[r][c] > SECTION_WET]
    return max(both)[1:] if both else None


def wet_against_dry(grey: np.ndarray, dry: np.ndarray, masks: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """Wet pixels of each towel against its dry picture, corrected for a brighter or darker room."""
    wall = polygon_mask(grey.shape, WALL_PATCH)
    light = float(np.median(grey[wall]) / np.median(dry[wall]))
    return {z: wet_pixels(grey, m, dry * light) for z, m in masks.items()}


def write_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def lock_folder(run: Path) -> IO[bytes] | None:
    """Hold the run folder until the returned file is closed or the process ends. None when another watch holds it."""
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


class Watch:
    def __init__(self, camera: Camera, run: Path, test: bool) -> None:
        self.camera, self.run, self.frames, self.test = camera, run, run / "frames", test
        self.frames.mkdir(parents=True, exist_ok=True)
        self.state_file = run / "state.json"
        self.state = (json.loads(self.state_file.read_text(encoding="utf-8")) if self.state_file.exists() else
                      {"phase": "waiting", "started_at": datetime.now().isoformat(timespec="seconds"),
                       "frames": 0, "first_wet": {}})
        self.streak = 0  # samples in a row that met the current phase's condition
        self.previous: dict[str, list[list[float]]] = {}
        self.masks: dict[str, np.ndarray] = {}
        self.picture = np.zeros((1, 1, 3), dtype=np.float32)  # latest colour picture from the camera

    def log(self, text: str) -> None:
        line = f"{datetime.now().isoformat(timespec='seconds')} {printable(text)}"
        print(line, flush=True)
        with (self.run / "watch.log").open("a", encoding="utf-8", newline="\n") as f:
            f.write(line + "\n")

    def notify(self, title: str, insight: str, key: str, loud: bool = True) -> None:
        """Phone alert through TeleFi; critical goes to Telegram at once, info to its file only.
        A rehearsal only logs it."""
        if self.test:
            self.log(f"notify (test, not sent): {title} | {insight}")
            return
        self.log(f"notify: {title} | {insight}")
        error = alert(title, insight, f"{key}-{self.state['started_at']}", loud)
        if error:
            self.log(f"notify failed: {error}")

    def save_frame(self, wet_by_zone: dict[str, np.ndarray], caption: str) -> None:
        """Save the current colour picture (self.picture) with the towels marked."""
        first = {z: tuple(v["section"]) for z, v in self.state["first_wet"].items()}
        self.state["frames"] += 1
        render(Image.fromarray(self.picture.astype(np.uint8)), wet_by_zone, caption, first).save(
            self.frames / f"{self.state['frames']:06d}.jpg", quality=85)

    def waiting(self, grey: np.ndarray) -> None:
        wet = {z: wet_in_one_picture(grey, m) for z, m in self.masks.items()}
        dry = all(w.sum() / m.sum() < DRY_MAX and np.median(grey[m]) > MIN_TOWEL_BRIGHTNESS
                  for w, m in zip(wet.values(), self.masks.values()))
        self.streak = self.streak + 1 if dry else 0
        self.log("waiting for dry towels: " + ", ".join(f"{z[0]} {w.sum() / self.masks[z].sum():.0%}" for z, w in wet.items()))
        if self.streak >= CONFIRM or self.test:
            np.save(self.run / "dry.npy", grey)
            self.state.update(phase="armed", armed_at=datetime.now().isoformat(timespec="seconds"))
            self.streak = 0
            self.save_frame({z: np.zeros_like(m) for z, m in self.masks.items()}, "all dry: watch armed")
            self.notify("Leak watch armed", "All towels read dry. The counter has started.", "armed", loud=False)

    def armed(self, grey: np.ndarray, trigger: float) -> bool:
        """One sample against the dry picture. True when the watch has fired."""
        wet = wet_against_dry(grey, np.load(self.run / "dry.npy"), self.masks)
        now, armed_at = datetime.now(), datetime.fromisoformat(self.state["armed_at"])
        elapsed = str(now - armed_at).split(".")[0]
        for zone, w in wet.items():
            shares = section_shares(w, ZONES[zone])
            found = wettest_new_section(shares, self.previous.get(zone, shares)) if zone in self.previous else None
            self.previous[zone] = shares
            if found and zone not in self.state["first_wet"]:
                self.state["first_wet"][zone] = {"section": list(found), "at": now.isoformat(timespec="seconds"),
                                                 "edge": edge_of(*found), "after": elapsed}
                self.notify(f"Water reached towel {zone}", f"First wet at its {edge_of(*found)}, {elapsed} after dry.",
                            f"first-{zone}")
        share = {z: float(w.sum() / self.masks[z].sum()) for z, w in wet.items()}
        self.save_frame(wet, f"{now:%Y-%m-%d %H:%M:%S}  +{elapsed} since dry")
        self.log("armed: " + ", ".join(f"{z[0]} {s:.0%}" for z, s in share.items()))
        self.streak = self.streak + 1 if max(share.values()) >= trigger else 0
        if self.streak < CONFIRM:
            return False
        video = self.timelapse()
        proof = f"Video: {video}" if video else f"The video could not be built; the frames are in {self.frames}"
        order = sorted(self.state["first_wet"].items(), key=lambda kv: kv[1]["at"])
        story = "; ".join(f"{z} at its {v['edge']} after {v['after']}" for z, v in order) or "no single section led"
        self.state.update(phase="done", video=str(video or ""), fired_at=now.isoformat(timespec="seconds"))
        self.notify(f"Leak found: towel {max(share, key=share.get)} is {max(share.values()):.0%} wet",
                    f"Order of arrival: {story}. {proof}", "fired")
        return True

    def timelapse(self) -> Path | None:
        """All frames from dry to now as one mp4, thinned to VIDEO_MAX_FRAMES. None when it could not be built."""
        out = self.run / f"leak-timelapse-{datetime.now():%Y-%m-%d-%H%M}.mp4"
        keep = max(1, -(-self.state["frames"] // VIDEO_MAX_FRAMES))
        try:
            r = subprocess.run(
                [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-framerate", str(VIDEO_FPS), "-start_number", "1",
                 "-i", str(self.frames / "%06d.jpg"), "-vf", f"select='not(mod(n,{keep}))',setpts=N/{VIDEO_FPS}/TB",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out)],
                capture_output=True, text=True, timeout=VIDEO_TIMEOUT_S, creationflags=NO_WINDOW,
            )
        except subprocess.TimeoutExpired:  # boundary: the alert must still go out without the video
            self.log(f"time-lapse failed: not finished in {VIDEO_TIMEOUT_S} s")
            return None
        if r.returncode or not out.exists():
            self.log(f"time-lapse failed: {r.stderr[-300:]}")
            return None
        return out

    def loop(self, interval: float, trigger: float) -> int:
        fails, lit = 0, False  # lit: the light was switched on for the sample being retried
        deadline = datetime.fromisoformat(self.state["started_at"]) + timedelta(days=MAX_RUN_DAYS)
        while self.state["phase"] != "done":
            if datetime.now() > deadline:
                self.notify("Leak watch expired", f"No towel passed {trigger:.0%} wet in {MAX_RUN_DAYS} days.", "expired")
                return 1
            try:
                self.picture = self.camera.picture()
                grey = to_grey(self.picture)
                if grey.mean() < DARK_BRIGHTNESS:  # the camera has no infrared: without its light it sees nothing
                    if lit:
                        lit = False  # the next round sends the command again
                        raise CameraError("picture still dark with the camera light switched on")
                    self.log(f"picture too dark ({grey.mean():.0f}): switching the camera light on")
                    if not self.camera.light(True):
                        raise CameraError("the camera took the light command, but its light is still off")
                    lit = True  # only after the light reads back on, so a failed command is sent again
                    time.sleep(LIGHT_SETTLE_S)
                    continue
                fails, lit = 0, False
            except CameraError as e:  # camera or network away, e.g. just after wake
                fails += 1
                self.log(f"grab failed ({fails} in a row): {e}")
                if fails == FAILS_BEFORE_ALERT:
                    self.notify("Leak watch cannot reach the camera", f"{fails} grabs failed in a row.", "camera")
                time.sleep(interval)
                continue
            if not self.masks:
                try:
                    self.masks = zone_masks(grey.shape)
                except ConfigError as e:  # logged, because a hidden watch has no console to show it
                    self.log(f"config problem: {e}")
                    return 1
            if self.state["phase"] == "waiting":
                self.waiting(grey)
            elif self.armed(grey, trigger):
                write_json(self.state_file, self.state)
                return 0
            write_json(self.state_file, self.state)
            time.sleep(interval)
        self.log("already done; use --reset for a new watch")
        return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--reset", action="store_true", help="forget the last run")
    ap.add_argument("--test", action="store_true", help="short live rehearsal in run-test/")
    args = ap.parse_args()
    run = HERE / ("run-test" if args.test else "run")
    try:
        camera = Camera(SITE["camera"])  # before the run folder is touched: a missing password deletes nothing
    except ConfigError as e:
        print(f"config problem: {printable(str(e))}")
        return 1
    lock = lock_folder(run)
    if lock is None:
        print(f"another watch already runs on {run}: nothing changed")
        return 0
    with lock:
        if args.reset or args.test:
            for f in [*run.glob("frames/*.jpg"), run / "state.json", run / "dry.npy"]:
                f.unlink(missing_ok=True)
        return Watch(camera, run, args.test).loop(
            TEST_INTERVAL_S if args.test else INTERVAL_S, 0.0 if args.test else TRIGGER)


if __name__ == "__main__":
    sys.exit(main())
