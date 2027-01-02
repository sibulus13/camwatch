# robot-meet: a robot vacuum drives to a meeting point on a schedule

```mermaid
flowchart LR
    D{"start time:<br/>on dock?"}
    D -->|no| S["alert: skipped"]
    D -->|yes| G["go to x, y"] --> W{"there in<br/>5 min?"}
    W -->|yes| A["alert: ready"]
    W -->|no or<br/>failed| L["alert: lost"]
```

A robot vacuum waits at a door or a landing at a set time, so a person can pick it up there. It is one Home Assistant package file. Your settings stay in Home Assistant's own `secrets.yaml`, outside this repository.

## What it needs

- Home Assistant with the [Dreame integration](https://github.com/Tasshack/dreame-vacuum), 2.0.3 or later, and a robot it can drive.
- [TeleFi](https://pypi.org/project/telefi/) for the phone alert, set up once with its own README.
- For the scripts here: Home Assistant in WSL, in one folder of your Linux home that holds `venv/` and `config/`.

## Set it up

`<distro>` is the name of your WSL distribution. `<folder>` is the Home Assistant folder, relative to your Linux home. Run the commands in PowerShell, in the top folder of this repository.

1. **Find your point.** Drive or carry the robot to the place. In Home Assistant, open Developer tools, States, and the robot's map (`camera.<name>`). Note `x` and `y` of `vacuum_position`.
2. **Fill in the settings.** Copy the keys of [secrets.example.yaml](secrets.example.yaml) into `config/secrets.yaml` of your Home Assistant and change them there. Every key is required; the [contract](../docs/work/robot-meet-v1/README.md#robot-meetsecretsv1) explains each one.
   - `robot_meet_alert_python` must be a Python that has `telefi` installed. Home Assistant's own `venv` does not have it. From WSL this can be your Windows Python: `/mnt/<drive>/<path>/python.exe`.
   - Keep the quotes around the time. No double quote or backslash inside an alert text.
3. **Load packages.** Add to `config/configuration.yaml`, once:

   ```yaml
   homeassistant:
     packages: !include_dir_named packages
   ```

4. **Install.** This checks everything first, then restarts Home Assistant. Add `--no-restart` to restart it yourself.

   ```powershell
   wsl -d <distro> bash robot-meet/apply.sh <folder>
   ```

   `REFUSED: <reason>` means nothing was changed. Fix the reason and run it again. The script never writes your `secrets.yaml`, `configuration.yaml` or `automations.yaml`.
5. **Watch the first go-to.** Stay with the robot. In Developer tools, Actions, call `dreame_vacuum.vacuum_goto` with your robot, `x` and `y`. Send the robot back to its dock. Then open the automation "Robot meet" and choose Run: this drives the robot again and sends a real alert. A robot that is not on its dock gets the "skipped" alert instead.
6. **Start at logon.** This registers a hidden task named `Camwatch_HomeAssistant`. It stops Home Assistant and starts it once through the task, then prints `PASS` or `FAILED`.

   ```powershell
   powershell -ExecutionPolicy Bypass -File robot-meet/register-task.ps1 -Distro <distro> -Folder <folder>
   ```
7. **Wake the computer for it.** Home Assistant skips a start time it slept through. This registers a hidden weekly task named `Camwatch_RobotMeetWake`, which wakes the computer and starts Home Assistant if it does not run. Give the days of `robot_meet_days` as full English names, and a time about 10 minutes before `robot_meet_time`. It runs the task once, stops nothing, and prints `PASS` or `FAILED`.

   ```powershell
   powershell -ExecutionPolicy Bypass -File robot-meet/register-wake-task.ps1 -Distro <distro> -Folder <folder> -Days <day,day> -At <HH:mm>
   ```

   - Waking works from sleep and hibernate. It does not work from shutdown, and by default not on battery.
   - After such a wake, Windows can go back to sleep after about 2 minutes when nobody uses the computer. The script warns when this setting is too short. To keep the computer awake for 20 minutes instead:

     ```powershell
     powercfg /setacvalueindex SCHEME_CURRENT SUB_SLEEP UNATTENDSLEEP 1200
     powercfg /setactive SCHEME_CURRENT
     ```

   - After a change of the days or the time in `secrets.yaml`, run this step again.

Start and stop by hand: `wsl -d <distro> --cd ~ bash <folder>/start.sh`, and the same with `stop.sh`. A second start is refused. After a change in `secrets.yaml`, run step 4 again.

To remove it: delete `config/packages/robot_meet.yaml`, restart Home Assistant, and run `Unregister-ScheduledTask` with `-TaskName Camwatch_HomeAssistant`, and again with `-TaskName Camwatch_RobotMeetWake`. If you registered the recorder, remove its task too ([how](#record-each-run)).

## Record each run

`robot_record.py`, in the top folder of this repository, looks once at what Home Assistant recorded about the last scheduled run and writes one [run file](../README.md#the-run-file), which any page can show. It only reads: no robot moves, no alert is sent, and the automation stays as it is.

| The sentence in the file | Status |
|---|---|
| The robot is at the meeting point. | `ok` |
| The robot was not on its dock, so it did not go. | `failed` |
| The robot started but did not reach the meeting point. / The robot did not leave its dock. | `failed` |
| The automation did not start at its time. | `failed` |
| The run was cut off, so it is not known whether the robot arrived. | `failed` |

1. **Fill in the settings.** Copy the `robot_meet` part of [config.example.json](../config.example.json) into your `config.json`. `robot`, `days` and `time` are the values of `robot_meet_entity`, `robot_meet_days` and `robot_meet_time` in your `secrets.yaml`; change both together.
2. **Give it a token.** In Home Assistant, open your profile, Security, and create a long-lived access token. Put it in your `.env` file as `HOME_ASSISTANT_TOKEN=<token>`. The token can do everything you can do in Home Assistant, so keep it out of every other file. It is sent unencrypted when the address starts with `http`, so use the default address on the same computer.
3. **Try it:** `python robot_record.py`. It prints what it wrote, or one line `FAILED: <name>: <reason>` and writes nothing.
4. **Let it run by itself.** This registers a hidden weekly task named `Camwatch_RobotMeetRecord`, runs it once and prints `PASS` or `FAILED`. Give a time 20 minutes after `robot_meet_time`; a missed start is made up for as soon as possible.

   ```powershell
   powershell -ExecutionPolicy Bypass -File robot-meet/register-record-task.ps1 -Days <day,day> -At <HH:mm>
   ```

The files are `run/robot-meet/runs/<run_id>.json`, one for each scheduled run, named by its start time in UTC. A second look at the same run writes nothing. A run counts as over 10 minutes after its start time.

What it cannot tell: whether the phone got the alert, and, when nothing was recorded around the start time, whether the computer was on. Only the last scheduled run is looked at. An arrival in the last seconds of the 5 minutes can be recorded as not arrived. How it judges: [work item](../docs/work/robot-run-record-v1/README.md#what-is-observed).

To stop it, run the script with `-Remove` instead of the days and the time.

## Safety

- A person watches the first go-to to every new point. Choose a point with no drop near it.
- Never publish or share the hidden `config/.storage` folder: it holds the robot account's tokens. `apply.sh` does not read it.
- `secrets.yaml` holds your home's values. Git ignores a file of that name here, but keep it out of this folder.

## Limits

- The computer must be awake at the start time. Step 7 wakes it from sleep or hibernate. If it is shut down or still asleep, there is no run and no alert.
- The scripts are for Home Assistant in WSL. The package file works in any installation that can run the alert command.
- A wrong entity name or a point the robot cannot reach is not caught before a run. That run ends in the "lost" alert.
- The robot's map must be the one your point was measured on. This part does not switch maps.
- Only one robot and one point.

## Files

| File | Job |
|---|---|
| `robot_meet.yaml` | the package: schedule, steps, alert command |
| `secrets.example.yaml` | every setting, with neutral values |
| `apply.sh` | check, install, restart |
| `start.sh`, `stop.sh` | run exactly one Home Assistant; `apply.sh` copies them into its folder |
| `register-task.ps1`, `start-ha.cmd` | start at logon without a window |
| `register-wake-task.ps1`, `ensure-ha.cmd` | wake the computer before the start time and make sure Home Assistant runs |
| `register-record-task.ps1` | write down how each scheduled run went |
