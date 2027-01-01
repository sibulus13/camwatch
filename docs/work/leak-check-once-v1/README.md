---
id: leak-check-once-v1
type: feature
standard: 3
tier: T2
risk: [contract, removal, concurrency]
status: building
baseline: {hash: "sha256:36d27aba7aadf9811965e87b5b1497b2f9a87ec4826cbd2a8bb79f0f3465fc6b", date: "2027-01-01"}
touches: [watch, camera, contracts, docs]
layers: {architecture: none, component: none, functional: none, data: none}
created: "2027-01-01"
owner: maintainer
---
# leak-check-once v1: one run checks everything since the last one, then ends

```mermaid
flowchart LR
    T["wake, sign-in,<br/>17:00, by hand"] -->|starts| W["watch.py<br/>one run"]
    cam["camera.py"] -->|"stored and<br/>live pictures"| W
    W <-->|"checked<br/>up to"| S["state.json"]
    W -->|"what, where,<br/>when"| A["phone alert"]
    W -->|"steps,<br/>result"| R["run file, for any<br/>runner or page"]
```

**How late a leak can be reported.** The check runs after a wake, at sign-in and daily at 17:00, not all the time. On a computer that never sleeps, water at 18:00 is reported at 17:00 the next day: **up to about a day late**. On a computer that sleeps or is switched off it is reported when someone wakes it and signs in. More daily times make it shorter: `-At 05:00,11:00,17:00,23:00` gives 6 hours.

## Purpose

The leak watch is an endless loop, but a leak on paper towels is not time critical and the camera records all the time.
One run now judges the recording since the last check, alerts, saves its state and ends. Nothing has to stay alive.
Each run also writes a small public file with its steps and its result, so any runner can host it and any page can draw it.

**For the maintainer to answer** (the build does not wait): the two [owner questions](#owner-questions).

## Goals and non-goals

- Goal: every minute since the last check is judged, reported as not seen, or left for the next run by name. None is dropped silently, and no stretch is ever checked for ever: each run that reaches the camera moves forward.
- Goal: the first water on a towel is found to the minute, with about 60 pictures for a day instead of 288.
- Goal: a run that fails, dies or hangs is visible.
- Goal: one way to run. The loop is removed.
- Non-goal: finding a leak within minutes; waking the computer by default; a general job framework; changes to `robot-meet/` or `rules.py`.

## One run

```mermaid
flowchart LR
    L{"lock free?"} -->|no| X["end: already<br/>running"]
    L -->|yes| A["1 recordings:<br/>how far back"] --> B["2 scan:<br/>every 30 min"] --> C["3 live:<br/>picture now"]
```

```mermaid
flowchart LR
    C["3 live"] -->|"dry to wet<br/>somewhere"| D["4 search:<br/>halve to 1 min"] --> E["5 alerts"] --> F["6 save"]
    C -->|no change| E
    C -->|"no live<br/>picture"| E
```

| What happened | Phone | Result |
|---|---|---|
| Dry all the time | nothing; a quiet line in the local file | `ok` |
| Water came and is still there | first water with edge and time; "Leak found" with the video | `ok` |
| Water came and dried | first water, and when it was dry again | `ok` |
| Part of the time not recorded or dark, also days of it | loud: from when to when it was not checked, and the state now | `deviated` |
| More to check than one run may fetch | quiet line; the rest stays for the next run; the state now is known | `deviated` |
| Camera away | nothing the first time; loud from the second failed run in a row | `failed` |

## What already exists

Searched the repository for a one-shot check, a run record and a second scheduler: none exists. Extending `watch.py`; nothing is copied.

| Role | Where | Use |
|---|---|---|
| One stored picture by time | `camera.py:208` | unchanged |
| Judging a picture | `watch.py:122`, `towels.py` | unchanged, for stored and live pictures |
| Lock, atomic write | `watch.py:135`, `watch.py:129` | the lock is unchanged; the atomic write moves to `runfile.py` with a bounded retry, and both files use it |
| Fetch counting, dark, missing, failed | `watch.py:412` | becomes the cached `look` of this page |
| Alert texts, 6-hour repeat, dry again, video | `watch.py:278`, `:307`, `:315`, `:447` | kept, with the changes named below |
| Endless loop, 15-minute gap, replay, 14 days | `watch.py:477`, `:375`, `:57` | removed |
| Hidden start | `scripts/run-hidden.vbs` | unchanged |
| A register script that proves itself | `robot-meet/register-wake-task.ps1` | pattern |

This page replaces these parts of [watch-replay-v1](../watch-replay-v1/README.md): rules 1 to 5, 9, 10 and 12, the 14 days in rule 6, and the gap alerts. Its `stored_picture`, its light rule and its decision that light never holds back an alert stay. Off the shelf: no recorder found in the earlier survey checks old footage by itself after a pause ([P4](../watch-replay-v1/evidence/probe.md)).

## Contracts

Frozen first. Times in `state.json` stay local without a zone; times in `run.v1` are UTC with `Z` and whole seconds.

### Command

| Command | Does | Exit code |
|---|---|---|
| `python watch.py` | one run, then ends | 0: `ok`, `deviated`, or another run is at work; 1: `failed`; 2: wrong arguments |
| `python watch.py --scheduled` | the same, recorded as started by the schedule | same |
| `python watch.py --reset` | forgets the state, then one run | same |
| `python watch.py --test` | silent rehearsal in `run-test/`: takes the picture now as the dry one, sets the last check 2 hours back, and does one whole run with a trigger of 0%. Alerts are only logged | same |

"Already running" ends at once, without waiting and without touching a file.

There is no `--once`, because there is no other mode. The old scheduled task also calls `python watch.py`, so it stays valid: it then does one run at sign-in.

### run.v1: the run file

`contracts/run.v1.json`, and one file per run: `run/runs/<run_id>.json`. It is replaced as a whole (temporary file, then `os.replace`) at the start, at each step change, at most every 30 s inside a step, and at the end. While `status` is `running` it is the progress; after that it is the result. Only `runfile.py` writes it. Files older than 60 days are deleted in step `save`.

```json
{"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": "run.v1.json",
 "type": "object", "additionalProperties": false,
 "required": ["schema", "job", "title", "run_id", "started_by", "started_at", "updated_at", "ended_at", "status",
              "summary", "failureClass", "requires", "steps", "deviations", "errors", "artifacts", "effects", "details"],
 "properties": {
  "schema": {"const": "run.v1"},
  "job": {"type": "string", "pattern": "^[a-z0-9]+(-[a-z0-9]+)*$"},
  "title": {"type": "string", "minLength": 2, "maxLength": 40},
  "run_id": {"type": "string", "pattern": "^[0-9]{8}T[0-9]{6}Z$"},
  "started_by": {"enum": ["schedule", "hand"]},
  "started_at": {"$ref": "#/$defs/time"}, "updated_at": {"$ref": "#/$defs/time"}, "ended_at": {"$ref": "#/$defs/time_or_null"},
  "status": {"enum": ["running", "ok", "deviated", "failed"]},
  "summary": {"type": "string", "maxLength": 300},
  "failureClass": {"enum": [null, "camera-unreachable", "config", "alert-not-sent", "interrupted", "precondition-not-met", "not-completed", "internal"]},
  "requires": {"type": "array", "items": {"type": "object", "additionalProperties": false, "required": ["id", "text", "met"],
    "properties": {"id": {"type": "string"}, "text": {"type": "string"}, "met": {"type": ["boolean", "null"]}}}},
  "steps": {"type": "array", "minItems": 1, "items": {"type": "object", "additionalProperties": false,
    "required": ["id", "title", "done_when", "state", "started_at", "ended_at", "note"],
    "properties": {"id": {"type": "string"}, "title": {"type": "string", "minLength": 2, "maxLength": 40},
     "done_when": {"type": "string", "minLength": 10, "maxLength": 200},
     "state": {"enum": ["waiting", "running", "ok", "failed", "not-reached"]},
     "started_at": {"$ref": "#/$defs/time_or_null"}, "ended_at": {"$ref": "#/$defs/time_or_null"},
     "note": {"type": "string", "maxLength": 200}}}},
  "deviations": {"type": "array", "items": {"type": "object", "additionalProperties": false, "required": ["kind", "text", "from", "to"],
    "properties": {"kind": {"enum": ["not-seen", "carried-over"]}, "text": {"type": "string"},
     "from": {"$ref": "#/$defs/time"}, "to": {"$ref": "#/$defs/time"}}}},
  "errors": {"type": "array", "items": {"type": "object", "additionalProperties": false, "required": ["source", "message"],
    "properties": {"source": {"type": "string"}, "message": {"type": "string", "maxLength": 300}}}},
  "artifacts": {"type": "array", "items": {"type": "object", "additionalProperties": false, "required": ["kind", "path"],
    "properties": {"kind": {"enum": ["video", "log"]}, "path": {"type": "string", "pattern": "^[A-Za-z0-9_-][A-Za-z0-9._-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*)*$"}}}},
  "effects": {"type": "array", "items": {"type": "object", "additionalProperties": false, "required": ["kind", "key", "title", "loud", "sent"],
    "properties": {"kind": {"const": "alert"}, "key": {"type": "string"}, "title": {"type": "string"},
     "loud": {"type": "boolean"}, "sent": {"type": "boolean"}}}},
  "details": {"type": "object", "properties": {"wet": {"type": "array", "uniqueItems": true, "items": {"type": "string"}}}}},
 "$defs": {"time": {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$"},
  "time_or_null": {"anyOf": [{"$ref": "#/$defs/time"}, {"type": "null"}]}}}
```

Rules the schema cannot hold, checked by `runfile.py` when it writes:

- `ended_at` is null exactly while `status` is `running`. `failureClass` is set exactly when `status` is `failed`.
- A run without `deviations` is `ok`; with them it is `deviated`, unless it failed.
- All steps are in the file from the start, in order. At most one is `running`. A step with nothing to do ends `ok` and says so in `note`. After the run ended, a step that never started is `not-reached`.
- An artifact is a name below the run folder, such as `video/20270102.mp4`. The pattern refuses a drive letter, a backslash, a network share, `~`, `%NAME%`, a leading slash and `..`. `artifact()` also refuses a file that does not lie in the run folder, because a pattern cannot see that.
- No text holds an address, a password, a path or a camera file name.

**How old a `running` file may be.** A run at work writes its file at least every 5 minutes. A reader treats a file as **interrupted** when `status` is `running` and `updated_at` is more than **30 minutes** old: the run ended at `updated_at`, the step that was `running` failed then, and the later steps were not reached. The reader only concludes this; it never changes the file. If the file is written again later (the computer slept during the run), it is a live run again. The next run closes a dead file for good, as `interrupted`. This rule is the `description` of `updated_at` in the schema file, so every reader finds it there.

**Replacing the file while someone reads it.** On Windows `os.replace` fails with `PermissionError` while another program has the file open (tried on 2027-01-01). So `write_atomic` in `runfile.py`, used for the run file and for `state.json`, tries again every 0.1 s, for 5 s at most, and then raises. A run file that could not be replaced at a step or a picture is not an error: the check goes on and the next write brings it up to date. Only when `finish` cannot write it either does the run end with exit code 1 and a line in the log. A reader opens the file, reads it whole, closes it at once, and has the same short retry.

| For this job | Value |
|---|---|
| `job`, `title` | `leak-check`, `Leak check` |
| `steps` | `recordings` Ask what is recorded; `scan` Look every 30 minutes; `live` Look now; `search` Find the first water; `alerts` Send the alerts; `save` Save the state |
| `requires` | one entry, `camera-reachable`. Nothing about the computer being awake: the run catches up |
| `details` | `phase`; `window` {`from`, `to`, `checked_to`}; `pictures` {`asked`, `dark`, `missing`, `failed`}; `towels`: name to wet share now (0 to 1), or null; `wet`: names of the towels that are wet at the end of the run, empty when dry, absent while unknown. `window.checked_to` shows how far the scan is while the run works, and at the end where the next run starts |

A new optional field keeps the name `run.v1`. Anything else is `run.v2`.

### watch-state.v3

`run/state.json`. Every new field is optional, so a v1 or v2 file is valid.

| Field | Change | Meaning |
|---|---|---|
| `sampled_at` | meaning narrowed | everything up to here was judged or reported. Normally the time of the last live picture; after a cap, the end of the part that is finished, **also when no picture in that part could be read** |
| `shares` | kept | the last reading; it is the first point of the next search |
| `seen_at` | new, time | when that last reading was taken. Earlier than `sampled_at` only after a stretch nobody saw; missing means the same time |
| `first_wet`, `leak_alerts`, `armed_at`, `started_at`, `video`, `fired_at` | kept | as in v2 |
| `seen_with` | new, time | the `sampled_at` that `seen_at` belongs to. When they differ, the earlier version moved `sampled_at`, and `seen_at` is ignored |
| `sent` | new, list of alert keys | sent since `sampled_at` last moved; emptied when it moves |
| `unsent` | new, list of {`title`, `insight`, `key`, `loud`, optional `zones`} | alerts to send first in the next run |
| `failed_runs` | new, integer | raised by one when a run starts, set to 0 when it ends `ok` or `deviated`. A run that dies is therefore counted without any code running |
| `gap` | no longer written | dropped at the first save |
| `frames` | left as it is | only the earlier version reads it |
| `phase` | `done` no longer written | a file in `done` goes on as `armed`: no alarm ends the check |

### camera.v1, one more method

```python
def recorded_since(self) -> datetime | None    # local PC time; None: the camera has no storage or nothing on it
```

It asks `StorageInfo` (message 1020) under one 30-second deadline, takes the partition with the largest `TotalSpace`, and moves its `OldStartTime` from the camera's clock to the PC's, as `stored_picture` does. Any refusal, lost connection or unusable reply is a `CameraError` under the same error rule. It only reads ([probe, P1](evidence/probe.md)).

### scan.py: the search, without camera, clock or files

```python
@dataclass(frozen=True)
class Reading:                              # one judged picture
    at: datetime
    shares: dict[str, list[list[float]]]    # towel -> wet share of its 16 sections
    total: dict[str, float]                 # towel -> wet share of the whole towel

@dataclass(frozen=True)
class Arrival:                              # one time water came to one towel
    zone: str
    at: datetime                            # first picture that shows it wet
    last_dry: datetime                      # last picture before it that does not
    section: tuple[int, int] | None         # None: no single section led
    dry_by: datetime | None                 # first picture that shows it dry again
    unseen_from: datetime | None            # set when a stretch nobody saw lies directly before `at`

@dataclass(frozen=True)
class Found:
    arrivals: list[Arrival]
    dried: dict[str, datetime]              # towel that was wet before -> first picture that shows it dry
    wet: frozenset[str]                     # towels wet at `done_to`; goes in again as `wet` next time
    done_to: datetime

class OutOfBudget(Exception): ...           # raised by `look`: no more pictures in this run

Look = Callable[[datetime], Reading | None] # None: no readable picture of that minute

def scan(start: datetime, end: datetime, look: Look) -> tuple[list[Reading], datetime]
def find_arrivals(readings: list[Reading], wet: frozenset[str], look: Look, newest: datetime, done_to: datetime) -> Found
def unseen(readings: list[Reading], start: datetime, done_to: datetime) -> list[tuple[datetime, datetime]]
```

- `scan` starts at `sampled_at` and returns the time up to which it has **looked**, whether or not a picture was readable. It is earlier than `end` only after `OutOfBudget`. It judges no towel as wet or dry, so it does not need `wet`.
- `readings` for the other two begins with the last known reading, at its own time `seen_at`, and ends with the live one when there is one.
- `wet` is the towels that were already wet at that first reading: the keys of `first_wet` in the state. Such a towel is no arrival until it was dry in between. So a damp start never alerts again.
- `done_to` goes in from `scan`, or is the time of the live picture. `Found.done_to` is earlier only after `OutOfBudget`.
- `unseen` gives each stretch over `UNSEEN_S` without a reading, cut to `start` and `done_to`. So a hole that reaches over two runs is named in both, each time only the new part.

`newest` is the newest minute the recording can be asked for. `watch.py` passes a `look` that keeps every reading of the run, so a second question about the same minute costs nothing, for whichever towel it is asked.

### runfile.py: the run record

```python
class RunFile:
    def __init__(self, folder: Path, job: str, title: str, steps: list[tuple[str, str, str]],   # id, title, done_when
                 requires: list[tuple[str, str]], started_by: str) -> None                       # id, text
    def step(self, step_id: str) -> ContextManager[None]      # running -> ok, or failed when it raises
    def beat(self, note: str = "", **details: object) -> None # progress of the running step
    def met(self, requirement_id: str, met: bool) -> None
    def deviation(self, kind: str, text: str, start: datetime, end: datetime) -> None
    def error(self, source: str, message: str) -> None
    def effect(self, key: str, title: str, loud: bool, sent: bool) -> None
    def artifact(self, kind: str, path: Path) -> None
    def finish(self, summary: str, failure_class: str | None = None) -> str                      # the status
def write_atomic(path: Path, text: str) -> None                # bounded retry, see run.v1
def latest(folder: Path) -> dict | None
def close_interrupted(folder: Path) -> bool                   # called with the lock held: ends a file left `running`
```

## Rules

| Setting (constants in `watch.py` and `scan.py`) | Value | Why |
|---|---|---|
| `COARSE_STEP_S` | 30 min | must be shorter than a towel's drying time, which is **not measured**. A soaked towel stayed wet for 7 hours or more; a splash is unknown ([P2](evidence/probe.md)). A day costs 48 pictures, about 2 minutes. **Revisit** when the drying probe of P2 shows water that is gone in under 90 minutes: then a third of that time |
| `SEARCH_TO_S` | 60 s | inside one 5-minute recording; a stored time is good to about a minute. An interval is normally 30 minutes, 37 before the live picture and 40 beside an unreadable look, so at most 6 halvings |
| `NEIGHBOUR_S` | 5 min | the next recording, tried when a picture is not readable, but only once per hole |
| `UNSEEN_S` | 45 min | one and a half steps between two readings is a stretch nobody saw |
| `RECORDING_END_S` | 6 min | the file being recorded is not proven readable (as before) |
| `MAX_PICTURES` | 300 a run, of which the scan may use 200 | 200 looks are 4 days. The rest is for the search and the video. A picture is at most 600 KB, so this is also the limit on bytes: about 180 MB |
| `FETCH_LIMIT_S` | 20 min a run | each fetch counts for 2 minutes at most, so a sleep during one does not use it up (as before) |
| `LIVE_TRIES` | 5, 60 s apart | the network is often away after a wake |
| `FAILED_RUNS_ALERT` | 2 | one failed run is normal after a wake; two in a row are about a day |
| `REPEAT_S` | 5 h 50 min | the 6 hours of before, less 10 minutes. With `-At` every 6 hours a start a few seconds early would otherwise skip one and make it 12 |
| `RUN_LIMIT_S` | 50 min of awake time | a full run needs about 35: 20 to fetch, 10 for the live picture, 5 for the video |

1. **Wet and dry.** A towel is wet in a picture when a section is over `SECTION_WET` or the towel is at least `TRIGGER` (35%) wet. It is dry again when every section is under `SECTION_DAMP`. In between it keeps its last state. These are today's limits.
2. **Scan.** From `sampled_at`, one look every 30 minutes up to 7 minutes ago, oldest first. That is one minute more than `RECORDING_END_S`, so the confirming picture of the last look is readable too. The live picture is the last point. So a run soon after another asks for no stored picture at all. Where the card does not reach back to `sampled_at`, the scan starts at `recorded_since()` and the time before is reported as not seen.
3. **Search.** For each towel and each pair of neighbouring readings that goes from not wet to wet, look in the middle, keep the half that goes from not wet to wet, and stop at one minute. That is at most 6 halvings. Each is one look, or two when it is wet and must be confirmed (rule 4). With the confirmation of the reading itself, one arrival costs at most 13 pictures.
   - **What makes halving valid:** inside one 30-minute interval a towel turns wet at most once and is still wet at its end, because it dries more slowly than the step. This holds only per interval. Halving the whole window would miss water that came and dried, so it is never done.
   - **When it does not hold:** water that comes and dries between two looks is missed. That is the known limit of this design, and the reason for the revisit trigger above. Water that comes twice in one interval is found, but maybe at its second time.
4. **Confirm.** Every wet stored look, in the scan and in the search, counts only when the picture one minute later is wet too, on the same towel. **A look that is not confirmed counts as not wet, and the search goes on from there.** So a person who stands there is not a leak, and does not hide water that comes 5 minutes later. A section that hovers around the limit is found at the first look where it is wet twice. If the confirming picture cannot be read, the look counts: silence is the worse error. The named section is the wettest one that is wet in both.
5. **Not readable** (dark, missing, failed, wrong size): try 5 minutes later, then 5 minutes earlier. In the search, when neither works, stop there and say "between `last_dry` and `at`".
   - **A hole.** In the scan, once a look and both neighbours were not readable, each further look costs **one** picture until one is readable again. So one run crosses about 4 days of hole. `recorded_since()` does not help here: it is the start of the oldest file, and newer days can be gone ([P1](evidence/probe.md)).
   - **The hole is passed, not repeated.** `sampled_at` moves to the end of what was looked at, also when nothing was readable. The closing notice is then loud: "Not checked: from ... to ..., no readable recording."
   - **The camera does not answer.** Five *failed* fetches in a row end the stored pictures of this run. Dark and missing are answers and do not count. If the live picture then works, the failed minutes are asked for once more and the scan goes on. Five more failures in a row mean that the fault is in the recording: the failed looks are a hole as above, and the rest is carried over. If it does not work, the run is `failed` and `sampled_at` stays.
6. **Cap.** When `look` has no budget left, `sampled_at` is set to the end of the finished part. The rest is a `carried-over` deviation and the next run starts with it. The live picture is judged and alerts go out in any case, but it is not part of `readings` and is not kept: the next run starts from what was wet at `sampled_at`. Two carried-over runs never check the same finished part twice. When a part was also not seen, the loud notice is used, and it names both.
7. **Live.** Light on if it is off, then one picture. When it would change something (a towel newly wet, at 35% or more, or dry again), a second one 60 seconds later must agree, as today. While the phase is `waiting`, two dry pictures arm the check; there is nothing to scan yet.
8. **No recording at all.** `recorded_since()` is `None` or raises: no scan. One live picture is judged, the whole window is `not-seen`, and the alert says so loudly. When it raised, it is asked once more after the live picture; if it raises again, `sampled_at` stays and the next run tries that time again.
9. **Alerts** are sent after the search in one step, newest state included, and the state is saved after each one. A key in `sent` is not sent again. An alert that fails 3 times goes to `unsent`, and the run ends `failed` with `alert-not-sent`.
10. **A clock change** of the computer inside the window: as before, that window is not scanned and is reported as not seen.
11. **Failure.** Every end writes the run file. An unexpected error is caught once, in `main`: class `internal`, with the error's type only. At the second failed run in a row one loud alert goes out, then one a day while it lasts. It goes out at the start of a run when the runs before it could not send it.
12. **Died or hung.** A limit inside the process, because the limit of the scheduled task ends only the hidden starter and not Python ([P3](evidence/probe.md)). Before the lock is taken, `main` starts a daemon thread that counts awake time in ticks of 5 s and after `RUN_LIMIT_S` closes the run file as `interrupted` and ends the process with `os._exit(1)`. A sleep during a run does not count, so a healthy run goes on after it. The system then frees the lock. The next run finds the older file still `running` and closes it as `interrupted`; `failed_runs` has counted it already, so the second one in a row is alerted by rule 11. A start that does not get the lock ends with 0 at once.
13. **Frames and video.** Frames are named by picture time (`20270102-030800.jpg`) and deleted after 30 days. Because the scan leaves few frames, a new leak first fetches one picture per 5 minutes from 1 hour before the first water to 2 hours after it, from what is left of the budget. The video is the only way to tell light from water.

### Alerts

Texts stay as in watch-replay-v1 unless named here. Every run ends with exactly one closing notice.

| Alert | Key | Loud | Change |
|---|---|---|---|
| armed | `armed` | no | none |
| first water, recorded | `first-<towel>-<at>` | yes | one per towel and run. Names edge and time, each further arrival, and "dry again by `<time>`". It replaces "Seen in the recording: `<n>`% wet", which would say the same twice |
| first water, live | same | yes | none |
| leak found, still wet | `leak-<time>` | yes | last sentence: "The next check runs at the next wake, sign-in or daily time." Repeated by the first run that is `REPEAT_S` or more after the last one |
| closing notice, all seen | `check-<from>-<to>` | no | "Checked from ... to ...: every 30 minutes, `<n>` pictures", what was found, every towel now |
| closing notice, part not seen | same | yes | "Not checked: from ... to ..., <why>", one line for each stretch, and the state of every towel now |
| closing notice, rest carried over, all else seen | same | no | says from when the next run goes on |
| checks are failing | `failing-<day>` | yes | "The leak check failed `<n>` times in a row: `<class>`. Towels not checked since `<sampled_at>`." |

## Decision: no more 14-day end

**Chosen: removed.** The limit existed because an endless process must end some day. A run now ends by itself within 50 minutes, which keeps the rule "ends by itself". What would be left of the limit is harm: a check that stops on a date nobody remembers, and the present one would have ended on 2027-01-13. The check ends when the maintainer ends it: `register-task.ps1 -Remove`. Rejected: a longer limit (the same silent end, later), and an end that asks first (a message that needs an answer while nobody is home). Revisit if an unused check keeps the light on for a month.

## The scheduled task

`scripts/register-task.ps1`, parameters `-At` (one or more times, default `17:00`), `-Wake` (off by default) and `-Remove`. The task keeps its name, `Camwatch_LeakWatch`, so it replaces the old one in place.

| Part | Value |
|---|---|
| Action | `wscript.exe //B //Nologo run-hidden.vbs python watch.py --scheduled` |
| Trigger 1 | a wake: event id 1 of `Microsoft-Windows-Power-Troubleshooter` in the System log, 1 minute later |
| Trigger 2 | sign-in of this user, 1 minute later |
| Trigger 3 | daily at `-At` |
| Settings | hidden, `IgnoreNew`, `StartWhenAvailable`, also on battery, limit 1 hour (a second net; the real limit is rule 12), no admin rights; `WakeToRun` only with `-Wake` |

**What it does, in this order:** it checks that Python runs `watch.py --help` with 0; registers the new task; ends a leak check that is still running from this folder (the process, not only the task); starts the task; waits up to 15 minutes.
**PASS** needs all of: task result 0; a new run file that is valid, `started_by` `schedule`, `ok` or `deviated`; all three triggers in the registered task; no leak check process left; no visible window of `wscript` or `python` seen while it ran. Otherwise it prints `FAILED: <reason>` and ends with 1. It warns when the log holds no wake event, and with `-Wake` when wake timers are off or the computer would sleep again within 20 minutes, as `robot-meet/register-wake-task.ps1` does.

**Switch-over, with no time unchecked.** The recording covers the change itself: the old loop saved `sampled_at` a minute before it ended, and the first new run starts there.

1. Build and review in a separate checkout. The running loop is not touched.
2. In the new checkout, set `CAMWATCH_CONFIG` to the live folder's `config.json` (git-ignored, so the new checkout has none) and run `python watch.py --test`. It uses its own `run-test/` and sends nothing.
3. Copy `run/state.json` and `run/dry.npy` aside. Merge.
4. Run the register script. It ends the loop and makes the first run.
5. The closing notice must start at the loop's last sample.

It must be done before 2027-01-13, when the old loop ends by itself. **Rollback:**

1. Run `register-task.ps1 -Remove` and check out the earlier commit.
2. In `run/state.json`, set `started_at` to the present time. Without this the earlier version counts its 14 days from the first start (`watch.py:479`): after 2027-01-13 it would send "expired" and end at once.
3. Run its register script. It reads the v3 file, ignores the new fields and catches up from `sampled_at`, at most 24 hours.
4. Its log shows a new sample within 2 minutes.

## Behaviour

All tests use a fake camera and replace `alert`; none sends anything. Only AC-15 needs the real camera and is skipped unless `HOMECUE_CAMERA_LIVE=1` is set and there is a `config.json`, here or named by `HOMECUE_CAMERA_CONFIG`.

| AC | Traces | Given / when | Pass when | Fail when | Test |
|---|---|---|---|---|---|
| AC-1 | rules 1 to 4 | 24 h timelines made by a function of time: nothing; water that stays; water that dries after 2 h; two towels at different times; two towels in the same half hour; the same towel twice, 6 h apart; each also judged minute by minute, with the same confirmation, as the reference | every arrival has the same towel, minute and section as the reference; looks used: at most 48, plus 13 for each arrival; nothing: no arrival and 48 at most | another minute, a missed arrival, one too many, or more looks | `tests/test_scan.py::test_search_finds_what_a_full_scan_finds` |
| AC-2 | rules 3, 4, 5; `wet` | **(a)** a person covers a towel in one look only. **(b)** the same, and water comes 5 minutes after that look. **(c)** the same in the middle of a search, with water later in that interval. **(d)** a section moves at random between 45% and 55% for 24 h, 500 fixed seeds. **(e)** the confirming picture is missing. **(f)** the middle of a search is missing, its neighbour is not. **(g)** all pictures inside the interval are missing. **(h)** 2 h in the scan are dark. **(i)** a towel is wet at the start, stays damp, then dries, then gets wet | **(a)** no arrival. **(b), (c)** the water, at the minute of the reference. **(d)** an arrival in each of the 500. **(e)** an arrival. **(f)** the reference, or 5 minutes off at most. **(g)** an arrival "between" two times. **(h)** one unseen stretch, and a towel wet after it has `unseen_from`. **(i)** nothing at the start, one `dried`, one arrival | a passer-by is a leak or hides one, a hovering section is never reported, a damp start alerts again, or an invented minute | `tests/test_scan.py::test_unreadable_and_unconfirmed_looks_are_bridged_or_named` |
| AC-3 | rule 6 | 6 days since the last check with water on day 1 and day 6; then a second run; and a run whose 20 minutes are used up | first run: 200 scan looks at most, 300 in all, day-1 water alerted, live state judged, `deviated` with `carried-over` from the exact end of the finished part; second run starts there, asks for no finished minute again and finds the day-6 water | time that is neither judged nor named, more pictures, or a loop that never catches up | `tests/test_watch.py::test_a_cap_leaves_the_rest_to_the_next_run` |
| AC-4 | rules 2, 5, 8 | **(a)** the card reaches back 1 of 3 days. **(b)** the camera has no storage. **(c)** `recorded_since` raises and the live picture works. **(d)** `recorded_since` says 72 days, but the 5 days after `sampled_at` are missing, and water comes on day 6: two runs. **(e)** every stored picture fails, the live one works | **(a) to (c)** the 2 days, or the whole window, are `not-seen` in the file and in one loud notice; one live picture is judged and live water still alerts; after (c) `sampled_at` stays and the next run checks the window. **(d)** run 1: `sampled_at` moves by at least 4 days with no reading, and the loud notice names exactly that window; run 2: names only the rest of the hole, judges what comes after it and finds the water; no minute is asked for twice. **(e)** `sampled_at` moves past the failed looks, loudly | "checked", a quiet notice, a run that starts where the last one started, or a crash | `tests/test_watch.py::test_time_without_a_recording_is_named_and_passed` |
| AC-5 | alerts; rules 7, 9, 13 | water came in the night and is still there; a run 2 h later and one 5 h 55 min later; then the towel is dry; then new water; and a night that is dry | one run sends the first-water alert with edge and minute and "Leak found" with a video that starts dry; 2 h: silent; 5 h 55 min: "Still wet"; new water alerts at once; the dry night sends one quiet notice and nothing loud | a repeat within 6 h, silence on new water, a loud dry night, or frames out of order | `tests/test_watch.py::test_one_run_tells_the_whole_story_of_a_leak` |
| AC-6 | one instance | a second start while a healthy run is at work; then the daily start 10 minutes after the wake run ended, with the towel still wet | the second start changes no file and ends with 0 within 5 s; the later run asks for no stored picture and sends no loud alert | two runs at once, or the same water alerted twice | `tests/test_watch.py::test_overlapping_triggers_check_once_and_alert_once` |
| AC-7 | rules 9, 12; `sent` | the process ends right after the first alert; the next run starts | the old file is closed as `interrupted`; the same window is judged again; the alert sent before is not sent again; the others are | a second copy, a lost alert, or a file that stays `running` | `tests/test_watch.py::test_a_run_that_died_is_closed_and_finished_by_the_next` |
| AC-8 | rule 11 | no live picture in 5 tries, twice; a third failure the same day; then a good run; the same with a config problem; an unexpected exception | each: exit code 1, file `failed` with its class, recorded water still alerted; the loud alert comes at the second failure only; the good run sets the count to 0; the exception's text is in no file | exit code 0, silence after two failures, or an alert each time | `tests/test_watch.py::test_failed_runs_are_visible_and_alert_at_the_second` |
| AC-9 | rule 12 | a process of its own whose camera never returns, with the limit set to 3 s; then a normal run; the same twice in a row; and a healthy run during which the clock jumps 8 hours, as after a sleep | the process is gone within 10 s with exit code 1 and the lock is free; the normal run closes the file as `interrupted` and does the work; the second in a row is alerted once; the run with the jump ends `ok` | a hung process that keeps the lock, or a sleep that ends a healthy run | `tests/test_watch.py::test_a_hung_run_ends_itself` |
| AC-10 | rule 9; `unsent` | the alert channel refuses 3 times; the next run finds it working | the first run is `failed` with `alert-not-sent` and keeps the alert; the next sends it first, once | a leak alert that is lost or marked as sent | `tests/test_watch.py::test_an_alert_that_could_not_be_sent_goes_out_next_run` |
| AC-11 | run.v1 | **(a)** the files of AC-3 to AC-10, and every version of the file written during one run. **(b)** an unknown status; an artifact with a drive letter, a network share with either kind of slash, `~`, `%NAME%`, a leading slash, `..`, or a backslash (the test puts these together in code, because the public-data scan refuses such a path in any file); a file outside the run folder given to `artifact()`. **(c)** a reader holds the run file open for 1 s, and one for longer than the retry | **(a)** all valid against `contracts/run.v1.json` and the rules below it; steps only move forward; none holds the fake password or the camera's address. **(b)** each is refused. **(c)** the file is written after the first; after the second the check still ends with its result and the next write succeeds | an invalid file at any moment, a schema that accepts a bad one, or a reader that breaks the check | `tests/test_watch.py::test_every_outcome_gives_a_valid_run_file`, `tests/test_runfile.py::test_bad_run_files_are_refused`, `tests/test_runfile.py::test_a_reader_does_not_break_the_writer` |
| AC-12 | watch-state.v3; 14 days | state files of v1 and v2: `waiting`, `armed`, `done`, with an open `gap`, without `sampled_at`, and one 40 days old; towels dry and wet while `waiting` | each goes on: `done` as `armed`; no `sampled_at`: live picture only; 40 days: a normal run, no "expired"; `waiting` arms after two dry pictures; `sampled_at`, `shares` and `frames` keep the types the earlier version reads | a crash, a lost phase, or a check that ends by age | `tests/test_watch.py::test_an_old_state_file_goes_on` |
| AC-13 | camera.v1 | a loopback camera one hour behind with two partitions; no storage; a refusal; silence; a reply without times | the larger partition's oldest time on the PC's clock; `None`; the others `CameraError` within 30 s, without address or password | the wrong partition or clock, or a hang | `tests/test_camera.py::test_recorded_since` |
| AC-14 | the task | the text of the register script; then, by hand at the switch-over, its own proof | three triggers, hidden, `IgnoreNew`, `StartWhenAvailable`, 1 hour, no `Highest`, `WakeToRun` only with `-Wake`; the script prints `PASS` | a missing trigger or setting, or `PASS` without a new run file | `tests/test_register_task.py::test_the_task_has_its_triggers_and_limits` |
| AC-15 | live switch | `python watch.py --test` against the real camera | exit code 0 within 10 minutes, a valid run file with all six steps `ok`, and nothing sent | an error, a sent alert, or a missing step | `tests/test_watch.py::test_live_rehearsal` |

## Outcomes

| Dimension | Level | Row or n/a reason | AC |
|---|---|---|---|
| success | L3 | water since the last check is found to the minute and alerted | AC-5 |
| invalid input | L3 | pictures that cannot be read or confirmed are bridged or named | AC-2 |
| dependency fails | L3 | no recording, or days missing in it: passed with a loud notice, and a live picture | AC-4 |
| timeout | L3 | a hung run ends itself; the fetch limit carries the rest over (AC-3) | AC-9 |
| crash mid-step | L3 | the next run closes the dead one and finishes its work | AC-7 |
| concurrent actor | L3 | a second start changes nothing; a reader of the run file does not break the run (AC-11) | AC-6 |
| duplicate or replay | L3 | overlapping triggers alert once | AC-6 |
| arrival channel | L3 | the task has all three triggers; a start by hand uses the same command | AC-14 |
| performance or cost | L3 | 48 looks a day and at most 13 for each arrival | AC-1 |
| security | L3 | no password or address in a run file | AC-11 |
| data and compatibility | L3 | old state files go on, and run files are valid | AC-12 |
| operability | L3 | two failed runs in a row reach the phone | AC-8 |

## Approach

| Option | Verdict |
|---|---|
| Looks every 30 minutes, then halving inside one interval | **chosen**: a day in about 2 minutes, exact to the minute |
| Every 5 minutes (today) | rejected: 288 pictures a day, 12 minutes, and still not exact |
| Halving the whole window | rejected: not valid, water that came and dried is missed |
| Keep the loop beside `--once` | rejected: two ways to run, two sets of tests, and the loop is the part that dies silently |
| A progress file and a separate result file | rejected: one file read at two moments cannot disagree with itself |
| `watch.py` starts itself again after each run | rejected: that is the loop again; the system's scheduler does it |

| Choice | Default | Why | Reversible by |
|---|---|---|---|
| Time between checks on a computer that never sleeps | once a day | decided: not time critical. Water at 18:00 is then reported at 17:00 the next day | `-At 05:00,11:00,17:00,23:00` |
| Leak repeat | by the first run after 5 h 50 min | no process waits for the hour; the 10 minutes absorb a start that is a little early | `REPEAT_S` |
| Failed runs before an alert | 2 | see the settings | one constant |
| Settings in code | constants | the other limits are there, and no second user needs them | moving them to the config |
| Run files | kept 60 days | small, and a page needs a history | one constant |

## Build plan

```mermaid
flowchart LR
    F["freeze:<br/>this page"] --> A["A scan"]
    F --> B["B run file"]
    F --> C["C camera"]
    F --> D["D task"]
    A --> W["E watch"]
    B --> W
    C --> W
    W --> I["switch-over,<br/>pilot"]
    D --> I
```

Size M. A to D share no file and start together. E starts against the frozen signatures with its own fakes and joins last.

| Track | Owns | Size | ACs | Shown alone by |
|---|---|---|---|---|
| A scan | `scan.py`, `tests/test_scan.py` | S | AC-1, AC-2 | the test's table: timeline, arrival found, looks used |
| B run file | `runfile.py`, `contracts/run.v1.json`, `tests/test_runfile.py`, `tests/fixtures/run.v1/` (`valid/`, `invalid/`) | S | AC-11 (b), (c) | a sample run file that validates |
| C camera | `camera.py`, `tests/test_camera.py` | S | AC-13 | `python camera.py status` also prints since when it has recordings |
| D task and docs | `scripts/register-task.ps1`, `tests/test_register_task.py`, `README.md`, `CLAUDE.md`, `docs/DECISIONS.md` | S | AC-14 | `-Remove` and register under a test name |
| E watch, **integrator** | `watch.py`, `tests/test_watch.py` | M | AC-3 to AC-10, AC-11 (a), AC-12, AC-15 | `python watch.py --test` |

- **B's valid fixtures are the contract for readers**: one file each for running, `ok` and dry, `ok` with a leak, `deviated` both ways, and `failed`. E is the integrator: it joins the tracks, runs AC-11 (a) over its own output against B's schema, and closes AC-11. So producer and reader test the same schema.
- **Tests of `tests/test_watch.py` that change.** Removed with the loop: `test_watch_expires_after_14_days_with_an_alert`, `test_watch_still_looks_just_before_14_days`, `test_an_expired_watch_names_its_last_leak_alert`, `test_dark_pictures_with_the_light_on_alert_once_at_30`, `test_good_picture_resets_the_failure_count`, `test_only_a_pause_over_15_minutes_is_a_gap`. Replaced by an AC above: the gap, replay and restart tests from `test_a_waiting_watch_replays_nothing` to `test_restart_keeps_the_previous_sample`. Kept, driven by single runs instead of a loop: the zone, light, first-wet, title, 6-hour, failed-send, slope and floor tests. E lists each in its commit.
- D's texts: `README.md` (one run instead of a loop, triggers, what a computer that stays awake means, the run file, how late a leak can be reported, the rollback steps, the stop steps become `-Remove`, seven camera methods, the 30-minute limit), `CLAUDE.md` ("seven methods"), `docs/DECISIONS.md` (a row for the run-once check that supersedes the 14 days of D11; a row for the step with its revisit trigger).
- Tests come first and name `leak-check-once-v1/AC-n`.

**Pilot, main session.** 1. AC-15. 2. The switch-over. 3. The next real wake starts a run by itself, seen in its run file: this proves trigger 1. 4. The maintainer reads one real closing notice and approves. 5. The drying probe of [P2](evidence/probe.md). Review on 2027-01-08; everything done by 2027-01-13. Stop and go back to the design if a stored picture takes over 10 s, or if the pilot misses water that a look by eye finds.

## The robot job, later

`robot-meet/` already starts on a schedule and ends. To be drawn the same way it would write the same `run.v1` file, with its own `job` (`robot-meet`). Nothing is built here.

| Field | For the robot |
|---|---|
| `steps` | On the dock; Drive to the point; Arrived; Send the alert |
| `requires` | `pc-awake` and `home-assistant-running`, both provided by its wake task |
| `status` | `ok` for ready; `deviated` for skipped or lost, which needs new deviation kinds and so `run.v2`, or `failed` with its own class |
| Written by | one more call in the automation, next to its alert call |

## Assumptions

Each row gives its basis and kind. A1 and A2 are readings of the request, for the maintainer to correct.

| Assumption | Observed | If violated |
|---|---|---|
| A1 (assumed, intent): "repeat every 6 hours" means no more often than that, and only when a run happens | `watch.py:59` the loop could keep the hour; single runs cannot | flag: more times in `-At` |
| A2 (assumed, intent): one failed run is not worth a message, two are | `docs/work/watch-replay-v1/evidence/probe.md:60` up to 3 grabs fail after a wake | flag: one constant |
| A3 (assumed, technical): water stays visible for longer than 30 minutes | `docs/work/leak-check-once-v1/evidence/probe.md:37` seen for 7 hours on a soaked towel; a splash is not measured | flag: shorter step; the drying probe decides |
| A4 (derived, technical): the card keeps more than a day; calculated about 10 days, observed so far at least 36 hours | `docs/work/leak-check-once-v1/evidence/probe.md:25` calculated from its size; stored pictures found back to 36 hours and none at 48 hours or older, most likely because recording began recently. The daily default is inside both, and the pilot measures it again | keep: `recorded_since` is read every run and lost time is named |
| A5 (derived, technical): every wake leaves event 1 | `docs/work/leak-check-once-v1/evidence/probe.md:49` 18 in 14 days | keep: sign-in, the daily time and its catch-up remain |
| A6 (assumed, technical): 300 single logins in a row are fine for the camera | `docs/work/watch-replay-v1/evidence/probe.md:32` 15 were tried | defer: 5 failures in a row end the fetching and the rest is carried over |
| A7 (derived, technical): the user is signed in when a trigger fires | `scripts/register-task.ps1:11` the task runs in the user's session | flag: after a restart nothing runs until someone signs in |

Standing preferences applied: event-driven starts and nothing left waiting; survives a sleeping computer; hidden and without admin rights; one responsibility per part behind a versioned contract; contracts first, then tracks that can each be shown; one closing notice per run, loud only when something needs attention; do not judge again what was seen; three ways to start (event, schedule, by hand); tests send nothing; a real run as the pilot before it counts as done. Applied in part: tunable values belong in one file, but these join the existing constants in code.

## Owner questions

The build waits for neither.

| # | Question | Default | Alternative and its cost |
|---|---|---|---|
| 1 | May the daily check wake the computer when nobody is home for days? **Two limits:** a computer that sleeps all that time checks nothing; and after a restart (an update, a power cut) nothing runs until someone signs in. Waking solves only the first. | no, as decided: the job only catches up | yes, recommended for a long absence: `-Wake`. It wakes once a day, for a few minutes, on mains power only. Without it, water may be reported only on return, and when the card is full (calculated: about 10 days; observed so far: at least 36 hours) its recording is gone. For the second limit: pause updates before leaving; a power cut stays uncovered |
| 2 | In such a time, should a dry check send one short message a day to the phone? | no, as today: a dry day is silent | yes: one message a day, and its absence then shows that the computer, the network or the check is down. Silence cannot show that |

## To consider

| Finding | Where it goes |
|---|---|
| Nothing reports that no run happened at all (computer off, task disabled) | owner question 2 covers a long absence; a page that shows the age of the last run covers the rest |
| A card that refuses every stored picture for days moves on by only a few looks a run, loudly each time; the live picture is judged in each | only if it is ever seen: then a larger step across failed looks |
| The light stays on after `-Remove` | `-Remove` prints the command that switches it off |
| One login for many pictures would be faster | only if A6 breaks |

## Probe

[evidence/probe.md](evidence/probe.md): what the card keeps, what is known about drying and how to measure it, wake events and triggers. The stored-video messages are in the probe of watch-replay-v1. 2027-01-01.

## Changes since baseline

| Date | Kind | Stage | Change | Why (what exposed it) | Who asked | Test |
|---|---|---|---|---|---|---|
| 2027-01-01 | correction | implement | rule 5, the camera does not answer: when the live picture works, every failed minute is asked for once more and the scan goes on; only what fails twice is passed as not seen | five failures before a working live picture discarded up to 90 readable minutes | design verify | `tests/test_watch.py::test_failures_that_pass_do_not_lose_readable_minutes`, `tests/test_watch.py::test_stored_pictures_that_all_fail_are_passed_loudly` |
| 2027-01-01 | correction | implement | rule 8 and AC-4 (c): a failed `recorded_since()` is asked again after the live picture worked. When it fails again, the window is named loudly and `sampled_at` stays, so the next run checks that time. Limit: a camera that never answers this question is loud in every run and its window grows | one error lost the whole window; about 11 of 1500 grabs fail on the real camera | design verify | `tests/test_watch.py::test_one_failed_answer_of_the_card_loses_nothing`, `tests/test_watch.py::test_a_card_that_does_not_answer_keeps_the_window` |
| 2027-01-01 | correction | implement | rule 6: after a cap the live picture is not in `readings`. It is judged against the end of the finished part, alerts, and is not kept in `first_wet`, `shares` or `seen_at`; `wet` of the next run is what was wet at `done_to`. `sent` keeps the key of an alert about water after `done_to` | halving crossed unchecked days, and the next run gave a false "dry again" and a second alert | design verify | `tests/test_watch.py::test_a_cap_leaves_the_rest_to_the_next_run` |
| 2027-01-01 | correction | implement | rule 11: "checks are failing" goes out at the end of the second failed run and also at the start of a run that follows two or more failed or interrupted ones, once a day in all | if every run hangs, no run reaches its end | design verify | `tests/test_watch.py::test_a_hung_run_ends_itself`, `tests/test_watch.py::test_failed_runs_are_visible_and_alert_at_the_second` |
| 2027-01-01 | correction | implement | rule 12: at the limit the run closes its own file as `interrupted` (10 s at most for that), then ends. AC-9's "the next run closes it" still holds for a run that was killed | a reader had to wait 30 minutes to see it | maintainer's session | `tests/test_watch.py::test_a_hung_run_ends_itself`, `tests/test_watch.py::test_a_run_that_died_is_closed_and_finished_by_the_next` |
| 2027-01-01 | correction | implement | run.v1: `watch.py` writes the file at each step and at most every 30 s inside a step, not after each picture. That is under 100 writes in the longest run; a reader that never lets go of the file costs 5 s each, so about 8 minutes of the 50 | a reader that holds the file costs up to 5 s per write | track B builder | `tests/test_watch.py::test_every_outcome_gives_a_valid_run_file` |
| 2027-01-01 | correction | implement | alert keys: `first-<towel>-<at>` has the time of the **last** arrival that the alert names; an arrival whose `last_dry` is before that time is not told again. `check-<from>-<to>` has both ends | one alert can name a recorded and a live arrival; with `from` alone a second notice of the same window was dropped as a repeat | track E builder | `tests/test_watch.py::test_a_cap_leaves_the_rest_to_the_next_run`, `tests/test_watch.py::test_a_card_that_does_not_answer_keeps_the_window` |
| 2027-01-01 | correction | implement | watch-state.v3: an entry in `unsent` can also hold `zones`, the towels of a leak alert. `leak_alerts` is set only when that alert is sent | without it the next run sent the kept alert and a new one for the same water | track E builder | `tests/test_watch.py::test_an_alert_that_could_not_be_sent_goes_out_next_run` |
| 2027-01-01 | correction | implement | watch-state.v3: a towel that is only in `leak_alerts`, not later than `sampled_at`, also counts as wet at the start | the earlier version kept a towel without a leading section there only, so its water would alert again | track E builder | `tests/test_watch.py::test_a_towel_the_earlier_version_kept_only_as_alerted_is_not_new_water` |
| 2027-01-01 | correction | implement | watch-state.v3, `section` when no single section led: the wettest one is stored and the edge says "no single section led" | the earlier version cannot read an empty section, so a rollback would crash | track E builder | `tests/test_watch.py::test_water_without_a_leading_section_keeps_a_section_for_the_earlier_version` |
| 2027-01-01 | correction | implement | no closing notice while waiting for dry towels, and none when the camera did not answer | nothing was checked; the table "What happened" says nothing goes out for the first failed run | track E builder | `tests/test_watch.py::test_wet_or_missing_towels_keep_the_check_waiting`, `tests/test_watch.py::test_failed_runs_are_visible_and_alert_at_the_second` |
| 2027-01-01 | correction | implement | a closing notice that names unseen time gives the number of pictures instead of "Checked from ... to ..."; a dry one says "No new water" | the first would contradict itself, and the second is also true for a towel that stays wet | track E builder | `tests/test_watch.py::test_time_without_a_recording_is_named_and_passed` |
| 2027-01-01 | correction | implement | rule 13: the video goes from 1 hour before the first water to now, without the earlier limit of 12 hours back, thinned to 240 frames | after a day between two runs a 12-hour video showed no dry paper | track E builder | `tests/test_watch.py::test_the_video_reaches_back_to_dry_paper_after_days` |
| 2027-01-01 | correction | implement | after the live picture the scan goes on with what was recorded since it started, also when the computer slept during it | with one fixed end the time of that sleep was a stretch nobody saw | track E builder | `tests/test_watch.py::test_a_sleep_during_a_run_does_not_end_it` |
| 2027-01-01 | correction | implement | a state file that cannot be read is left as it is, and that run alerts at once | no count of failed runs can be read then, so rule 11 would stay silent for ever | track E builder | `tests/test_watch.py::test_a_state_file_that_cannot_be_read_is_loud_and_kept` |
| 2027-01-01 | correction | implement | a missing password is now a failed run with a run file; `--reset` still deletes nothing first | AC-8 asks for a file for a config problem | track E builder | `tests/test_watch.py::test_missing_password_deletes_nothing_and_is_a_failed_run` |
| 2027-01-01 | correction | implement | `--test`: the trigger of 0% is made in `watch.py`, which gives `scan.py` at least 35% for each towel; the logged shares can therefore read 35% | `find_arrivals` has no parameter for the trigger, and only the rehearsal needs one | track E builder | `tests/test_watch.py::test_rehearsal_logs_its_alerts_and_sends_none` |
| 2027-01-01 | correction | implement | the light is also switched on while the check waits for dry towels | rule 7 names no phase, and the dry picture must be taken in the light that stays on | track E builder | `tests/test_watch.py::test_the_check_arms_with_the_light_on` |
| 2027-01-01 | correction | implement | scan.py: readings after `done_to` are ignored | the time before them was not looked at | track A builder | `tests/test_scan.py::test_a_cap_in_the_scan_keeps_the_live_picture_out_of_the_search` |
| 2027-01-01 | correction | implement | rule 4: only a towel that is not wet yet is confirmed | water that stays would cost two pictures per look and break the limit of AC-1 | design verify | `tests/test_scan.py::test_a_towel_that_is_already_wet_costs_no_extra_picture` |
| 2027-01-01 | correction | implement | rule 3: the last interval, up to the live picture, can take 6 halvings; a stretch over 45 minutes is not halved | 37 minutes need 6; in a stretch nobody saw water can have come and dried | track A builder | `tests/test_scan.py::test_the_last_interval_ends_at_the_live_picture`, `tests/test_scan.py::test_unreadable_and_unconfirmed_looks_are_bridged_or_named` |
| 2027-01-01 | correction | implement | rule 5: the neighbours tried in a search stay inside the interval, and the search ends 1 minute before `newest` | a look outside proves nothing about the interval, and the last look needs its confirming picture | track A builder | `tests/test_scan.py::test_unreadable_and_unconfirmed_looks_are_bridged_or_named` |
| 2027-01-01 | correction | implement | rule 6: at a cap a single unreadable look is left to the next run | `unseen` names only stretches over 45 minutes, so it would be dropped silently | track A builder | `tests/test_scan.py::test_a_cap_in_a_hole_leaves_no_time_unnamed` |
| 2027-01-01 | correction | implement | rule 6: out of budget in the first interval, the search gives the coarse answer ("between") | else a run that cannot search would never move on | track A builder | `tests/test_scan.py::test_a_search_without_budget_stops_before_that_interval_but_never_stands_still` |
| 2027-01-01 | scope added | implement | runfile.py: `check(data)` is public, as are `.path` and `.data` of `RunFile` | producer and readers test with the same rules | track B builder | `tests/test_watch.py::test_every_outcome_gives_a_valid_run_file`, `tests/test_runfile.py::test_bad_run_files_are_refused` |
| 2027-01-01 | correction | implement | run.v1: private-looking text is replaced with `[removed]`, and long text is cut | refusing it would lose the record of a run because of one message | track B builder | `tests/test_runfile.py::test_no_address_password_or_path_reaches_the_file`, `tests/test_runfile.py::test_long_texts_are_cut_to_the_limit_of_the_schema` |
| 2027-01-01 | correction | implement | run.v1: a second run in the same second gets the next second as `run_id` | two files would have the same name | track B builder | `tests/test_runfile.py::test_latest_is_the_newest_readable_run` |
| 2027-01-01 | correction | implement | camera.v1, `recorded_since()`: one more try after an error, both within the 30 s; a start in the future is a `CameraError` | single errors are normal; a wrong clock must not give a made-up time | track C builder | `tests/test_camera.py::test_recorded_since_survives_one_error`, `tests/test_camera.py::test_recorded_since_fails_as_a_camera_error` |
| 2027-01-01 | correction | implement | camera.v1: the library's keep-alive timer is off on connections with a deadline, so also for `stored_picture()` | it reads and sends on the same connection beside the caller, without a time limit | track C builder | `tests/test_camera.py::test_keep_alive_never_runs_beside_a_read_with_a_deadline` |
| 2027-01-01 | correction | implement | `python camera.py status` ends with 1 when this question fails, after it printed the other values | a failed part must not look like success | track C builder | `tests/test_camera.py::test_status_prints_since_when_it_has_recordings` |
| 2027-01-01 | correction | implement | `--test` without a first picture ends as `camera-unreachable`; the later steps are `not-reached` | a trial run against an address without a camera tried five pictures twice, about 20 minutes | track E builder | `tests/test_watch.py::test_a_rehearsal_without_a_camera_fails_after_five_tries` |
| 2027-01-01 | scope added | qa | **Contract change**, run.v1 stays compatible: `details.wet`, optional, the names of the towels that are wet at the end of the run; empty when dry, absent while unknown | a reader had to read a sentence to know whether a towel is wet | maintainer's session | `tests/test_watch.py::test_a_run_file_names_the_wet_towels`, `tests/test_runfile.py::test_the_wet_towels_are_a_field_of_their_own` |
| 2027-01-01 | correction | qa | rule 9: a kept leak alert is recorded with the time of its own picture, not of the later sending, and a towel that dried since then is taken out of it. In the run that sends it, the 6-hour repeat for the same towels waits | a towel that was dry again counted as wet, so new water on it was quiet | code review | `tests/test_watch.py::test_new_water_after_a_resent_alert_is_new`, `tests/test_watch.py::test_a_resent_alert_is_not_followed_by_a_reminder_in_the_same_run` |
| 2027-01-01 | correction | qa | run.v1: `phase`, `window` and `towels` are in the file as soon as the state is read, also when the run fails; `window.checked_to` is where the next run starts once the run ended. A run that arms the check ends with `phase` `armed` | they were written only with the closing notice | code review | `tests/test_watch.py::test_a_run_file_says_what_it_knows_as_soon_as_it_does`, `tests/test_watch.py::test_wet_or_missing_towels_keep_the_check_waiting` |
| 2027-01-01 | correction | qa | watch-state.v3: `seen_with`; a `seen_at` that belongs to another `sampled_at` is ignored, so nothing has to be deleted after a rollback and a return | the earlier version leaves `seen_at` as it was, which gave a loud false "Not checked" | code review | `tests/test_watch.py::test_the_time_of_the_last_reading_is_ignored_after_a_rollback`, `tests/test_watch.py::test_a_hole_of_days_is_passed_in_two_runs` |
| 2027-01-01 | correction | qa | AC-15 and the switch-over: the settings are named with `CAMWATCH_CONFIG`; the live test needs `config.json` or `HOMECUE_CAMERA_CONFIG`; a second rehearsal test runs as its own process with the example settings and a made-up camera | a fresh checkout has no `config.json` | code review | `tests/test_watch.py::test_the_rehearsal_works_in_a_fresh_checkout` |
| 2027-01-01 | correction | qa | rule 12: temporary files lie in `scratch-*` in the run folder; they are deleted at the end of a run, at the limit, and at the start of the next run | a killed run left recorded video in the system's temporary folder | code review | `tests/test_watch.py::test_recorded_video_of_a_killed_run_is_deleted`, `tests/test_watch.py::test_a_hung_run_ends_itself` |
| 2027-01-01 | correction | qa | A4 and owner question 1: about 10 days is calculated; observed so far are at least 36 hours | a read-only check found stored pictures back to 36 hours and none at 48 hours or older | maintainer's session | none: a fact about one camera; the pilot measures it again |
| 2027-01-01 | contract | integrate | `run.v1` `failureClass` gains two neutral kinds, `precondition-not-met` and `not-completed`, for jobs other than the leak check; the leak check never writes them | the list is closed, so a later addition would need a new version; before the first release no reader exists | main session |
