---
id: robot-meet-v1
type: feature
standard: 3
tier: T2
risk: [contract]
status: building
baseline: {hash: "sha256:3a2377b12152dfeb82abb3533323a17de84c19d38ec3086be95d9aa36102ef88", date: "2027-01-01"}
touches: [robot-meet, docs]
layers: {architecture: none, component: none, functional: none, data: none}
created: "2027-01-01"
owner: maintainer
---
# robot-meet v1: a robot vacuum drives to a meeting point on a schedule

```mermaid
flowchart LR
    pkg["robot_meet.yaml<br/>public"] -->|apply.sh| ha["Home Assistant"]
    sec["secrets.yaml<br/>private, live only"] -->|robot-meet.secrets.v1| ha
    ha -->|go to x, y| robot["robot"]
    robot -->|state, position| ha
    ha -->|title, text| tf["TeleFi:<br/>phone alert"]
```

## Purpose

A robot vacuum can wait at a door or a landing at a set time, so a person can pick it up there.
This works today from a private folder that mixes the steps with one home's values.
This item moves the steps here as a reusable part. The values go to a private file that no repository holds.

## Goals and non-goals

- Goal: anyone with Home Assistant and a robot of the Dreame family can use it by filling in one file.
- Goal: no personal value in this repository, and no configuration under version control.
- Goal: the running schedule moves over with its behaviour and its alert texts unchanged.
- Non-goal: a robot adapter inside camwatch's own Python code (camwatch v2).
- Non-goal: switching the robot's map, starting a clean, or an always-on computer.

## What happens on a run

```mermaid
flowchart LR
    D{"start time:<br/>on dock?"}
    D -->|no| S["alert: skipped"]
    D -->|yes| G["go to x, y"] --> W{"there in<br/>5 min?"}
    W -->|yes| A["alert: ready"]
    W -->|no or<br/>failed| L["alert: lost"]
```

If the computer is off or asleep at that time, there is no run and no alert. The README says so. A weekly task wakes it from sleep or hibernate shortly before.

## What already exists

Searched the repository for a robot, Home Assistant files and a hidden starter: only the starter exists, and it is reused.

| Role | Where | Use |
|---|---|---|
| Start a program without a window | `scripts/run-hidden.vbs` | used as it is; the private copy is dropped |
| Register a hidden logon task | `scripts/register-task.ps1` | pattern only: it starts a different program |
| Scan for personal data | `tests/test_docs.py:53` | extended by one kind |
| Phone alert | `notify.py:9` | same library, called directly: Home Assistant runs outside this folder |

## Contracts

### robot-meet.secrets.v1

Written by the user in `secrets.yaml` of the live Home Assistant config. Read only by `robot_meet.yaml`, with `!secret`. Every key is required. Renaming, removing or adding a required key makes a new version.

| Key | Type | Meaning |
|---|---|---|
| `robot_meet_entity` | text | the robot, `vacuum.<name>` |
| `robot_meet_map_entity` | text | the robot's map, `camera.<name>`; its `vacuum_position` holds `x` and `y` |
| `robot_meet_x`, `robot_meet_y` | whole number, mm | the meeting point on the robot's map |
| `robot_meet_tolerance_mm` | whole number, mm | arrived when both `x` and `y` are closer than this |
| `robot_meet_time` | text **in quotes**, `"HH:MM:SS"` | start time, local |
| `robot_meet_days` | list of `mon` to `sun` | days it runs |
| `robot_meet_ready_title`, `robot_meet_ready_text` | text | alert on arrival |
| `robot_meet_skipped_title`, `robot_meet_skipped_text` | text | alert when the robot is not on its dock |
| `robot_meet_lost_title`, `robot_meet_lost_text` | text | alert when it did not arrive |
| `robot_meet_alert_python` | text | a Python that has `telefi` installed, as a path Home Assistant can run |

Alert texts may hold `{{ states(robot) }}`. They must not hold a double quote or a backslash, because Home Assistant splits the command like a shell line.

`robot-meet/secrets.example.yaml` holds every key with neutral values: `vacuum.my_robot`, `camera.my_robot_map`, x 1000, y 2000, tolerance 500, `"10:00:00"`, `[mon]`, plain texts, `python3`.

### Names other parts see

| Name | Value |
|---|---|
| package file in the live config | `packages/robot_meet.yaml` |
| automation id, alias and entity | `robot_meet`, `Robot meet`, `automation.robot_meet` (Home Assistant names the entity after the alias) |
| shell command | `robot_meet_alert`, called with `python`, `title`, `insight` |
| TeleFi envelope | source `robot-meet`, kind `result`, severity `critical`, key `robot-meet-<time to the second>` |
| logon task | `Camwatch_HomeAssistant` |
| wake task | `Camwatch_RobotMeetWake` |

### Commands

`<folder>` is the Home Assistant folder, relative to the Linux home. It holds `venv/` and `config/`.

| Command | Does | Result |
|---|---|---|
| `apply.sh <folder> [--no-restart]` | checks, installs, restarts | 0; or 1 and one line `REFUSED: <reason>`, with nothing changed. A failed restart passes on the code of `start.sh` or `stop.sh` |
| `start.sh`, `stop.sh` | as today; the folder is the one the script lies in | as today; `start.sh` refuses a second copy |
| `register-task.ps1 -Distro <name> -Folder <folder>` | registers the logon task and proves it with one real start | `PASS` or `FAILED` line |
| `register-wake-task.ps1 -Distro <name> -Folder <folder> -Days <day,day> -At <HH:mm>` | registers the weekly wake task and proves it with one run that stops nothing | `PASS` or `FAILED` line; a `WARNING` line for a power setting that defeats the wake |
| `ensure-ha.cmd <name> <folder>` | runs `start-ha.cmd` | 0 when Home Assistant was started or `start.sh` answers `REFUSED: already running`; any other exit code as it is |

All parameters are required. The name and the folder accept only letters, digits and `. _ - /`, the days only full English day names, the time only `HH:mm`. The task stores them, so no file here holds them. `start-ha.cmd` receives them from the task and runs `wsl.exe -d <name> --cd ~ bash <folder>/start.sh`.

**`apply.sh`, in order:**

1. Refuse when `config/` or `venv/` is missing, when `configuration.yaml` has no `packages: !include_dir_named packages` line (one behind a `#` does not count; print the two lines to add), or when `x`, `y` or the tolerance is not a whole number.
2. Make a temporary folder with links to the live config's visible files and a copy of its `packages/`, and put the new package there. Hidden folders are not linked.
3. Run `check_config --info automation` on it, at most 180 s. Refuse on a non-zero exit code (print the last 20 lines), when the messages before the list of automations hold `Failed config`, `Incorrect config` or `ERROR` (print that line and the 4 after it), or when the list has no automation with the id `robot_meet`.
4. Copy the package beside its target and rename it into place; copy `start.sh` and `stop.sh`.
5. Unless `--no-restart`: run `stop.sh`, then `start.sh`.

It never writes `secrets.yaml`, `configuration.yaml` or `automations.yaml`.

## Behaviour

Tests are silent and move nothing. "Live switch" marks a test that needs a real Home Assistant: it is skipped unless `ROBOT_MEET_LIVE=<distro>:<folder>` is set. It only reads the live copy.

| AC | Traces | Given / when | Pass when | Fail when | Test |
|---|---|---|---|---|---|
| AC-1 | secrets.v1 | the package, the example and the key table above | all three name the same keys; entities, position, tolerance, time, days, texts and Python path in the package are all `!secret` | a key is missing from one of them, or the package holds such a value itself, or the alias is not `Robot meet` | `tests/test_robot_meet.py::test_package_example_and_contract_name_the_same_keys` |
| AC-2 | secrets.v1; live switch | a temporary config with the package and the example, checked by the real Home Assistant | exit code 0, no `Failed config`, `Incorrect config` or `ERROR`, and the resolved output shows the automation `robot_meet` | any of these words, or no automation | `tests/test_robot_meet.py::test_home_assistant_accepts_the_example` |
| AC-3 | apply.sh | a temporary folder with its own secrets, configuration and automations, and a fake `hass` that accepts; `--no-restart`, run twice | the package is installed; the three files are byte-identical both times | one of them changed, or the package is missing | `tests/test_robot_meet.py::test_apply_keeps_the_users_files` |
| AC-4 | apply.sh refusals | one fault each: no packages line; that line behind a `#`; x is `abc`; no tolerance; no `venv/`; a wrong call; a check that does not list `robot_meet`; `hass` exits 1; `hass` exits 0 with the real `Incorrect config` text, then with the real `ERROR` text; the fake `hass` also records the installed package while it runs | exit code 1, a `REFUSED` line naming that fault, the earlier package byte-identical during and after the check, `start.sh` and `stop.sh` untouched | exit code 0, another reason, or any changed file | `tests/test_robot_meet.py::test_apply_refuses_and_changes_nothing` |
| AC-5 | alerts | the steps of the package; its alert code run with `publish` replaced, a text with an emoji and an apostrophe | each of the three ends in the run diagram has exactly one alert; the go-to has `continue_on_error`, the wait has `00:05:00` and `continue_on_timeout`; `publish` gets a valid envelope with both texts intact and source `robot-meet` | an end without an alert, or a changed text | `tests/test_robot_meet.py::test_every_outcome_sends_one_alert` |
| AC-6 | nothing personal | every file git would publish; a planted path under a WSL drive mount, built from parts; a file `robot-meet/secrets.yaml` | the scan is clean, reports the planted path, and git ignores the file | a find, a missed sample, or a file git would add | `tests/test_docs.py::test_published_files_hold_nothing_personal`, `tests/test_robot_meet.py::test_private_settings_stay_out_of_git` |
| AC-7 | switch-over; live switch | the live copy after the switch | first, and before anything else, exactly one Home Assistant process runs (the test never starts one); the newest recorded state of `automation.robot_meet` is `on` and newer than the process start; the package resolves to the values in the live `secrets.yaml`; exactly one automation in the config calls the go-to; `start.sh` answers `REFUSED` with the process unchanged | `off` or old, another value, two automations, no process or two; a failure names keys and counts, never a value | `tests/test_robot_meet.py::test_live_copy_runs_this_package_once` |
| AC-8 | wake task | `ensure-ha.cmd` through the hidden starter, with a stand-in for `wsl.exe`; `register-wake-task.ps1` with a stand-in for every command that reaches the system | only `REFUSED: already running` with exit code 1 becomes 0; the task is weekly, hidden, wakes the computer, starts late if missed, and has a local start time; `PASS` needs task result 0, page status 200 and one process; wake timers that are off give a `WARNING`; a bad day or time registers nothing | another failure becomes 0, a start time with a time zone, a `PASS` without one of the three, or a task from a bad value | `tests/test_robot_meet.py::test_wake_starter_accepts_only_a_running_copy`, `tests/test_robot_meet.py::test_wake_task_wakes_the_computer_and_leaves_home_assistant_alone`, `tests/test_robot_meet.py::test_wake_task_says_what_is_wrong`, `tests/test_robot_meet.py::test_wake_task_refuses_bad_days_and_times` |

## Outcomes

| Dimension | Level | Row or n/a reason | AC |
|---|---|---|---|
| success | L3 | the schedule runs from this package with the private values | AC-7 |
| invalid input | L3 | a wrong setting is refused before it is installed | AC-4 |
| dependency fails | L3 | a failed go-to still ends in the "lost" alert | AC-5 |
| timeout | L3 | a robot that never arrives ends in the "lost" alert after 5 minutes | AC-5 |
| crash mid-step | L3 | the check runs on a temporary folder, so an unfinished install leaves the earlier package | AC-4 |
| concurrent actor | L3 | a second start is refused, and the wake task takes that for success (the refusal itself: AC-7) | AC-8 |
| duplicate or replay | L3 | installing twice gives the same result; the old and new schedule never both run | AC-7 |
| arrival channel | L3 | settings arrive only through `secrets.yaml` | AC-1 |
| performance or cost | L1 | one short run on a few days a week | - |
| security | L3 | no personal value is published | AC-6 |
| data and compatibility | L3 | the user's own files stay byte-identical | AC-3 |
| operability | L3 | a refusal names its reason | AC-4 |

## Approach

| Option | Verdict |
|---|---|
| One Home Assistant package file, settings through `!secret` | chosen: both are Home Assistant's own mechanisms, and installing touches no user file |
| Keep replacing `automations.yaml` and cutting `configuration.yaml` | rejected: destroys other automations ([probe](evidence/probe.md), G1) |
| A settings file in this folder that `apply.sh` copies or merges into `secrets.yaml` | rejected: two copies that drift, and a way to overwrite other secrets |
| A Home Assistant blueprint | rejected: cannot hold the alert command, and its inputs are saved in `automations.yaml` |

| Choice | Default | Why | Reversible by |
|---|---|---|---|
| Folder | `robot-meet/` at the root | flat like `contracts/` and `scripts/`, same name as the keys; no empty level for a second Home Assistant part | renaming it and registering the task again |
| Home of the private file | only the live `secrets.yaml` | Home Assistant reads it there; one copy, outside every repository | copying it elsewhere |
| Alert texts | settings | they name a place, and the present texts stay word for word | moving them back |
| Distro and folder | parameters, stored in the task | needed once; not worth a second settings file | adding such a file |
| New automation id | `robot_meet` | a neutral name; the old entry stays as an unavailable row, to delete by hand | the old id in the backup |
| TeleFi source | `robot-meet` | the old label names a private project | one word |

## Build plan

One builder. The files depend on each other, and a second builder would only wait.

| Owner | Files |
|---|---|
| builder | `robot-meet/`: `robot_meet.yaml`, `secrets.example.yaml`, `apply.sh`, `start.sh`, `stop.sh`, `start-ha.cmd`, `register-task.ps1`, `README.md`; `tests/test_robot_meet.py`, `tests/live_check.py`; `tests/test_docs.py` (the kind "WSL drive mount" and its sample); `.gitignore` (`secrets.yaml`); `.gitattributes` (`*.cmd` with CRLF); one link and limits line in the root `README.md`; a row in `docs/DECISIONS.md` |
| main session | the live switch-over, the line in `CLAUDE.md` that says this part's settings live in Home Assistant, the push |

- Keep the automation's steps as they are. Only values become `!secret`, and the package passes `robot_meet_alert_python` to the alert, which runs `env "{{ python }}" -c ...`.
- On Windows the tests run `apply.sh` with the Bash that comes with Git, found through `git --exec-path`. Plain `bash` can be the one of WSL.
- `robot-meet/README.md` is the guide: what it needs (the [Dreame integration](https://github.com/Tasshack/dreame-vacuum), 2.0.3 or later, and TeleFi), find your point, fill in the keys, add the packages line, apply, register. It names the limits: computer awake; scripts are for Home Assistant in WSL, while the package works in any installation that can run the alert command; a wrong entity name is not caught before a run.
- It also holds the safety rules: first go-to watched by a person, and never publish the hidden storage folder, which holds the robot account's tokens.

## Switch-over

```mermaid
flowchart TD
    B["back up live files"] --> E["add values, remove old parts,<br/>add packages line"] --> A["apply.sh"]
    A -->|AC-7 passes| T["new logon task,<br/>remove old one"] --> R["first scheduled<br/>run is right"] --> X["archive the<br/>private folder"]
    A -->|refused, or AC-7 fails| K["restore backup,<br/>restart"]
```

1. Start at least one hour before, and not during, a scheduled run. Do steps 2 to 5 in one sitting.
2. Copy `configuration.yaml`, `automations.yaml`, `secrets.yaml`, `start.sh` and `stop.sh` to a backup folder inside the live folder.
3. Add the keys to `secrets.yaml`, with the present values and texts word for word.
4. Remove the old automation and the old alert command, and add the packages line. The running copy still holds the old schedule in memory until the restart.
5. Run `apply.sh`, then AC-2 and AC-7 with the live switch on. Compare time, days, position, tolerance and texts with the backup: all equal.
6. Register the new task, and remove the old one only after `PASS`. Run AC-7 again.
7. The next scheduled run is the pilot. After the right alert arrives, move the private folder to the archive and add its row to the archive index. Until then it is the way back.

**Rollback:** copy the backup over the live files, delete `packages/robot_meet.yaml`, restart with `stop.sh` and `start.sh`. If the old task is gone, register it from the private folder. Never run the private folder's own `apply.sh` during the trial: it would bring the old schedule back beside the new one.

**Before the push:** the main session searches the tree for the live entity names, coordinates and the maintainer's private names and places. That list stays outside this repository.

## Assumptions

Each row gives its basis and kind. A1 and A2 are readings of the request, for the maintainer to correct.

| Assumption | Observed | If violated |
|---|---|---|
| A1 (assumed, intent): "private, git-ignored file" is met by a file that lies outside every repository | `docs/work/robot-meet-v1/evidence/probe.md:21` the live file exists and is empty of real keys | flag: add a git-ignored copy here if a backup is wanted |
| A2 (assumed, intent): the alert texts stay word for word, and only the sender label changes | `notify.py:6` each part has its own label | flag: change one word |
| A3 (derived, technical): `!secret` works in a package for numbers, lists and templates | `docs/work/robot-meet-v1/evidence/probe.md:29` | refuse: the check fails before the install |
| A4 (derived, technical): the exit code of the check is not enough | `docs/work/robot-meet-v1/evidence/probe.md:31` | keep: the text search stays |
| A5 (derived, technical): the live state can be read without a token | `docs/work/robot-meet-v1/evidence/probe.md:41` | defer: read it on the automation page |
| A6 (assumed, technical): a wrong entity name or an unreachable point ends in the "lost" alert | `docs/work/robot-meet-v1/evidence/probe.md:33` the check does not see it | flag: the first go-to is watched |

Standing preferences applied: every tunable value in one file; extension only where needed; hidden background jobs without admin rights; silent tests; a pilot on a real run before it counts as done. Open questions: none.

## Probe

[evidence/probe.md](evidence/probe.md): what the private source does, what Home Assistant's check catches, and what can be read from the live copy. 2027-01-01.

## Changes since baseline

| Date | Kind | Stage | Change | Why (what exposed it) | Who asked | Test |
|---|---|---|---|---|---|---|
| 2027-01-01 | correction | implement | the automation's alias is exactly `Robot meet` | Home Assistant names the entity after the alias, and the earlier alias names a place in a home | design review | `tests/test_robot_meet.py::test_package_example_and_contract_name_the_same_keys` |
| 2027-01-01 | correction | implement | AC-7 reports key names and counts only; the comparison runs inside WSL in `tests/live_check.py` and sends back no value | pytest prints compared values, and these are private | design review | `tests/test_robot_meet.py::test_a_wrong_live_value_is_reported_by_name_only` |
| 2027-01-01 | correction | implement | `apply.sh` accepts only a packages line that is not behind a `#`, and refuses when the check does not list the automation `robot_meet` | with the line commented out the check passes and the package is never loaded | design review | `tests/test_robot_meet.py::test_apply_refuses_and_changes_nothing` |
| 2027-01-01 | correction | implement | AC-7 first requires exactly one Home Assistant process, the one of this folder, and ends there otherwise | its `start.sh` step would start a copy that is not running | design review | `tests/test_robot_meet.py::test_live_copy_runs_this_package_once` (live switch) |
| 2027-01-01 | correction | implement | the guide says that the alert's Python needs `telefi` and that Home Assistant's own does not have it; the rollback forbids the private `apply.sh` during the trial | both would fail only at a run: no alert, or two schedules | design review | none: text only |
| 2027-01-01 | correction | implement | the check runs with `--info automation`; the three words are searched only in the messages before the list of automations, without colour codes | the plain check prints no automation, and the list holds the user's own texts, where a word such as ERROR is no fault | builder's probe | `tests/test_robot_meet.py::test_apply_refuses_and_changes_nothing` |
| 2027-01-01 | correction | implement | loosens: for a reported word, `apply.sh` prints that line and the 4 after it, not the last 20 | the check prints the whole package after the cause, so the last 20 lines hid the cause and showed settings | builder's rehearsal with the real check | `tests/test_robot_meet.py::test_apply_refuses_and_changes_nothing` |
| 2027-01-01 | correction | implement | the logon task's proof waits up to 6 minutes, not 3, and also fails when `stop.sh` fails | `start.sh` itself waits up to 5 minutes, so a slow first start was reported as failed | builder | none: registering a task is a live step |
| 2027-01-01 | scope added | implement | `pyyaml` in `requirements.txt`, and `tests/live_check.py` | the tests read YAML; the live comparison needs Home Assistant's own Python | builder | `tests/test_robot_meet.py::test_package_example_and_contract_name_the_same_keys` |
| 2027-01-01 | scope added | implement | tests for the line endings and for the hidden starter's arguments and exit code | the scripts cross three shells, each with its own rules, and no criterion covered that | builder | `tests/test_robot_meet.py::test_scripts_have_the_line_endings_their_shell_needs`, `tests/test_robot_meet.py::test_hidden_starter_passes_the_folder_and_the_exit_code` |
| 2027-01-01 | scope added | implement | `register-wake-task.ps1`, `ensure-ha.cmd`, the task `Camwatch_RobotMeetWake`, AC-8 and a step in the guide | the computer may be asleep at the start time, and Home Assistant does not run a missed slot | maintainer | `tests/test_robot_meet.py::test_wake_starter_accepts_only_a_running_copy`, `tests/test_robot_meet.py::test_wake_task_wakes_the_computer_and_leaves_home_assistant_alone`, `tests/test_robot_meet.py::test_wake_task_says_what_is_wrong`, `tests/test_robot_meet.py::test_wake_task_refuses_bad_days_and_times` |
| 2027-01-01 | correction | implement | the wake task's start time is stored without a time zone | the cmdlet stores it in UTC, so the wake would be an hour off after a clock change | builder's probe | `tests/test_robot_meet.py::test_wake_task_wakes_the_computer_and_leaves_home_assistant_alone` |
| 2027-01-01 | correction | implement | the wake timer warning also appears for the setting "Important Wake Timers Only" | that setting does not let an ordinary task wake the computer | builder | `tests/test_robot_meet.py::test_wake_task_says_what_is_wrong` |
| 2027-01-01 | scope added | implement | a second warning, and a command in the guide, when Windows sleeps again within 15 minutes of an unattended wake | this hidden power setting is 2 minutes on the tested computer, shorter than the 10 minutes between the wake and the start time | builder's probe | `tests/test_robot_meet.py::test_wake_task_says_what_is_wrong` |
