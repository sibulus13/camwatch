# Probe for camwatch v2, 2026-12-30

```mermaid
flowchart LR
    code["v1 code"] -->|read| G["P1: five gaps confirmed"]
    code -->|phases copied| T["P2: new trigger table<br/>gives the same phases"]
    web["existing tools"] -->|docs, repositories| S["P3: survey"]
```

Read from the v1 tree on 2026-12-30, the day v1 was first published, 339 tests green, Windows 11, Python 3.12. No camera was used and nothing was sent. Line numbers are those of that day; v2 removes most of these files, so the v2 page cites this one.

## P1: the gaps in v1

| # | Gap | Evidence in v1 |
|---|---|---|
| G1 | two loops, each with its own trigger | `rules.py:157` loops over rules and sleeps 30 s; `watch.py:205` loops over phases and sleeps 60 s |
| G2 | a rule has one condition and fires once | `rules.py:143` tests one reading; `rules.py:148` knows only the time of the last firing; "twice in a row" exists only in `watch.py:145` and `watch.py:171` |
| G3 | the time-lapse belongs to the leak watch | `watch.py:183` is a method of `Watch` and reads its frame counter |
| G4 | no device type, no alert channel in the config | `camera.py:100` is the only device class and `rules.py:154` calls it by name; `notify.py:4` imports one alert library |
| G5 | rules cannot read wetness | `rules.py:72` lists three inputs; the wetness code is called only from `watch.py` and `view.py` |
| G6 | settings are read while modules are imported | `config.py:141`, `towels.py:27`, `watch.py:57`: importing the detector without a `leak_watch` key ends the process |
| G7 | the viewer imports the leak watch | `view.py:33` |
| G8 | the watch switches the light on by itself in the dark | `watch.py:217`: a rule inside the loop, beside the rule in the example config that does the same |

## P2: the new trigger table against the v1 phases

The v2 transition table was written as a 30-line script and compared with the v1 phase logic, copied from `watch.py`, on 20,000 random sequences of up to 25 looks at two zones, one look in ten failing.

| Check | Result |
|---|---|
| sequences in which the phases differ | 0 (16,538 ended waiting, 1,654 armed, 1,808 done) |
| start on noise, stop after 4 quiet looks in a row, one noisy look between | one `start`, one `stop` at the sixth look, no new start inside the cooldown |
| the device dies right after the start, `after_s` 600, a look every 30 s | `stop` at 600 s, with no reading |
| a rule without `stop`, cooldown 0, condition stays true | `start` at every look, so a failed "light on" is sent again |

No sequence held a share of exactly 35%. v1 fires at exactly 35%; v2 compares strictly, as rules do in v1.

`time.monotonic()` on this Windows build reads `GetTickCount64`, a clock that runs on while the PC sleeps.

## P3: survey

Read on 2026-12-30. Star counts, licences and releases come from the GitHub API that day.

| Tool | Shape | Health |
|---|---|---|
| [Home Assistant](https://www.home-assistant.io/docs/automation/trigger/) | automation: trigger, condition, action. A [numeric trigger](https://www.home-assistant.io/triggers/numeric_state/) has `above`, `below` and `for`; it fires on a crossing, and "the timer resets if Home Assistant restarts". [Run modes](https://www.home-assistant.io/docs/automation/modes/) say what a second start does; the default ignores it | 93,472 stars, Apache-2.0, release 2026-12-28 |
| [icsee-ptz](https://github.com/dbuezas/icsee-ptz) for Home Assistant | the same camera family as v1: video, motion alarm, white light, volume, and the speaker as a media player; "each camera only gets the entities it supports" | 155 stars, MIT, release 2026-12-30 |
| [Frigate](https://docs.frigate.video/) | recorder with object detection. A recording follows an event from start to end, with [time before and after it](https://docs.frigate.video/configuration/record), and exports a time-lapse. It publishes over MQTT and leaves actions to other systems | 39,119 stars, MIT, release 2026-12-06 |
| [Node-RED](https://nodered.org/docs/user-guide/concepts) | nodes joined by wires; a node has at most one input and any number of outputs; its memory "is lost on restart unless a persistent store is configured" | 24,058 stars, Apache-2.0, release 2026-12-18 |
| [go2rtc](https://github.com/AlexxIT/go2rtc) | stream server; speaks DVRIP, two-way sound included | 15,066 stars, MIT, release 2026-12-16 |

What they need on a Windows PC:

- Home Assistant: [a virtual machine](https://www.home-assistant.io/installation/windows/) with VirtualBox, VMware Workstation or Hyper-V.
- Frigate: Docker; ["Windows is not officially supported"](https://docs.frigate.video/frigate/installation).

What none of them has: comparing marked zones with a dry reference picture. The Home Assistant [camera page](https://www.home-assistant.io/integrations/camera/) has snapshot and record actions and no time-lapse.

Not checked: icsee-ptz on the tested camera model, forums, and any tool in practice. Everything in P3 is from documentation and source.
