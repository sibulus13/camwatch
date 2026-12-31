# Probe, 2026-12-30

```mermaid
flowchart LR
    tree["working tree"] -->|suite| P1["P1: red at import"]
    tree -->|copy with a plain zone_masks| copy["scratch copy"]
    copy -->|suite, 20 mutants| P2["P2: 16 survive"]
    copy -->|fakes on loopback| P3["P3: defects reproduced"]
```

Python 3.12.4 on Windows 11. No real camera was used. P2 and P3 ran on a scratch copy in which `zone_masks` was a plain loop over the zones with no checks.

## P1: the suite on the tree as it is

`python -m pytest -q` stops while collecting: `ImportError: cannot import name 'zone_masks' from 'towels'`. With the stand-in function, 21 tests pass.

## P2: mutation baseline

One edit at a time, then the whole suite. "Survived" means that no test noticed.

| # | File | Mutant | Result |
|---|---|---|---|
| M1 | rules.py | `above`: `>` becomes `>=` | survived |
| M2 | rules.py | `below`: `<` becomes `<=` | survived |
| M3 | rules.py | `matches`: `and` becomes `or` | killed |
| M4 | rules.py | `due`: `>=` becomes `>` | killed |
| M5 | rules.py | `due`: `last_fired is None or` becomes `last_fired is not None and` | killed |
| M6 | rules.py | default cooldown 300 becomes 0 | survived |
| M7 | rules.py | `run` ignores the cooldown | survived |
| M8 | rules.py | `run` never records that a rule fired | survived |
| M9 | rules.py | `picture_change` never stores the picture | survived |
| M10 | rules.py | `picture_change` drops the absolute value | survived |
| M11 | rules.py | `sound_level` uses the maximum instead of the mean | survived |
| M12 | rules.py | `check_rule` skips the camera | survived |
| M13 | rules.py | `check_rule` skips the input | survived |
| M14 | rules.py | `check_rule` skips the condition | survived |
| M15 | rules.py | `check_rule` skips the outputs | killed |
| M16 | rules.py | `check_rule` skips the name | survived |
| M17 | watch.py | `wet_against_dry`: no light correction | survived |
| M18 | watch.py | `wet_against_dry`: divides by the light instead of multiplying | survived |
| M19 | watch.py | `wet_against_dry`: the light ratio is upside down | survived |
| M20 | watch.py | `wet_against_dry`: a towel zone is used as the wall patch | survived |

M17 to M20 survive because the only light test makes the room brighter with dry towels. Brighter paper never reads wet, with or without the correction.

## P3: defects reproduced with fakes

| Case | Result |
|---|---|
| control port closed on loopback | `CameraError`, after 2 s |
| control connection closed during login | `CameraError` |
| after the login: connection closed instead of a reply | `TypeError` |
| after the login: reply without the setting | `KeyError` |
| after the login: reply that is not JSON | `JSONDecodeError` |
| after the login: setting of another shape | `IndexError` |
| connection closed during `play` | `play` reports success; when it sends on the socket itself instead of through the library, `CameraError` |
| zone outside the picture | `IndexError` |
| `reference_patch` outside the picture, soaked towels | 0 wet pixels in every zone, with only a numpy warning |
| first output fails, `light` second | `light` never runs |
| `light` step without `on`; rule without `then` | both pass `check_rule`, then raise `KeyError` |
| dark picture, "light on" command fails | sent once in 4 dark looks |
| `POST /stop` with `Sec-Fetch-Site: cross-site` | 200, the viewer ends |
| `GET /` beside one silent connection | no answer within 6 s |
| picture slower than the idle limit (limit lowered to 3 s for the test) | 200, then the viewer ends |

## P4: one place handles a missing config

In the scratch copy, `config.py` turned the `ConfigError` of `load()` into `SystemExit("config problem: ...")`. All five scripts, started on a missing file, then printed exactly one line and ended with exit code 1. Each of them reaches `config.py` before anything else that reads settings.

## Sources read

- The repository: every Python file, the tests, the scripts, README and the decisions log.
- [W3C Fetch Metadata](https://www.w3.org/TR/fetch-metadata/), working draft of 2026-09-21: the values of `Sec-Fetch-Site`, and that it is sent only to trustworthy addresses.
- [Frigate audio detectors](https://docs.frigate.video/configuration/audio_detectors), read 2026-12-30: volume gates a classifier for named sounds.
