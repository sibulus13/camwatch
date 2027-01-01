---
id: watch-replay-v1
type: feature
standard: 3
tier: T2
risk: [contract, removal]
status: building
baseline: {hash: "sha256:f761d1bcaec635ef69cdbd194e46d10e96e9d7089211056e350dce9311b6b451", date: "2027-01-01"}
touches: [camera, watch, docs]
layers: {architecture: none, component: none, functional: none, data: none}
created: "2027-01-01"
owner: maintainer
---
# watch-replay v1: after a sleep, the leak watch looks at what it missed

```mermaid
flowchart LR
    cam["camera.py:<br/>live stream,<br/>stored video"]
    cam -->|"picture(),<br/>stored_picture(time)"| watch["watch.py"]
    watch <-->|last sample,<br/>gap| state["state.json"]
    watch -->|frames in<br/>time order| lapse["time-lapse"]
    watch -->|what, where,<br/>when| alert["phone alert"]
```

## Purpose

The leak watch runs on a PC that may sleep for hours, and the PC is not to be kept awake.
Water that arrives in that time is missed, or is reported with a place and a time that nobody saw ([probe](evidence/probe.md), W2).
The camera records all the time. After a gap the watch now fetches those pictures, judges them exactly like live ones, and alerts on what happened.

**For the maintainer to confirm** (the build does not wait, see [Owner questions](#owner-questions)): the camera light stays on while the watch is armed, a dry night sends nothing to the phone, and a leak alert no longer ends the watch.

## Goals and non-goals

- Goal: after a gap, the alert names the towel, the edge and the time of the first water, taken from the recording.
- Goal: the time-lapse runs from dry to wet without a hole.
- Goal: the watch never passes off time it could not see as dry.
- Goal: water that shows on a towel always reaches the phone. A false alarm is acceptable, silence is not.
- Goal: no single alarm ends the watch, from a recording or live.
- Non-goal: keeping the PC awake; replaying sound; a second detector; the one-runtime redesign ([camwatch-v2](../camwatch-v2/README.md)).
- Non-goal: replay while the watch still waits for dry towels. There is no dry picture to compare with yet.

## What happens after a gap

```mermaid
flowchart LR
    G{"15 min since<br/>last sample?"}
    G -->|"yes,<br/>armed"| R["judge stored pictures,<br/>one per 5 min;<br/>wet: first alert"]
    R -->|"caught up,<br/>or a limit"| J["judge live:<br/>gap notice;<br/>35% wet twice:<br/>leak alert"]
    G -->|no| J
```

| What happened in the gap | What the phone gets | The watch |
|---|---|---|
| Nothing, and all of it was seen | nothing; a quiet notice goes to the local file | stays armed |
| Water arrived and is still there | "Seen in the recording" with edge and recorded time; about 2 minutes later "Leak found" with the time-lapse | stays armed |
| Water arrived and dried again | the same first alert; then a notice that the towel is dry now | stays armed, ready for the next water |
| Too dark, no recording, or no answer | a loud notice: this time could not be checked, and why | stays armed |

Samples (made-up values):

> **Seen in the recording: water reached towel A**
> First wet at its right edge (toward the window) at 2027-01-02 03:08, 6:41:00 after dry. Found in the camera's recording, to be confirmed by live pictures. A change of light can look like water.

> **Leak watch could not check part of the time it was away**
> Away from 2027-01-01 23:10 to 2027-01-02 07:05. Not seen: 2027-01-01 23:10 to 2027-01-02 07:05. Of 93 recorded pictures, 93 were too dark, 0 were missing and 0 failed. Water that came and dried in that time was not noticed. Now: A 0% wet, B 0% wet.

## What already exists

Searched the repository for stored video, replay and gap handling: none exists. The parts below are extended, not copied. camwatch-v2 skips missed looks, so its draft does not hold this role.

| Role | Where | Use |
|---|---|---|
| Control connection with its error rule | `camera.py:153` | `stored_picture` runs inside it |
| Cancelling the keep-alive | `camera.py:206` | same step before the transfer |
| Averaging 8 decoded frames | `camera.py:122` | the decoding half is shared by both picture methods |
| First wet section, edge, trigger, frame, alert | `watch.py:154` | one judging path for live and stored pictures; it takes the picture's time |
| Atomic state file | `watch.py:83` | unchanged |
| Fake camera, fake control port | `tests/test_watch.py:37`, `tests/test_camera.py:61` | extended |

Off the shelf: Frigate can search old recordings by hand, but found nothing that does it after a pause by itself, and it needs a computer that stays awake ([probe](evidence/probe.md), P4).

## Contracts

Both are frozen first. Everything not named here stays as in [camwatch-v1](../camwatch-v1/README.md#contracts). Versions are names on this page, not fields in a file.

### camera.v1, one more method

```python
def stored_picture(self, at: datetime) -> np.ndarray | None    # at: local PC time, no zone
```

| Result | Means |
|---|---|
| a picture | same type, size and averaging as `picture()`, recorded within a minute of `at` |
| `None` | the camera answered and has no recording that covers `at` |
| `CameraError` | anything else: unreachable, refused, cut off, not decodable |

- It only reads, and blocks for at most 60 s: **one** deadline of 30 s runs from the connection to the last byte, and 30 s are for ffmpeg. Before every library call and every read, the socket's timeout is set to what is left of the 30 s, at most `CONTROL_TIMEOUT_S`.
- The fetched bytes and the decoded frames live in one temporary folder that is deleted when the call ends, also after an error.
- **Clock.** In every call, offset = PC time minus `cam.get_time()`. The camera is asked for `at` minus the offset, and its file times are read on its own clock.
- **Which file.** Ask for files from 10 minutes before to 1 minute after that moment, and take the one with `BeginTime <= moment < EndTime`; if several fit, the one that begins last. A window this small never fills the 64-file reply, so paging is not needed.
- **Near a file's end.** Start at the moment asked for, but no later than 20 s before `EndTime` and no earlier than `BeginTime`. Files and steps are both 5 minutes long, so without this rule one unlucky phase would fail for every picture.
- **Transfer.** Messages and fields as in the [probe](evidence/probe.md), P1. Stop after 600,000 bytes, at the empty packet or at the time limit. If the time limit passes first, it is a `CameraError`. Other message numbers are skipped. A packet that claims more than 1,000,000 bytes is a `CameraError`. Once the bytes are there, a failing `DownloadStop` is ignored: the connection closes next.
- **Is it the right time?** Each keyframe in the data starts with `00 00 01 FC`, and bytes 8 to 11 of that head hold its time on the camera's clock: a little-endian number with, from the top, year minus 2000 (6 bits), month (4), day (5), hour (5), minute (6), second (6). The first one must lie within 30 s of the `StartTime` that was sent. A camera that ignores `StartTime`, or a head that is missing or holds no real date, is a `CameraError`. In 15 real fetches the difference was -2 to +9 s.
- **No recording** is a reply with code 109 or 119, or a successful one (100, 110, 111) with no list, an empty list or no file that fits. Any other code is a `CameraError`.
- The error rule of camera.v1 holds. Texts also never hold a recording's file name.
- **Another brand** without storage raises `CameraError`, like a camera without a light.
- New command: `python camera.py stored <minutes>` fetches the picture from that many minutes ago (a whole number, 6 to 1440) and prints its time, size, brightness and the seconds it took. It saves nothing. No recording: one line, exit code 1.

### watch-state.v2

`run/state.json` as in watch-state.v1, plus the fields below. All are optional, so an old file is a valid v2 file. `watch.py` stays the only writer. `view.py` reads only `phase` and does not change.

| Field | Type | Present | Meaning |
|---|---|---|---|
| `sampled_at` | time | from `armed` | time of the last judged picture, live or stored; at arming it equals `armed_at` |
| `shares` | object, zone name to 4 rows of 4 numbers | after the first armed sample | wet share of each section in that picture: today's in-memory `previous` |
| `gap` | object | after the first gap | the latest gap, see below |
| `leak_alerts` | object, zone name to time | after the first leak alert | when this towel was last named in a leak alert; removed when it is dry again (rule 11) |
| `first_wet.<zone>.unseen_from` | time | only when unseen time lies directly before, or between, the two samples that made the entry | last time before it at which the watch saw the towels |

| Field of `gap` | Type | Meaning |
|---|---|---|
| `from` | time | the last sample before the gap |
| `to` | time, absent while open | the first judged live picture after it |
| `handled_to` | time, absent until a replay ended | up to here the gap was replayed or given up |
| `asked`, `dark`, `missing`, `failed` | integers | stored pictures asked for, and those not judged, by reason |
| `seen_at` | time, optional | picture time of this gap's `seen` alert |
| `unseen` | list of `[from, to]` times | stretches over 15 minutes between two judged pictures |

- Times of `first_wet`, `fired_at`, `after` and the captions are the **picture's** time. For a live picture that is now, as today.
- **Changed from v1:** a `first_wet` entry is removed when its towel is dry again (rule 11). `fired_at` and `video` belong to the latest leak alert and may be present in `armed`. A normal watch no longer enters `done`; only the rehearsal does. A v1 file already in `done` still ends at once.
- The state is saved after each judged stored picture and when a replay ends. A restart during a replay is therefore only a shorter gap: it goes on from `sampled_at` and keeps an open `gap`.
- An armed file without `sampled_at` (from v1) starts without a replay and gets the field at its first sample.

### config.v1

No change and no new key. The limits below are constants in `watch.py`, next to the existing ones.

### Alerts

Sent through the unchanged notify.v1. Times are written `YYYY-MM-DD HH:MM` with real digits. "Loud" goes to the phone.

| Alert | Key | Loud | Text |
|---|---|---|---|
| first wet, live | `first-<zone>-<at>-<started_at>` | yes | as today |
| first wet, stored picture | same | yes | title `Seen in the recording: water reached towel <zone>`; the text of the sample above |
| first wet with `unseen_from`, live or stored | same | yes | `Wet at its <edge> when seen again at <time>. Not seen since <unseen_from>, so the water came in that time and maybe at another place.` It never says "first wet at". |
| 35% wet in two stored pictures in a row | `seen-<gap.from>-<started_at>`, once per gap | yes | `Seen in the recording: towel <zone> was <n>% wet at <time>`; to be confirmed by live pictures |
| leak, live pictures only (rule 6) | `leak-<time>-<started_at>` | yes | title as today, `Leak found: towel <zone> is <n>% wet`, or `Still wet: ...` for a repeat; order of arrival and video as today; an entry from a stored picture adds `(from the recording)`, one with `unseen_from` adds `(not seen since <time>)`. Last: `A change of light can look like water: check the video. The watch goes on; python watch.py --reset starts a new one.` |
| expired | `expired-<started_at>` | yes | as today; if a leak alert was sent, `Last leak alert: <time>` instead of "no towel passed" |
| gap, all seen, no new first wet | `gap-<from>-<started_at>` | no | `Leak watch caught up`: away from, to; checked every 5 minutes; no towel got wet |
| gap, all seen, a new first wet | same | yes | the same title; each new first wet with edge and time; every towel's share now; a towel without a wet section now is called dry again |
| gap, with unseen time | same | yes | as the dark sample above: away from, to; the first 3 unseen stretches and how many more; the four counts, and `clock change` when that is the reason; that water which came and dried was not noticed; any new first wet; every towel's share now |

## Rules

| Limit | Value | Why |
|---|---|---|
| Gap | over 15 min since `sampled_at` | the longest normal pause in 1478 samples was 6.4 min, the shortest real sleep 130 min; two missing stored pictures in a row are still no hole |
| Step | 5 min | one picture per recorded file; a leak spreads over minutes; 8 hours are 95 pictures |
| Close look | every minute of the last step | the live interval, so the first edge and time are as good as live |
| End of replay | pictures up to 6 min ago | the file being recorded is not proven readable; the next live picture covers the rest |
| Longest window | the newest 24 h | a towel that is dry at its start rules out water that came earlier and stayed |
| Time | 20 min per replay | then live watching goes on; a real fetch took 1.3 to 2.6 s, so 8 hours take about 3 minutes |
| Failures | 5 fetches failed in a row | Wi-Fi is often away for a moment after a wake; 60 s wait after each. A picture of the wrong size counts as failed here too; a dark or a missing one is an answer and ends the row |
| Repeat of a leak alert | 6 h for the same towel | long enough not to nag; short enough that water which comes during a false alarm is named the same day |

1. **Before every live sample** in `armed`, not only at the start: a sleeping PC usually does not restart the watch. The live picture comes first, because it proves that the camera answers.
2. **When to replay.** When real time since the later of `sampled_at` and an open gap's `handled_to` is over 15 minutes. Both times are turned into points in time first (`datetime.timestamp()`), so a clock change does not stretch or hide a gap.
3. **The replay** goes forward from that time in steps, up to 6 minutes before *now*, where now moves on during the replay. If the start is older than 24 h, it starts 24 h ago. When it ends, finished or at a limit, `handled_to` becomes now.
4. **One judging path.** `armed` takes the picture's time as an argument and is used for live and stored pictures alike: same dry picture, same section rules, same frame numbering. Only the alert differs: two stored pictures in a row at 35% send the `seen` alert, once per gap; two live ones the leak alert. The count starts at 0 again after a replay.
5. **Close look.** When a stored picture shows a wet section on a towel without a `first_wet` entry, the minutes between the step before and this one are fetched and judged first, in time order, and then this picture.
6. **Leak alert, and nothing silences it.** No check of the light holds back a picture or an alert ([decision](#decision-light-or-water)). When a towel is at least 35% wet in two live pictures in a row, the alert goes out at once, unless that towel was named in one less than 6 h ago (`leak_alerts`). It names every towel over the limit and builds the time-lapse. So a towel that stays wet is named again every 6 h, another towel at once, and the same towel at once after it was dry. The watch stays armed until `--reset` or its 14 days.
7. **Not judged:** a stored picture darker than `DARK_BRIGHTNESS`, a missing one, a failed one, and one whose size differs from `dry.npy`. None of them becomes a frame. A dark stored picture never switches the light.
8. **Unseen time.** When two judged pictures are more than 15 minutes apart, that stretch goes into `gap.unseen`. An entry gets `unseen_from` when **either** of the two samples that confirm it is the first one after such a stretch. So a section that was wet before the stretch and is wet after it also carries the warning, and the time of the wake is never given as the time of the first water.
9. **The 20 minutes** are the sum of the steps, each with its wait and counted as 2 minutes at most. So a PC that falls asleep again during the replay does not use them up.
10. **Closing a gap.** A gap stays open until its time was replayed or reported as not checkable **and** a live picture was judged; that picture closes it and sends the one notice. Until then:
    - a replay cut off by another sleep goes on where it stopped, through the second sleep too;
    - a sleep after the replay but before the live picture is replayed as part of the same gap (rule 2);
    - a closed gap never stops the next one: the next night starts from a new `sampled_at`.
11. **Dry again.** A towel is dry again when two live pictures in a row show no wet section on it and less than `DRY_MAX` (15%) wet. Its `first_wet` entry and its `leak_alerts` time are then removed, and a log line keeps them. The next water on it is new and alerts at once. An earlier false alarm can therefore not use up the alert for a real leak.
12. **Clock change.** If the PC's offset from UTC at the start of the gap and now differ, the gap is not replayed: an hour that exists twice, or not at all, cannot be told apart in the file times. All of it goes to `gap.unseen`, with `clock change` as the reason.
13. **The rehearsal** (`test=True`) differs only as in v1: it sends nothing, arms at once and skips the light step. A gap is replayed in it too.

### The light

The tested camera has no infrared, so a recording of a dark room is black. Today the watch switches the light on only when a *live* picture is too dark, and never off ([probe](evidence/probe.md), W4). If the PC falls asleep while daylight is enough, the night is lost.

**Default** (constant `KEEP_LIGHT_ON`). The watch owns the light and only ever switches it **on**, as `watch.py:216` does already. No rule switches it off.

- **About to arm,** once per start: read the light. If it is off, switch it on, wait `LIGHT_SETTLE_S` and wait for dry towels again, so that the dry picture is taken in the same light.
- **Already armed** at the start (a watch armed before this version, or any restart): read the light. If it is off, switch it on, wait, and log that the dry picture may be from another light and that `--reset` with dry towels takes a new one.
- A camera without a light, or a failed command, is logged, and the watch goes on.

| | Light stays on while armed (default) | Light only when a live picture is dark (today) |
|---|---|---|
| Gain | the night's recording can be judged | the room may be dark at night |
| Cost | a light in the room day and night, up to 14 days | a gap that starts in daylight ends in "could not be checked" |

`python camera.py light off` undoes it until the next start of the watch or the next dark live picture, which switch it on again; `KEEP_LIGHT_ON = False` undoes it for good. Logged as D10 in `docs/DECISIONS.md`, `assumed`.

## Decision: light or water

**Context.** Wetness is judged by brightness. Light that falls more weakly on one towel than on the wall patch reads as water: a slope of 20% gave 40% wet. The first answer was a check of the floor around each towel that refused such pictures. It fails in both directions: real water on the floor is refused too, so a leak stays silent, and some slopes pass.

**What the probe shows** ([P5 and P6](evidence/probe.md)). In 15 real pictures through a day no dry towel read wet. Of 84 made-up slopes in 12 or more directions, 12 reached the 35% limit, and the floor check accepted 4 of them. Measuring each side of the towel apart does not help: a harmful slope looked normal on all sides (0.99), while a picture with real water fell to 0.89, and sunlight beside a towel reached 1.95 with nothing wrong.

| Option | Verdict |
|---|---|
| No light check: always alert, say that light can look like water, and never let one alarm end the watch | **chosen**: no rule is left that can hide a leak, and the harm of a false alarm shrinks to one message |
| A. Keep the floor check for wording and for ending the watch only | rejected: 4 of 12 harmful slopes pass, so a false alarm could still end the watch and the next leak would be silent; and a leak on a wet floor would be worded as doubtful |
| B1. A patch that water cannot reach | rejected: the wall patch is one already; it sees no light that differs between wall and floor |
| B2. Compare each stored picture with the one before | rejected: slow water cancels out like slow light, and a towel wet since the start of a gap shows nothing. The 15 pictures hold no arrival of water, so they cannot show that it works |
| B3. A gradient test per towel | rejected: water from one edge is itself a gradient |
| C. A constant light only, every misfit a fault alert | its first half is kept (the light stays on); rejected as a guard: sun comes in beside the lamp, and it needs a misfit check, which does not exist |

**Decision.** The light never decides whether an alert is sent. The camera light is kept on to make changes rare. Since no picture can prove that an alarm is real, no alarm ends the watch: it stays armed until the maintainer resets it or 14 days pass.

**What it cannot do.** It cannot tell light from water; the maintainer does, with the video. Strong light straight on a wet towel can hide the water while it lasts. Wet paper stays wet for hours (towel D was over 35% for at least 7 h), so the alert then comes late, not never. Water on a towel that already has a false first-wet entry is named again only from 35% on.

**Reversible:** yes, by one rule and one text. **Revisit when** two false alarms come from light within one watch, or a detector is added that does not use brightness. Then collect those pictures first: a separator must be shown on them.

## Behaviour

All tests use a fake camera or a loopback control port, and replace `alert`. Only AC-14 needs the real camera; it is skipped unless `HOMECUE_CAMERA_LIVE=1` is set.

| AC | Traces | Given / when | Pass when | Fail when | Test |
|---|---|---|---|---|---|
| AC-1 | rules 1, 2 | an armed watch whose last sample is 15 min old, and one where it is 16 min old; each in the running process and after a restart; and a `waiting` watch after 8 h | no stored picture is asked for in the first case and in `waiting`; in the second it is asked for, before the next live picture is judged | a normal pause starts a replay, or a gap is found only after a restart | `tests/test_watch.py::test_only_a_pause_over_15_minutes_is_a_gap` |
| AC-2 | rules 4, 5, 6; alerts | 8 h away; in the recording water enters towel A at its right edge, spreads over the whole towel within 5 minutes, and stays | `first_wet` has the right edge and a time within 2 minutes of the real one; the recorded alerts say "to be confirmed"; the leak alert comes only after two wet live pictures, with the video; the phase stays `armed`; the frames' captions only go forward in time | a leak alert from the recording alone, another edge, the time of the wake, a frame out of order, or a watch that ends | `tests/test_watch.py::test_water_that_arrived_in_the_gap_is_found_with_its_edge_and_time` |
| AC-3 | rule 11; alerts | in the gap towel A gets 50% wet and dries again; later, with no gap, it gets wet live | the recorded alerts with their times; one loud gap notice that says A has no wet section now; the later water sends its own first-wet and leak alerts at once | no alert, or the later water is silent | `tests/test_watch.py::test_water_that_came_and_dried_in_the_gap_is_reported` |
| AC-4 | alerts | 8 h away, all stored pictures dry and bright | exactly one notice, with `loud=False`; the frames hold one picture per 5 minutes; the close look never runs | a loud alert, no notice, or a hole in the frames | `tests/test_watch.py::test_a_dry_gap_sends_one_quiet_notice` |
| AC-5 | rules 7, 8; alerts | every stored picture is dark; then live pictures are dry in one case and wet in the second; in a third, one section is wet in the last sample before the gap and wet after it; and a gap of which only the middle 2 h are dark | one loud notice with the unseen stretch and the count of dark pictures; no dark frame is saved and no light command is sent for it; in the second and third case the entry has `unseen_from`, and its alert does not say "first wet at" | the notice says dry, the wake is given as the time of the first water, or the dark hours are missing from the notice | `tests/test_watch.py::test_a_dark_recording_is_reported_as_not_checked` |
| AC-6 | rules 7, 10 | `stored_picture` always returns `None`; always raises `CameraError`; raises four times and then works; always returns another picture size | one loud notice with the right count each time, which in the third case names only the 25 unseen minutes; always raising and always another size each end after 5 calls; the live watch goes on and still sends the leak alert on wet live pictures | the watch ends, hangs, stays silent, or gives up after one failure | `tests/test_watch.py::test_a_gap_that_cannot_be_replayed_is_reported_and_watching_goes_on` |
| AC-7 | rules 3, 9, 12 | 3 days away; fetches that take 60 s each on a fake clock; a clock that jumps 6 h during one fetch; a gap over the night on which the PC's clock goes back an hour | the first picture asked for is at most 24 h old and the days before are in `unseen`; the replay ends after 20 min of steps with a loud notice; after the jump the replay goes on through those 6 h too; the clock-change gap asks for no picture and is reported whole as not seen | an unbounded replay, an early end after the jump, unseen time left out of the notice, or the repeated hour reported as checked | `tests/test_watch.py::test_replay_stays_within_its_limits`, `tests/test_watch.py::test_a_clock_change_is_not_reported_as_checked` |
| AC-8 | watch-state.v2 | a v1 state file in each phase; then a full run through a gap to a leak alert and on; the rehearsal | v1 files resume in their phase without a replay, and one in `done` ends at once; the rehearsal still ends in `done`; afterwards the file has exactly the fields of the tables above, with their types | a crash, a lost phase, a replay without `sampled_at`, or a field that is missing or extra | `tests/test_watch.py::test_an_old_state_file_resumes`, `tests/test_watch.py::test_watch_goes_from_waiting_to_done_across_a_restart` |
| AC-9 | rule 10; watch-state.v2 | the process ends during a replay, after the first-wet alert and the save behind it, and starts again; a replay ends, the live picture fails, and the PC sleeps another 8 h; a gap is closed and the next night follows | each alert key is sent once over both runs; no stored time up to the saved `sampled_at` is asked for again; the second 8 h are replayed in the same open gap, with one notice from the first `from`; the next night is replayed as its own gap | a second alert, a frame twice, or a night that is never asked for | `tests/test_watch.py::test_restart_during_a_replay_does_not_alert_twice`, `tests/test_watch.py::test_the_next_sleep_is_never_skipped` |
| AC-10 | `shares` | a section is wet in the last sample before a restart and in the first one after it, with no gap | the first-wet entry is made at that first sample | a second sample is needed | `tests/test_watch.py::test_restart_keeps_the_previous_sample` |
| AC-11 | stored_picture | a loopback camera whose clock is one hour behind, with two files; moments in the middle of a file, 5 s before its end, and exactly at the start of the next | the claim names the right file, and its `StartTime` is on the camera's clock, and 20 s before the end in the second case; the result is float32 and the mean of up to 8 frames | the PC's time is sent, the wrong file is claimed, or the moment near the end fails | `tests/test_camera.py::test_stored_picture_uses_the_cameras_clock_and_the_right_file` |
| AC-12 | stored_picture | codes 109 and 119; a successful reply with no list, an empty list, or no file that fits; another code; a refused claim; a connection that closes, goes silent, or sends a byte every 9 s during the transfer; a packet that claims 2 GB; bytes that hold no picture; a keyframe stamped 10 minutes away from the time asked for; one without a stamp | the first five return `None`; the others raise `CameraError`, none later than 60 s; the temporary folder is gone; no text holds the password, an address or the file name | the two kinds are mixed up, a picture of another time is returned, another exception, a hang, or a name in the text | `tests/test_camera.py::test_no_recording_is_none`, `tests/test_camera.py::test_failed_fetch_is_a_camera_error` |
| AC-13 | the light | towels are dry and the light is off; on; missing (raises); a command that reads back off; then a watch that is already armed, with the light off; dark live pictures after that | about to arm and off: one "on" command, and the dry picture is a later one; on: no command; raises or reads back off: a log line, and the watch arms; already armed: switched on, with a log line; no "off" command is ever sent; the rehearsal never does the light step | the dry picture is from before the light went on, any "off" command, or the watch never arms | `tests/test_watch.py::test_the_watch_arms_with_the_light_on`, `tests/test_watch.py::test_an_armed_watch_switches_the_light_on` |
| AC-14 | stored_picture; live switch | `python camera.py stored 30` against the camera in the local `config.json` | exit code 0 within 60 s, and the size equals that of `picture()`; the test prints only size, brightness and seconds and keeps no picture | an error, or another size | `tests/test_camera.py::test_live_stored_picture` |
| AC-15 | rules 6, 11 | (a) no water, and a slope of light that reads at least 35% wet: 20% straight on, 25% diagonal; then the old light again, then real water on the same towel; (b) the slope stays for 8 h and real water comes during it, on the same and on another towel; (c) real water on towel A with a dry floor, with the floor around every towel 10% darker, and with half of that floor 30% darker; each of (c) on a new watch and after (a) | (a) one leak alert that names the light, the watch stays armed, and the real water alerts at once; (b) the other towel at once, the same one within 6 h; (c) the leak alert goes out in every case, as with a dry floor | a real leak without an alert, a watch that ended, or a second alert for the same unbroken wetness within 6 h | `tests/test_watch.py::test_no_light_and_no_earlier_alarm_silences_a_leak` |

## Outcomes

| Dimension | Level | Row or n/a reason | AC |
|---|---|---|---|
| success | L3 | water that arrived in the gap is reported with its edge and time | AC-2 |
| invalid input | L3 | a malformed or oversized reply is one named error | AC-12 |
| dependency fails | L3 | no storage or an unreachable camera gives a loud notice, and watching goes on | AC-6 |
| timeout | L3 | the replay ends at its limit and says what was not seen | AC-7 |
| crash mid-step | L3 | a restart goes on from the last saved picture | AC-9 |
| concurrent actor | L1 | the run folder's lock from camwatch-v1 allows one watch only | - |
| duplicate or replay | L3 | no alert and no frame twice after a restart; unbroken wetness is named every 6 h at most | AC-9 |
| arrival channel | L3 | a gap is found after a sleep in the same process and after a restart | AC-1 |
| performance or cost | L3 | at most 24 h of recording and 20 minutes of work | AC-7 |
| security | L3 | no password, address or file name in any text | AC-12 |
| data and compatibility | L3 | a v1 state file resumes in its phase, `done` included | AC-8 |
| operability | L3 | a dark gap is never reported as dry | AC-5 |

## Approach

| Option | Verdict |
|---|---|
| One method, `stored_picture(time)`, one login per picture | **chosen**: no list, no paging and no open session cross the seam; a fake is one function |
| A list of recordings plus a fetch by name | rejected: file names and the camera's clock would leak into `watch.py`, and paging is unproven |
| Fetch whole files and read many pictures from each | rejected: about 20 times the bytes for a picture per minute that is rarely needed |
| Only compare the first live picture after the wake | rejected: that is today; it invents the place and time, and misses water that dried |

How light and water are told apart has its own [decision](#decision-light-or-water).

| Choice | Default | Why | Reversible by |
|---|---|---|---|
| Light while armed | stays on | without it a night can be black | `light off`, or removing one step |
| Close look | 4 extra pictures when a towel turns wet | paper can soak through within one step, and the first edge is the question | one constant |
| A clean gap | quiet notice | one loud message every morning would be noise; the other choice is owner question 2 | one argument |
| A leak alert while the towel stays wet | repeated every 6 h | silence is the worse error; `--reset` or a dry towel ends it | one constant |
| A gap not fully seen | loud, once per gap | silence would read as "dry" | one argument |
| First wet after unseen time | reported with a warning, not left out | the place where it is wet still helps | one text |
| State version | optional fields, version in the name only | the v1 rule: an optional key breaks nothing | - |
| Limits | constants in `watch.py` | that is where the watch's other limits are | moving them to the config |

## Build plan

```mermaid
flowchart LR
    F["freeze the two<br/>contracts here"] --> A["A camera"]
    F --> B["B watch"]
    F --> C["C docs"]
    A --> I["integrator:<br/>suite, AC-14"]
    B --> I
    C --> I
    I --> P["pilot: one<br/>real night"]
```

A, B and C share no file and start together. Size: A is S, B is M, C is S.

| Track | Owns | Builds | ACs | Shown alone by |
|---|---|---|---|---|
| A camera | `camera.py`, `tests/test_camera.py` | `stored_picture`, the `stored` command; the frame-averaging half of `picture` becomes shared | AC-11, AC-12, AC-14 | `python camera.py stored 30` |
| B watch | `watch.py`, `tests/test_watch.py` | gap, replay, state fields, alert texts, the leak alert and its repeat, the light step | AC-1 to AC-10, AC-13, AC-15 | the AC-2 test with `--basetemp`, which leaves its frames and time-lapse to look at |
| C docs | `README.md`, `docs/DECISIONS.md`, the comment in `scripts/register-task.ps1:2` | see below | none | reading |

- **A** writes the tests against the loopback control port and replaces ffmpeg at `subprocess.run`. It makes no more than a few single calls to the real camera. `tests/conftest.py` sets the example config and a fake password for every test, so the live test starts its own process without `CAMWATCH_CONFIG` and `CAMERA_PASSWORD`.
- **B** gives `FakeCamera` a `stored_picture(at)` and a fake clock. It never imports anything new from `camera.py`. The exact-fields assertion in `tests/test_watch.py:221` changes with the contract. `FakeCamera.light` must accept a call without an argument.
- **C**: `README.md` says what happens after a sleep, has the `stored` command, says six methods instead of five, and lists these limits: needs a memory card that records all the time; the light stays on while armed; recorded times are good to about a minute; a gap over a clock change is not checked; a change of light on a towel can look like water, and strong light on it can hide water for a while; the watch goes on after a leak alert until `--reset` or 14 days; the sixth method is tested on one model. `docs/DECISIONS.md` gets a row for this design.
- The integrator updates the words "five methods" in `CLAUDE.md`, adds one row to camwatch-v1's "Changes since baseline" that points here, and runs the whole suite.
- On 2027-01-01 another builder had uncommitted changes in both `README.md` and `docs/DECISIONS.md` (D10 was added beside them): track C starts after **both** files are committed.
- Tests come first and name `watch-replay-v1/AC-n`. Nobody edits `robot-meet/` or its tests.

**Pilot, main session**

1. Run AC-14. Read the light: `python camera.py status`. The live watch is armed already, so its next start applies the light step for an armed watch.
2. Silent rehearsal: copy `run/` to a temporary folder, set `sampled_at` 60 minutes back, and run `Watch(camera, <copy>, test=True).loop(INTERVAL_S, TRIGGER)` until the gap notice is in its log. Note the seconds per picture. Over 10 s each, stop and go back to the design.
3. Restart the real watch. An old state file has no `sampled_at`, so the first replay follows the next sleep.
4. The next night is the pilot. It counts as done when its notice matches the log and the time-lapse frames have no hole. Review on 2027-01-08 at the latest.

**Rollback:** the earlier `watch.py` reads the new state file and ignores the extra fields; a towel over 35% wet then ends it, as before. Delete `sampled_at` from the file before coming back to this version.

## Assumptions

Each row gives its basis and kind. A1, A2 and A9 are readings of the request, for the maintainer to correct.

| Assumption | Observed | If violated |
|---|---|---|
| A1 (assumed, intent): a light in the room all night is acceptable while the watch is armed | `watch.py:216` it already stays on once a dark picture switched it on | flag: `KEEP_LIGHT_ON = False`, and dark gaps are reported as not checked |
| A2 (assumed, intent): a clean night sends nothing to the phone | `watch.py:152` the "armed" notice is quiet in the same way | flag: one argument makes it loud |
| A9 (assumed, intent): a repeated alert is better than a watch that ended on a false one | `watch.py:178` today the first alarm ends it | flag: owner question 3 |
| A3 (derived, technical): stored and live pictures can be judged against the same dry picture, by day and by night | `docs/work/watch-replay-v1/evidence/probe.md:75` 15 real pictures: dry towels 0%, wet ones wet; one room and one day | flag: a false alarm, which ends nothing |
| A4 (derived, technical): recorded times are right to within a minute | `docs/work/watch-replay-v1/evidence/probe.md:96` the picture's own stamp was at most 9 s off | refuse: a stamp over 30 s off is an error |
| A5 (assumed, technical): 100 logins in a row are fine for the camera | `docs/work/watch-replay-v1/evidence/probe.md:32` 15 were | defer: the failure limit ends the replay with a notice; a shared session is the next step |
| A6 (derived, technical): the camera's clock does not change during a gap | `docs/work/watch-replay-v1/evidence/probe.md:96` the offset was steady over a day | flag: a change of the camera's own clock in a gap shifts recorded times by that amount; a change of the PC's clock is rule 12 |
| A7 (derived, technical): the alert library drops a repeated key | `docs/work/camwatch-v1/README.md:364` for 360 minutes | keep: a crash between a live alert and the save behind it can repeat it once, because its time differs; recorded ones keep their key |
| A8 (derived, technical): the watch's own live reads never overlap a fetch | `watch.py:205` one loop does both | keep: a viewer open at the same time may make a fetch fail, and it is counted |

Standing preferences applied: a standard spec once the function is proven; one responsibility per part behind one contract; contract first, then tracks that can each be shown; only what the first real run needs; reversible choices decided and logged; one notification per run, loud only when something needs attention; background work survives a sleeping PC; tests send nothing; a real night as the pilot before it counts as done. One is applied in part: tunable values belong in one config file, but these limits join the watch's existing constants in code.

## Owner questions

The build waits for none of them. Each default can be changed later in one place.

| # | Question | Default | Alternative |
|---|---|---|---|
| 1 | May the camera light stay on, all night too, while the watch is armed? | yes: the night's recording can be judged | no: gaps that start in daylight may end in "could not be checked" |
| 2 | Should a night that was fully checked and dry send a message to the phone? | no: a quiet line in the local file. A dry night then looks the same as a watch that has stopped | yes: one short message after each gap, which also proves that the watch is alive |
| 3 | After a leak alert, should the watch go on, and repeat the alert every 6 h while the towel is wet? | yes: a false alarm can never leave the room unwatched | no: it ends after the first leak alert, as today; after a false alarm nothing is watched until someone restarts it |

## To consider

| Finding | Where it goes |
|---|---|
| The light stays on after the watch is done or has expired | backlog: switch it off at the end if the watch switched it on |
| A watch that passes its 14 days during a gap expires without a replay, and its alert says no towel passed 35% | backlog: replay first, when it is first seen |
| The exact-phase tests of camwatch-v1 that expect `done` after live water change with this contract | track B, listed in its commit |

## Probe

[evidence/probe.md](evidence/probe.md): the stored-video messages that work, 15 stored pictures through a day judged offline against the live dry picture, made-up slopes of light and why the floor cannot tell them from water, the real pauses in the watch's log, and what is not proven. 2027-01-01.

## Changes since baseline

| Date | Kind | Stage | Change | Why (what exposed it) | Who asked | Test |
|---|---|---|---|---|---|---|
| 2027-01-01 | correction | implement | camera.v1, the one deadline: the fetch uses a socket of its own that limits every connect, send and read to what is left of the 30 s; the library's calls run on it, and its `connect()` is not used | the library connects before it sets any time limit, and it hides a lost or silent connection, so a timeout during the file list was reported as "refused (code unknown)" | track A builder | `tests/test_camera.py::test_failed_fetch_is_a_camera_error` ("silent", "a slow file list") |
| 2027-01-01 | correction | implement | camera.v1, packet limit: the limit of 1,000,000 bytes also holds for the camera's JSON replies, not only for video packets | the library asks for as many bytes as a reply claims | track A builder | `tests/test_camera.py::test_failed_fetch_is_a_camera_error` ("2 GB packet"; the same read serves both) |
| 2027-01-01 | correction | implement | camera.v1, known limit: the 30 s do not cover the name lookup when `host` is a name instead of an address; the operating system limits that | found while reading the connect step | track A builder | none: no behaviour change |
| 2027-01-01 | correction | implement | rule 11: a towel is dry again only when two live pictures in a row show **every** section of it under `SECTION_DAMP` (15%), instead of no section over 50% and under 15% in total | a share hovering at the 50% limit armed and re-armed the first-wet alert, about 5 loud alerts an hour in a simulation | design review, finding 1 | `tests/test_watch.py::test_a_share_hovering_at_the_section_limit_alerts_once` |
| 2027-01-01 | correction | implement | rule 6, time-lapse: the video runs from `VIDEO_LEAD_S` (1 h) before the first water on the named towels to now, never more than `VIDEO_WINDOW_S` (12 h) back, thinned to 240 frames. Each frame file carries its picture's time as its file time, so the window needs no new state field. Water that came more than 12 h before the alert is not in the video | spread over the whole watch it thinned to one frame per 18 to 84 minutes, and the video is the only way to tell light from water | design review, finding 2 | `tests/test_watch.py::test_the_time_lapse_shows_the_hours_around_the_event` |
| 2027-01-01 | correction | implement | AC-15: the slopes are given by the share they read on the dry towel B of the example zones: 30% straight reads 45%, 35% diagonal reads 63%. The test asserts that share before it uses the slope | the slopes written in AC-15 (20% and 25%) read 0% to 18% on the example zones, so no alert would have been tested | design review, finding 3 | `tests/test_watch.py::test_no_light_and_no_earlier_alarm_silences_a_leak` |
| 2027-01-01 | correction | implement | alerts: a leak or `seen` alert that could not be sent sets neither `leak_alerts`, `video`, `fired_at` nor `seen_at`, and the next judged picture tries again with the same video. Every other alert is kept in memory and sent again before the next live picture. Known limit: an alert of this second kind is lost if the process ends before it could be sent | a failed send marked as sent was followed by 6 hours of silence | design review, finding 4 | `tests/test_watch.py::test_a_failed_send_is_tried_again` |
| 2027-01-01 | correction | implement | camwatch-v1 tests whose expectation changes from `done` to `armed` after live water: `test_first_wet_alert_keys_use_the_whole_zone_name` (the key also holds the time), `test_watch_goes_from_waiting_to_done_across_a_restart` (the new fields; `done` is now checked on a rehearsal), `test_normal_watch_sends_its_alerts` (the key `leak-` instead of `fired-`) and `test_watch_fires_from_35_percent_wet` (the alert is counted, not the phase) | a leak alert no longer ends the watch; the item did not name them | design review, finding 5 | `tests/test_watch.py::test_first_wet_alert_keys_use_the_whole_zone_name`, `tests/test_watch.py::test_watch_goes_from_waiting_to_done_across_a_restart`, `tests/test_watch.py::test_normal_watch_sends_its_alerts`, `tests/test_watch.py::test_watch_fires_from_35_percent_wet` |
| 2027-01-01 | correction | implement | leak alert: the title names the towel the alert is about, a newly wet one before one that is only due again; the other towels over the limit follow in the text. The two pictures in a row are counted for each towel apart | with two wet towels the title could name the one already reported | design review, finding 6 | `tests/test_watch.py::test_the_title_names_the_towel_that_is_new` |
| 2027-01-01 | correction | implement | rule 2: the running process keeps the two times that decide about a gap in memory as well, with the information which of two equal hours they mean. Known limit: after a restart inside that one hour the watch can report one gap too many | a time without a zone, read back during the hour that exists twice, looks an hour old: the watch replayed again and again and never judged a live picture | builder, track B | `tests/test_watch.py::test_a_clock_change_is_not_reported_as_checked` |
| 2027-01-01 | correction | implement | rule 1: after a replay a new live picture is taken; the one that proved that the camera answers is not judged | it is as old as the replay was long, up to 20 minutes | builder, track B | `tests/test_watch.py::test_water_that_arrived_in_the_gap_is_found_with_its_edge_and_time` |
| 2027-01-01 | correction | implement | known limit: `(from the recording)` in a leak alert is worked out from the latest gap, so an entry from an earlier gap loses the words | `first_wet` has no field that says where an entry came from, and the contract is frozen | builder, track B | none: known limit, wording only |
| 2027-01-01 | correction | implement | build plan: track C also changes the words "five methods" in `CLAUDE.md`, which the plan gave to the integrator | the code review found them out of date together with `README.md` | maintainer's session | none: wording only |
