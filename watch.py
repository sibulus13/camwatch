"""Leak watch: follow the paper towels from dry to wet, say where water arrived first, prove it on video.

  python watch.py            run or resume the watch (safe to start again after a reboot); it runs until --reset or 14 days
  python watch.py --reset    forget the last run and wait for dry towels again
  python watch.py --test     short live rehearsal: arms at once, fires after two samples; alerts are logged, not sent

Phases, kept in run/state.json so a sleeping or restarted PC resumes where it stopped:
  waiting  every towel reads dry in CONFIRM samples in a row -> save the dry picture, go to armed
  armed    each sample is compared with the dry picture; the first wet section of each towel is
           recorded with its edge; one towel past TRIGGER -> time-lapse video + alert, and the watch goes on
  done     only the rehearsal ends here, after its leak alert

After a gap (the PC slept) an armed watch first judges the camera's own recording of that time, the same way
as live pictures. No check of the light holds back an alert, because light cannot be told from water
(docs/work/watch-replay-v1).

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
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import IO

import imageio_ffmpeg
import numpy as np
from PIL import Image

from camera import DARK_BRIGHTNESS, LIGHT_SETTLE_S, NO_WINDOW, Camera, CameraError, to_grey
from config import CONFIG, ConfigError, printable
from notify import alert
from towels import (SECTION_DAMP, SECTION_WET, SECTIONS, WALL_PATCH, ZONES, polygon_mask, render, section_shares, wet_in_one_picture,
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
TRIGGER = 0.35  # wet share of one towel that sends the leak alert
CONFIRM = 2  # samples in a row needed, so a person walking past is not a leak
MAX_RUN_DAYS = 14  # the watch gives up after this
FAILS_BEFORE_ALERT = 30  # camera grabs failed in a row before one alert
REPEAT_S = 6 * 3600  # a towel that stays wet is named again after this
KEEP_LIGHT_ON = True  # the camera has no infrared, so a recording of a dark room shows nothing
GAP_S = 15 * 60  # a longer pause between two judged pictures is a gap; the longest normal one was 6.4 min
STEP_S = 5 * 60  # one stored picture per recorded file
CLOSE_LOOK_S = 60  # between two steps, once a towel turned wet: the live interval
REPLAY_END_S = 6 * 60  # the file still being recorded is not proven readable
REPLAY_WINDOW_S = 24 * 3600  # only the newest part of a long gap is replayed
REPLAY_LIMIT_S = 20 * 60  # then live watching goes on
FETCH_COUNTS_S = 2 * 60  # one fetch uses up at most this much of the limit, so a sleep during it does not end the replay
FETCH_FAILS = 5  # stored pictures failed in a row before the replay is given up
FETCH_RETRY_S = 60  # the network is often away for a moment after a wake
VIDEO_FPS = 4
VIDEO_MAX_FRAMES = 240  # a longer window is thinned to this many frames
# The video is the only way to tell light from water, so it stays close to the event instead of spanning the watch:
VIDEO_LEAD_S = 3600  # from this long before the first wet section, to show the towel dry
VIDEO_WINDOW_S = 12 * 3600  # but never older: a night fits, and one frame per 3 minutes is left after thinning
VIDEO_TIMEOUT_S = 300
EPOCH = datetime(1970, 1, 1)
SITE = CONFIG["leak_watch"]
EDGE_HINTS: dict[str, str] = SITE.get("edge_hints", {})  # what lies beyond each side of the picture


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
        self.streak = 0  # samples in a row that read dry while waiting
        self.wet_runs: Counter[str] = Counter()  # towel -> pictures in a row past the trigger
        self.dry_runs: Counter[str] = Counter()  # towel -> live pictures in a row without a damp section
        # Times that decide about a gap are kept here too: a file time cannot say which of two equal hours it means.
        times = [self.state.get("sampled_at"), self.state.get("gap", {}).get("handled_to")]
        self.sampled, handled = (datetime.fromisoformat(t) if t else None for t in times)
        self.handled = max((t for t in (self.sampled, handled) if t), default=None)  # looked at or given up, up to here
        self.clock_changed = False  # the latest gap was not replayed because of a clock change
        self.light_checked = False
        self.unsent: list[tuple[str, str, str, bool]] = []  # alerts to send again
        self.unsent_video: Path | None = None  # of a leak alert that could not be sent
        self.masks: dict[str, np.ndarray] = {}
        self.picture = np.zeros((1, 1, 3), dtype=np.float32)  # latest colour picture from the camera

    def log(self, text: str) -> None:
        line = f"{datetime.now().isoformat(timespec='seconds')} {printable(text)}"
        print(line, flush=True)
        with (self.run / "watch.log").open("a", encoding="utf-8", newline="\n") as f:
            f.write(line + "\n")

    def notify(self, title: str, insight: str, key: str, loud: bool = True, keep: bool = True) -> bool:
        """Phone alert through TeleFi; critical goes to Telegram at once, info to its file only. False when it could
        not be sent: it is then sent again before the next live picture, unless the caller does that (keep=False).
        A rehearsal only logs it."""
        if self.test:
            self.log(f"notify (test, not sent): {title} | {insight}")
            return True
        self.log(f"notify: {title} | {insight}")
        error = alert(title, insight, f"{key}-{self.state['started_at']}", loud)
        if error:
            self.log(f"notify failed: {error}")
            if keep:
                self.unsent.append((title, insight, key, loud))
        return not error

    def save_frame(self, wet_by_zone: dict[str, np.ndarray], caption: str, at: datetime) -> None:
        """Save the current colour picture (self.picture) with the towels marked. The file's time is the picture's."""
        first = {z: tuple(v["section"]) for z, v in self.state["first_wet"].items()}
        self.state["frames"] += 1
        frame = self.frame(self.state["frames"])
        render(Image.fromarray(self.picture.astype(np.uint8)), wet_by_zone, caption, first).save(frame, quality=85)
        os.utime(frame, (at.timestamp(), at.timestamp()))

    def frame(self, number: int) -> Path:
        return self.frames / f"{number:06d}.jpg"

    def light_on(self) -> None:
        if not self.camera.light(True):
            raise CameraError("the camera took the light command, but its light is still off")

    def ensure_light(self) -> bool:
        """Once per start: switch the camera light on if it is off. True when the next picture is in another light."""
        if self.light_checked or self.test or not KEEP_LIGHT_ON:
            return False
        self.light_checked = True
        try:
            if self.camera.light():
                return False
            self.light_on()
        except CameraError as e:
            self.log(f"the camera light could not be switched on, the watch goes on without it: {e}")
            return False
        self.log("the camera light was off: switched on")
        time.sleep(LIGHT_SETTLE_S)
        return True

    def waiting(self, grey: np.ndarray, at: datetime) -> None:
        wet = {z: wet_in_one_picture(grey, m) for z, m in self.masks.items()}
        dry = all(w.sum() / m.sum() < DRY_MAX and np.median(grey[m]) > MIN_TOWEL_BRIGHTNESS
                  for w, m in zip(wet.values(), self.masks.values()))
        self.streak = self.streak + 1 if dry else 0
        self.log("waiting for dry towels: " + ", ".join(f"{z[0]} {w.sum() / self.masks[z].sum():.0%}" for z, w in wet.items()))
        if self.streak >= CONFIRM or self.test:
            if self.ensure_light():
                self.streak = 0  # the dry picture must be taken in the light that stays on
                return
            np.save(self.run / "dry.npy", grey)
            self.state.update(phase="armed", armed_at=iso(at), sampled_at=iso(at))
            self.sampled = self.handled = at
            self.save_frame({z: np.zeros_like(m) for z, m in self.masks.items()}, "all dry: watch armed", at)
            self.notify("Leak watch armed", "All towels read dry. The counter has started.", "armed", loud=False)

    def armed(self, grey: np.ndarray, trigger: float, at: datetime, live: bool = True) -> bool:
        """One picture taken at `at`, live or from the recording, against the dry picture. True when a rehearsal is done."""
        wet = wet_against_dry(grey, np.load(self.run / "dry.npy"), self.masks)
        shares = {z: section_shares(w, ZONES[z]) for z, w in wet.items()}
        wettest = {z: max(map(max, rows)) for z, rows in shares.items()}
        share = {z: float(w.sum() / self.masks[z].sum()) for z, w in wet.items()}
        after = str(timedelta(seconds=int(seconds_between(datetime.fromisoformat(self.state["armed_at"]), at))))
        unseen_from, previous = self.unseen_before(at), self.state.get("shares", {})
        for zone in wet:
            found = wettest_new_section(shares[zone], previous[zone]) if zone in previous else None
            if found and zone not in self.state["first_wet"]:
                self.water_arrived(zone, found, at, after, unseen_from, live)
        self.save_frame(wet, f"{at:%Y-%m-%d %H:%M:%S}  +{after} since dry", at)
        self.log(("armed: " if live else f"recording {iso(at)}: ") + ", ".join(f"{z[0]} {s:.0%}" for z, s in share.items()))
        self.state.update(sampled_at=iso(at), shares=shares)
        self.sampled = self.handled = at
        for zone in wet:
            self.wet_runs[zone] = self.wet_runs[zone] + 1 if share[zone] >= trigger else 0
            self.dry_runs[zone] = self.dry_runs[zone] + 1 if live and wettest[zone] < SECTION_DAMP else 0
        past = [z for z in wet if self.wet_runs[z] >= CONFIRM]
        if not live:
            self.seen_in_recording(past, share, at)
            return False
        if "gap" in self.state and "to" not in self.state["gap"]:
            self.close_gap(share, wettest, at)
        for zone in wet:
            if self.dry_runs[zone] >= CONFIRM:
                self.dry_again(zone)
        return self.leak(past, share, at)

    def unseen_before(self, at: datetime) -> str | None:
        """Note a stretch nobody saw before this picture. Its start, when this picture or the one before is the first
        after such a stretch: water confirmed by these two may have come at any time in it."""
        unseen = self.state.get("gap", {}).get("unseen", [])
        if self.sampled and seconds_between(self.sampled, at) > GAP_S:
            unseen.append([iso(self.sampled), iso(at)])
        return unseen[-1][0] if unseen and unseen[-1][1] in (iso(at), self.state.get("sampled_at")) else None

    def water_arrived(self, zone: str, section: tuple[int, int], at: datetime, after: str, unseen_from: str | None,
                      live: bool) -> None:
        edge = edge_of(*section)
        entry = {"section": list(section), "at": iso(at), "edge": edge, "after": after}
        if unseen_from:
            entry["unseen_from"] = unseen_from
            text = (f"Wet at its {edge} when seen again at {minute(at)}. Not seen since {minute(unseen_from)}, "
                    "so the water came in that time and maybe at another place.")
        elif live:
            text = f"First wet at its {edge}, {after} after dry."
        else:
            text = f"First wet at its {edge} at {minute(at)}, {after} after dry."
        title = f"Water reached towel {zone}"
        if not live:
            title = f"Seen in the recording: water reached towel {zone}"
            text += (" Found in the camera's recording, to be confirmed by live pictures."
                     " A change of light can look like water.")
        self.state["first_wet"][zone] = entry
        self.notify(title, text, f"first-{zone}-{iso(at)}")

    def seen_in_recording(self, past: list[str], share: dict[str, float], at: datetime) -> None:
        gap = self.state["gap"]
        if past and "seen_at" not in gap:
            zone = max(past, key=share.get)
            if self.notify(f"Seen in the recording: towel {zone} was {share[zone]:.0%} wet at {minute(at)}",
                           "Found in the camera's recording, to be confirmed by live pictures. "
                           "A change of light can look like water.", f"seen-{gap['from']}", keep=False):
                gap["seen_at"] = iso(at)

    def dry_again(self, zone: str) -> None:
        """Forget the water on this towel, so the next water on it is new. Needs every section under SECTION_DAMP:
        with the limit that made it wet, a share hovering there would alert again and again."""
        first = self.state["first_wet"].pop(zone, None)
        alerted = self.state.get("leak_alerts", {}).pop(zone, None)
        if first or alerted:
            self.log(f"towel {zone} is dry again; first wet was {first}, last leak alert {alerted}")

    def leak(self, past: list[str], share: dict[str, float], at: datetime) -> bool:
        """Alert for the towels past the trigger, unless each was named in the last REPEAT_S. True ends a rehearsal."""
        alerts = self.state.get("leak_alerts", {})
        due = ([z for z in past if z not in alerts]
               or [z for z in past if not 0 <= seconds_between(datetime.fromisoformat(alerts[z]), at) < REPEAT_S])
        if not due:
            return False
        named = max(due, key=share.get)
        video = self.unsent_video or self.timelapse(past, at)
        proof = f"Video: {video}" if video else f"The video could not be built; the frames are in {self.frames}"
        order = sorted(self.state["first_wet"].items(), key=lambda kv: kv[1]["at"])
        story = "; ".join(f"{z} at its {v['edge']} after {v['after']}{self.origin(v)}" for z, v in order) or "no single section led"
        others = ", ".join(f"{z} {share[z]:.0%} wet" for z in past if z != named)
        sent = self.notify(f"{'Still wet' if named in alerts else 'Leak found'}: towel {named} is {share[named]:.0%} wet",
                           (f"Also: {others}. " if others else "") + f"Order of arrival: {story}. {proof}. "
                           "A change of light can look like water: check the video. "
                           "The watch goes on; python watch.py --reset starts a new one.", f"leak-{iso(at)}", keep=False)
        self.unsent_video = None if sent else video
        if not sent:  # not marked as sent, so the next sample tries again
            return False
        self.state.update(leak_alerts=alerts | dict.fromkeys(past, iso(at)), video=str(video or ""), fired_at=iso(at))
        if self.test:
            self.state["phase"] = "done"
        return self.test

    def origin(self, first: dict) -> str:
        # shortcut: only the latest gap is kept, so an entry from an earlier one loses "(from the recording)";
        # add a field to first_wet when that matters
        gap = self.state.get("gap", {})
        recorded = bool(gap) and gap["from"] < first["at"] < gap["to"]
        unseen = f" (not seen since {minute(first['unseen_from'])})" if "unseen_from" in first else ""
        return (" (from the recording)" if recorded else "") + unseen

    def close_gap(self, share: dict[str, float], wettest: dict[str, float], at: datetime) -> None:
        """The first live picture after a gap: say once what was seen in it and what was not."""
        gap = self.state["gap"]
        gap["to"] = iso(at)
        unseen = gap["unseen"]
        new = {z: v for z, v in self.state["first_wet"].items() if v["at"] > gap["from"]}
        text = f"Away from {minute(gap['from'])} to {minute(at)}. "
        if unseen:
            stretches = ", ".join(f"{minute(a)} to {minute(b)}" for a, b in unseen[:3])
            more = f" and {len(unseen) - 3} more" if len(unseen) > 3 else ""
            reason = " Reason: clock change." if self.clock_changed else ""
            text += (f"Not seen: {stretches}{more}.{reason} Of {gap['asked']} recorded pictures, {gap['dark']} were too dark, "
                     f"{gap['missing']} were missing and {gap['failed']} failed. "
                     "Water that came and dried in that time was not noticed. ")
        else:
            text += "The recording was checked every 5 minutes. "
        for zone, first in new.items():
            how = "wet when seen again" if "unseen_from" in first else "first wet"
            text += f"Towel {zone}: {how} at its {first['edge']} at {minute(first['at'])}. "
            if wettest[zone] <= SECTION_WET:
                text += f"Towel {zone} has no wet section now: dry again. "
        if not new and not unseen:
            text += f"A towel was wet at {minute(gap['seen_at'])}. " if "seen_at" in gap else "No towel got wet. "
        text += "Now: " + ", ".join(f"{z} {s:.0%} wet" for z, s in share.items()) + "."
        title = "Leak watch could not check part of the time it was away" if unseen else "Leak watch caught up"
        self.notify(title, text, f"gap-{gap['from']}", loud=bool(unseen or new))

    def replay(self, trigger: float) -> None:
        """Judge the camera's recording of the time since self.handled. Always ends: at 6 minutes ago, after
        REPLAY_LIMIT_S of fetching, after FETCH_FAILS failures in a row, or at a clock change."""
        if "to" in self.state.get("gap", {"to": None}):  # no open gap to go on with
            self.state["gap"] = {"from": iso(self.sampled), "asked": 0, "dark": 0, "missing": 0, "failed": 0, "unseen": []}
            self.clock_changed = False
        self.log(f"not watched since {iso(self.handled)}: looking at the camera's recording")
        self.wet_runs.clear()
        self.dry_runs.clear()
        self.spent, self.fetch_fails = 0.0, 0
        cursor = self.handled
        while self.may_fetch():
            now = clock()  # moves on during the replay, also when the PC sleeps again
            if utc_offset(cursor) != utc_offset(now):  # an hour that exists twice, or not at all, cannot be told apart
                self.clock_changed = True
                break
            at, oldest = shifted(cursor, STEP_S), shifted(now, -REPLAY_WINDOW_S)
            if seconds_between(at, oldest) > 0:
                at = cursor = oldest
            if seconds_between(at, now) < REPLAY_END_S:
                break
            picture = self.fetch(at)
            if picture is not None and self.shows_new_water(picture):
                for back in range(STEP_S - CLOSE_LOOK_S, 0, -CLOSE_LOOK_S):
                    between = shifted(at, -back)
                    if seconds_between(cursor, between) > 0 and self.may_fetch():
                        self.judge_stored(self.fetch(between), between, trigger)
            self.judge_stored(picture, at, trigger)
            cursor = at
        self.handled = clock()
        self.state["gap"]["handled_to"] = iso(self.handled)
        self.wet_runs.clear()
        write_json(self.state_file, self.state)

    def may_fetch(self) -> bool:
        return self.spent < REPLAY_LIMIT_S and self.fetch_fails < FETCH_FAILS

    def fetch(self, at: datetime) -> np.ndarray | None:
        """One picture from the recording, or None when it cannot be judged; the gap counts why."""
        gap, began, problem = self.state["gap"], clock(), ""
        gap["asked"] += 1
        try:
            picture = self.camera.stored_picture(at)
            if picture is None:
                problem = "missing"
            elif to_grey(picture).shape != np.load(self.run / "dry.npy", mmap_mode="r").shape:
                raise CameraError("the recorded picture has another size than the dry one")
            elif to_grey(picture).mean() < DARK_BRIGHTNESS:
                problem = "dark"
        except CameraError as e:  # camera or network away
            problem = "failed"
            self.log(f"recording {iso(at)} failed: {e}")
            time.sleep(FETCH_RETRY_S)
        self.fetch_fails = self.fetch_fails + 1 if problem == "failed" else 0
        self.spent += min(max(seconds_between(began, clock()), 0), FETCH_COUNTS_S)
        if problem:
            gap[problem] += 1
            return None
        return picture

    def shows_new_water(self, picture: np.ndarray) -> bool:
        wet = wet_against_dry(to_grey(picture), np.load(self.run / "dry.npy"), self.masks)
        return any(max(map(max, section_shares(w, ZONES[z]))) > SECTION_WET
                   for z, w in wet.items() if z not in self.state["first_wet"])

    def judge_stored(self, picture: np.ndarray | None, at: datetime, trigger: float) -> None:
        if picture is None:
            return
        self.picture = picture
        self.armed(to_grey(picture), trigger, at, live=False)
        write_json(self.state_file, self.state)  # a restart goes on from here

    def timelapse(self, zones: list[str], at: datetime) -> Path | None:
        """The frames around the event as one mp4: from VIDEO_LEAD_S before the first water on these towels, at most
        VIDEO_WINDOW_S back, thinned to VIDEO_MAX_FRAMES. None when it could not be built."""
        out = self.run / f"leak-timelapse-{at:%Y-%m-%d-%H%M}.mp4"
        arrivals = [datetime.fromisoformat(v["at"]).timestamp() for z, v in self.state["first_wet"].items() if z in zones]
        start = max(at.timestamp() - VIDEO_WINDOW_S, min(arrivals, default=0) - VIDEO_LEAD_S)
        last = first = self.state["frames"]
        while self.frame(first - 1).exists() and self.frame(first - 1).stat().st_mtime >= start:
            first -= 1
        keep = -(-(last - first + 1) // VIDEO_MAX_FRAMES)
        try:
            r = subprocess.run(
                [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-framerate", str(VIDEO_FPS), "-start_number", str(first),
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

    def resend(self) -> None:
        unsent, self.unsent = self.unsent, []
        for title, insight, key, loud in unsent:
            self.notify(title, insight, key, loud)

    def loop(self, interval: float, trigger: float) -> int:
        fails, lit = 0, False  # lit: the light was switched on for the sample being retried
        deadline = datetime.fromisoformat(self.state["started_at"]) + timedelta(days=MAX_RUN_DAYS)
        while self.state["phase"] != "done":
            self.resend()
            if datetime.now() > deadline:
                result = (f"Last leak alert: {minute(self.state['fired_at'])}." if "fired_at" in self.state else
                          f"No towel passed {trigger:.0%} wet in {MAX_RUN_DAYS} days.")
                self.notify("Leak watch expired", result, "expired")
                return 1
            try:
                self.picture = self.camera.picture()
                grey = to_grey(self.picture)
                if grey.mean() < DARK_BRIGHTNESS:  # the camera has no infrared: without its light it sees nothing
                    if lit:
                        lit = False  # the next round sends the command again
                        raise CameraError("picture still dark with the camera light switched on")
                    self.log(f"picture too dark ({grey.mean():.0f}): switching the camera light on")
                    self.light_on()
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
            now = clock()
            if self.state["phase"] == "waiting":
                self.waiting(grey, now)
            elif self.ensure_light():
                self.log("the dry picture may be from another light; --reset with dry towels takes a new one")
                continue
            elif self.handled and seconds_between(self.handled, now) > GAP_S:
                self.replay(trigger)
                continue  # with a fresh live picture: this one is as old as the replay was long
            elif self.armed(grey, trigger, now):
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
