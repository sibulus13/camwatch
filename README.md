# homecue

A home device acts on a cue and tells your phone. Two parts today:

- **Camera watch** (this page): turn a cheap Wi-Fi camera into a sensor and an actuator: watch for one thing, prove it on video, alert a phone, and act back through the camera's own light and speaker.
- **Robot meet** ([`robot-meet/`](robot-meet/README.md)): a Home Assistant package that drives a robot vacuum to a point on a schedule and alerts you when it is there.

**How late a leak can be reported: up to about a day.** The leak check does not watch all the time. It runs after the computer wakes, at sign-in and daily at 17:00, and then looks at everything the camera recorded since its last run. [More daily times](#when-it-runs) make the delay shorter.

The repo was named `camwatch` until 2027-01-01; work items and task names keep that name.

```mermaid
flowchart LR
    input[input<br/>picture, sound] --> cond{condition<br/>above / below}
    cond -->|match| out[outputs<br/>notify, light, beep,<br/>volume, snapshot]
    out -.->|light, speaker| input
```

Everything is one pattern: **read an input, test a condition, run outputs.** Two ways to use it:

- **Rules** (`rules.py`): if-this-then-that, written in `config.json`, no code.
- **A check** (`watch.py`): one run with a memory of the last one, built from the same parts. The included one finds where water enters a room.

## Rules: if this, then that

```json
{
  "name": "noise heard",
  "camera": "garage",
  "when": { "input": "sound_level", "above": 2000 },
  "then": [
    { "do": "notify", "title": "Noise heard near the camera" },
    { "do": "light", "on": true },
    { "do": "beep", "seconds": 2 },
    { "do": "snapshot" }
  ],
  "cooldown_s": 300
}
```

| Inputs | Reads |
|---|---|
| `sound_level` | microphone loudness over 3 seconds, 0-32767 |
| `brightness` | picture brightness, 0-255 |
| `picture_change` | brightness change since the same rule's previous look, 0-255; the first look is always 0 |

| Outputs | Does |
|---|---|
| `notify` | phone alert (`title`, optional `loud: false`) |
| `light` | camera light `on: true` or `false` |
| `beep` | tone through the camera speaker (optional `seconds`, up to 60, and `hz`, under 4000) |
| `volume` | speaker volume (`level` 0-100) |
| `snapshot` | saves a picture to `run/snapshots/` |

`above` and `below` are strict: a reading equal to the limit does not match. With both, both must hold. Give every rule its own name. All rules are checked before any camera is read. A failed output is printed and the next one still runs. After a rule fires, it stays quiet for `cooldown_s` seconds (300 if not set).

`python rules.py --once` reads every rule's input once, prints the value, and runs the outputs of rules that match: use it to find your `sound_level` and `brightness` thresholds. It cannot find a `picture_change` threshold, because the first look is always 0: run `python rules.py`, which looks every 30 seconds, and read the printed values. Ctrl+C stops it. A new input or output is one function added to a table in `rules.py`.

Ideas the same three inputs cover: a noise or movement alarm for a shed or a pet area; a deterrent light and sound for animals; "the light was left on"; "the room went dark" as a power-cut hint.

## The leak check

It answers one question: **where does water enter a room first?** Lay paper towels along the edges and point the camera at them. The camera records all the time, so nothing has to run all the time on the computer: each run judges the recording since the last run, alerts, saves its state and ends.

```mermaid
flowchart LR
    scan["recording:<br/>every 30 min"] --> live["picture<br/>now"]
    live -->|"new<br/>water"| search["find the<br/>minute"]
    search --> done["alert,<br/>save, end"]
    live -->|no change| done
```

1. The first runs wait until every towel reads dry, then save that picture as the reference.
2. Each towel is split into 16 sections, and every picture is compared with the dry one.
3. Where a towel went from dry to wet between two looks, the run halves that time until it knows the minute. A wet recorded picture counts only when the picture one minute later is wet too, so a person walking past is not a leak.
4. The alert names the towel, the edge the water started from and the time. When a towel is at least 35% wet now, a second alert follows with a time-lapse video of the hours around the event.

| What happened since the last run | Your phone gets |
|---|---|
| Dry all the time | nothing; a quiet line goes to the local file |
| Water came and is still there | the first water with edge and time, then "Leak found" with the video |
| Water came and dried | the first water, and when it was dry again |
| Part of the time was dark, missing or not readable | from when to when it was not checked, and how the towels are now |
| More to check than one run may fetch (about 4 days) | nothing for the rest; the next run goes on there. The towels now are known |
| The camera did not answer | nothing the first time; an alert from the second failed run in a row, then one a day |

Water found after a time nobody saw is reported with that time, never with a made-up arrival time. What the check cannot do is under [Limits](#limits).

**It goes on after an alert.** A towel that stays wet is named again by the first run about 6 hours or more after the last alert, another towel by the next run. A towel that is dry again is ready for new water. No alarm and no date ends the check: it goes on until you [remove it](#stop-it).

**The camera light stays on while the check is armed**, all night too and also between the runs, so that the camera's own recording shows something.

Local only: no cloud, no account, no vendor app involved.

### When it runs

`scripts/register-task.ps1` (Windows) registers a hidden task named `Camwatch_LeakWatch`, makes one real run and prints `PASS` or `FAILED: <reason>`. That first run is a real check: it uses the camera and can alert.

```bash
powershell -ExecutionPolicy Bypass -File scripts/register-task.ps1
```

| The task starts | |
|---|---|
| after the computer wakes from sleep | 1 minute later |
| when you sign in | 1 minute later |
| daily at 17:00 | or as soon as possible after a missed start |

- **A computer that stays awake** has only the daily start: water at 18:00 is reported at 17:00 the next day. `-At 05:00,11:00,17:00,23:00` makes that 6 hours at most.
- **A computer that sleeps or is off** checks nothing until someone wakes it or signs in; then it catches up. `-Wake` lets the daily times wake it from sleep, on mains power if the power plan allows it, but not from being switched off.
- **After a restart** nothing runs until someone signs in.
- Two starts close together do no harm: only one run works at a time, and the later one has little left to check.

`python watch.py` makes the same run by hand at any time.

### The run file

Each run writes one file, `run/runs/<run_id>.json`, named by its start time in UTC. While `status` is `running` it shows the progress; after that it is the result: `ok`, `deviated` (part of the time was not seen, or is left for the next run) or `failed`. It lists the steps, what was not checked, the alerts and the errors, and holds no password and no camera address. A file that still says `running` more than 30 minutes after its `updated_at` belongs to a run that was interrupted; the next run closes it. Files are kept for 60 days. Any program may read them; the format is [contracts/run.v1.json](contracts/run.v1.json).

### Stop it

```bash
powershell -ExecutionPolicy Bypass -File scripts/register-task.ps1 -Remove
python camera.py light off
```

The first line removes the task and ends a check that is running from this folder; the second switches the light off. A run started by hand stops with Ctrl+C. Registering again goes on from the saved state.

### Go back to the version that ran all the time

1. Run `scripts/register-task.ps1 -Remove`, then check out the earlier commit.
2. In `run/state.json`, set `started_at` to the present time, in the form it already has. That version ends 14 days after `started_at`; with the old value it can send "expired" and end at once.
3. Run that version's `scripts/register-task.ps1`. It reads the same state file and catches up from the last check, at most 24 hours.
4. Its log in `run/` must show a new sample within 2 minutes.

## A robot that meets you

[`robot-meet/`](robot-meet/README.md) is a separate part for Home Assistant: a robot vacuum of the Dreame family drives to a meeting point on a schedule, and a phone alert says whether it got there. It shares the alert service and the hidden starter with the rest. `robot_record.py` writes down how each scheduled run went ([how](robot-meet/README.md#record-each-run)).

## Tested hardware

| Device | What works |
|---|---|
| ICSee / Xiongmai camera, model `50X20-SWBG` (firmware 2021) | picture and microphone over RTSP; white light, speaker volume and speaker playback, and the recordings on its memory card, over the control port (DVRIP, port 34567) |

Measured on that model: it has no infrared, so with its white light off the picture is black (the leak check keeps the light on while it is armed); a 1000 Hz test tone played through the speaker made up 88% of what the microphone heard.

## Quick start

Python 3.12. Developed on Windows 11; the scheduled-task scripts are Windows only, the rest is plain Python.

```bash
pip install -r requirements.txt
cp config.example.json config.json     # then set your camera's address and mark your zones
cp .env.example .env                   # copy .env.example to .env and edit it: set your camera's password
python camera.py status
python camera.py check                 # live pass/fail of light, volume and speaker
```

`config.json` and `.env` are git-ignored. The settings are checked against [contracts/config.v1.json](contracts/config.v1.json) at every start; a problem ends the program with one line that names the bad key. The password is read from the environment first, then from the `.env` file the config names. Use a password of letters and digits: symbols break the stream address.

Alerts go through [TeleFi](https://pypi.org/project/telefi/) (Telegram); set it up once with its own README. Until its hub runs, alerts stay in the log in `run/` and TeleFi's local spool.

## Commands

| Step | Command |
|---|---|
| Camera status | `python camera.py status` |
| Light, volume, test tone | `python camera.py light on\|off`, `volume <0-100>`, `beep [seconds]` |
| Test the camera's recording | `python camera.py stored <minutes>`: fetches the picture from that many minutes ago (6 to 1440) and prints its size, brightness and the seconds it took; saves nothing |
| Live pass/fail of every actuator | `python camera.py check` (makes light and noise, then restores the settings) |
| Run the rules, or one round of them | `python rules.py`, `python rules.py --once` |
| One-picture towel proof | `python towels.py <picture.jpg> <out.jpg>` |
| One run of the leak check, then it ends | `python watch.py` (exit code 0: done, or another run is at work; 1: failed; 2: wrong arguments) |
| The same, recorded as started by the schedule | `python watch.py --scheduled` |
| Forget the state, then one run | `python watch.py --reset` |
| Rehearsal: one run over the last 2 hours; alerts are written to the log, not sent | `python watch.py --test` |
| Register the scheduled task, or remove it | `scripts/register-task.ps1`, `scripts/register-task.ps1 -Remove` ([how](#when-it-runs)) |
| Write down how the robot's last scheduled run went | `python robot_record.py` ([how](robot-meet/README.md#record-each-run)) |
| Live look in the browser | `python view.py` (page at `http://127.0.0.1:8765/`) |
| Tests | `python -m pytest -q` |

State, frames, log, video and [run files](#the-run-file) live in `run/`. Each run starts where the last one ended, from `run/state.json`.

Only one run works per folder: it holds a lock on `run/watch.lock`, and a second copy ends at once without changing anything. The file may stay behind after a run; that is harmless. A run that hangs ends itself after 50 minutes. The rehearsal has its own folder, `run-test/`, and its own lock.

The viewer runs at most once, reads the camera only while its page is open, and ends on the page's Stop button or 20 seconds after its page is closed. Reloading the page keeps it running.

## Parts (one job each)

What crosses between the parts is written down in the [contracts](docs/work/camwatch-v1/README.md#contracts); the recording has [its own](docs/work/watch-replay-v1/README.md#contracts), and so have [the single run and its file](docs/work/leak-check-once-v1/README.md#contracts).

| File | Job |
|---|---|
| `config.py` | the one place site settings come from: cameras, zones, ports, where the password lives |
| `contracts/config.v1.json` | the schema `config.json` is checked against |
| `camera.py` | one camera as sensor and actuator; the only code that talks to a camera |
| `rules.py` | if-this-then-that: inputs, conditions, outputs |
| `towels.py` | detector: the towel zones and the wet share of each section |
| `watch.py` | one run of the leak check, its state and its lock |
| `scan.py` | the search: which recorded minutes to look at, and when water came; no camera, no files |
| `runfile.py` | the run file |
| `robot_record.py` | the run file of the robot's last scheduled run, read from Home Assistant |
| `contracts/run.v1.json` | the schema of the run file |
| `scripts/register-task.ps1` | the scheduled task, and the proof that it works |
| `notify.py` | phone alert |
| `view.py` | live look in the browser |

## Other cameras and devices

Everything above the camera uses seven methods: `picture()`, `stored_picture(at)`, `recorded_since()`, `listen(seconds)`, `light(on)`, `volume(level)`, `play(sound)`.

How far it reaches today, stated plainly:

| Part | Works with | Tested on |
|---|---|---|
| Inputs (picture, sound) | any camera with a local RTSP stream: set `"rtsp_url"` on its entry in `config.json` (placeholders `{host}`, `{user}`, `{password}`) | one model |
| Outputs (light, volume, speaker) | cameras of the Xiongmai family, sold under many names and used with the ICSee or XMEye apps; the light needs a model that has one | one model |
| Recording (`stored_picture`, `recorded_since`) | cameras of the Xiongmai family with a memory card that records all the time | one model |
| Cloud-only cameras with no local stream | not supported | |
| Smart lights, plugs, sirens, speakers | not supported | |

- **Another camera brand** needs its own three output methods, and its own `stored_picture(at)` and `recorded_since()` if it keeps recordings. ONVIF, TP-Link Tapo, Reolink and Hikvision each have a local API. None is implemented here.
- **A device without storage** has no recording to return: its `stored_picture(at)` raises `CameraError` and its `recorded_since()` returns `None`. The leak check then judges one live picture per run and says that the time between was not checked.
- **Other smart devices** fit as new outputs in `rules.py`, most simply through one Home Assistant bridge, which already speaks to most lights, plugs and sirens. Not implemented.

## Security

- The stream address carries the camera password. While a picture is being read it is visible in the PC's process list, and it crosses your network unencrypted. This is how the camera's RTSP login works.
- The control port is unencrypted and its password hash is weak. Anyone on the same network who can capture traffic can recover the password.
- Cameras of this family run old firmware with a history of published flaws. Put the camera on an isolated network (guest Wi-Fi or a separate VLAN) and block its internet access; this project needs neither the vendor cloud nor the vendor app.
- The viewer listens on `127.0.0.1` only, has no login, and refuses requests that come from another website or arrive under another site's name, so a web page elsewhere cannot read the picture or stop the viewer through your browser. Do not expose its port to a network.
- The checks stop web pages, not programs: any program or other user on this PC can read the picture and stop the viewer.
- The password is sent to whatever address the config names. Read `host`, `rtsp_url`, `password_var` and `env_file` before using a config someone else wrote.
- Error messages and logs never contain the stream address or the password.
- In `requirements.txt` the camera library, the ffmpeg build, numpy, pillow and jsonschema are pinned to exact versions; `telefi`, `pytest` and `pyyaml` (used by the tests only) are version ranges.

## Limits

- Zones are marked by hand in picture pixels. Re-mark them when the camera or the towels move.
- **Water that comes and dries again within 30 minutes can be missed.** The check looks at one recorded picture every 30 minutes. A soaked towel stayed wet for 7 hours or more; how long a small splash stays visible has not been measured.
- A towel that is evenly soaked before the check arms reads dry.
- Alerts carry text and the video's path; the video itself is not sent.
- Wetness is judged by brightness against the dry picture, with one wall patch correcting for room light. A camera that switches between colour and night mode after the dry picture was taken is untested.
- The viewer takes any program already on its port for a running viewer and opens the page on it. If another page appears, change `viewer_port`.
- The check switches the camera light on and never off again, also not when a run ends or the task is removed. `python camera.py light off` switches it off until the next run; `KEEP_LIGHT_ON = False` in `watch.py` stops it from lighting a room that is bright enough.
- The check needs a memory card in the camera that records all the time. The tested camera's card should hold about 10 days (calculated from its size, not observed); so far stored pictures were found back to 36 hours, which covers the daily default. What was overwritten before a run is reported as not checked. Dark, missing or unreadable recordings are reported as not checked, never as dry.
- One run looks at about 4 days of recording at most and fetches for at most 20 minutes; the next run goes on from there. After 5 failed fetches in a row it fetches no more recorded pictures in that run.
- Nothing reports that no run happened at all, for example because the computer was off or the task was disabled. The newest file in `run/runs/` shows when the last run was.
- Recorded times are read on the camera's own clock, corrected by its difference from the PC's now, and are good to about a minute. If the camera's clock is changed between two runs, they are off by that much. The time between two runs with a change to or from summer time in it is not checked but reported as such.
- A change of light on a towel can look like water, and every leak alert says so: check the video. Strong light straight on a wet towel can hide the water while it lasts.
- The time-lapse starts 1 hour before the first water on the towels it is about, but never more than 12 hours before the alert. Water that came earlier is not in it.
- Nothing stops two copies of `rules.py` started by hand: each reads the camera and sends its own alerts.
- `robot-meet` runs only while the computer is awake (a task can wake it from sleep, not from shutdown), and its scripts are for Home Assistant in WSL ([its limits](robot-meet/README.md#limits)).

## Status and what remains

Version 1 works and is in daily use on the tested camera: the rules, the viewer and the camera's picture, sound, light, volume and speaker have run on real hardware, and the test suite covers each of them.

The leak check as single runs is new and replaces a watch that ran all the time. Its parts are covered by tests with a simulated camera. A start by a real wake, and a real day judged from the recording, are not confirmed yet ([pilot](docs/work/leak-check-once-v1/README.md#build-plan)).

What is not built yet, in order of importance:

| Remaining | Why it matters | Today |
|---|---|---|
| One runtime | The rules run as a loop, the leak check as single runs | Run `rules.py` and `watch.py` as two programs |
| Start and stop conditions on a rule | An action cannot span a duration, such as recording from "armed" to "fired" | Only the leak check has this, built in |
| Time-lapse as a rule output | No other rule can record one | Only the leak check records one |
| Device and alert channel chosen in the config | A second device family means editing code | One camera family, one alert service |
| A wetness input for rules | The leak check cannot be written as a rule | Leak check settings under `leak_watch` |

The design for these is drafted in [`docs/work/camwatch-v2/README.md`](docs/work/camwatch-v2/README.md). It is a draft, not a promise: it gets built when a second use case or a second device needs it.

## Licence

MIT, see [LICENSE](LICENSE).
