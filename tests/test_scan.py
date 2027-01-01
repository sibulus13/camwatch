"""leak-check-once-v1/AC-1 and AC-2: the search for the first water, on made-up timelines. No camera, clock or files."""
from __future__ import annotations

import random
from collections.abc import Callable
from datetime import datetime, timedelta

import pytest

from scan import Found, OutOfBudget, Reading, find_arrivals, scan, unseen

START = datetime(2027, 1, 1, 17, 0)
DAY = 24 * 60
SCAN_LOOKS, ARRIVAL_LOOKS = 48, 13  # the stated cost of a day, and of each arrival in it
DRY = 0.05
ENTRY, LATER = (3, 0), (1, 1)  # the water enters at one section; 13 minutes later another one is wetter
Towel = Callable[[int], list[list[float]]]  # minute -> wet share of each section


def at(minute: float) -> datetime:
    return START + timedelta(minutes=minute)


def minute(time: datetime) -> float:
    return (time - START).total_seconds() / 60


def sections(entry: float = DRY, later: float = DRY, rest: float = DRY) -> list[list[float]]:
    rows = [[rest] * 4 for _ in range(4)]
    rows[ENTRY[0]][ENTRY[1]], rows[LATER[0]][LATER[1]] = entry, later
    return rows


def water(*spells: tuple[int, int]) -> Towel:
    """Water from the first to before the second minute of each spell, spreading from ENTRY to LATER."""
    def towel(now: int) -> list[list[float]]:
        for begin, end in spells:
            if begin <= now < end:
                return sections(0.6, min(0.9, DRY + 0.05 * (now - begin)))
        return sections()
    return towel


class Recording:
    """The stored pictures. Like the real `look` it keeps every reading, so only a new minute counts as a picture."""

    def __init__(self, towels: dict[str, Towel], missing: set[int] = frozenset(), budget: int = 10_000) -> None:
        self.towels, self.missing, self.budget, self.asked = towels, missing, budget, set()

    def reading(self, now: int) -> Reading:
        shares = {zone: towel(now) for zone, towel in self.towels.items()}
        return Reading(at(now), shares, {z: sum(map(sum, rows)) / 16 for z, rows in shares.items()})

    def look(self, time: datetime) -> Reading | None:
        now = int(minute(time))
        if now not in self.asked and len(self.asked) >= self.budget:
            raise OutOfBudget
        self.asked.add(now)
        return None if now in self.missing else self.reading(now)


def check(recording: Recording, wet: frozenset[str] = frozenset(), length: int = DAY) -> tuple[Found, list[Reading]]:
    """One run over `length` minutes that ends with a stored picture."""
    readings, done_to = scan(START, at(length), recording.look)
    readings = [recording.reading(0), *readings]
    return find_arrivals(readings, wet, recording.look, at(length + 1), done_to), readings


def is_wet(rows: list[list[float]]) -> bool:
    return max(map(max, rows)) > 0.50 or sum(map(sum, rows)) / 16 >= 0.35


def full_scan(towels: dict[str, Towel], length: int = DAY) -> list[tuple]:
    """The reference: every minute judged, a wet one only when the next is wet too."""
    found = []
    for zone, towel in towels.items():
        state = False
        for now in range(1, length + 1):
            rows, after = towel(now), towel(now + 1)
            if not state and is_wet(rows) and is_wet(after):
                both = [(rows[r][c], (r, c)) for r in range(4) for c in range(4) if min(rows[r][c], after[r][c]) > 0.50]
                found.append((zone, at(now), max(both)[1] if both else None))
                state = True
            elif state and max(map(max, rows)) < 0.15:
                state = False
    return sorted(found, key=lambda arrival: arrival[1])


def summary(found: Found) -> list[tuple]:
    return [(a.zone, a.at, a.section) for a in found.arrivals]


@pytest.mark.parametrize("towels, count", [
    pytest.param({"A": water(), "B": water()}, 0, id="nothing"),
    pytest.param({"A": water((617, 9999)), "B": water()}, 1, id="stays"),
    pytest.param({"A": water((1, 9999))}, 1, id="wet the whole day"),
    pytest.param({"A": water((617, 737)), "B": water()}, 1, id="dries after 2 h"),
    pytest.param({"A": water((617, 9999)), "B": water((200, 9999))}, 2, id="two towels"),
    pytest.param({"A": water((617, 9999)), "B": water((604, 9999))}, 2, id="two towels in one half hour"),
    pytest.param({"A": water((400, 520), (760, 9999))}, 2, id="twice, 6 h apart"),
    pytest.param({"A": lambda now: sections(0.4, 0.4, 0.4) if now >= 617 else sections()}, 1, id="no section leads"),
])
def test_search_finds_what_a_full_scan_finds(towels, count):
    """leak-check-once-v1/AC-1"""
    recording = Recording(towels)
    found, _ = check(recording)
    assert len(found.arrivals) == count
    assert summary(found) == full_scan(towels)
    assert len(recording.asked) <= SCAN_LOOKS + ARRIVAL_LOOKS * count


def test_every_minute_of_an_interval_is_found_within_the_cost():
    """leak-check-once-v1/AC-1"""
    for begin in range(601, 631):
        towels = {"A": water((begin, 9999))}
        recording = Recording(towels)
        found, _ = check(recording)
        assert summary(found) == full_scan(towels)
        assert len(recording.asked) <= SCAN_LOOKS + ARRIVAL_LOOKS


def test_a_towel_that_is_already_wet_costs_no_extra_picture():
    """leak-check-once-v1/AC-1, rule 4: only a towel that is not wet yet is confirmed"""
    recording = Recording({"A": water((-60, 9999))})
    found, _ = check(recording, wet=frozenset({"A"}))
    assert (found.arrivals, found.dried, found.wet) == ([], {}, {"A"})
    assert len(recording.asked) == SCAN_LOOKS


@pytest.mark.parametrize("begin", [31, 45, 59, 63, 66])
def test_the_last_interval_ends_at_the_live_picture(begin):
    """leak-check-once-v1/AC-1: 36 minutes, 6 halvings, and no picture from the file still being recorded"""
    recording, live, newest = Recording({"A": water((begin, 9999))}), 66, 60
    readings, _ = scan(START, at(live - 7), recording.look)
    found = find_arrivals([recording.reading(0), *readings, recording.reading(live)], frozenset(), recording.look,
                          at(newest), at(live))
    assert [minute(a.at) for a in found.arrivals] == [begin if begin <= newest - 1 else live]
    assert max(recording.asked) <= newest
    assert len(recording.asked) <= 1 + ARRIVAL_LOOKS - 1  # one scan look; the live picture is confirmed already


def covered(*minutes: int, then: Towel = water()) -> Towel:
    """Somebody covers the towel in these minutes."""
    return lambda now: sections(0.9, 0.9, 0.9) if now in minutes else then(now)


def damp_start(now: int) -> list[list[float]]:
    return sections(0.3) if now < 300 else water((617, 9999))(now)


@pytest.mark.parametrize("towel, missing, wet, arrivals, dried", [
    pytest.param(covered(600), (), "", [], {}, id="a: a person in one look"),
    pytest.param(covered(600, then=water((605, 9999))), (), "", [(604, 605)], {}, id="b: water 5 minutes after a person"),
    pytest.param(covered(615, then=water((622, 9999))), (), "", [(621, 622)], {}, id="c: a person in the search"),
    pytest.param(water((617, 9999)), [631], "", [(616, 617)], {}, id="e: no confirming picture"),
    pytest.param(covered(600), [601], "", [(599, 600)], {}, id="e: a wet look that cannot be confirmed counts"),
    pytest.param(water((617, 9999)), [615], "", [(616, 617)], {}, id="f: the middle is missing"),
    pytest.param(water((612, 9999)), range(615, 620), "", [(611, 612)], {}, id="f: a whole recording is missing"),
    pytest.param(water((617, 9999)), range(615, 620), "", [(614, 620)], {}, id="f: with the water in it"),
    pytest.param(water((617, 9999)), range(601, 630), "", [(600, 630)], {}, id="g: the whole interval is missing"),
    pytest.param(damp_start, (), "A", [(616, 617)], {"A": 300}, id="i: damp, dry, wet"),
])
def test_unreadable_and_unconfirmed_looks_are_bridged_or_named(towel, missing, wet, arrivals, dried):
    """leak-check-once-v1/AC-2 (a) to (c), (e) to (g), (i). An arrival is (last dry, first wet)."""
    found, readings = check(Recording({"A": towel}, set(missing)), frozenset(wet))
    assert [(minute(a.last_dry), minute(a.at)) for a in found.arrivals] == arrivals
    assert {zone: minute(time) for zone, time in found.dried.items()} == dried
    assert not any(a.unseen_from for a in found.arrivals) and unseen(readings, START, at(DAY)) == []


def test_a_section_that_hovers_at_the_limit_is_reported():
    """leak-check-once-v1/AC-2 (d)"""
    for seed in range(500):
        values = random.Random(seed)
        shares = [values.uniform(0.45, 0.55) for _ in range(DAY + 2)]
        found, _ = check(Recording({"A": lambda now: sections(shares[now])}))
        assert len(found.arrivals) == 1, seed
        first = int(minute(found.arrivals[0].at))
        assert min(shares[first], shares[first + 1]) > 0.50, seed


def test_a_hole_costs_one_picture_a_look_and_is_named():
    """leak-check-once-v1/AC-2 (h)"""
    recording = Recording({"A": water((640, 9999))}, set(range(595, 716)))
    found, readings = check(recording)
    assert unseen(readings, START, found.done_to) == [(at(570), at(720))]
    assert [(a.last_dry, a.at, a.unseen_from) for a in found.arrivals] == [(at(570), at(720), at(570))]
    assert len(recording.asked) == SCAN_LOOKS + 2 + 1  # both neighbours once, and the confirming picture


def test_a_towel_that_dried_says_when():
    """leak-check-once-v1/AC-1: the first picture that shows it dry"""
    found, _ = check(Recording({"A": water((617, 737))}))
    assert [a.dry_by for a in found.arrivals] == [at(750)] and not found.wet


def test_a_cap_in_the_scan_keeps_the_live_picture_out_of_the_search():
    """leak-check-once-v1/AC-2, rule 6: time that was not looked at is never halved"""
    recording = Recording({"A": water((900, 9999))}, budget=10)
    readings, done_to = scan(START, at(DAY), recording.look)
    assert done_to == at(300)
    found = find_arrivals([recording.reading(0), *readings, recording.reading(DAY)], frozenset(), recording.look,
                          at(DAY), done_to)
    assert found == Found([], {}, frozenset(), at(300))


def test_a_cap_in_a_hole_leaves_no_time_unnamed():
    """leak-check-once-v1/AC-2, rule 6: one unreadable look is left to the next run, a longer hole is passed and named"""
    def capped(budget: int) -> tuple[datetime, list]:
        recording = Recording({"A": water()}, set(range(55, DAY)), budget)
        readings, done_to = scan(START, at(DAY), recording.look)
        return done_to, unseen([recording.reading(0), *readings], START, done_to)
    assert capped(4) == (at(30), [])
    assert capped(6) == (at(120), [(at(30), at(120))])


def test_a_hole_over_two_runs_is_named_in_each_for_its_own_part():
    """leak-check-once-v1/AC-2, contract of `unseen`"""
    recording = Recording({"A": water()})
    readings = [recording.reading(-90), recording.reading(60), recording.reading(90)]
    assert unseen(readings, START, at(200)) == [(START, at(60)), (at(90), at(200))]


def test_a_search_without_budget_stops_before_that_interval_but_never_stands_still():
    """leak-check-once-v1/AC-2, rule 6"""
    towels = {"A": water((617, 9999)), "B": water((200, 300))}
    recording = Recording(towels, budget=SCAN_LOOKS + ARRIVAL_LOOKS)
    found, readings = check(recording)
    assert [(a.zone, minute(a.at)) for a in found.arrivals] == [("B", 200)]
    assert (found.done_to, found.wet) == (at(600), frozenset())

    rest = [r for r in readings if r.at >= found.done_to]
    spent = Recording(towels, budget=0)
    found = find_arrivals(rest, found.wet, spent.look, at(DAY + 1), at(DAY))
    assert [(a.zone, minute(a.last_dry), minute(a.at)) for a in found.arrivals] == [("A", 600, 630)]
    assert found.done_to == at(DAY)


def test_a_run_soon_after_another_asks_for_no_picture():
    """leak-check-once-v1/AC-1, rule 2"""
    recording = Recording({"A": water()})
    assert scan(START, at(-5), recording.look) == ([], START)
    assert scan(START, at(20), recording.look) == ([], at(20))
    assert not recording.asked
