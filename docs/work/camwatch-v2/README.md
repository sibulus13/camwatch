---
id: camwatch-v2
type: feature
standard: 3
tier: T2
risk: [contract, security, concurrency, removal]
status: draft
touches: [devices, inputs, rules, outputs, runtime, viewer, docs]
layers: {architecture: none, component: none, functional: none, data: none}
created: "2026-12-30"
owner: maintainer
---
# camwatch v2: one runtime

```mermaid
flowchart LR
    dev["devices"] -->|"picture,<br/>sound"| inp["inputs"]
    inp -->|reading| run["runtime"]
    trig["trigger"] -->|moment| run
    run -->|state| view["viewer"]
    run -->|event| out["outputs:<br/>alert, switch,<br/>tone, video"]
```

## Purpose

v1 proved every function on a real camera. Its shape did not keep up: it has two loops, and the leak watch is a special case beside the rules ([probe](evidence/probe.md), P1).
v2 has one loop and one kind of rule. A rule has a **start** and a **stop**, so an action can last, such as a time-lapse from the first dry picture to the leak.
The leak watch, a deterrent for an unattended room and the next use case are then settings, not code.

**For the maintainer:** one question is open, at [Open question](#open-question). The choices made for you are in [Defaults](#defaults). The rest of the page is for builders.

## Goals and non-goals

- Goal: one runtime loop; no code that knows about leaks outside the wetness input.
- Goal: each part has one job and is replaceable behind a frozen contract.
- Goal: a new device family is one new file and its `type` in the config.
- Goal: everything v1 settled still holds: named errors, no secrets in any text, one copy per folder, a silent rehearsal, viewer-http.v1.
- Non-goal: a smart home platform. Non-camera devices come through a bridge to one, when the first is needed.
- Non-goal: object recognition, video streaming, a settings page.

## User path

```mermaid
flowchart TD
    A["write config.json"] --> B["read: see every value"]
    B -.->|problem| A
    B -->|"limits chosen"| C["rehearse: nothing sent"] -->|"steps right"| D["run"]
    D -->|any time| E["view: live look"]
    D -->|"rules done, stop, or 14 days"| F["ended"]
```

Every command is `python -m camwatch <command>`:

| Command | Does | Ends |
|---|---|---|
| `run` | runs or resumes the rules | table in [runtime.v1](#runtimev1) |
| `read` | reads every input twice, `every_s` apart, and prints the values; no output, no state, no lock | after the second round |
| `rehearse` | takes every rule once through start and stop | by itself |
| `stop` | asks the running copy to end, waits up to 90 s | 0 when it has ended or none ran, 1 when it is still busy |
| `reset` | sets the saved state aside, so every rule starts again; episode folders stay | at once |
| `view` | the live look | Stop button, or 20 s after the page closes |
| `device <name> <verb>` | v1's camera commands by hand: `status`, `switch on\|off`, `volume`, `beep`, `snapshot`, `check` | after the verb |

## What already exists

Searched the repository root for each role: v2 moves working code and rewrites only the loops.

| Role | v1 | v2 |
|---|---|---|
| Camera commands and stream | `camera.py` | moved into two device adapters |
| Settings, secrets, escaping | `config.py` | moved; read once by the entry point instead of at import |
| Wetness, zones, marks | `towels.py`, and three functions in `watch.py` | moved into the wetness input |
| Rule checks, readings, steps | `rules.py` | split into checks, inputs and outputs |
| Lock, atomic state file, log | `watch.py` | moved into the run folder part |
| Two loops, two triggers | `rules.py`, `watch.py` | replaced by one loop and one trigger |
| Viewer | `view.py` | moved; loses its import of the leak watch |

### Adopt or build

Surveyed on 2026-12-30; sources, dates and health are in the [probe](evidence/probe.md), P3.

| Component | Verdict | Why |
|---|---|---|
| Whole tool: [Home Assistant](https://www.home-assistant.io/docs/automation/trigger/) with [icsee-ptz](https://github.com/dbuezas/icsee-ptz) | **build now, bridge later**; see the open question | Its documentation covers rules, alerts, and this camera family's light, volume and speaker. It would leave only the wetness check and the time-lapse to write. The price is a [virtual machine](https://www.home-assistant.io/installation/windows/) that is always on, for one camera and two rules |
| Whole tool: [Frigate](https://docs.frigate.video/) | not adopted | made for recognizing objects; needs Docker, and Windows is not officially supported; no comparison with a dry picture |
| Flow engine: [Node-RED](https://nodered.org/docs/user-guide/concepts) | not adopted | joins parts well, but the camera control and the wetness check would still be ours, plus a second runtime |
| Rule vocabulary | **adopt** Home Assistant's: trigger, `above`, `below`, action; a start during a run is ignored | known words, and rules can move there later |
| Recording that follows an event | **adopt** Frigate's idea: it starts and ends with the event | that is the start and stop pair |
| Settings check, video, alerts | **keep** `jsonschema`, `imageio-ffmpeg`, `telefi` | in use since v1 |
| Other devices | **bridge**: one `home_assistant` device type over its [REST interface](https://contributors.home-assistant.io/core/internals/rest-api/), built when the first such device exists | one adapter instead of one per brand |

**The honest reading:** a person who already runs Home Assistant should use it with icsee-ptz, and needs from camwatch only the wetness check. camwatch stays a separate tool because it is small, runs directly on a Windows PC and is proven on this camera.
**The limit on building:** a third device family, a second home, or a wish for a settings page means moving the rules to Home Assistant instead of growing this tool.

## Parts

All code is in one package folder, `camwatch/`, beside the v1 files until the switch-over.

| Part | File | One responsibility |
|---|---|---|
| Contracts | `contracts.py` | the shared types and errors on this page; no behaviour |
| Settings | `config.py` | read and check the config file; fetch secrets |
| Adapter lookup | `adapters.py` | find the file named by a `type` |
| Devices | `devices/<type>.py` | talk to one family of devices |
| Samples | `samples.py` | picture and sound arithmetic: brightness, test tone |
| Inputs | `inputs.py` | turn a device's picture or sound into one number |
| Wetness | `wetness.py` | the wetness input: zones, dry reference, first wet edge |
| Rule check | `rules.py` | refuse a rule that cannot work, before anything runs |
| Trigger | `trigger.py` | decide start and stop from matches and time; touches nothing |
| Outputs | `outputs.py` | do one step: notify, switch, beep, volume, snapshot, timelapse |
| Channels | `channels/<type>.py` | deliver one message |
| Run folder | `runfolder.py` | the lock, the state file, the stop request |
| Runtime | `runtime.py` | the one loop: when to look, and in which order things happen |
| Viewer | `view.py` | show the live picture and the state; never write them |
| Commands | `__main__.py`, `by_hand.py` | the command line; `by_hand.py` drives one device by hand |

**Who may import whom.** Every part may import `contracts.py`. Only `__main__.py` calls `config.load`; the others get their settings as arguments. `trigger.py` imports nothing else. Inputs and outputs never import each other, `runtime.py` or an adapter. `view.py` never imports `runtime.py`.

### Not abstracted, on purpose

| Left out | Why |
|---|---|
| Plugin registry, entry points | the folder listing is the list of types |
| Adapter files for inputs and outputs | each is a short function; two tables are easier to read than ten files |
| Async framework, threads | looks are seconds long and at least 5 s apart; one at a time is enough |
| Database, message bus | one writer, one small JSON file |
| Expression language for conditions | `any`, `all`, `above` and `below` cover both use cases |
| Common base class for devices | a device is any class that keeps device.v1 |
| Several switches on one device | no such device yet; two device entries do it |

## Contracts

Versions are names on this page, except `version` in config.v2 and state.v2. The types below are the whole of `camwatch/contracts.py`; they freeze when this item is locked.

```python
class ConfigError(RuntimeError): ...    # settings are wrong: the program ends with one line
class DeviceError(RuntimeError): ...    # v1's CameraError: a device did not answer or refused
class ChannelError(RuntimeError): ...   # a message was not delivered
class NoReading(RuntimeError): ...      # the device answered, but nothing can be judged (a dark picture)

Moment = Literal["none", "start", "look", "finding", "stop"]

@dataclass(frozen=True)
class Finding:                          # something an input noticed, reported once per episode
    key: str                            # unique within the episode, for example the zone name
    text: str

@dataclass(frozen=True)
class Reading:
    value: float                        # the one number the conditions test
    text: str                           # the same for a person: "A 3% wet, B 40% wet"
    picture: np.ndarray | None = None   # uint8 RGB with the input's marks drawn; None for sound
    findings: tuple[Finding, ...] = ()

@dataclass
class Memory:                           # one per rule and input
    saved: dict                         # JSON values; kept across a restart, emptied when an episode ends
    fresh: dict                         # any values; gone after a restart
    folder: Path | None                 # the episode's folder; None while the rule is idle

@dataclass(frozen=True)
class Event:
    rule: str
    moment: Moment
    at: datetime                        # with its UTC offset, like every time in v2
    started_at: datetime
    folder: Path                        # the episode's folder; run/snapshots for a rule without a stop
    pictures: dict[str, np.ndarray]     # device name -> the marked picture judged in this look, if any
    text: str                           # the message for a person
    key: str                            # the same event always has the same key
```

**Text rule, from v1, for every error, log line and message:** one line, control characters escaped, and never a secret, a stream address, a library's own error text or a config value other than a name.

### device.v1

Producer: `camwatch/devices/<type>.py`, class `Device`. Consumers: inputs, outputs, `by_hand.py`.

```python
class Device:
    capabilities: ClassVar[frozenset[str]]      # a subset of the method names below
    def __init__(self, name: str, entry: dict, secret: Callable[[str], str]) -> None
    def picture(self) -> np.ndarray             # float32 RGB, height x width x 3, 0-255
    def listen(self, seconds: float) -> np.ndarray      # int16 mono, 8000 samples per second
    def switch(self, on: bool | None = None) -> bool    # its on/off output; None only reads; returns the state read back
    def volume(self, level: int | None = None) -> int   # 0-100; None only reads
    def play(self, pcm: np.ndarray) -> None     # int16 mono, 8000 per second; blocks for its length
```

- A class has exactly the methods it declares. The rule check guarantees that no other is called.
- The constructor checks its own keys of the device entry, raises `ConfigError` naming the bad key, and uses no network. `secret(variable)` returns a secret by its variable name.
- Any failure to reach or command the device is a `DeviceError` that starts with the device's name. Limits: 60 s for a picture, `seconds` plus 60 s for sound, 10 s for one control reply.
- `switch` is the camera's white light on a camera, and the socket on a plug.

| Type | Capabilities | Keys of its entry |
|---|---|---|
| `rtsp` | `picture`, `listen` | `rtsp_url` (required, v1's placeholder rule), `host`, `user`, `password_var` |
| `xiongmai` | all five; its stream code is the `rtsp` adapter's | `host` (required), `user`, `password_var`, `rtsp_url` |
| `home_assistant`, not built | `switch` first | one entity and a token variable; its own small work item |

`adapters.py` finds a type, for devices and for channels:

```python
def types(kind: Literal["devices", "channels"]) -> list[str]    # module names in that package folder
def adapter(kind: str, type_name: str) -> type                  # its class Device or Channel
```

A name that is not in `types()` is never imported: `ConfigError`, naming the known types. So is an adapter whose library is not installed, naming the library. A site installs only what its types need.

### input.v1

Producer: the table `INPUTS` in `inputs.py`. Consumers: `runtime.py`, `view.py`, `rules.py`.

```python
@dataclass(frozen=True)
class Input:
    needs: frozenset[str]                                   # capabilities of its device
    check: Callable[[dict], list[str]]                      # problems in its settings, as texts
    read: Callable[[Device, dict, Memory], Reading]         # raises DeviceError, NoReading or ConfigError; writes no file
    begin: Callable[[Memory], None] = nothing               # an episode starts: keep what was just judged

INPUTS: dict[str, Input]
```

| Type | `value` | Settings | Needs |
|---|---|---|---|
| `sound_level` | root mean square of the sound, 0-32767 | `seconds`, over 0 to 60, default 3 | `listen` |
| `brightness` | mean brightness, 0-255 | none | `picture` |
| `picture_change` | mean absolute brightness change since this rule's previous look; the first is 0 | none | `picture` |
| `wetness` | wet share of the wettest zone, 0-1 | v1's `zones`, `reference_patch`, `edge_hints`; zone names follow the name pattern below | `picture` |

**`wetness`:**

- **Before an episode** (`folder` is `None`) it judges each zone against its own brightest paper, as v1 does while waiting. A zone whose median brightness is 100 or less holds no towel and counts as 1. So `below: 0.15` means "every zone is there and dry".
- **`begin`** saves the grey picture of the last `read` as `reference.npy` in the episode's folder.
- **During an episode** it compares with that reference, corrected by the reference patch. `above: 0.35` means "some zone is wet enough".
- **Findings:** the first wet section of each zone, with v1's rule (over half wet in this look and the one before) and its edge text. The section is kept in `saved`, so the marked picture outlines it after a restart too.
- **A dark picture** (mean under 15) raises `NoReading`. It must never read as wet.
- **A zone or patch that does not fit the picture** raises `ConfigError`, as v1's zones.v1.

### rule.v2

Producer: `rules` in the config. Consumers: `rules.py`, `trigger.py`, `runtime.py`.

A condition tests one input, or a list under `any` or `all`. `above` and `below` are strict, and with both, both must hold. Every list is read in full at each look.

| Key | Meaning | Default |
|---|---|---|
| `name` | unique, ignoring case | required |
| `start` | the condition that starts it; `samples` looks in a row | required, 1 |
| `stop` | the condition that ends it, with its own `samples`; or `after_s`, seconds since the start; or both, whichever comes first | none: the rule fires and is over |
| `at_start` | steps to run once at the start | `[]` |
| `during` | steps that last from start to stop: `timelapse` | `[]` |
| `at_finding` | steps to run for each new finding | `[]` |
| `at_stop` | steps to run once at the end | `[]` |
| `every_s` | time between looks, 5 or more | `runtime.every_s` |
| `cooldown_s` | quiet time before it may start again: from the stop, or from the start of a rule without one | 300 |
| `repeat` | `false`: done after one time | `true` |
| `enabled` | `false`: checked, not run | `true` |

```mermaid
stateDiagram-v2
    direction LR
    [*] --> idle
    idle --> idle: no match, cooldown,<br/>or fired without a stop
    idle --> active: start
    active --> active: look, or failed look
    active --> idle: stop, repeat true
    active --> done: stop, repeat false
    idle --> done: fired without a stop,<br/>repeat false
```

`trigger.py` is the only place that decides a moment. It reads no clock, file or device.

```python
@dataclass
class Progress:
    phase: Literal["idle", "active", "done"] = "idle"
    streak: int = 0                     # looks in a row that matched; not saved
    started_at: datetime | None = None
    quiet_from: float | None = None     # monotonic; not saved, so a restart clears the cooldown

def matches(condition: dict, values: dict[str, float]) -> bool
def step(rule: dict, progress: Progress, matched: bool | None, now: datetime, clock: float) -> Moment
```

`matched` is `None` for a failed look, which leaves the streak alone. "Confirmed" means: this look matched, and the streak has reached `samples`. The first row that fits applies:

| Phase | Look | Moment | New phase |
|---|---|---|---|
| done | any | `none` | done |
| idle | not confirmed, or inside the cooldown | `none` | idle |
| idle | confirmed, rule without `stop` | `start` | idle, or done with `repeat: false` |
| idle | confirmed | `start` | active, streak 0 |
| active | confirmed, or `after_s` has passed, even on a failed look | `stop` | idle, or done with `repeat: false` |
| active | failed | `none` | active |
| active | any other | `look` | active |

The streak also counts during the cooldown. This table gave the same phases as v1's leak watch on 20,000 random sequences ([probe](evidence/probe.md), P2).

**Refused at start** by `rules.check(config)`, before any device object is made. One `ConfigError` names the rule and the problem:

- an unknown input, device, channel, step or type;
- a missing capability, such as `rule 'deterrent': 'beep' needs 'play', which device 'door' (rtsp) does not have`; inputs are checked the same way;
- a step in the wrong list: only `timelapse` goes in `during`, and it goes nowhere else;
- `timelapse` in a rule whose device lacks `picture`;
- two rules with one name; a number that is not finite; every v1 limit on steps.

### output.v1

Producer: the table `OUTPUTS` in `outputs.py`. Consumer: `runtime.py`, `rules.py`.

```python
@dataclass(frozen=True)
class Output:
    target: Literal["device", "to"]                     # the step's key that names a device or a channel
    needs: frozenset[str]                               # capabilities of that device
    lasts: bool                                         # True: belongs in `during`
    outside: bool                                       # True: acts outside this PC, so a rehearsal only logs it
    check: Callable[[dict], list[str]]                  # problems in the step's own keys, unknown keys included
    run: Callable[[dict, Event, Device | Channel], str | None]  # raises on failure; may return a line for later messages

OUTPUTS: dict[str, Output]
```

| `do` | Keys | Needs | Does |
|---|---|---|---|
| `notify` | `to`, `title` (default: the rule's name), `loud` (true) | a channel | sends `event.text` |
| `switch` | `device`, `on` | `switch` | switches it; a state read back that differs is a failure |
| `beep` | `device`, `seconds` (2, at most 60), `hz` (1000, under 4000) | `play` | plays a tone |
| `volume` | `device`, `level` 0-100 | `volume` | sets the speaker |
| `snapshot` | `device` | `picture` | takes a **new** picture and saves it in `event.folder` |
| `timelapse` | `device`, `fps` (4), `max_frames` (240) | `picture` | called at start, at every look and at stop |

**`timelapse`** saves one frame at each call in `<folder>/frames/`, numbered after the last file there. It uses `event.pictures` for its device, or takes a picture when there is none, with the time and the time since the start as caption. At stop it builds `<folder>/timelapse.mp4`, thinned to `max_frames`, within 300 s, and returns `Video: <path>`. A failed build keeps the frames.

### channel.v1

Producer: `camwatch/channels/<type>.py`, class `Channel`. Consumers: `outputs.py`, and `runtime.py` for its own alerts.

```python
class Channel:
    def __init__(self, name: str, entry: dict, secret: Callable[[str], str]) -> None    # ConfigError; no network
    def send(self, title: str, text: str, key: str, loud: bool) -> None                 # raises ChannelError
```

A repeated `key` may be dropped by the channel. Types: `telefi` (v1's `notify.py`) and `log`, which writes the message to the runtime's log. A rehearsal replaces every channel with `log`.

### config.v2

Producer: the person who sets up the site. Consumer: `config.py`. The schema becomes `contracts/config.v2.json`:

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "camwatch config.v2",
  "type": "object",
  "required": ["version", "runtime", "devices", "channels", "inputs", "rules"],
  "additionalProperties": false,
  "properties": {
    "version": { "const": 2 },
    "env_file": { "type": "string", "default": ".env" },
    "runtime": {
      "type": "object",
      "required": ["channel"],
      "additionalProperties": false,
      "properties": {
        "channel": { "type": "string", "description": "a key of channels, for the runtime's own alerts" },
        "every_s": { "type": "number", "minimum": 5, "default": 30 },
        "failed_looks": { "type": "integer", "minimum": 1, "default": 30 },
        "max_days": { "type": "number", "exclusiveMinimum": 0, "maximum": 365, "default": 14 }
      }
    },
    "viewer": {
      "type": "object",
      "required": ["input"],
      "additionalProperties": false,
      "properties": {
        "input": { "type": "string", "description": "a key of inputs whose device has pictures" },
        "port": { "type": "integer", "minimum": 1024, "maximum": 65535, "default": 8765 }
      }
    },
    "devices": { "$ref": "#/$defs/typed", "minProperties": 1 },
    "channels": { "$ref": "#/$defs/typed", "minProperties": 1 },
    "inputs": {
      "$ref": "#/$defs/typed",
      "minProperties": 1,
      "additionalProperties": { "required": ["device"], "properties": { "device": { "type": "string" } } }
    },
    "rules": { "type": "array", "minItems": 1, "items": { "$ref": "#/$defs/rule" } }
  },
  "$defs": {
    "name": { "type": "string", "pattern": "^[A-Za-z0-9](?:[A-Za-z0-9 _-]{0,62}[A-Za-z0-9])?$" },
    "typed": {
      "type": "object",
      "propertyNames": { "$ref": "#/$defs/name" },
      "additionalProperties": {
        "type": "object",
        "required": ["type"],
        "properties": { "type": { "type": "string", "pattern": "^[a-z][a-z0-9_]*$" } }
      }
    },
    "limits": {
      "type": "object",
      "required": ["input"],
      "anyOf": [{ "required": ["above"] }, { "required": ["below"] }],
      "additionalProperties": false,
      "properties": { "input": { "type": "string" }, "above": { "type": "number" }, "below": { "type": "number" } }
    },
    "limit_list": { "type": "array", "minItems": 1, "items": { "$ref": "#/$defs/limits" } },
    "when": {
      "type": "object",
      "additionalProperties": false,
      "properties": {
        "input": { "type": "string" },
        "above": { "type": "number" },
        "below": { "type": "number" },
        "any": { "$ref": "#/$defs/limit_list" },
        "all": { "$ref": "#/$defs/limit_list" },
        "samples": { "type": "integer", "minimum": 1, "maximum": 1000, "default": 1 },
        "after_s": { "type": "number", "exclusiveMinimum": 0 }
      },
      "dependentRequired": { "above": ["input"], "below": ["input"] },
      "if": { "required": ["input"] },
      "then": { "anyOf": [{ "required": ["above"] }, { "required": ["below"] }] }
    },
    "steps": {
      "type": "array",
      "items": { "type": "object", "required": ["do"], "properties": { "do": { "type": "string" } } }
    },
    "rule": {
      "type": "object",
      "required": ["name", "start"],
      "additionalProperties": false,
      "properties": {
        "name": { "$ref": "#/$defs/name" },
        "enabled": { "type": "boolean", "default": true },
        "every_s": { "type": "number", "minimum": 5 },
        "start": {
          "$ref": "#/$defs/when",
          "oneOf": [{ "required": ["input"] }, { "required": ["any"] }, { "required": ["all"] }],
          "not": { "required": ["after_s"] }
        },
        "stop": {
          "$ref": "#/$defs/when",
          "oneOf": [
            { "required": ["input"] }, { "required": ["any"] }, { "required": ["all"] },
            { "required": ["after_s"], "not": { "anyOf": [{ "required": ["input"] }, { "required": ["any"] }, { "required": ["all"] }] } }
          ]
        },
        "at_start": { "$ref": "#/$defs/steps" },
        "during": { "$ref": "#/$defs/steps" },
        "at_finding": { "$ref": "#/$defs/steps" },
        "at_stop": { "$ref": "#/$defs/steps" },
        "cooldown_s": { "type": "number", "minimum": 0, "default": 300 },
        "repeat": { "type": "boolean", "default": true }
      },
      "dependentRequired": { "during": ["stop"], "at_finding": ["stop"], "at_stop": ["stop"] }
    }
  }
}
```

- **Who checks what.** The schema checks the shape. The adapter, input or output named by a `type` or `do` checks its own keys. `rules.check` checks the names between sections. So a new device, channel, input or step never changes the schema.
- **Unknown keys are refused** outside device, channel, input and step entries, which their own part checks. v1 ignored them, but a misspelt `stop` would turn a rule into another one.
- `config.load(path)` fills in the schema's defaults and keeps v1's rules: UTF-8 with or without a mark, finite numbers only, no control characters, errors that name the key, an unknown one included, and never the value. `config.secret(config, variable)` reads the environment, then `env_file`. Without a `password_var` key a device uses `CAMERA_PASSWORD`.
- A file without `version` is a v1 file: `ConfigError`, pointing to the migration note in the README. Nothing converts it.

**Both use cases as settings.** This whole block is the new example config:

```json
{
  "version": 2,
  "runtime": { "channel": "phone" },
  "viewer": { "input": "towels" },
  "devices": { "garage": { "type": "xiongmai", "host": "192.168.0.50" } },
  "channels": { "phone": { "type": "telefi" } },
  "inputs": {
    "light level": { "type": "brightness", "device": "garage" },
    "noise": { "type": "sound_level", "device": "garage" },
    "movement": { "type": "picture_change", "device": "garage" },
    "towels": {
      "type": "wetness",
      "device": "garage",
      "reference_patch": [[100, 20], [200, 20], [200, 80], [100, 80]],
      "edge_hints": { "top": "toward the far wall", "left": "toward the door" },
      "zones": {
        "A": [[100, 150], [200, 150], [200, 250], [100, 250]],
        "B": [[300, 150], [500, 150], [500, 250], [300, 250]]
      }
    }
  },
  "rules": [
    {
      "name": "dark",
      "start": { "input": "light level", "below": 15 },
      "at_start": [{ "do": "switch", "device": "garage", "on": true }],
      "cooldown_s": 0
    },
    {
      "name": "leak",
      "every_s": 60,
      "start": { "input": "towels", "below": 0.15, "samples": 2 },
      "stop": { "input": "towels", "above": 0.35, "samples": 2 },
      "at_start": [{ "do": "notify", "to": "phone", "title": "Leak watch armed", "loud": false }],
      "during": [{ "do": "timelapse", "device": "garage" }],
      "at_finding": [{ "do": "notify", "to": "phone", "title": "Water reached a towel" }],
      "at_stop": [{ "do": "notify", "to": "phone", "title": "Leak found" }],
      "repeat": false
    },
    {
      "name": "deterrent",
      "enabled": false,
      "start": { "any": [{ "input": "noise", "above": 2000 }, { "input": "movement", "above": 8 }] },
      "stop": { "all": [{ "input": "noise", "below": 1000 }, { "input": "movement", "below": 4 }], "samples": 4, "after_s": 600 },
      "at_start": [
        { "do": "switch", "device": "garage", "on": true },
        { "do": "beep", "device": "garage", "seconds": 2 },
        { "do": "notify", "to": "phone", "title": "Movement or noise" }
      ],
      "at_stop": [{ "do": "switch", "device": "garage", "on": false }]
    }
  ]
}
```

The three rules are examples, not a set to run together: "dark" would switch the light back on after "deterrent" switched it off. The noise and movement limits are placeholders; `read` gives the real ones.

**From config.v1**

| v1 | v2 |
|---|---|
| no `version` | `"version": 2` |
| `cameras.<name>` | `devices.<name>` with `"type": "xiongmai"`; with another brand's `rtsp_url`, `"type": "rtsp"` |
| `password_var` | on each device |
| `viewer_port` | `viewer.port`, and `viewer.input` names what to show |
| `leak_watch.camera`, `zones`, `reference_patch`, `edge_hints` | an input of type `wetness` with the same values |
| `watch.py` | the rule "leak" above |
| the watch's own light in the dark | the rule "dark" above |
| rule `camera` and `when.input` | a named input, and `device` on each step |
| rule `when`, `then` | `start`, `at_start` |
| step `light` | `switch` |
| step `notify` | needs `to`, a key of `channels` |

### state.v2

Producer: `runtime.py`, through `runfolder.py`; the only writer, one at a time. Consumers: `runtime.py` after a restart, and `view.py`. `run/state.json` is UTF-8 JSON, replaced atomically after every look. Times are ISO 8601 with their UTC offset.

| Field | Type | Present | Meaning |
|---|---|---|---|
| `version` | 2 | always | |
| `started_at` | time | always | start of `max_days` |
| `looked_at` | time | after the first look | the runtime's last sign of life |
| `expired_at` | time | after `max_days` | the final alert went out |
| `rules` | object, rule name to entry | always | an entry without a rule in the config is kept and ignored |
| `rules.*.phase` | `idle`, `active` or `done` | always | |
| `rules.*.last` | `{at, text, failed}` | after its first look | the last reading's text, or the reason there was none |
| `rules.*.episode` | object | while `active`, and in `done` after a stop | below |
| `episode.id` | text | always | start time to the millisecond, `2026-12-30T22-10-05-123`; part of every key |
| `episode.started_at` | time | always | |
| `episode.findings` | list of `{key, text, at}` | always | an entry is never changed |
| `episode.made` | list of text | always | lines returned by steps, such as the video's path |
| `episode.memory` | object, input name to `saved` | always | |

An episode's folder is `run/episodes/<id> <rule name>/`. The runtime never deletes one.

```python
# camwatch/runfolder.py
def lock(run: Path) -> IO[bytes] | None         # v1's operating-system lock, same file: watch.lock
def load(run: Path) -> dict                     # a new state when there is no file; ConfigError when it is unreadable or not version 2
def save(run: Path, state: dict) -> None        # atomic; tries again for 1 s when Windows has the file open
def set_aside(run: Path) -> None                # state.json becomes state-<time>.json
def ask_to_stop(run: Path, wait_s: float) -> bool
def asked_to_stop(run: Path) -> bool
```

The lock file keeps v1's name, so a v1 watch and a v2 runtime never share a folder.

### runtime.v1

```python
def run(config: dict, folder: Path, rehearsal: bool = False) -> int     # the exit code
```

```mermaid
flowchart LR
    S["run"] -->|lock free| L["look at each<br/>due rule"]
    S -->|lock held| X["exit 0,<br/>nothing changed"]
    S -->|"config or state<br/>problem"| C["exit 1,<br/>one line"]
    L -->|"wait in<br/>1 s steps"| L
    L -->|"stop asked, or<br/>all rules done"| Z["exit 0,<br/>state saved"]
    L -->|max_days| M["alert once,<br/>exit 0"]
```

**One look at one rule, in this order:**

1. Read the inputs named in `start` while idle, or in `stop` while active. An input named twice is read once.
2. Ask the trigger for the moment.
3. At `start` of a rule with a `stop`: read any input of `stop` not read yet; if that fails, the start waits for the next look with its streak kept. Then make the episode's folder and call `begin` of each input of `stop`.
4. At `look` and `stop`: run `at_finding` for each finding whose key is new.
5. Run `during`, then `at_start` or `at_stop`. Steps run in the order written, and a failed step never stops the next one.
6. Save the state.

- **At least once.** The state is saved last. A crash in between repeats the look, with the same keys after a start that was saved.
- **Message text.** `start`: the texts of this look's readings. `finding`: its text and the time since the start. `stop`: the texts of the readings, or `time limit reached`, then the findings in order, then the `made` lines.
- **Key.** `<rule>-<moment>-<step number>-<episode id>`, plus the finding's key. A rule without a stop uses its firing time to the millisecond as the id. This closes v1's lost second alert.
- **Failed looks.** `DeviceError` and `NoReading` are logged, and so is any other error by its type only. After `failed_looks` in a row the rule alerts once, and again only after a good look. A `ConfigError` ends the runtime with exit code 1.
- **Missed looks**, after sleep or a slow device, are skipped and not made up.
- **Rehearsal** uses `run-test/`, emptied first, and looks every 5 s. Every enabled rule starts at its first good look and stops two good looks later, whatever the readings. Steps marked `outside` are logged as `<do> (rehearsal, not done)`; a message is logged in full. It ends with 1 when a rule has not finished after 20 looks.
- **Stopping** leaves devices as they are. The last line names the rules still active.
- **Lifecycle.** One copy per run folder; no window; `stop` ends it within the step in progress; it ends by itself when all rules are done or after `max_days`; it resumes when started again by hand, at logon, after a crash or after a stop. The scheduled task restarts it only after a failure.
- **Log.** `run/runtime.log` and the console, one line per event.

### Viewer

viewer-http.v1 is unchanged. The viewer opens its own `Device`, reads `state.json` and calls `read` of `viewer.input` with a **copy** of the memory of the first rule whose episode uses that input, or an idle memory. It writes nothing in the run folder.

- The caption gives the time, then each enabled rule with its phase and last text, then `last look <time> ago`.
- It takes no lock, so it works with or without a running runtime.
- When no rule has looked for longer than three times its `every_s`, the caption says `runtime not running?`.

## Behaviour

| AC | Traces | Given / when | Pass when | Fail when | Test |
|---|---|---|---|---|---|
| AC-1 | device.v1 | both device types, each against a fake server or fake ffmpeg that answers, closes, sends damaged data and times out | declared capabilities equal the class's methods; good answers have the contract's types; every failure is a one-line `DeviceError` that starts with the name and holds no secret or address | a method without its declaration or the reverse, another exception, or a secret in the text | `tests/test_devices.py::test_each_type_has_exactly_what_it_declares`, `tests/test_devices.py::test_each_failure_is_a_named_device_error` |
| AC-2 | rule.v2, capabilities | the deterrent rule on an `rtsp` device; a `wetness` input on a device without `picture` | exit code 1 and one line naming the rule or input, the step, the capability, the device and its type; no device object was made | it starts, or the line leaves one of these out | `tests/test_settings.py::test_missing_capability_is_refused_by_name` |
| AC-3 | config.v2 | the example config; a v1 file; a misspelt `stop`; each refusal listed in rule.v2; a value that looks like a password in a bad place | the example passes; each other file gives one line that names the key and exit code 1; the v1 file's line names the migration note | a bad file starts, a traceback, or a value from the file in the text | `tests/test_settings.py::test_example_config_is_accepted`, `tests/test_settings.py::test_each_bad_config_is_refused_by_name`, `tests/test_settings.py::test_v1_config_points_to_the_migration_note` |
| AC-4 | adapters | a new adapter file with only `switch` in the devices folder, and a config with that `type`; an unknown type; an adapter whose library is missing | a rule switches the new device with no other file changed; the other two are a `ConfigError` naming the known types or the library | another file must change, or an unlisted name is imported | `tests/test_devices.py::test_new_device_is_one_file_and_its_type`, `tests/test_devices.py::test_unknown_type_or_missing_library_is_named` |
| AC-5 | input.v1 | known pictures and sounds; v1's wet, dry, dimmer and brighter towels; a zone with no towel; a dark picture; a restart between `begin` and `read` | values equal the table's definitions; the wetness cases match v1's results; no towel reads 1; dark raises `NoReading`; the reference survives the restart | a dark picture or a dimmer room reads wet, or `read` writes a file | `tests/test_inputs.py::test_input_values`, `tests/test_inputs.py::test_wetness_matches_v1`, `tests/test_inputs.py::test_dark_picture_is_no_reading`, `tests/test_inputs.py::test_reference_survives_a_restart` |
| AC-6 | trigger | every row of the transition table; `any` and `all`; readings under, at and over a limit; one non-matching look inside a streak; a failed look inside a streak | the moment and phase of the table, for each | any other moment or phase | `tests/test_trigger.py::test_transition_table`, `tests/test_trigger.py::test_conditions` |
| AC-7 | leak as settings | the example's "leak" rule and a fake camera: two dry looks, then zone A half wet from its left edge in two looks; and a search of the package for the words leak, towel and wet | one episode; alerts in the order armed, first water with v1's edge text, leak found with the video's path; a playable video; phase `done`, exit 0; the words appear only in `wetness.py`, and as its table entry in `inputs.py` | an alert is missing or doubled, or another part knows about leaks | `tests/test_use_cases.py::test_leak_watch_is_only_settings`, `tests/test_use_cases.py::test_only_the_wetness_input_knows_about_leaks` |
| AC-8 | deterrent as settings | the example's "deterrent", enabled: noise, then the picture change made by its own light, then four quiet looks in a row; a second noise inside the cooldown | light on, tone and alert once; light off at the fourth quiet look; no new start inside the cooldown | it triggers itself, or the light stays on | `tests/test_use_cases.py::test_deterrent_is_only_settings` |
| AC-9 | resume | the runtime ended during `idle`, during `active`, and between the steps of a stop and the saved state; then started again | it resumes the saved phase and episode; findings are not repeated; the repeated stop sends the same keys; frame numbers go on | a new episode, a lost frame, or a new key for the same event | `tests/test_runtime.py::test_resumes_after_a_restart`, `tests/test_runtime.py::test_crash_before_the_save_repeats_the_same_keys` |
| AC-10 | one copy | a second `run`, a `reset`, and a v1-style lock holder, on a held folder; a state file that is damaged or from v1 | each second one prints one line and changes no file, exit 0 for `run`, 1 for `reset`; a bad state file is one line, exit 1, and stays as it was | two writers, or a state file is overwritten | `tests/test_runtime.py::test_second_copy_changes_nothing`, `tests/test_runtime.py::test_unreadable_state_is_kept` |
| AC-11 | lifecycle | `stop` during a wait, with none running, and with an old stop request left behind; all rules done; `max_days` passed, then started twice more | it ends within 2 s of a wait with its state saved; none running is exit 0; an old request does not stop a new run; the expiry alert is sent once in all; every case exits 0 | it hangs, needs a kill, alerts at each start, or runs forever | `tests/test_runtime.py::test_stop_request_ends_the_run`, `tests/test_runtime.py::test_ends_by_itself` |
| AC-12 | failures | a device that fails for 35 looks, then answers; one that dies during an episode with `after_s`; a step that raises; a channel that raises; a damaged input that raises `KeyError` | one alert at look 30; the episode ends at `after_s` with its `at_stop` steps; later steps and other rules still run; a failed step is logged as failed only | the loop ends, more than one alert, or a light left on because no reading came | `tests/test_runtime.py::test_failed_looks_alert_once`, `tests/test_runtime.py::test_time_limit_ends_an_episode_without_a_reading`, `tests/test_runtime.py::test_failed_step_does_not_stop_the_next`, `tests/test_outputs.py::test_each_step_acts_or_raises` |
| AC-13 | rehearsal | the example config, all rules enabled, fake devices that record every call | every rule goes through start and stop; no `switch`, `play`, `volume` or `send` reaches a device or a real channel; the log holds each message; `run/` is untouched; it exits 0 | anything is sent or switched, or it never ends | `tests/test_runtime.py::test_rehearsal_acts_on_nothing` |
| AC-14 | viewer | v1's request tests; a page opened with no state, an active episode, and a last look long ago | viewer-http.v1 holds; the picture is marked against the episode's reference; the caption names each rule's phase and an old last look; no file in the run folder changes | v1's refusals weaken, or the viewer writes or locks | `tests/test_live_view.py::test_http_contract_holds`, `tests/test_live_view.py::test_shows_the_runtime_state`, `tests/test_live_view.py::test_changes_no_file` |
| AC-15 | secrets; switch-over | every failure of AC-1 and AC-12 in one run with a known password; the published tree after the switch-over | the password and stream address are in no log, state, message or console line; the v1 scripts are gone; the README has the v1 to v2 table and commands; v1's scan for personal data passes | a secret in any text, a leftover v1 script, or a command in the README that does not exist | `tests/test_runtime.py::test_no_text_holds_a_secret`, `tests/test_docs.py::test_readme_commands_exist`, `tests/test_docs.py::test_published_files_hold_nothing_personal` |

## Outcomes

| Dimension | Level | Row or n/a reason | AC |
|---|---|---|---|
| success | L3 | the leak watch runs as settings, from dry to alert and video | AC-7 |
| invalid input | L3 | a bad config, a misspelt key included, ends with one line that names it | AC-3 |
| dependency fails | L3 | an unreachable device or channel is logged, alerted once and never stops the other rules | AC-12 |
| timeout | L3 | an episode with `after_s` ends on time with no reading | AC-12 |
| crash mid-step | L3 | a crash before the save repeats the look with the same keys | AC-9 |
| concurrent actor | L3 | a second copy, a reset or a v1 watch on the same folder changes nothing | AC-10 |
| duplicate or replay | L3 | a condition that stays true starts nothing new during an episode or its cooldown | AC-8 |
| arrival channel | L3 | started by hand, at logon, after a crash, after a stop or after expiry: the same resume rules | AC-11 |
| performance or cost | L1 | one user, one PC, a look every 30 or 60 seconds | - |
| security | L3 | no secret in any text, and the viewer's refusals are unchanged | AC-15 |
| data and compatibility | L3 | a v1 config or v1 state is refused by name and never overwritten | AC-10 |
| operability | L3 | one stop command, no kill, and it ends by itself | AC-11 |

## Approach

| Option | Verdict |
|---|---|
| One loop, rules with start and stop, adapters for devices and channels only | **chosen**: the smallest shape that closes all five gaps, checked against v1's phases |
| Keep v1 and lift the shared steps into a base class for watches | rejected: a second loop per use case stays, and each new watch is code |
| Move the rules to Home Assistant now and keep only the wetness check | rejected for v2, the first choice if the open question is answered with yes |

### Defaults

Chosen for you, all approved together with this page.

| Choice | Default | Why | Reversible by |
|---|---|---|---|
| Light step | renamed `switch`, on any device with an on/off output | a plug then needs no new step | one table entry |
| `CameraError` | renamed `DeviceError`, same rules | a plug is not a camera | rename |
| How a type is found | by file name in a folder, no list to edit | "one new file" stays true, and builders share no file | a table in `adapters.py` |
| Second device type | `rtsp`, split out of the camera code | proves the seam with hardware on hand | deleting one file |
| Light in the dark | a rule in the config, no longer hidden in the watch | one kind of rule | the example config |
| Expiry | exit code 0, one alert in all | v1's 1 made the scheduled task start it again three times | one return value |
| Rehearsal | also silences light and tone | a rehearsal at night should wake nobody | the `outside` flag |
| Exactly 35% wet | no longer fires; over 35% does | one meaning of `above` | the limit in the config |
| Deterrent | ships with `enabled: false` | it makes noise in a room; it goes on after its pilot | one setting |
| v1's one-picture proof, `towels.py` on a file | dropped | the live look shows the same marks | git history |
| v1 scripts | deleted at the switch-over, not kept beside v2 | two runtimes is the defect this item removes | git history |

## Build plan

```mermaid
flowchart LR
    P["contracts,<br/>then A to F"]
    P -->|suite<br/>green| M1["M1 one rule,<br/>real camera"]
    M1 --> M2["M2 leak<br/>as settings"]
    M1 --> M3["M3 deterrent<br/>pilot"]
    M2 --> M4["M4 switch-over"]
```

Seam 0 comes first and is small. A to F then run at the same time against the fakes of seam 0. No two seams share a file. Files without a folder are in `camwatch/`.

| Seam | Files it owns | Codes against | ACs | Size |
|---|---|---|---|---|
| 0 contracts | `__init__.py`, `contracts.py`, `contracts/config.v2.json` (repository root), `tests/fakes.py` | this page | none | S |
| A devices | `adapters.py`, `devices/`, `channels/__init__.py` (empty), `samples.py`, `by_hand.py`, `tests/test_devices.py` | device.v1 | AC-1, AC-4 | M |
| B settings and trigger | `config.py`, `rules.py`, `trigger.py`, `config.example.v2.json` (repository root), `tests/test_settings.py`, `tests/test_trigger.py` | config.v2, rule.v2, input.v1, output.v1 | AC-2, AC-3, AC-6 | M |
| C inputs | `inputs.py`, `wetness.py`, `tests/test_inputs.py` | input.v1, device.v1 | AC-5 | M |
| D outputs | `outputs.py`, `channels/telefi.py`, `channels/log.py`, `tests/test_outputs.py` | output.v1, channel.v1 | AC-12, its step test | S |
| E runtime | `runfolder.py`, `runtime.py`, `__main__.py`, `scripts/register-runtime.ps1`, `tests/test_runtime.py`, `tests/test_use_cases.py` | every contract | AC-7 to AC-13, AC-15 | L |
| F viewer | `view.py`, `tests/test_live_view.py` | input.v1, state.v2, viewer-http.v1 | AC-14 | S |
| G switch-over (integrator) | every other file: README, `CLAUDE.md`, `docs/DECISIONS.md`, `config.example.json`, `requirements.txt`, `tests/conftest.py`, `tests/test_docs.py`, all v1 files | the finished parts | AC-15 | S |

**Rules for builders.** Each works on a branch of their own. Write the test first and name it with `camwatch-v2/AC-n`. Tests use fakes and loopback, never a real camera, a real alert or the real `run/`. The v1 files stay untouched and green until M4; moved code is copied. A contract that turns out wrong stops the seam and comes back to this page. `by_hand.py` closes v1's `volume` limit with non-ASCII digits.

### Milestones

Each ends in something to look at, and is accepted before the next one starts.

| Milestone | Definition of done | Evidence | Size |
|---|---|---|---|
| M1 one rule, one real camera | seams 0 to F merged, both suites green; `read` prints all four inputs from the real camera; "dark" switches the light on; `stop` ends it | log extract | L |
| M2 the leak watch as settings | `rehearse` passes; then real towels, dry to wet, with v1 watching the same towels from its own folder: both name the same towel and edge first, and v2's alert and video arrive | the video, both logs | M |
| M3 the deterrent | limits taken from `read` in the real room; one real trigger: light, tone and alert, then off again; it does not trigger itself; the same input settings also run on a device of type `rtsp`; the maintainer switches it on or not | captioned video | S |
| M4 switch-over | v1 scripts and tests removed, `config.example.v2.json` replaces the example, task registered under its new script, README and decisions current, camwatch-v1 set to `killed` with `supersededBy: camwatch-v2`; the maintainer approves the push | suite and scan on an exported tree | S |

M2 and M3 do not depend on each other. M2 comes first, because the leak is the reason the tool exists.

**Review date: 2027-01-15.** If M2 is not done by then, stop, keep v1, and take the open question again.

### Known blockers

| Blocker | Blocks | Way round |
|---|---|---|
| Wetting real towels and triggering the deterrent need a person in the room | M2, M3 | fakes and the rehearsal prove everything else first |
| No camera of a second brand | a real test of `rtsp` | the tested camera's own stream, opened as `rtsp`; the README says so |
| Unknown: does a mean over the whole picture notice a small animal | M3 | measure with `read`; if it does not, one new input that compares a zone, which is the "at most one new input" |
| No Linux or macOS machine | a claim of support there | the README says untested |

## Assumptions

Each row names its basis and kind. The `intent` rows are for the maintainer to confirm or correct.

| Assumption | Observed | If violated |
|---|---|---|
| A1 (assumed, intent): "stop = a zone wet enough twice in a row" is `above` 35% with `samples` 2, v1's numbers | `docs/work/camwatch-v2/evidence/probe.md:36` | flag: change the example config |
| A2 (assumed, intent): "sound or motion" means either one starts it, and both must be quiet to end it | `docs/work/camwatch-v2/evidence/probe.md:32` | flag: change `any` and `all` in the config |
| A3 (assumed, intent): one place to look at is the existing viewer with a state caption, not a new page | `docs/work/camwatch-v2/evidence/probe.md:22` | flag: a status page is its own small item |
| A4 (derived, technical): the trigger table keeps the leak watch's phases | `docs/work/camwatch-v2/evidence/probe.md:31` | refuse: a difference in AC-7 stops M2 |
| A5 (assumed, technical): one look at a time is fast enough; a dead device delays other rules by about a minute per look | `docs/work/camwatch-v2/evidence/probe.md:16` | flag: see To consider, one picture per round |
| A6 (derived, technical): the monotonic clock runs on while the PC sleeps, so a cooldown does not stretch | `docs/work/camwatch-v2/evidence/probe.md:38` | keep: a longer cooldown does no harm |
| A7 (assumed, technical): nobody else depends on the v1 commands or config yet | `docs/work/camwatch-v2/evidence/probe.md:10` | flag: keep v1 on a branch and say so in the README |

**Preferences applied**, by their wording: "one responsibility per part, separated concerns, abstraction only at the levels the scope needs"; "a function is built only when it is needed"; "adopt free, widespread, well-validated off-the-shelf platforms"; "each layer talks to the next through a neutral contract"; "every value I may tune for an agent or job lives in one config file"; "background jobs never put a window on my screen"; "anything I will see or touch is done only after a pilot"; "contracts freeze first so parts build in parallel"; "every plan has time-boxed milestones, blockers and a stop or review date"; "diagrams are wider than tall".

One is applied in part: "a spec fixes only the high-level standard parts plus the minimum surface for the first real run". The contracts are complete, because parallel builders were asked for. The bridge and anything beyond the two use cases are named and not designed.

## Open question

**Is Home Assistant running in this home, or wanted for other devices this year?**

| Answer | What follows | Cost |
|---|---|---|
| No, or not soon (**recommended**) | v2 as written; the bridge waits for the first other device | this page's build: one L and otherwise M and S |
| Yes | build only the wetness check, publish it to Home Assistant as a sensor, and use icsee-ptz for the camera and its automations for the rules | much less code, but a virtual machine to keep running, and a day-one test of icsee-ptz on this camera, which nobody has done |

Recommended because one camera and two rules do not justify a platform. It is the only choice here that is expensive to change after the build. A device adapter and rules in Home Assistant's words keep the later move small.

## To consider

| Finding | Where it goes |
|---|---|
| Rules on the same camera each take their own picture | one picture per round and device, when a site has more than three rules on one camera |
| Frames of a long episode are all kept on disk; 14 days at one a minute is about 20,000 | drop every second frame while recording, when a run first uses more than 1 GB |
| A failed "off" at the stop is logged and not tried again | retry at the next look, when it is first seen on real hardware |
| A camera model without a light still declares `switch` | a per-device list of missing capabilities, when such a model is at hand |
| Two rules can switch the same light against each other | a warning in the rule check, when a real config needs both |

## Probe

[evidence/probe.md](evidence/probe.md): the gaps in v1 at their lines, the trigger table against v1's phases, and the survey, 2026-12-30.

## Design review, 2026-12-30: fix first

An independent design and security review judged this draft before lock. Verdict: fix first. This page is not built until these are folded in.

| # | Finding | Change needed |
|---|---|---|
| 1 | The switch-over can leave the leak unwatched without anyone being told: version 2 meets version 1's lock, state file and config | State the default config path and run folder; build and rehearse in a separate config and run folder; replace the switch-over with ordered steps (convert, rehearse, stop the old task and process, move the old run folder aside, start and confirm the new task, only then delete the old scripts); add a rollback line and a criterion for "version 1 lock or state present" |
| 2 | The adopt-or-build argument rules out a home-automation platform because it needs a virtual machine or a container, which the maintainer's stated preference says is never a reason on its own; it also leaves out that the existing integration for this camera family has a motion sensor | Argue from the other grounds (integration untested on this camera, version 1 proven, size of each path) and say plainly that building departs from the preference |
| 3 | A stop with only a duration has no defined behaviour in the trigger table | With no condition in `stop`, the condition counts as not matched; test a timed recording |
| 4 | Three seams cannot build in parallel as written: the rule check needs the real input, output and adapter tables; the log channel has no stated way to reach the log; the text and number helpers have no owner | Pass the tables in as arguments; name one logging mechanism; give the helpers a file in the contracts seam |
| 5 | The run limit in days ends every rule, not only the leak watch, and runs no stop steps | Make it a rule key, or state it and test what happens to an active episode |
| 6 | A rehearsal cannot pass in a dark room, because it only logs the light command | Say "light the room first" and print that hint |
| 7 | The address checks of config.v1 (`host`, `rtsp_url`, `password_var` patterns) are not carried over | List them as constructor checks and test them |
| 8 | The runtime owns the loop and also message wording, keys, failure alerts, expiry and rehearsal | Move wording and keys to one small pure module, or state the ownership |

Ten smaller points (alert keys for repeated failures, a rule edited while active, a zone that stops fitting at run time, the viewer contract copied into this page, and similar) were also recorded for the fix round.

What the review confirmed: the trigger table gives the same phases as version 1's leak watch on 20,000 random sequences; the leak watch and a deterrent both work as settings; a second device family is one file plus a `type`; no settings value can load an arbitrary file.
