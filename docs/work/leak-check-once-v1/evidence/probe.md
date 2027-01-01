# Probe for leak-check-once-v1, 2027-01-01

```mermaid
flowchart LR
    cam["real camera"] -->|"one login, two<br/>read-only questions"| R["P1: what the<br/>card keeps"]
    log["watch log,<br/>earlier probe"] -->|read| D["P2: how long a<br/>towel stays wet"]
    pc["the computer"] -->|read| W["P3: wake events,<br/>task triggers"]
```

No picture, address, file name or password is kept here. Nothing was written to the camera, and the running watch kept its one sample a minute.

## P1: how long the camera keeps a recording

One login: message `1020` with `Name` `"StorageInfo"`, and one file list (`1440`) from 400 days ago until now.

| Read | Value |
|---|---|
| `StorageInfo` | answered with code 100: a list of disks, each with `Partition` entries holding `TotalSpace`, `RemainSpace` (hexadecimal, MB), `OldStartTime`, `NewEndTime` (camera's clock) |
| Largest partition | `0x72dd` = 29,405 MB in total, `0x0` MB left; its newest time was the minute of the probe |
| Second partition | 1,029 MB in total |
| Oldest recording | 72 days old, the same in `StorageInfo` and, within 3 minutes, in the file list |
| The oldest files | clips of about 15 seconds, not the 5-minute files of today |

- **The card shows no space left and the camera still records, so it overwrites.** That is an inference; an overwrite was not seen.
- **72 days is not what to plan with.** The old part holds short clips. The 5-minute files take about 9.4 MB each ([earlier probe, P1](../../watch-replay-v1/evidence/probe.md)), so about 2,700 MB a day, and 29,405 MB hold **about 10 days**. That is calculated, not observed. A read-only check on 2027-01-01 found stored pictures back to 36 hours and none at 48 hours or older, most likely because recording began recently. So at least 36 hours are observed; a daily check is inside both, and the pilot measures it again.
- `OldStartTime` is the start of the oldest file, not a promise that everything since then was recorded.

**Not proven:** the order in which old files are overwritten; whether both kinds of recording share one limit; another camera model.

## P2: how long a towel stays wet

Nobody has measured it. What the records hold:

| Source | Found |
|---|---|
| 15 stored pictures against the dry picture ([earlier probe, P5](../../watch-replay-v1/evidence/probe.md)) | one soaked towel was still 60% wet after 7 hours, another 48% after 8.5 hours |
| The watch's log while it waited for dry towels, judged without a dry picture | one towel's share fell from 78% to 33% in 12 minutes, and another's from 92% to 42% in 5 minutes |

The second row is not a drying time: that judgement has no dry picture, one towel's share rose while the other's fell, and the first source shows that towel soaked hours later. It does show that the reading can move fast, so the step between two looks is 30 minutes and not hours. A small splash is the open case.

**A cheap way to measure it** (5 minutes of hands, about 2 minutes of computer): put one teaspoon of water on one towel and note the time. A day later, read one stored picture per 10 minutes of the first 4 hours and one per hour after that (44 pictures), judge them against the dry picture, and note when no section is over 50% any more. Repeat with a few drops. Nothing has to run meanwhile. The leak check will alert on this water, which is correct.

## P3: the computer

| Question | Found |
|---|---|
| Does a wake leave an event? | yes: 18 events with id 1 from `Microsoft-Windows-Power-Troubleshooter` in the System log in 14 days; readable without admin rights |
| Kind of sleep | S3 |
| Can a task start on it? | an event trigger takes a query on the log and a `Delay` ([Microsoft](https://learn.microsoft.com/en-us/windows/win32/taskschd/taskschedulerschema-eventtriggertype-complextype), read 2027-01-01) |
| A missed 17:00 | `StartWhenAvailable` starts it after a delay of 10 minutes by default, for time-based triggers only ([Microsoft](https://learn.microsoft.com/en-us/windows/win32/taskschd/tasksettings-startwhenavailable), read 2027-01-01) |
| Ending a task | ends `wscript` only; the Python process goes on (README, "Stop the watch") |

The start on a wake was not tried with this job. The pilot proves it.

## P4: two trials for the design fixes

2027-01-01, on made-up data; no camera.

| Trial | Result |
|---|---|
| `os.replace` onto a file another handle has open for reading, on Windows | `PermissionError`, WinError 5; it works as soon as the reader has closed the file |
| A section drawn at random between 45% and 55% at every look for 24 h, 500 seeds; a wet look counts only when the picture one minute later is wet too | found in all 500 |
| Pictures asked inside a hole when only its first look tries both neighbours | a 34-hour hole costs 70; 200 pictures cross 99 hours |
