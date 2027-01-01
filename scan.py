"""The search for the first water on each towel: coarse looks, then halving inside one interval.

Pure functions, used by watch.py: no camera, clock, network or files. The caller passes `look`, which gives the judged
picture of a minute. Contract and rules: docs/work/leak-check-once-v1/README.md.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from itertools import pairwise
from math import ceil

from towels import SECTION_DAMP, SECTION_WET

TRIGGER = 0.35  # a towel this wet as a whole is wet, also when no single section is
COARSE_STEP_S = 30 * 60  # must be shorter than a towel's drying time, which is not measured
SEARCH_TO_S = 60  # a stored time is good to about a minute
CONFIRM_S = 60  # a wet look counts only when this much later is wet too, so a person walking past is not a leak
NEIGHBOUR_S = 5 * 60  # the next recording, tried when a picture is not readable
UNSEEN_S = 45 * 60  # more than this between two readings is a stretch nobody saw


@dataclass(frozen=True)
class Reading:
    """One judged picture."""
    at: datetime
    shares: dict[str, list[list[float]]]  # towel -> wet share of its 16 sections
    total: dict[str, float]  # towel -> wet share of the whole towel


@dataclass(frozen=True)
class Arrival:
    """One time water came to one towel."""
    zone: str
    at: datetime  # first picture that shows it wet
    last_dry: datetime  # last picture before it that does not
    section: tuple[int, int] | None  # None: no single section led
    dry_by: datetime | None  # first picture that shows it dry again
    unseen_from: datetime | None  # set when a stretch nobody saw lies directly before `at`


@dataclass(frozen=True)
class Found:
    arrivals: list[Arrival]
    dried: dict[str, datetime]  # towel that was wet before -> first picture that shows it dry
    wet: frozenset[str]  # towels wet at `done_to`; goes in again as `wet` next time
    done_to: datetime


class OutOfBudget(Exception):
    """Raised by `look`: no more pictures in this run."""


Look = Callable[[datetime], Reading | None]  # the reading of exactly that minute; None: no readable picture of it


def scan(start: datetime, end: datetime, look: Look) -> tuple[list[Reading], datetime]:
    """One look per COARSE_STEP_S after `start`, and the time up to which it has looked. That is `end`, unless the
    budget ran out. An unreadable look then counts as done only once it belongs to an unseen stretch: a single one is
    left to the next run, because `unseen` would not name it."""
    step, neighbour = timedelta(seconds=COARSE_STEP_S), timedelta(seconds=NEIGHBOUR_S)
    readings: list[Reading] = []
    done = seen = at = start
    in_hole = False
    try:
        while (at := at + step) <= end:
            tries = [at] if in_hole else [at, at + neighbour, at - neighbour]
            reading = _first_readable([t for t in tries if t <= end], look)
            in_hole = reading is None
            if reading:
                readings.append(reading)
                seen = reading.at
                done = max(at, seen)
            elif _seconds(seen, at) > UNSEEN_S:
                done = at
    except OutOfBudget:
        return readings, done
    return readings, max(start, end)


def find_arrivals(readings: list[Reading], wet: frozenset[str], look: Look, newest: datetime, done_to: datetime) -> Found:
    """Every time water came or dried between the first reading and `done_to`; a later reading is ignored, because the
    time before it was not looked at. Out of budget, it stops before the interval it could not search. Only in the
    very first interval it takes the coarse answer instead, so that each run moves forward."""
    arrivals: list[Arrival] = []
    dried: dict[str, datetime] = {}
    latest: dict[str, int] = {}  # towel that is wet since an arrival -> index of that arrival
    now_wet = set(wet)
    intervals = pairwise([r for r in readings if r.at <= done_to])
    for number, (before, after) in enumerate(intervals):
        dry_zones = [z for z in after.shares if z not in now_wet]
        try:
            new = [_search(z, before.at, after, look, newest) for z in dry_zones]
        except OutOfBudget:
            if number:
                done_to = before.at
                break
            new = [_search(z, before.at, after, lambda _: None, newest) for z in dry_zones]
        for zone in [z for z in after.shares if z in now_wet and _wettest(after, z) < SECTION_DAMP]:
            now_wet.remove(zone)
            if zone in latest:
                index = latest.pop(zone)
                arrivals[index] = replace(arrivals[index], dry_by=after.at)
            else:
                dried[zone] = after.at
        for arrival in sorted((a for a in new if a), key=lambda a: a.at):
            latest[arrival.zone] = len(arrivals)
            now_wet.add(arrival.zone)
            arrivals.append(arrival)
    return Found(arrivals, dried, frozenset(now_wet), done_to)


def unseen(readings: list[Reading], start: datetime, done_to: datetime) -> list[tuple[datetime, datetime]]:
    """Each stretch over UNSEEN_S without a reading, cut to `start` and `done_to`."""
    times = [r.at for r in readings if r.at < done_to] or [start]
    return [(max(a, start), b) for a, b in pairwise([*times, done_to]) if _seconds(a, b) > UNSEEN_S and b > start]


def _seconds(start: datetime, end: datetime) -> float:
    return (end - start).total_seconds()


def _first_readable(times: list[datetime], look: Look) -> Reading | None:
    return next((reading for t in times if (reading := look(t))), None)


def _wettest(reading: Reading, zone: str) -> float:
    return max(map(max, reading.shares[zone]))


def _is_wet(reading: Reading, zone: str) -> bool:
    return _wettest(reading, zone) > SECTION_WET or reading.total[zone] >= TRIGGER


def _confirmed(zone: str, reading: Reading, look: Look, newest: datetime) -> Reading | None:
    """The picture that confirms this wet one; the same one when no later picture can be read, because silence is the
    worse error. None: not wet, or not confirmed."""
    if not _is_wet(reading, zone):
        return None
    later = reading.at + timedelta(seconds=CONFIRM_S)
    second = (look(later) if later <= newest else None) or reading
    return second if _is_wet(second, zone) else None


def _search(zone: str, dry_at: datetime, wet: Reading, look: Look, newest: datetime) -> Arrival | None:
    """The first water on a towel that was not wet at `dry_at`. None when `wet` does not show any. An unseen stretch is
    not halved: water may have come and dried in it."""
    proof = _confirmed(zone, wet, look, newest)
    if not proof:
        return None
    unseen_from = dry_at if _seconds(dry_at, wet.at) > UNSEEN_S else None
    while not unseen_from and _seconds(dry_at, wet.at) > SEARCH_TO_S:
        middle = _middle(dry_at, wet.at, look, newest)
        if not middle:
            break
        if again := _confirmed(zone, middle, look, newest):
            wet, proof = middle, again
        else:
            dry_at = middle.at
    return Arrival(zone, wet.at, dry_at, _wettest_section(wet.shares[zone], proof.shares[zone]), None, unseen_from)


def _middle(low: datetime, high: datetime, look: Look, newest: datetime) -> Reading | None:
    """A reading strictly between the two: in the middle, else NEIGHBOUR_S later, else earlier. None later than can
    still be confirmed."""
    minute, neighbour = timedelta(seconds=SEARCH_TO_S), timedelta(seconds=NEIGHBOUR_S)
    last = newest - timedelta(seconds=CONFIRM_S)
    middle = low + ceil(_seconds(low, high) / SEARCH_TO_S) // 2 * minute
    tries = [middle, min(middle + neighbour, high - minute, last), max(middle - neighbour, low + minute)]
    return _first_readable([t for t in tries if low < t < high and t <= last], look)


def _wettest_section(first: list[list[float]], second: list[list[float]]) -> tuple[int, int] | None:
    """The wettest section of the first picture that is wet in both."""
    both = [(share, r, c) for r, row in enumerate(first) for c, share in enumerate(row)
            if min(share, second[r][c]) > SECTION_WET]
    return max(both)[1:] if both else None
