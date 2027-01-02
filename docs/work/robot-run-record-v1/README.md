---
id: robot-run-record-v1
type: feature
standard: 3
tier: T2
risk: [contract, security]
status: building
baseline: {hash: "sha256:948dcc7959e943f82efb9363b8395badaf7a25dc3e742c280764be8abb444492", date: "2027-01-02"}
touches: [robot-meet, runfile, config, contracts, docs]
layers: {architecture: none, component: none, functional: none, data: none}
created: "2027-01-01"
owner: maintainer
---
# robot-run-record v1: write down how the robot's scheduled run went

```mermaid
flowchart LR
    T["weekly task,<br/>20 min after"] -->|starts| R["robot_record.py<br/>one look"]
    HA["Home Assistant"] -->|"history, logbook<br/>(GET only)"| R
    C["config.json, .env"] -->|"schedule,<br/>token"| R
    R -->|run.v1| F["run file, for<br/>any page"]
```

## Purpose

[robot-meet](../robot-meet-v1/README.md) alerts a phone but leaves no record, so a page can only say "no run yet".
The automation stays as it is. This part looks afterwards at what Home Assistant recorded, and writes one run file.

## Goals and non-goals

- Goal: one valid `run.v1` file for each scheduled run, with a sentence a person understands.
- Goal: what is not known is called not known.
- Non-goal: changing the automation, calling an action, sending an alert, or starting a run again.
- Non-goal: proving that the phone got the alert. Home Assistant does not record that.
- Non-goal: runs before the last one. A run is lost when no look succeeds before the next run is over.

## What is observed

```mermaid
flowchart TD
    S{"started by<br/>its schedule?"} -->|no| N["failed:<br/>did not start"]
    S -->|yes| D{"on dock<br/>then?"}
    D -->|no| K["failed:<br/>not on dock"]
    D -->|yes| E{"ended by<br/>itself?"}
    E -->|no| I["failed:<br/>interrupted"]
    E -->|yes| A{"under 5 min,<br/>left, now idle?"}
    A -->|yes| O["ok"]
    A -->|no| L["failed:<br/>did not arrive"]
```

| Step | Evidence |
|---|---|
| wake | the schedule started the automation; or else any history row of the automation or the robot within 2 minutes of the start time. Without one the step fails with the note "Not known" |
| start | the logbook has "triggered by time" within 2 minutes after the start time |
| go | the robot's history: `docked` at the start, then another state, and `idle` when the run ended; and the run ended in under 5 minutes |
| alert | the run ended by itself, on a path that ends in an alert |

**Why the time tells.** The automation itself compares the robot's position with the point. It waits 5 minutes for that and then sends its alert at once. So a run that ended sooner saw the robot arrive, and no map position has to leave Home Assistant. An arrival in the last seconds of the 5 minutes, with its alert after them, is recorded as not arrived.

## Contracts

**run.v1** ([schema](../../../contracts/run.v1.json), unchanged), written by `runfile.RunFile`: job `robot-meet`, steps `wake`, `start`, `go`, `alert`, `started_by` `schedule`.

- `run_id` and `started_at` are the scheduled start. Step times and `ended_at` are when it happened. Only `updated_at` is the time of writing. For this, `RunFile` takes an optional `clock`; without it nothing changes.
- `failureClass`: `precondition-not-met` (did not start, or not on the dock), `not-completed`, `interrupted`. `effects` stays empty.

**config.v1** ([schema](../../../contracts/config.v1.json)) gains the optional part `robot_meet`:

| Key | Meaning |
|---|---|
| `robot`, `days`, `time` | required; the same values as `robot_meet_entity`, `robot_meet_days` and `robot_meet_time` in Home Assistant's `secrets.yaml` |
| `home_assistant_url` | default `http://localhost:8123` |
| `token_var` | the variable that holds the access token, default `HOME_ASSISTANT_TOKEN`; read from the environment or the `.env` file |
| `run_folder` | default `run/robot-meet`, relative to the settings file; the file is `runs/<run_id>.json` below it |

**Command:** `python robot_record.py`. Exit code 0: recorded, already recorded, or nothing to record. 1: nothing written, with one line `FAILED: <name>: <reason>`; names: `config`, `home-assistant-unreachable`, `token-refused`, `home-assistant-error`, `no-history`, `not-written`, `timeout`. `--folder` checks the settings and prints the run folder.

**Task:** `Camwatch_RobotMeetRecord`, from `robot-meet/register-record-task.ps1 -Days <day,day> -At <HH:mm>`. The days and the time are parameters, as for the wake task, because they describe one home.

## Behaviour

Tests are silent: Home Assistant is a loopback server that only knows GET.

| AC | Traces | Given / when | Pass when | Fail when | Test |
|---|---|---|---|---|---|
| AC-1 | run.v1 | a run that arrived, also with a later start by hand; then the real command with a settings file | `ok`, four steps `ok`, the times are those of the run | another status, or the time of writing in a step | `tests/test_robot_record.py::test_a_run_that_arrived_is_ok`, `tests/test_robot_record.py::test_the_command_itself`, `tests/test_runfile.py::test_a_run_that_is_written_afterwards_has_the_times_it_happened` |
| AC-2 | dock | the robot is cleaning at the start time | `precondition-not-met`; `go` failed, `alert` ok | `ok`, or a robot said to have gone | `tests/test_robot_record.py::test_a_robot_that_was_not_on_its_dock` |
| AC-3 | arrival | the robot stands still elsewhere after 5 minutes; never leaves; the run ends at once by an error | `not-completed`; the alert is claimed only when the run got that far | an arrival, or an alert that was not sent | `tests/test_robot_record.py::test_a_run_that_started_and_did_not_arrive`, `tests/test_robot_record.py::test_a_run_that_ended_early_without_arriving_claims_no_alert` |
| AC-4 | start | no start by the schedule: with and without other rows around that time; a start by hand | `precondition-not-met`, "The automation did not start at its time."; a computer that may have been off is called not known | a guess about the computer, or the start by hand taken for the scheduled one | `tests/test_robot_record.py::test_a_run_that_never_started`, `tests/test_robot_record.py::test_a_start_by_hand_is_not_the_scheduled_run` |
| AC-5 | cut off | Home Assistant restarts during the run, or no end is recorded | `interrupted` | an arrival | `tests/test_robot_record.py::test_a_run_that_was_cut_off` |
| AC-6 | once | a second look; a look with no run due; an automation that was not there yet; a file left half written | one file, byte-identical; nothing written and exit code 0; the half-written one is replaced | a second file, or a failure from before the automation existed | `tests/test_robot_record.py::test_the_same_run_is_recorded_once`, `tests/test_robot_record.py::test_nothing_is_written_when_no_run_is_due`, `tests/test_robot_record.py::test_a_record_that_was_cut_off_is_written_again` |
| AC-7 | cannot know; secrets | no answer, a refused token, an error, a redirect, another shape, no history, a bad setting, an answer that never ends | exit code 1, one named line, no file; no token, address or robot name in it; a redirect is not followed | a file, a hang, or a secret shown | `tests/test_robot_record.py::test_what_cannot_be_known_now_writes_nothing`, `tests/test_robot_record.py::test_a_missing_or_broken_token_is_named_and_not_shown`, `tests/test_robot_record.py::test_every_wait_ends`, `tests/test_robot_record.py::test_bad_settings_are_refused_by_name_only` |
| AC-8 | task | the script with a stand-in for every command that reaches the system | weekly, hidden, starts late when missed, local time; `PASS` needs task result 0, no window, no process left and a valid file or nothing to record; bad settings register nothing | a `PASS` without one of these | `tests/test_register_record_task.py::test_the_task_is_weekly_hidden_and_starts_late_when_missed`, `tests/test_register_record_task.py::test_pass_needs_a_whole_run`, `tests/test_register_record_task.py::test_nothing_is_registered_from_bad_settings` |

## Outcomes

| Dimension | Level | Row or n/a reason | AC |
|---|---|---|---|
| success | L3 | a run that arrived is recorded as `ok` | AC-1 |
| invalid input | L3 | a bad setting or an answer of another shape is named | AC-7 |
| dependency fails | L3 | no Home Assistant now: nothing is written | AC-7 |
| timeout | L3 | 10 s for a call, 3 tries, 5 minutes for the command | AC-7 |
| crash mid-step | L3 | a half-written file is replaced by the next look | AC-6 |
| concurrent actor | L1 | the task never runs twice at once; two looks by hand in the same instant could write two files | - |
| duplicate or replay | L3 | the file is named by the scheduled start, so a second look finds it | AC-6 |
| arrival channel | L3 | the task and a start by hand use the same command | AC-8 |
| performance or cost | L1 | three small requests, a few times a week | - |
| security | L3 | the token goes only to the configured address and is never shown | AC-7 |
| data and compatibility | L3 | the files pass the unchanged contract | AC-1 |
| operability | L3 | every refusal has a name | AC-7 |

## Approach

| Option | Verdict |
|---|---|
| Look at history and logbook afterwards | chosen: the automation is not touched, and a look works hours later too |
| `last_triggered` and the present state only | rejected: a later run or a robot sent home hides what happened |
| The automation writes the record itself | rejected for now: it would change before its first real run |
| The trace of the run | rejected: exact, but only on the WebSocket API and only for the last 5 runs |
| The robot's map position | rejected: a position in a home would have to be stored in a second place |

## Assumptions

| Assumption | Observed | If violated |
|---|---|---|
| A start and an end leave one history row each | `docs/work/robot-run-record-v1/evidence/probe.md:8` | flag: the run is recorded as interrupted |
| The logbook names a start by the schedule | `docs/work/robot-run-record-v1/evidence/probe.md:7` | flag: the run is recorded as not started |
| The computer and Home Assistant use the same time zone | `docs/work/robot-meet-v1/README.md:75` the start time is local | flag: the run is recorded as not started |

## Probe

[evidence/probe.md](evidence/probe.md): read in the source, not yet seen on a live copy.

## Pilot

Not done: the live read is unproven until a token is set up. After a scheduled run, run `python robot_record.py` and compare the sentence with the alert on the phone. Then register the task.
