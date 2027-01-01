# homecue

A home device acts on a cue and tells your phone. Two parts today:

- **Camera watch** (this page): turn a cheap Wi-Fi camera into a sensor and an actuator: watch for one thing, prove it on video, alert a phone, and act back through the camera's own light and speaker.
- **Robot meet** ([`robot-meet/`](robot-meet/README.md)): a Home Assistant package that drives a robot vacuum to a point on a schedule and alerts you when it is there.

The repo was named `camwatch` until 2027-01-01; work items and task names keep that name.

```mermaid
flowchart LR
    input[input<br/>picture, sound] --> cond{condition<br/>above / below}
    cond -->|match| out[outputs<br/>notify, light, beep,<br/>volume, snapshot]
    out -.->|light, speaker| input
```

Everything is one pattern: **read an input, test a condition, run outputs.** Two ways to use it:

- **Rules** (`rules.py`): if-this-then-that, written in `config.json`, no code.
- **A watch** (`watch.py`): a longer job with memory, built from the same parts. The included one finds where water enters a room.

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

## The leak watch

It answers one question: **where does water enter a room first?** Lay paper towels along the edges, point the camera at them, and the watch:

1. waits until every towel reads dry, then saves that picture as the reference;
2. splits each towel into 16 sections and compares every new picture with the dry one;
3. alerts when the first section of a towel turns wet, naming the towel and the edge it started from;
4. when one towel is 35% wet, builds a time-lapse video from dry to wet and alerts again.

Local only: no cloud, no account, no vendor app in the loop.

## A robot that meets you

[`robot-meet/`](robot-meet/README.md) is a separate part for Home Assistant: a robot vacuum of the Dreame family drives to a meeting point on a schedule, and a phone alert says whether it got there. It shares the alert service and the hidden starter with the rest, no Python code.

## Tested hardware

| Device | What works |
|---|---|
| ICSee / Xiongmai camera, model `50X20-SWBG` (firmware 2021) | picture and microphone over RTSP; white light, speaker volume and speaker playback over the control port (DVRIP, port 34567) |

Measured on that model: it has no infrared, so with its white light off the picture is black (the watch switches the light on when a picture is too dark); a 1000 Hz test tone played through the speaker made up 88% of what the microphone heard.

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

Alerts go through [TeleFi](https://pypi.org/project/telefi/) (Telegram); set it up once with its own README. Until its hub runs, alerts stay in the watch log and TeleFi's local spool.

## Commands

| Step | Command |
|---|---|
| Camera status | `python camera.py status` |
| Light, volume, test tone | `python camera.py light on\|off`, `volume <0-100>`, `beep [seconds]` |
| Live pass/fail of every actuator | `python camera.py check` (makes light and noise, then restores the settings) |
| Run the rules, or one round of them | `python rules.py`, `python rules.py --once` |
| One-picture towel proof | `python towels.py <picture.jpg> <out.jpg>` |
| Run or resume the leak watch | `python watch.py` |
| Start a new watch | `python watch.py --reset` |
| Rehearsal: alerts are written to the log, not sent | `python watch.py --test` |
| Live look in the browser | `python view.py` (page at `http://127.0.0.1:8765/`) |
| Tests | `python -m pytest -q` |

State, frames, log and video live in `run/`. The watch resumes from `run/state.json` after a sleep or a reboot. On Windows, `scripts/register-task.ps1` registers it as a hidden task named `Camwatch_LeakWatch` that starts at logon.

Only one watch runs per folder: it holds a lock on `run/watch.lock`, and a second copy prints one line and ends without changing anything. The file may stay behind after a stop; that is harmless. The rehearsal has its own folder, `run-test/`, and its own lock.

**Stop the watch.** Started by hand: Ctrl+C. Started by the scheduled task: ending the task leaves its Python process running, so do both steps in PowerShell:

```powershell
Disable-ScheduledTask -TaskName Camwatch_LeakWatch
Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" |
    Where-Object CommandLine -like '*watch.py*' |
    ForEach-Object { Stop-Process -Id $_.ProcessId }
```

This stops every Python process whose command line holds `watch.py`. A stopped watch resumes from its saved phase at the next start. `Enable-ScheduledTask -TaskName Camwatch_LeakWatch` turns the task back on.

The viewer runs at most once, reads the camera only while its page is open, and ends on the page's Stop button or 20 seconds after its page is closed. Reloading the page keeps it running.

## Parts (one job each)

What crosses between the parts is written down in the [contracts](docs/work/camwatch-v1/README.md#contracts).

| File | Job |
|---|---|
| `config.py` | the one place site settings come from: cameras, zones, ports, where the password lives |
| `contracts/config.v1.json` | the schema `config.json` is checked against |
| `camera.py` | one camera as sensor and actuator; the only code that talks to a camera |
| `rules.py` | if-this-then-that: inputs, conditions, outputs |
| `towels.py` | detector: the towel zones and the wet share of each section |
| `watch.py` | the leak watch, its state and its lock |
| `notify.py` | phone alert |
| `view.py` | live look in the browser |

## Other cameras and devices

Everything above the camera uses five methods: `picture()`, `listen(seconds)`, `light(on)`, `volume(level)`, `play(sound)`.

How far it reaches today, stated plainly:

| Part | Works with | Tested on |
|---|---|---|
| Inputs (picture, sound) | any camera with a local RTSP stream: set `"rtsp_url"` on its entry in `config.json` (placeholders `{host}`, `{user}`, `{password}`) | one model |
| Outputs (light, volume, speaker) | cameras of the Xiongmai family, sold under many names and used with the ICSee or XMEye apps; the light needs a model that has one | one model |
| Cloud-only cameras with no local stream | not supported | |
| Smart lights, plugs, sirens, speakers | not supported | |

- **Another camera brand** needs its own three output methods. ONVIF, TP-Link Tapo, Reolink and Hikvision each have a local API. None is implemented here.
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
- A towel that is evenly soaked before the watch arms reads dry.
- Alerts carry text and the video's path; the video itself is not sent.
- Wetness is judged by brightness against the dry picture, with one wall patch correcting for room light. A camera that switches between colour and night mode mid-watch is untested.
- The viewer takes any program already on its port for a running viewer and opens the page on it. If another page appears, change `viewer_port`.
- The watch switches the camera light on in the dark and never off again. Switch it off with `python camera.py light off`.
- Nothing stops two copies of `rules.py` started by hand: each reads the camera and sends its own alerts.
- `robot-meet` runs only while the computer is awake (a task can wake it from sleep, not from shutdown), and its scripts are for Home Assistant in WSL ([its limits](robot-meet/README.md#limits)).

## Status and what remains

Version 1 works and is in daily use on the tested camera: the rules, the leak watch, the viewer and all five camera actions have run on real hardware, and the test suite covers each of them.

What is not built yet, in order of importance:

| Remaining | Why it matters | Today |
|---|---|---|
| One runtime loop | The rules and the leak watch each run their own loop | Run `rules.py` and `watch.py` as two programs |
| Start and stop conditions on a rule | An action cannot span a duration, such as recording from "armed" to "fired" | Only the leak watch has this, built in |
| Time-lapse as a rule output | No other rule can record one | Only the leak watch records one |
| Device and alert channel chosen in the config | A second device family means editing code | One camera family, one alert service |
| A wetness input for rules | The leak watch cannot be written as a rule | Leak watch settings under `leak_watch` |

The design for these is drafted in [`docs/work/camwatch-v2/README.md`](docs/work/camwatch-v2/README.md). It is a draft, not a promise: it gets built when a second use case or a second device needs it.

## Licence

MIT, see [LICENSE](LICENSE).
