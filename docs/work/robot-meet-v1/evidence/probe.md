# Probe for robot-meet v1, 2027-01-01

```mermaid
flowchart LR
    src["private source files"] -->|read| R["P1: what must change"]
    ha["Home Assistant 2026.12.4"] -->|throwaway config| C["P2: what its check catches"]
    live["live copy"] -->|read-only| L["P3: what can be observed"]
```

The function itself was proven on 2026-12-31: one watched go-to with the real robot, and one start through the logon task.
For this probe no robot moved, nothing was sent, and the live Home Assistant was neither changed nor restarted. Every check used a temporary folder.

## P1: the private source

| # | Found | Consequence |
|---|---|---|
| G1 | installing replaces the whole `automations.yaml` and cuts `configuration.yaml` from a marker line to the end | would destroy another user's automations: unfit for a public part |
| G2 | the files are copied first and checked after | a refused file stays in place and breaks the next start |
| G3 | entity names, position, days, time, a Linux home path, a WSL name and a Python path are in tracked text | all of them move out |
| G4 | its copy of `run-hidden.vbs` differs from `scripts/run-hidden.vbs` here only in comments | use the one here |
| G5 | the live `secrets.yaml` exists and holds only Home Assistant's sample key | the new keys are added to it |

## P2: Home Assistant's own check

A package file with an automation and a shell command, every setting read with `!secret`, in a temporary config.

| Case | What `check_config` does | Exit code |
|---|---|---|
| valid values: list of days, whole numbers, a text holding a template | resolves all of them; the text stays a template | 0 |
| a key is missing | `Failed config`, `Secret robot_meet_time not defined` | 1 |
| time without quotes, or `25:00:00` | `ERROR:...failed to setup triggers and has been disabled` | **0** |
| the same shell command defined twice | `Incorrect config`, `has duplicate key` | **0** |
| the position is the text `abc` | nothing | **0** |

- The exit code alone is not enough, and the source's text search misses `Incorrect config`.
- A temporary folder that links to the live config's files, without its hidden folders, can be checked in 2 seconds, robot integration included. The live files kept the same checksums.
- A shell command's first word is never a template, and the rest is split like a shell line: a double quote inside a text is lost. `env "{{ python }}" -c ...` runs a program whose path is a setting; emoji and an apostrophe arrived intact in Windows Python.

## P3: observing the live copy

- Its recorder database, opened read-only, gives the automation's state (`on`) and the time of that state. No token and no access to the hidden storage folder is needed.
- Home Assistant's own loader (`load_yaml` with `Secrets`) gives the values the package resolves to.
- One Home Assistant process was running.

## P4: current practice, read 2027-01-01

- [Packages](https://www.home-assistant.io/docs/configuration/packages/): one file can hold all parts of one feature. Named keys may not be defined twice.
- [Secrets](https://www.home-assistant.io/docs/configuration/secrets/): `!secret` looks in the file's own folder, then in the parent folders up to the main config.
