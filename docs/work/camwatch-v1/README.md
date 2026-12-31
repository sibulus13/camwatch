---
id: camwatch-v1
type: feature
standard: 3
tier: T2
risk: [contract, security]
status: spec-locked
baseline: {hash: "sha256:aadd2b765fab49763b6e5a9a7727af61313d5b8b1277029cbc4314bbd5f88761", date: "2026-12-31"}
touches: [camera, rules, viewer, docs]
layers: {architecture: none, component: none, functional: none, data: none}
created: "2026-12-30"
owner: maintainer
---
# camwatch v1: freeze the contracts, finish the open items, build per seam

```mermaid
flowchart LR
    cam["camera.py<br/>config: cameras"] -->|camera.v1| rules["rules.py<br/>config: rules"]
    cam -->|camera.v1| watch["watch.py<br/>config: leak_watch"]
    cam -->|picture| view["view.py<br/>viewer-http.v1"]
    towels["towels.py<br/>config: zones"] -->|zones.v1| watch
    towels -->|zones.v1| view
    rules -->|notify.v1| notify["notify.py"]
    watch -->|notify.v1| notify
    watch -->|watch-state.v1| view
```

## Purpose

camwatch turns a cheap Wi-Fi camera into a sensor and an actuator with one pattern: input, condition, outputs.
It was built as a spike with no spec, and the tree is broken mid-edit: the test suite fails at import ([probe](evidence/probe.md), P1).
This item freezes the contracts between the parts, so separate builders can finish the open items at the same time without reading each other's code.

Every part reads its settings through `config.py`; the diagram names the part of `config.v1` each one uses.

**How to use this page.** A builder needs the [contracts](#contracts), the rows of [Behaviour](#behaviour) for their seam, and their seam in the [build plan](#build-plan).
Contracts describe the code as it is. A line marked **change** describes what this item builds.
Every question found while writing this page is decided: see [Decisions](#decisions-on-the-open-questions). No open question remains.

## Goals and non-goals

- Goal: frozen contracts between all parts, each usable without reading the other parts.
- Goal: every open item of the pre-publish review is closed by a test or a named integrator check.
- Goal: seams with no shared files, one builder each.
- Non-goal: building the second detector, a second camera brand, smart-home outputs or video streaming.
- Non-goal: the public push. It stays with the maintainer's main session.

## What already exists

Searched the repo root for each role (zone masks, request refusal, step runner, settings): one implementation of each exists, and this item extends it.

| Role | Where | Use |
|---|---|---|
| Mask of one polygon | `towels.py:57` | `zone_masks` calls it for every zone |
| Named settings error | `config.py:21` | reused for a bad file, zone, patch or rule |
| "config problem" exit | `rules.py:140` | same wording and exit code in every other entry point |
| Refusal of foreign requests | `view.py:96` | gains the cross-site check |
| Message drawn as a picture | `view.py:64` | reused for every reason a picture cannot be made |

Off the shelf: [Frigate](https://docs.frigate.video/configuration/audio_detectors) (read 2026-12-30) detects objects and named sounds on RTSP cameras. It is an alternative to weigh when the second detector gets its own spec; it does not cover the towel comparison.

## Contracts

Versions are names on this page, not fields in the files. A breaking change to a contract gets a new version and stops the builders who use it. Adding an optional key is not breaking. Every name `tests/test_camwatch.py` uses keeps its signature.

### camera.v1

Producer: `camera.py`. Consumers: `rules.py`, `watch.py`, `view.py`. Only `camera.py` talks to a camera.

```python
class CameraError(RuntimeError): ...

AUDIO_RATE = 8000  # samples per second, for listen and play

class Camera:
    name: str                                               # the key under config "cameras"
    def __init__(self, name: str = <first camera>) -> None  # no network; ConfigError when the password is missing
                                                            # or rtsp_url cannot be filled in (see config.v1)
    def picture(self) -> np.ndarray
    def listen(self, seconds: float) -> np.ndarray
    def light(self, on: bool | None = None) -> bool
    def volume(self, level: int | None = None) -> int
    def play(self, pcm: np.ndarray) -> None
```

| Method | Takes | Returns | Blocks for |
|---|---|---|---|
| `picture` | nothing | float32 array, height x width x 3, RGB, 0-255; the mean of 8 frames | up to 60 s |
| `listen` | seconds | int16 mono samples at `AUDIO_RATE` | `seconds`, up to 60 s more |
| `light` | `True`, `False`, or `None` to only read | whether the light is on, read back from the camera | network time |
| `volume` | 0-100, or `None` to only read; the range is not checked | the level the camera reports | network time |
| `play` | int16 mono samples at `AUDIO_RATE` | nothing | the length of the sound |

- **Error rule.** A camera that is unreachable, refuses the login or rejects a command raises `CameraError`. Its text never holds the password or the stream address.
- **Change (Q1): no other error leaves the control port.** Any exception raised while talking to it becomes a `CameraError`: a missing reply, a reply that is not JSON, one without the setting, or one of another shape. The text names the camera and the type of the failure, not the reply. A `CameraError` raised inside passes through unchanged.
- **Change (Q1): `play` notices a lost connection.** Today the library hides a failed send, so `play` reports success. A connection that ends during the sound raises `CameraError`.
- **Change: the same holds for `picture` and `listen`.** Any failure to run ffmpeg or to read its output is a `CameraError`: a truncated, empty or non-image frame, or sound of odd length. Each frame file is closed before the temporary folder is removed; on Windows an open one hides the real failure behind a `PermissionError`.
- **Change: nothing leaks.** No error, log line, alert or printed text may hold the password, the stream address, ffmpeg's arguments or its error output from a stream, or an object that contains them. Errors are raised `from None`. A refusal code is shown only when it is an integer, else as `unknown`.
- **State.** Each call opens and closes its own connection. A light change shows in the picture after `LIGHT_SETTLE_S` (6 s), and the caller waits for it.
- **Helpers callers may import:** `to_grey(rgb)` (height x width brightness, 0-255), `tone(hz, seconds, loudness=0.4)` (samples for `play`), `DARK_BRIGHTNESS` (15), `LIGHT_SETTLE_S`, `NO_WINDOW`.
- **Another brand** provides a class with `name`, the same constructor and these five methods, units and error rule. A camera without a light or speaker raises `CameraError` from that method. If the brand has an RTSP stream, `picture` and `listen` already work through `rtsp_url`. Nothing selects an adapter per camera today; the second brand adds that.

### config.v1

Producer: the person who sets up the site. Consumer: `config.py`, which loads the file named by `CAMWATCH_CONFIG`, else `config.json` beside the code.

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "camwatch config.v1",
  "type": "object",
  "required": ["cameras"],
  "properties": {
    "env_file": { "type": "string", "default": ".env", "description": "relative to the config file's folder" },
    "password_var": { "type": "string", "pattern": "^[A-Za-z_][A-Za-z0-9_]*$", "default": "CAMERA_PASSWORD" },
    "viewer_port": { "type": "integer", "minimum": 1024, "maximum": 65535, "default": 8765 },
    "cameras": {
      "type": "object",
      "minProperties": 1,
      "additionalProperties": {
        "type": "object",
        "required": ["host"],
        "properties": {
          "host": { "type": "string", "pattern": "^[A-Za-z0-9._-]+$" },
          "user": { "type": "string", "default": "admin" },
          "rtsp_url": { "type": "string", "pattern": "^rtsps?://", "description": "may hold {host}, {user} and {password}" }
        }
      }
    },
    "rules": { "type": "array", "items": { "$ref": "#/$defs/rule" } },
    "leak_watch": {
      "type": "object",
      "required": ["camera", "reference_patch", "zones"],
      "properties": {
        "camera": { "type": "string", "description": "a key of cameras" },
        "reference_patch": { "type": "array", "minItems": 3, "items": { "$ref": "#/$defs/point" } },
        "edge_hints": {
          "type": "object",
          "propertyNames": { "enum": ["top", "bottom", "left", "right"] },
          "additionalProperties": { "type": "string" }
        },
        "zones": {
          "type": "object",
          "minProperties": 1,
          "propertyNames": { "minLength": 1 },
          "additionalProperties": { "type": "array", "minItems": 4, "maxItems": 4, "items": { "$ref": "#/$defs/point" } }
        }
      }
    }
  },
  "$defs": {
    "point": { "type": "array", "minItems": 2, "maxItems": 2, "items": { "type": "number" } },
    "rule": {
      "type": "object",
      "required": ["name", "camera", "when", "then"],
      "properties": {
        "name": { "type": "string", "minLength": 1 },
        "camera": { "type": "string", "description": "a key of cameras" },
        "when": {
          "type": "object",
          "required": ["input"],
          "anyOf": [{ "required": ["above"] }, { "required": ["below"] }],
          "properties": {
            "input": { "enum": ["sound_level", "brightness", "picture_change"] },
            "above": { "type": "number" },
            "below": { "type": "number" }
          }
        },
        "then": { "type": "array", "items": { "$ref": "#/$defs/step" } },
        "cooldown_s": { "type": "number", "minimum": 0, "default": 300 }
      }
    },
    "step": {
      "type": "object",
      "required": ["do"],
      "properties": {
        "do": { "enum": ["notify", "light", "beep", "volume", "snapshot"] },
        "title": { "type": "string" },
        "loud": { "type": "boolean", "default": true },
        "on": { "type": "boolean" },
        "seconds": { "type": "number", "exclusiveMinimum": 0, "maximum": 60, "default": 2 },
        "hz": { "type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 4000, "default": 1000 },
        "level": { "type": "integer", "minimum": 0, "maximum": 100 }
      },
      "allOf": [
        { "if": { "properties": { "do": { "const": "light" } } }, "then": { "required": ["on"] } },
        { "if": { "properties": { "do": { "const": "volume" } } }, "then": { "required": ["level"] } }
      ]
    }
  }
}
```

- Unknown keys are allowed and ignored.
- **Change (Q11): `config.load()` checks the file** against this schema, saved as `contracts/config.v1.json`, but leaves the `rules` key out: `check_rule` checks rules, so a new input or output stays one function in one table. It also refuses a `leak_watch.camera` that is not a key of `cameras`.
- `load()` raises `ConfigError` for a file that is missing, not UTF-8, not JSON or not valid. The one-line text names the file. For an invalid file it also names the path of the first bad key, such as `leak_watch.zones.A`, and the schema keyword that failed; for `required` it names the missing key too. It never quotes a value, because an `rtsp_url` can hold a password.
- The schema uses only local `#/$defs` references. `ValidationError.message` is never printed, because it quotes the value. In Python, `$` in a pattern also accepts a line break at the end, so `load()` refuses any control character in `host`, `rtsp_url` and `password_var` as well.
- **Change:** the file is read as `utf-8-sig`, so a byte-order mark is accepted. `NaN` and `Infinity` are not valid JSON here, and every number must be finite: `load()` refuses them, and a number too large to hold such as `1e999`, anywhere in the file.
- **Change: `rtsp_url`** may hold only the exact texts `{host}`, `{user}` and `{password}`. Any other brace, attribute, index, conversion or format code raises `ConfigError` without quoting the address.
- **The password is sent to whatever `host` and `rtsp_url` name.** Read both, and `password_var` and `env_file`, before using a config someone else wrote.
- **Change:** names taken from the config are printed with control characters escaped. The missing-password text names the keys `password_var` and `env_file`, not their values.
- `leak_watch` is needed by `watch.py`, `towels.py` and `view.py`. `rules` is needed by `rules.py`. Each camera name a rule or the watch uses must be a key of `cameras`.
- Points are `[x, y]` in picture pixels. Zone corners go top-left, top-right, bottom-right, bottom-left.
- **Change (Q11): no traceback for a settings problem.** Every entry point ends with exactly one line and exit code 1.

| Problem | Handled in | Seam |
|---|---|---|
| file missing or invalid, any entry point | `config.py`, where `CONFIG` is loaded at import: the `ConfigError` becomes `SystemExit("config problem: <text>")` | D |
| `leak_watch` missing, for `towels.py`, `watch.py` and `view.py` | `towels.py` at import, the same way; the other two import it before they read the key | A |
| `rules` missing, empty, not a list, or holding a bad rule, for `rules.py` | `rules.py` `main` | B |
| password missing, or an `rtsp_url` that cannot be filled in | `camera.py` `main` (exists, starts with `failed:`), `rules.py` `main` (exists), `watch.py` `main`, `view.py` before the port is opened | D, B, A, C |

  Except for `camera.py`'s last case, the line starts with `config problem: `. It may go to stdout or stderr. In the watch log and its printed copy a time may stand before it.
- `config.load()` adds `_dir`, the config file's folder. No one writes `_dir` by hand.
- The password never goes in this file. It comes from the environment variable named by `password_var`, else from `env_file`: UTF-8 text, with or without a byte-order mark. Neither one set raises `ConfigError`.

### rule.v1

Producer: `rules` in the config, shaped by `$defs/rule` above. Consumer: `rules.py`.

```python
INPUTS:  dict[str, Callable[[Camera, dict], float]]                 # (camera, memory) -> reading
OUTPUTS: dict[str, Callable[[Camera, dict, dict, float], object]]   # (camera, step, rule, reading); raises on failure

check_rule(rule: object, cameras: dict) -> None                     # raises ConfigError
matches(when: dict, value: float) -> bool
due(rule: dict, last_fired: float | None, now: float) -> bool       # monotonic seconds
run(rule_list: list[dict], once: bool) -> int                       # exit code
```

| Input | Reading |
|---|---|
| `sound_level` | root mean square of 3 s of sound, 0-32767 |
| `brightness` | mean brightness of a picture, 0-255 |
| `picture_change` | mean absolute brightness change since this rule's previous look, 0-255; the first look is always 0 |

| Output | Step keys | Does |
|---|---|---|
| `notify` | `title` (default: the rule's name), `loud` (default true) | sends a phone alert |
| `light` | `on` (required) | switches the light |
| `beep` | `seconds` (default 2), `hz` (default 1000) | plays a tone |
| `volume` | `level` (required) | sets the speaker volume |
| `snapshot` | none | saves a picture in `run/snapshots/` |

- **Condition.** `above` matches `value > above`. `below` matches `value < below`. An equal reading never matches. With both keys, both must hold.
- **Memory.** `memory` is one dict per rule name, kept until the process ends. Rule names must be unique, because memory and cooldown are keyed by name. This is not checked today.
- **Check first.** All rules are checked before any camera is read. An unknown camera, input or output, no condition, or no name raises `ConfigError` naming the problem. `main` prints `config problem: <text>` and returns 1.
- **Change (Q2, Q11): `check_rule` also refuses** a rule that is not an object; a `camera` that is not a string; `when` that is not an object; `then` that is missing or not a list; a step that is not an object; `light` without a true or false `on`; `volume` without a whole number `level` from 0 to 100; an `above`, `below` or `cooldown_s` that is not a number; a negative `cooldown_s`; and a `beep` outside its limits. The text names the rule, and for a step also its `do` and the missing key. An empty `then` is allowed.
- **Change: limits.** Every number must be finite. `beep` needs `seconds` over 0 and at most 60, and `hz` over 0 and under 4000.
- **Cooldown.** It starts when the rule fires, before its first output, whatever the outputs do. The rule may fire again when `now - last_fired >= cooldown_s`. A restart clears it.
- **Outputs** run in the order written. **Change:** each step runs in its own `try` that catches `Exception`. A failure prints `<do> failed: <error>`, skips that step's `did <do>` line, and the next step runs.
- **Change (Q9): a failed alert is a failed step.** `alert` returns an error text instead of raising, so `do_notify` raises it. The log then shows `notify failed: <error>` once and no `did notify`.
- **Input failure.** A `CameraError` while reading prints one line. The next rule still runs, and the next round tries again.
- **Rounds** are 30 s apart. `--once` does one round and returns 0.

### watch-state.v1

Producer: `watch.py`, the only writer, one copy at a time (see the lock below). Consumers: `watch.py` after a restart, and `view.py`, which reads `phase` and `dry.npy`. The rehearsal (`--test`) uses the same files under `run-test/`.

```mermaid
stateDiagram-v2
    [*] --> waiting: no state.json
    waiting --> waiting: a towel is wet or missing
    waiting --> armed: all towels dry in 2 samples in a row
    armed --> armed: below 35% wet
    armed --> done: one towel at least 35% wet in 2 samples in a row
    done --> [*]
    done --> waiting: --reset
    armed --> waiting: --reset
```

`run/state.json` is one UTF-8 JSON object, replaced atomically after each sample. Times are local time, ISO 8601, to the second, with no zone.

| Field | Type | Present | Meaning |
|---|---|---|---|
| `phase` | `waiting`, `armed` or `done` | always | the current phase |
| `started_at` | time | always | start of this watch; also part of every alert's repeat key |
| `frames` | integer, 0 or more | always | number of the last file in `run/frames/`, named `000001.jpg` upward |
| `first_wet` | object, zone name to entry | always, may be empty | first wet section of each towel; an entry is never changed |
| `armed_at` | time | from `armed` | when the dry picture was taken |
| `video` | string | in `done` | path of the time-lapse, or empty when it could not be built |
| `fired_at` | time | in `done` | when the watch fired |

A `first_wet` entry holds `section` (`[row, column]`, each 0-3, from the top left), `at` (time), `edge` (text for the alert) and `after` (text, time since `armed_at`).

- `run/dry.npy` is the dry reference: float32 brightness, height x width. It is written before `phase` becomes `armed`, so `armed` and `done` always have it.
- **First wet** means over 50% wet in this sample and the one before. The wettest section wins; a tie goes to the highest row, then the highest column.
- **Not saved:** the count of samples in a row and the previous sample. After a restart, both conditions need two new samples.
- **Rehearsal:** arms at the first sample and fires at any wetness after two.
- **Change (Q4): dark picture.** Below `DARK_BRIGHTNESS` the watch sends "light on". It counts the light as on only when the command succeeds. A failed command counts as one failed grab, waits the normal interval, and is sent again if the next picture is still dark. A picture that stays dark after the command succeeded is also a failed grab. After 30 failed grabs in a row the watch alerts once, as today.
- **Change (Q7): repeat keys.** A first-wet alert uses the key `first-<whole zone name>-<started_at>`.
- **Change (Q10): one copy per folder.** `watch.py` holds an operating-system lock on its run folder for its whole life, taken before `--reset` or `--test` deletes anything. A second copy prints one line, changes nothing and exits with code 0. A crash releases the lock. The lock is on the file `watch.lock` in that folder; the file may stay behind, and its presence alone means nothing. `run/` and `run-test/` have separate locks.
- **14 days** after `started_at` the watch alerts and exits with code 1. The phase does not change.
- **Order at the end:** video, then alert, then `state.json`. A crash in between repeats the alert. The same repeat key makes it a no-op when the restart comes within the alert library's window, 360 minutes by default.

### zones.v1

Producer: `towels.py` (seam A). Consumers: `watch.py`, `view.py`, `towels.py` `main`. **Change:** this function is new, and `watch.py` already imports it. The signature is frozen: one positional argument, no options.

```python
def zone_masks(shape: tuple[int, int]) -> dict[str, np.ndarray]    # shape is (height, width)
```

- It returns one boolean mask of that shape for every zone in the config, in config order.
- It raises `ConfigError` when a corner is outside `0 <= x <= width` or `0 <= y <= height`, or when the mask holds no pixel. The text names the zone and the picture size as width x height. A corner exactly on the border is allowed.
- **Q3:** the same call checks `leak_watch.reference_patch` by the same rule and raises `ConfigError` naming `reference_patch`. The patch is never in the returned dict.
- The result is never empty, and the function raises nothing but `ConfigError`. It reads no camera and no file, and changes no state, so a caller may keep the masks as long as the picture shape stays the same.
- **What seam C may assume:** all of the above. `view.py` calls `zone_masks(grey.shape)` at the first picture and keeps the result.
- **What seam D may assume:** nothing calls `zone_masks` from `camera.py` or `config.py`. In return, `load()` guarantees that every zone has four `[x, y]` number pairs and the patch at least three. Whether they fit the picture is checked here only.

Seam C also imports three functions that exist today. Their signatures are frozen:

```python
# towels.py
def wet_in_one_picture(grey: np.ndarray, mask: np.ndarray) -> np.ndarray              # a mask of the wet pixels
def render(picture: Image.Image, wet_by_zone: dict[str, np.ndarray], caption: str = "",
           first_wet: dict[str, tuple[int, int]] | None = None) -> Image.Image        # first_wet: zone -> (row, column)
# watch.py
def wet_against_dry(grey: np.ndarray, dry: np.ndarray, masks: dict[str, np.ndarray]) -> dict[str, np.ndarray]
```

| Caller | On `ConfigError` |
|---|---|
| `watch.py` | writes `config problem: <text>` to `run/watch.log`, prints it, returns 1 |
| `view.py` | serves a picture with the caption `config problem: <text>`; the viewer keeps running |
| `towels.py` `main` | prints `config problem: <text>`, exits with code 1 |

### viewer-http.v1

Producer: `view.py`, on `127.0.0.1` at `viewer_port` only. Consumer: its own page.

| Request | Answer |
|---|---|
| `GET /` | 200, `text/html; charset=utf-8`, the page |
| `GET /live.jpg` (any query) | 200, `image/jpeg`, a fresh picture with the zones marked; any failure to make it is a 200 picture carrying a message |
| `POST /stop` | 200, `text/plain`, `stopped`; the viewer ends after this answer |
| any other path | 404 |
| any refused request | 403 |

- Every 200 answer carries `Cache-Control: no-store`. **Change:** it also carries `Cross-Origin-Resource-Policy: same-origin`.
- **Refused:** a `Host` other than `127.0.0.1:<port>` or `localhost:<port>`. **Change:** also a `Sec-Fetch-Site` of `cross-site` or `same-site`, on every path and method. The values `same-origin` and `none` pass ([Fetch Metadata](https://www.w3.org/TR/fetch-metadata/), draft of 2026-09-21).
- **Change: also refused** is any request with an `Origin` header other than `http://127.0.0.1:<port>` or `http://localhost:<port>` (`null` included). A browser's WebSocket request carries `Origin` but may carry no `Sec-Fetch-Site`. A request is served only when all three checks pass; a missing `Origin` or `Sec-Fetch-Site` passes its own check.
- **The checks stop web pages, not programs:** any program or other user on this PC can read the picture and stop the viewer.
- A refused request has no effect: it neither stops the viewer nor counts as activity.
- **Change (Q5): messages in the picture.** `camera not reachable: <text>` for a `CameraError` (exists), `config problem: <text>` for a `ConfigError`, and `no picture: <type of the exception>` for anything else, such as a missing `dry.npy`.

```mermaid
stateDiagram-v2
    [*] --> serving: port free, page opened
    [*] --> handover: port taken
    handover --> [*]: page opened on the running viewer
    serving --> serving: page asks for a picture
    serving --> [*]: Stop button
    serving --> [*]: 20 s without a GET
```

- One request is handled at a time. The camera is read only for `/live.jpg`. The viewer opens no window of its own.
- **Change:** a connection that sends nothing is dropped after 2 s (`REQUEST_TIMEOUT_S = 2`). The limit is per read. A local program can still hold the viewer; that is accepted.
- **Change (Q5): the idle time does not run while a request is served.** The 20 s count from the end of the last accepted `GET` (accepted means not refused with 403), however long it took and whether or not it failed.
- **Change:** the page no longer sends `/stop` when it unloads. A reload keeps the viewer; closing the page ends it through the 20 s limit.

### notify.v1

`alert(title: str, insight: str, key: str, loud: bool = True) -> str | None` in `notify.py`. It returns an error text instead of raising. A `key` repeated within the alert library's window (360 minutes by default) is a no-op. `loud=False` goes to a local file only.

## Behaviour

"Exists" in the Traces column means the behaviour is in the code today. "Open item" means a builder makes it true.

| AC | Traces | Given / when | Pass when | Fail when | Test |
|---|---|---|---|---|---|
| AC-1 | Exists: towels; open item: mutation check | even, half-dark and evenly dim paper; a room 30% darker with dry towels; a room 30% brighter with the config's first towel darkened to half | only the dark half counts as wet, in the right sections; the dry towels show 0 wet pixels; the darkened towel reads fully wet | even or dim paper reads wet, the wrong section is named, or a mutant of the light correction (M17 to M20) leaves the suite green | `tests/test_camwatch.py::test_uniform_paper_reads_dry`, `tests/test_camwatch.py::test_darkened_half_reads_wet`, `tests/test_camwatch.py::test_sections_report_where_the_wet_part_is`, `tests/test_camwatch.py::test_evenly_dimmer_towel_is_not_wet_in_one_picture`, `tests/test_camwatch.py::test_wet_against_dry_ignores_a_room_that_got_brighter`, `tests/test_watch.py::test_light_correction_in_a_darker_and_a_brighter_room` |
| AC-2 | Open item: zones.v1; Q3 | a zone partly outside the picture, one fully outside, one lying on the right border so it holds no pixel, and a `reference_patch` partly and fully outside | `zone_masks` raises `ConfigError` naming the zone or `reference_patch`, and each of the three callers reacts as its table row says, `towels.py` with one line and exit code 1 | an `IndexError`, a silently clipped zone, a watch that runs with a bad patch, or a message without the name | `tests/test_watch.py::test_zone_outside_or_empty_is_a_named_config_error`, `tests/test_watch.py::test_reference_patch_outside_is_a_named_config_error`, `tests/test_watch.py::test_bad_zone_ends_the_watch_with_a_logged_message`, `tests/test_viewer.py::test_bad_zone_is_shown_in_the_picture`, `tests/test_watch.py::test_bad_zone_ends_the_one_picture_proof_with_one_line` |
| AC-3 | Q4: dark picture | dark pictures while "light on" fails twice and then succeeds; and dark pictures while it fails 30 times | the command is sent three times, then the watch goes on with the next bright picture; in the second case exactly one alert is sent | the command is sent only once, the log says the light is on after a failure, or there is no alert or more than one | `tests/test_watch.py::test_failed_light_command_is_sent_again`, `tests/test_watch.py::test_light_that_keeps_failing_alerts_once` |
| AC-4 | Exists: watch; Q7 | sections turn wet in one sample, then in two; two zones whose names share a first letter both turn wet | a first-wet section needs two samples; its edge is named with the site's hint, and an inner section is "the middle"; the two zones send alerts with different keys, each holding the whole zone name | one sample is enough, the edge is wrong, or the keys are equal | `tests/test_camwatch.py::test_section_must_be_wet_twice_to_count_as_first`, `tests/test_camwatch.py::test_edge_section_names_its_edge_with_the_site_hint`, `tests/test_camwatch.py::test_inner_section_is_not_an_edge`, `tests/test_watch.py::test_first_wet_alert_keys_use_the_whole_zone_name` |
| AC-5 | watch-state.v1, not tested yet | a fake camera shows two dry samples, the watch object is rebuilt on the same folder, then the camera shows one towel half dark twice; and a second watch, started plainly, with `--reset` and with `--test`, on a folder whose lock is held | the phases go `waiting`, `armed`, `done`; the rebuilt watch starts in `armed`; `state.json` holds exactly the fields the table gives for each phase; the second watch prints one line, returns 0 and leaves every file as it was, and a new watch can start once the lock is released | a restart loses the phase, or a field is missing, extra or of another type, or a second watch writes or deletes anything | `tests/test_watch.py::test_watch_goes_from_waiting_to_done_across_a_restart`, `tests/test_watch.py::test_second_watch_on_the_same_folder_changes_nothing` |
| AC-6 | camera.v1 errors; Q1 | a closed control port; a loopback server that, after the login, closes, sends text that is not JSON, leaves the setting out, or sends it in another shape; a refusal code (`Ret`) that is a text with a line break; one that closes during `play`; a stream that times out; ffmpeg that ends with an error and the stream address in its error output; ffmpeg that leaves a truncated picture, an empty one, or sound of odd length | each raises `CameraError`, and the text is one line and holds neither the password, the stream address nor the reply | another exception type, `play` returning normally, or the password or address in the text | `tests/test_camera.py::test_closed_control_port_is_a_camera_error`, `tests/test_camera.py::test_malformed_control_replies_are_camera_errors`, `tests/test_camera.py::test_connection_lost_during_play_is_a_camera_error`, `tests/test_camwatch.py::test_camera_errors_never_carry_the_password`, `tests/test_camera.py::test_damaged_frame_is_a_camera_error`, `tests/test_camera.py::test_ffmpeg_failures_never_carry_the_address` |
| AC-7 | Exists: camera.v1 sound | known samples and test tones | the A-law bytes match the standard values, and a tone is found only at its own pitch | a byte differs, or another pitch counts | `tests/test_camwatch.py::test_sound_encodes_to_standard_alaw`, `tests/test_camwatch.py::test_tone_share_hears_its_own_tone_only` |
| AC-8 | config.v1 settings; Q11 | the password only in `.env`, with and without a byte-order mark; a config with a byte-order mark; no password; a config that is missing, not JSON, without `cameras`, with a 3-corner zone, or with an unknown `leak_watch.camera`; a `host` that ends in a line break; an `rtsp_url` with another scheme, and one that cannot be filled in; a config holding `NaN` or `1e999`; each of the five scripts started on a missing or invalid file; `towels.py`, `watch.py` and `view.py` started without `leak_watch` | the password and the marked config are read; every other case is a `ConfigError` or, for a started script, exactly one line and exit code 1; the line names the bad key and quotes no value | a traceback, exit code 0, more than one line, or a value from the config in the text | `tests/test_camera.py::test_env_file_with_a_byte_order_mark_is_read`, `tests/test_camera.py::test_bad_config_is_a_named_error_without_values`, `tests/test_camera.py::test_every_script_ends_with_one_line_on_a_bad_config`, `tests/test_watch.py::test_missing_leak_watch_or_password_ends_with_one_line`, `tests/test_viewer.py::test_missing_password_ends_with_one_line`, `tests/test_camwatch.py::test_password_comes_from_the_env_file_when_not_in_the_environment`, `tests/test_camwatch.py::test_missing_password_is_a_named_error` |
| AC-9 | config.v1 schema | `config.example.json`, and copies with a 3-corner zone, a `light` step without `on`, and a rule with no condition | the example is valid under `contracts/config.v1.json`; its rules pass `check_rule` in the existing integrator test, not in D's; each broken copy is invalid | the example is refused, or a broken copy is accepted | `tests/test_camera.py::test_example_config_matches_the_schema`, `tests/test_camera.py::test_schema_refuses_broken_configs`, `tests/test_camwatch.py::test_example_config_rules_are_valid` |
| AC-10 | rule.v1; open item: mutation check | readings under, equal to and over each limit; two rounds inside and after the cooldown; two different pictures; known sound samples | outputs run only on a match and outside the cooldown; an equal reading does not match; the default cooldown is 300 s; readings equal the definitions in rule.v1 | any mutant in the integrator's list for `rules.py` leaves the suite green | `tests/test_rules.py::test_equal_reading_does_not_match`, `tests/test_rules.py::test_second_round_inside_the_cooldown_is_quiet`, `tests/test_rules.py::test_input_readings`, `tests/test_camwatch.py::test_rule_runs_its_output_when_the_input_passes_the_condition`, `tests/test_camwatch.py::test_rule_does_nothing_when_the_input_stays_under_the_condition`, `tests/test_camwatch.py::test_rule_stays_quiet_during_its_cooldown`, `tests/test_camwatch.py::test_below_condition_matches_only_smaller_readings` |
| AC-11 | rule.v1 check; Q2 | rules with an unknown camera, input or output, no condition, or no name; without `then`; with a `light` step without `on` and a `volume` step without `level`; each other case in the `check_rule` list; a `beep` of 61 seconds, one at 4000 Hz, and a number that is not finite; `rules` that is not a list | each raises `ConfigError` naming that problem before any camera is read; `main` prints one line and returns 1 | a bad rule starts, another exception type, or a text that does not name the problem | `tests/test_rules.py::test_each_bad_rule_is_refused_by_name`, `tests/test_rules.py::test_rules_that_are_not_a_list_end_with_one_line`, `tests/test_camwatch.py::test_rule_with_an_unknown_output_is_refused_before_running` |
| AC-12 | Open item: rule.v1 outputs; Q9 | a matching rule whose first output raises `CameraError`, then one whose first output raises `KeyError`, then one whose alert returns an error text; the second output is `light` | the light is switched each time, the failure is printed once as `<do> failed: <error>`, there is no `did` line for the failed step, and the cooldown has started | the light is not switched, the process ends, or the failed step prints `did` | `tests/test_rules.py::test_failing_output_does_not_stop_later_outputs`, `tests/test_rules.py::test_failed_alert_is_logged_as_failed` |
| AC-13 | Open item: viewer-http.v1 security | `POST /stop` and `GET /live.jpg` with `Sec-Fetch-Site` set to `cross-site`, `same-site`, `same-origin`, `none` and absent; `GET /` under a foreign `Host`; `GET /live.jpg` with `Upgrade: websocket`, a foreign `Origin` and no `Sec-Fetch-Site`; `POST /stop` with a foreign `Origin`, with `Origin: null` and with the viewer's own `Origin` | the first two values, the foreign host, and the foreign and `null` origins get 403, take no picture, leave the viewer running and do not count as activity; the rest get 200 with `Cross-Origin-Resource-Policy: same-origin` | another site stops the viewer or triggers a picture, or the viewer's own page is refused | `tests/test_viewer.py::test_cross_site_requests_are_refused`, `tests/test_viewer.py::test_own_page_requests_are_served`, `tests/test_camwatch.py::test_viewer_refuses_a_request_under_another_sites_name`, `tests/test_camwatch.py::test_viewer_serves_its_own_address`, `tests/test_viewer.py::test_foreign_origin_and_websocket_are_refused` |
| AC-14 | Open item: viewer-http.v1 lifecycle; Q5 | one silent open connection; a page loaded twice; a picture that takes longer than the idle time; a picture that fails with `CameraError` and one with `FileNotFoundError`; `POST /stop`; no request for the idle time; a start with the port taken | `GET /` is answered within 5 s beside the silent connection; the page has no unload handler and a second load is served; after a slow or failed picture the viewer still answers the next `GET`, and the failure is a 200 picture; stop and idle each end the loop; the second start opens the page once and returns | the viewer hangs, ends on reload or after a slow or failed picture, stays up, or runs twice | `tests/test_viewer.py::test_silent_connection_does_not_block`, `tests/test_viewer.py::test_reload_keeps_the_viewer`, `tests/test_viewer.py::test_slow_or_failed_picture_keeps_the_viewer`, `tests/test_viewer.py::test_stop_and_idle_end_the_viewer`, `tests/test_viewer.py::test_second_start_hands_over` |
| AC-15 | Open item: neutral public tree; known limits | every file git would publish (`git ls-files -co --exclude-standard`; every file in the folder when it is not a git checkout), and one planted sample of each forbidden kind, built from parts so that the test file itself passes | Text files hold no drive path in any form (a drive letter and a colon before a slash, a backslash or a doubled backslash, or a one-letter root folder as Git Bash writes it) outside Program Files; no `/home/<name>` or `/Users/<name>` path and no network share path; no email address, meaning a name, an at sign and a domain, so a plain account name in LICENSE is fine; and no private address (10/8, 172.16/12, 192.168/16, 169.254/16, 100.64/10, and the IPv6 unique-local and link-local ranges) except the literal 192.168.0.50, written in the test. An address has four parts, so a version number such as 10.4.0 is not one. No file is a picture, video, sound or `.npy` file, judged by extension and by its first bytes. The same check function reports every planted sample. README tells the reader to copy `.env.example`, and its Limits section names the port, the light and the two-copies limit | any of these is found, a planted sample is missed, a file is not UTF-8 text, README still writes `.env` with `echo`, or a limit is missing | `tests/test_docs.py::test_published_files_hold_nothing_personal`, `tests/test_docs.py::test_the_check_reports_each_planted_sample`, `tests/test_docs.py::test_quick_start_copies_the_env_example`, `tests/test_docs.py::test_readme_names_the_known_limits` |

## Outcomes

| Dimension | Level | Row or n/a reason | AC |
|---|---|---|---|
| success | L3 | a matching rule runs its outputs, and quiet readings do nothing | AC-10 |
| invalid input | L3 | a missing or invalid config ends with one line that names the bad key | AC-8 |
| dependency fails | L3 | an unreachable camera or a malformed reply is one named error | AC-6 |
| timeout | L3 | a silent connection is dropped and the page still loads | AC-14 |
| crash mid-step | L3 | the watch resumes in the phase it had saved | AC-5 |
| concurrent actor | L3 | a second watch on the same folder changes nothing (AC-5), and a second viewer hands over to the first (AC-14) | AC-5 |
| duplicate or replay | L3 | a rule that still matches stays quiet during its cooldown | AC-10 |
| arrival channel | L3 | requests from the page, another site and another host name | AC-13 |
| performance or cost | L1 | one user on one PC, with a look every 30 or 60 seconds | - |
| security | L3 | no other website can stop the viewer, read a picture, or trigger one from a page; a redirect the user opens directly can trigger one | AC-13 |
| data and compatibility | L3 | the example config matches the frozen schema | AC-9 |
| operability | L3 | a hidden watch with a bad zone leaves the reason in its log | AC-2 |

## Approach

| Option | Verdict |
|---|---|
| Freeze the contracts here, one builder per seam, no shared files | chosen: builders cannot collide, and the integrator tests the joins |
| One builder does everything in order | rejected: safe but slower, and it repeats the unreviewed single-session spike |
| Rebuild on an existing camera platform | rejected for v1: the working parts are small; weigh it again for the second detector |

| Choice | Default | Why | Reversible by |
|---|---|---|---|
| Zone touching the border | allowed; any corner past it is refused | a clipped zone gives a wrong wet share without a word | one comparison in `zone_masks` |
| What a failing output may raise | any `Exception` | one bad step must never stop the later ones | narrowing the `except` |
| Cooldown when outputs fail | starts anyway, as today | a broken speaker must not cause an alert every round | moving one line |
| Cross-site check | all paths, not only `/stop` and `/live.jpg` | one check, no path to forget | one condition |
| Silent connection limit | 2 s | well under the 20 s idle limit | one constant |
| Schema file | `contracts/config.v1.json`, copied from this page and read by `config.load()`; `jsonschema==4.26.0` becomes a runtime dependency | one validator for the whole file instead of hand-written checks | replacing one call in `load()` |
| Second watch | exits with code 0 | the scheduled task restarts a watch that ends with an error, and this is not one | one return value |
| New tests | one new file per seam | builders never edit the same test file | merging files |

## Build plan

```mermaid
flowchart TD
    A["A zones and watch"] -->|zone_masks| C["C viewer"]
    A --> I["integrator"]
    B["B rules"] --> I
    C --> I
    D["D camera and config"] --> I
    E["E docs and wording"] --> I
    I -->|green gate| P["publish: main session"]
    P -.->|later, own spec| F["F second detector"]
```

**One shared working tree.** The repository has no commit yet, so there are no branches or worktrees. All builders work in the same folder at the same time:

- No builder runs `git add`, `git commit`, `git stash`, `git checkout`, `git restore`, `git reset` or `git clean`. Any of these can destroy another builder's work.
- Each builder edits only the files of their seam and writes tests only in their own `tests/test_<seam>.py`.
- There is nothing to merge. `tests/test_camwatch.py`, `tests/conftest.py` and this page belong to the integrator. So does any file not listed below: `config.example.json`, `CLAUDE.md`, `LICENSE`, `scripts/register-task.ps1`.

**Order.** A to E start together, and A delivers `zone_masks` first. Until then `watch.py` cannot be imported, so C's tests and `tests/test_camwatch.py` stay red. B, D and E do not wait: each runs its own test file alone.

| Seam | Files it owns | Codes against | Builds | ACs |
|---|---|---|---|---|
| A zones and watch | `towels.py`, `watch.py`, `tests/test_watch.py` | camera.v1, config.v1, watch-state.v1, notify.v1 | `zone_masks` with the patch check (Q3), and its use in `watch.py` and `towels.py` `main`; the lock on the run folder (Q10); the light retry (Q4); whole zone names in keys (Q7); one line for a missing `leak_watch` or password (Q11); the phase and light-correction tests | AC-1, AC-2, AC-3, AC-4, AC-5, AC-8 |
| B rules | `rules.py`, `tests/test_rules.py` | camera.v1, rule.v1, notify.v1 | the wider `check_rule` (Q2, Q11) with its number limits; one `try` per output step; a failed alert logged as failed (Q9); the tests that kill the surviving mutants | AC-10, AC-11, AC-12 |
| C viewer | `view.py`, `tests/test_viewer.py` | camera.v1, zones.v1, watch-state.v1, viewer-http.v1 | cross-site and `Origin` refusal, the resource-policy header, the silent-connection limit, no unload beacon, the idle time and picture messages (Q5), one line for a missing password (Q11), `zone_masks` instead of its own loop (`view.py:67`), neutral wording | AC-2, AC-8, AC-13, AC-14 |
| D camera and config | `camera.py`, `config.py`, `contracts/config.v1.json`, `requirements.txt`, `tests/test_camera.py` | camera.v1, config.v1 | every control-port failure as `CameraError`, `play` included (Q1); every ffmpeg failure too, with no address or password in any text; a `ConfigError` for an `rtsp_url` that cannot be filled in; the schema file and its check in `load()`; one line for a bad config in every script (Q11) | AC-6, AC-8, AC-9 |
| E docs and wording | `README.md`, `docs/DECISIONS.md`, `notify.py` docstring, `scripts/run-hidden.vbs` comment, `.env.example`, `.gitignore`, `.gitattributes`, `tests/test_docs.py` | every contract | see below | AC-15 |
| F second detector | its own module and its own work item | camera.v1, notify.v1 | not built now | none |

AC-7 exists and needs no builder. AC-2 and AC-8 span seams: each builder writes the tests named in their own file. AC-15 reads the whole tree, so its final result is the integrator's, after A to D are done.

**Rules for every builder**

- Write the test first and see it fail for the stated reason. Name the criterion in the test as `camwatch-v1/AC-n`.
- Tests use fakes, `tests/conftest.py` and loopback. They never touch a real camera and never send an alert: replace `alert`.
- A test that starts a script uses a temporary config whose camera address is loopback, and a time limit.
- No test reads or writes the real `run/` or `run-test/`: pass a temporary folder, or replace `HERE` or `RUN`. A test that starts a script must be one that ends before `run/` is touched.
- Seam D writes the schema file first, then changes `load()` in one save, because every other part loads it.
- Seam D: set the control port through `DVRIPCam.PORTS["tcp"]`. The library sends a keep-alive right after the login and reads its answer, so a fake server must answer both before the reply under test.
- A contract that turns out wrong stops the seam. Report it; do not edit another seam's file.

**Wording and docs**

| Where | Seam | Change |
|---|---|---|
| `view.py:3`, `view.py:37`, `view.py:40`, `view.py:47` | C | page title "camwatch live look", download name `camwatch.jpg`, and "run `python view.py`" instead of any shortcut |
| `view.py:9` | C | the stop line matches the new lifecycle |
| `docs/DECISIONS.md:15` (D4) and `docs/DECISIONS.md:17` (D6) | E | "the maintainer approved", and "a second detector" with no place named |
| `docs/DECISIONS.md` | E | new rows: D7, contracts frozen in this work item, revisit on a second camera brand; D8, settings checked against the schema at load, revisit when the extra dependency causes trouble |
| `notify.py:1` | E | "through TeleFi (a notification service)" |
| `scripts/run-hidden.vbs:11` | E | a neutral example script path with no drive letter |
| `README.md:78` | E | "copy `.env.example` to `.env` and edit it" |
| `README.md:48` | E | `--once` cannot find a `picture_change` limit, because the first look is always 0; run `python rules.py` and read the printed values |
| `README.md:104` and `README.md:139` | E | closing the page ends the viewer after 20 s; requests from other websites are refused |
| `README.md:106` | E | the parts table and commands match the code after A to D, with a link to the contracts here and `contracts/config.v1.json` in the table |
| `README.md:142`, Limits | E | one line each for the three known limits below |
| `README.md:134`, Security | E | add "any program or other user on this PC can read the picture and stop the viewer"; correct the last sentence of `README.md:140`: most dependencies are pinned, `telefi` and `pytest` are version ranges |
| `README.md:102` | E | how to stop the watch, as below; a second copy ends by itself |
| four files that start with a byte-order mark: `.env.example`, `.gitignore`, `.gitattributes` (E), `requirements.txt` (D) | E, D | saved as plain UTF-8 |

**Stopping the watch** (seam E, README). Ending the scheduled task leaves its Python process running. README gives both steps, in PowerShell:

```powershell
Disable-ScheduledTask -TaskName Camwatch_LeakWatch
Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" |
    Where-Object CommandLine -like '*watch.py*' |
    ForEach-Object { Stop-Process -Id $_.ProcessId }
```

README also says that this stops every Python process whose command line holds `watch.py`, that a stopped watch resumes from its saved phase, and that `Enable-ScheduledTask` turns the task back on. Without the task, Ctrl+C stops it.

**Seam F, the second detector.** It watches for an animal: a picture change together with microphone loudness, answered with light and sound to drive it away. Its work item comes first and must settle four things:

- how two inputs combine, because rule.v1 tests one input per rule;
- whether `picture_change`, a mean over the whole picture, can see a small animal, measured on real pictures;
- its own optional config key and its own folder under `run/`, so config.v1 and watch-state.v1 stay as they are;
- who controls the light when the leak watch runs on the same camera.

Only then are the steps it shares with the leak watch lifted out of `watch.py`.

**What the integrator checks**

1. Each builder changed only its own files. The criterion ids are then added to the matching tests in `tests/test_camwatch.py`.
2. `python -m pytest -q` is green, with every test named above present.
3. Mutation check: each mutant in the [probe](evidence/probe.md) (P2) is applied alone, and the suite goes red. A survivor goes back to seam A or B, unless it is shown to change nothing.
4. Live run on a real camera: `python camera.py check`, `python rules.py --once`, `python watch.py --test`. In the viewer: load, reload (still running), Stop (ends), load, close the page (ends within about 20 s).
5. A reviewer who built none of it repeats checks 2 to 4.

**Publish gate, main session only, in this order**

1. Stage every file that will be public, `rules.py`, `contracts/` and `docs/work/` included. `git status --short` then shows nothing unstaged or untracked.
2. Export the index to an empty folder (`git checkout-index -a --prefix=<folder>/`) and run the suite there.
3. Scan the export for personal data: AC-15's test, plus a search for the maintainer's private names and places. That word list stays outside the repository. Check that the export holds no picture or video.
4. Make one commit with the no-reply address.
5. Push publicly after the maintainer approves. A public push cannot be undone.

## Assumptions

Each row gives its basis (derived, assumed or confirmed) and kind (technical or intent). The intent rows A1 and A2 were confirmed on 2026-12-30. A7 to A15 record the decided questions; each can be reversed and names what would reopen it.

| Assumption | Observed | If violated |
|---|---|---|
| A1 (confirmed, intent): "outside the picture" includes a zone that is only partly outside | `towels.py:57` clips such a zone silently today | flag: revisit when a real towel must lie across the picture's edge |
| A2 (confirmed, intent): the cooldown still starts before the outputs run; only the skipped outputs were the defect | `rules.py:118` sets it before the loop | flag: revisit when a failed output should be tried again before the cooldown ends |
| A3 (derived, technical): the viewer must react to a bad zone without ending | `view.py:63` already shows camera errors as a picture | keep: any visible message satisfies AC-2 |
| A4 (derived, technical): current browsers send `Sec-Fetch-Site` to a loopback address | `view.py:96` keeps the `Host` check for clients that do not send it | keep: the `Origin` check covers WebSockets and older browsers |
| A5 (derived, technical): a test can choose the control port | `camera.py:129` passes no port, so the library's own port table decides | keep: replace the library class with a fake that has the same methods |
| A6 (derived, technical): the towel zones need only the config and the picture shape | `towels.py:24` reads them once at import | refuse: a zone set that changes while running needs a new contract |
| A7 (assumed, technical), Q1: any exception on the control connection means the camera failed | `camera.py:135` catches two types today | flag: revisit when a bug in our own code is reported as a camera failure |
| A8 (assumed, technical), Q2: rules are checked in `check_rule`, not by the schema at load | `rules.py:81` is the one place rules are refused | flag: revisit when the two lists of step fields differ |
| A9 (assumed, technical), Q3: a bad `reference_patch` stops the watch | `watch.py:71` builds the patch with no check | flag: revisit when a site has no dry patch to mark |
| A10 (assumed, technical), Q4: a failed "light on" is a failed grab | `watch.py:190` marks the light on before the command | flag: revisit when the retries disturb a camera |
| A11 (assumed, technical), Q5: idle counts from the end of a request | `view.py:108` sets the time at the start | flag: revisit when a viewer stays up with no page open |
| A12 (assumed, technical), Q7: the whole zone name fits in the alert key | `watch.py:142` uses the first letter; the alert library cuts keys at 200 characters | flag: revisit when a zone name is longer than 100 characters |
| A13 (assumed, technical), Q9: a failed alert is a failed output | `rules.py:59` prints the error and returns normally | flag: revisit when an alert that is only stored for later counts as failed |
| A14 (assumed, technical), Q11: ending the process while `config.py` is imported is fine | `config.py:58` loads at import, and every script imports it first | flag: revisit when another program imports these modules |
| A15 (assumed, technical), Q10: the run folder is on a local disk, where the operating system's file lock works | `watch.py:221` puts it beside the code | flag: revisit when the folder moves to a network share |

## Decisions on the open questions

Decided on 2026-12-30. "Seen" means reproduced in the [probe](evidence/probe.md); "read" means found in the code only.

| # | What the code does today | Decision | Seam | Criterion |
|---|---|---|---|---|
| Q1 | Seen: a malformed control-port reply raises `KeyError`, `TypeError`, `IndexError` or a JSON error, and `play` reports success after the connection is lost | every one is a `CameraError` | D | AC-6 |
| Q2 | Seen: `check_rule` accepts a rule without `then` and a `light` step without `on` | refused by name, `volume` without `level` too | B | AC-11 |
| Q3 | Seen: a `reference_patch` outside the picture makes every towel read 0% wet, so the watch never fires | a named `ConfigError`, checked with the zones | A | AC-2 |
| Q4 | Seen: a failed "light on" is never sent again | sent again on the next round, with the existing alert after 30 failures | A | AC-3 |
| Q5 | Seen: a picture slower than 20 s ends the viewer | the idle time does not run while a request is served | C | AC-14 |
| Q7 | Read: two zones with the same first letter share an alert key | keys use the whole zone name | A | AC-4 |
| Q9 | Read: `did notify` is printed after a failed alert | a failed output is logged as failed only | B | AC-12 |
| Q11 | Seen: a missing `config.json` ends every script with a traceback | one line and exit code 1 | D for the file; A, B and C for their own part | AC-8, AC-11 |
| Q10 | Seen in the design review: several copies of `watch.py` ran on one folder, because ending the scheduled task leaves its Python process alive | a lock on the run folder; a second copy ends at once. `rules.py` stays a known limit | A | AC-5 |

### Known limits, not in v1

| # | Limit | What brings it back |
|---|---|---|
| Q6 | The viewer takes any program on its port for a running viewer and opens the page on it | another program is found on the viewer's port |
| Q8 | The watch switches the camera light on in the dark and never off again | a light left on disturbs someone, or the second detector shares the light |
| Q10 | Nothing stops two copies of `rules.py` started by hand | two copies are found running, or the second detector runs beside the watch |

## To consider

| Finding | Where it goes |
|---|---|
| Replacing `state.json` can fail with `PermissionError` on Windows while the viewer has it open. The window is very short. | backlog: retry the replace once, when it is first seen |

## Probe

[evidence/probe.md](evidence/probe.md): the suite run, the mutation baseline and the reproduced defects, 2026-12-30.

## Changes since baseline

This item has a baseline, so its build amendments are listed here (work-item standard, "An item with a baseline").
Stage `implement` is in the first published commit. Stage `qa` came from the checks after it. "Maintainer's session" is the session that ran the build.

| Date | Kind | Stage | Change | Why (what exposed it) | Who asked | Test |
|---|---|---|---|---|---|---|
| 2026-12-30 | correction | implement | rule.v1: `check_rule` also refuses a `name` that is not text, a `notify` `title` that is not text and a `loud` that is not true or false | these passed the check and failed later, or switched an alert to loud by accident (`"false"` counts as true) | maintainer's session | `tests/test_rules.py::test_each_bad_rule_is_refused_by_name` |
| 2026-12-30 | correction | implement | watch-state.v1, dark picture: `light(True)` that returns `False` is a failed attempt, like a refused command | the camera can accept the command and leave the light off | maintainer's session | `tests/test_watch.py::test_failed_light_command_is_sent_again`, `tests/test_watch.py::test_light_that_keeps_failing_alerts_once` |
| 2026-12-30 | correction | qa | watch-state.v1, dark picture: a light that goes off again is switched on again | after one success "light on" was never sent again while the pictures stayed dark | maintainer's session | `tests/test_watch.py::test_light_that_goes_off_again_is_switched_on_again`, `tests/test_watch.py::test_dark_pictures_with_the_light_on_alert_once_at_30` |
| 2026-12-30 | correction | implement | the watch checks the password before it takes the lock or deletes anything | `--reset` with no password would have deleted the last run and then ended | maintainer's session | `tests/test_watch.py::test_missing_password_ends_the_watch_with_one_line` |
| 2026-12-30 | scope added | implement | rehearsal: `watch.py --test` logs each alert as `notify (test, not sent): ...` and sends none | a rehearsal must not send real phone alerts | maintainer's session | `tests/test_watch.py::test_rehearsal_logs_its_alerts_and_sends_none`, `tests/test_watch.py::test_normal_watch_sends_its_alerts` |
| 2026-12-30 | correction | implement | the viewer keeps one set of zone masks per picture size | zones.v1 allows masks to be kept only while the picture shape stays the same | maintainer's session | `tests/test_viewer.py::test_picture_of_another_size_gets_its_own_zone_masks` |
| 2026-12-30 | correction | implement | viewer-http.v1: only a missing `Sec-Fetch-Site`, `same-origin` and `none` pass; any other value, unknown ones included, is refused | a list of refused values lets a new value through | maintainer's session | `tests/test_viewer.py::test_cross_site_requests_are_refused`, `tests/test_viewer.py::test_own_page_requests_are_served` (no test sends an unknown value) |
| 2026-12-30 | correction | implement | viewer-http.v1: a foreign request is refused with 403 before its method is looked at, so it never gets 501; an accepted request for an unknown path gets 404 | the refusal must hold for every method and path | maintainer's session | `tests/test_viewer.py::test_cross_site_requests_are_refused` (the `OPTIONS` case), `tests/test_viewer.py::test_unknown_path_is_not_found` |
| 2026-12-30 | correction | qa | the viewer prints nothing when the page closes its connection early (`ConnectionError`); every other error is still printed | closing the page during a picture printed a traceback | maintainer's session | `tests/test_viewer.py::test_page_closed_during_a_picture_is_silent`, `tests/test_viewer.py::test_other_errors_are_still_printed` |
| 2026-12-30 | correction | qa | a test pins that the viewer listens on `127.0.0.1` only | the contract said so and no test would have noticed a change | maintainer's session | `tests/test_viewer.py::test_only_this_pc_can_connect` |
| 2026-12-30 | correction | qa | the viewer's address reuse is off on Windows only | on Windows reuse lets two viewers bind one port; on other systems a quick restart needs it | maintainer's session | `tests/test_viewer.py::test_second_start_hands_over` (Windows; the other branch has not run) |
| 2026-12-30 | correction | implement | camera.v1: `play` sends on the socket itself and checks the connection before it sends Stop | the library hides a lost connection, and the last sends into a closed one still succeed | maintainer's session | `tests/test_camera.py::test_connection_lost_during_play_is_a_camera_error`, `tests/test_camera.py::test_play_stops_soon_after_the_connection_is_lost`, `tests/test_camera.py::test_play_ends_normally_while_the_camera_sends_its_own_sound` |
| 2026-12-30 | correction | qa | camera.v1: `play` cancels the library's keep-alive timer once the camera has accepted the talk Claim | on a sound longer than the interval, the timer read and wrote on the connection `play` was using | maintainer's session | `tests/test_camera.py::test_beep_longer_than_the_keep_alive_interval` |
| 2026-12-30 | correction | implement | camera.v1: a light mode that is not text, or a volume that is not a whole number, is a `CameraError` | a reply of the wrong type was returned as if it were a reading | maintainer's session | `tests/test_camera.py::test_malformed_control_replies_are_camera_errors` (light mode; no test sends a wrong volume) |
| 2026-12-30 | correction | qa | `config.printable()` is the one function that escapes control characters | `rules.py` and `towels.py` had their own versions, and the one in `rules.py` doubled a backslash | maintainer's session | `tests/test_rules.py::test_control_characters_in_a_rule_name_are_printed_escaped`, `tests/test_rules.py::test_backslash_in_a_rule_name_is_printed_once`, `tests/test_watch.py::test_control_characters_in_a_name_stay_on_one_log_line` |
| 2026-12-30 | correction | implement | config.v1: an `env_file` that cannot be read as UTF-8 text is a `ConfigError` | a folder or a damaged file ended with a traceback | maintainer's session | `tests/test_camera.py::test_missing_password_names_the_keys_not_the_values` |
| 2026-12-30 | correction | implement | config.v1: the placeholders of `rtsp_url` are checked when a `Camera(...)` is made, not in `load()` | the address is filled in there, and a camera nobody uses should not stop the others | maintainer's session | `tests/test_camera.py::test_address_that_cannot_be_filled_in_is_a_config_error`, `tests/test_camera.py::test_address_is_filled_in_once` |
| 2026-12-30 | correction | implement | AC-15: the leak scan counts a file with NUL bytes as "not text", skips `__pycache__` and `.pytest_cache` outside a git checkout, and does not take regex text for a drive path | UTF-16 text decoded as UTF-8 and hid its content; the test run itself makes the cache folders; the scan reported its own patterns | design review, note 1; maintainer's session | `tests/test_docs.py::test_the_check_reports_each_planted_sample`, `tests/test_docs.py::test_outside_a_checkout_every_file_but_the_caches_is_scanned`, `tests/test_docs.py::test_the_check_accepts_harmless_text` |
| 2026-12-30 | correction | qa | wrong use of `towels.py` or `camera.py beep` ends with a usage text or one line that names the problem | a missing argument, an unreadable picture or a bad length ended with a traceback | maintainer's session | `tests/test_watch.py::test_one_picture_proof_without_arguments_shows_its_usage`, `tests/test_watch.py::test_unreadable_picture_ends_the_one_picture_proof_with_one_line`, `tests/test_camera.py::test_bad_beep_length_is_a_usage_error` |
| 2026-12-30 | correction | qa | tests pin the watch limits: 15% dry, 35% wet, brightness 100, 14 days, 30 failed grabs | the contract gave the numbers and no test held them | maintainer's session | `tests/test_watch.py::test_wet_or_missing_towels_keep_the_watch_waiting`, `tests/test_watch.py::test_watch_fires_from_35_percent_wet`, `tests/test_watch.py::test_watch_expires_after_14_days_with_an_alert`, `tests/test_watch.py::test_watch_still_looks_just_before_14_days`, `tests/test_watch.py::test_good_picture_resets_the_failure_count` |
| 2026-12-30 | correction | qa | tests pin the camera's refusals, the alert key and `notify.py` | none of the three had a test | maintainer's session | `tests/test_camera.py::test_refusals_are_named_camera_errors`, `tests/test_rules.py::test_alert_key_differs_per_rule_and_per_minute`, `tests/test_notify.py::test_loud_sets_the_severity_and_success_returns_none`, `tests/test_notify.py::test_failed_alert_returns_the_error_text` |
| 2026-12-30 | correction | qa | known limit, not fixed: two alerts from one rule in the same minute share a key; the second is dropped but logged as sent | the key holds the rule's name and the minute (`rules.py`, `do_notify`) | maintainer's session | none: known limit, closed by [camwatch-v2](../camwatch-v2/README.md) |
| 2026-12-30 | correction | qa | known limit, not fixed: `camera.py volume` with a non-ASCII digit such as a superscript two passes the check and ends with a traceback | `str.isdigit` accepts digits that `int` refuses | maintainer's session | none: known limit, closed by [camwatch-v2](../camwatch-v2/README.md) |
| 2026-12-30 | correction | qa | known limit: Linux and macOS are untested, the file lock and the address-reuse branch included | every run was on Windows 11 | maintainer's session | none: no such machine in the build |
