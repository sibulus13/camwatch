# Probe for watch-replay-v1, 2027-01-01

```mermaid
flowchart LR
    cam["real camera"] -->|one spike, read-only| S["P1: stored video"]
    files["the fetched video"] -->|offline| J["P2, P5: same<br/>judgement, all day?"]
    log["watch log, code, tests"] -->|read| C["P3: today's behaviour"]
    web["web"] --> W["P4: current practice"]
```

No picture, address or recording file name is kept here. Nothing was written to the camera and no alert was sent.

## P1: fetching stored video from the camera

One camera of the Xiongmai family, over its control port (DVRIP, 34567), in one login.

| # | Message | Result |
|---|---|---|
| S1 | `1440` `OPFileQuery` with `BeginTime`, `EndTime`, `Channel` 0, `DriverTypeMask` `"0x0000FFFF"`, `Event` `"*"`, `StreamType` `"0x00000000"`, `Type` `"h264"` | a list `OPFileQuery` of files, each with `FileName`, `BeginTime`, `EndTime`; at most 64 in a reply |
| S2 | `1424` `OPPlayBack`, `Action` `"Claim"`, `Parameter` {`FileName`, `PlayMode` `"ByName"`, `StreamType` 0, `TransMode` `"TCP"`, `Value` 0, `Channel` 0}, `StartTime`, `EndTime` | `Ret` 100 |
| S3 | `1420`, same body, `Action` `"DownloadStart"` | no JSON reply; data comes as `1426` packets: a 20-byte head, then up to 32768 bytes; an empty packet ends the file |
| S4 | `1420`, same body, `Action` `"DownloadStop"` | ends the transfer |

- The camera records all the time, in files of 5 minutes: H.264, 1088 x 1080, 12 pictures a second, a keyframe about every 8 s.
- A whole file is about 9.4 MB and took about 10 s, so about 31 KB for each second of video.
- `StartTime` may lie inside a file: the data then starts near that moment.
- ffmpeg reads the raw bytes with `-f h264`. The camera's own frame heads need not be removed: the picture was identical with and without them.
- The library's keep-alive timer must be cancelled before the transfer, because it reads from the same connection. `play` does this already.
- After `DownloadStart` the library still holds its `busy` lock, because no reply was read.
- The camera's clock was one hour behind the PC's. Its file times use its own clock.

**Not proven:** a second page after 64 files; the file still being recorded; a camera without a card; a recording of a dark room (none was found, see P5); 100 fetches one after the other (15 were made).

## P2: does a stored picture judge like a live one?

The part fetched from 240 s inside a file was decoded offline and compared with the live watch's own dry picture, using `watch.wet_against_dry`.

| Bytes used | Pictures decoded | Wet share, each of four dry towels | Wettest section |
|---|---|---|---|
| 426 KB | 1 | 0.0% | 0.2% |
| 426 KB | 8, averaged | 0.0% | 0.2% |
| first 300 KB | 8, averaged | 0.0% | 0.2% |
| first 200 KB | none: no keyframe yet | - | - |
| whole file | 8, averaged | 0.0% | 0.6% |

- The stored picture has the same size as the live one and the same brightness within 2 units of 255. Decoding took 0.1 to 0.2 s.
- 200 KB is too little and 300 KB was enough, so 600 KB (about 19 s of video) leaves a margin of two.
- Wet towels are in P5.

## P3: today's watch

Read from the code, the tests and the live watch's log (1478 samples).

| # | Found | Consequence |
|---|---|---|
| W1 | the time between samples: middle 63 s, 99% under 105 s, longest without a sleep 384 s; the two real sleeps were 7822 s and 21379 s | a limit of 900 s separates them clearly |
| W2 | after a restart, two wet samples record a "first wet" section with the time of the restart (`tests/test_watch.py:213`) | worse than a missing answer: after a sleep the alert names a place and a time that nobody saw. "No single section led" appears only when no section is over half wet |
| W3 | a sleeping PC usually does not restart the watch: the same process goes on after the wake | a gap must be looked for before every sample, not only at the start |
| W4 | nothing in the watch ever switches the camera light off; it is switched on only when a live picture is too dark (`watch.py:212`) | the light stays on through a sleep once it is on. A recording is dark when the PC fell asleep while daylight was enough |
| W5 | the first grab after a wake often fails, up to 3 in a row in the log | one failed fetch must not end the replay |
| W6 | `armed` takes the time from the clock itself (`watch.py:157`) | the time must become an argument |

## P4: current practice, read 2027-01-01

- [python-dvr](https://raw.githubusercontent.com/OpenIPC/python-dvr/master/dvrip.py), the maintained relative of the library used here, lists files with the same message and asks again from the last file's end time while a reply is full. It names the codes 109 and 119 as "no file", and 110 and 111 as a successful search. Its download uses the same claim and start messages.
- [Frigate](https://docs.frigate.video/usage/history), a widely used recorder, can search saved recordings again by hand. No feature was found that does it by itself after a pause. It would also have to run on a computer that stays awake.

## P5: real recordings through a whole day, against the live dry picture

Fifteen single pictures, one short read-only session each, 400 KB each. Times are hours after the first of them. Some lie inside real sleeps of the PC, some in daylight.
Towels A and B were dry all the time. C and D were wet and drying, until the watch armed about 17 h after the first picture (the live log shows the same). "Wall" is the wall patch against the dry picture. "Floor" is the lowest and highest value of the floor check of P6 over the four towels.

| Hours | Mean brightness | Wall | Floor | A wet | B wet | C wet | D wet |
|---|---|---|---|---|---|---|---|
| 0 | 124 | 1.01 | 0.95-0.99 | 0% | 0% | 76% | 100% |
| 4.8 | 123 | 1.01 | 0.95-0.99 | 0% | 0% | 68% | 99% |
| 5.8 | 123 | 1.01 | 0.95-0.99 | 0% | 0% | 66% | 90% |
| 7.0 | 124 | 1.01 | 0.97-0.99 | 0% | 0% | 61% | 60% |
| 8.5 | 124 | 1.01 | 1.00-1.02 | 0% | 0% | 48% | 14% |
| 9.1 | 125 | 1.01 | 1.01-1.11 | 0% | 0% | 31% | 14% |
| 9.8 | 125 | 1.01 | 1.00-1.10 | 0% | 0% | 28% | 4% |
| 11.0 | 124 | 1.00 | 1.00-1.08 | 0% | 0% | 27% | 0% |
| 11.1 | 124 | 1.01 | 1.00-1.09 | 0% | 0% | 26% | 1% |
| 11.2 | 124 | 1.01 | 1.00-1.08 | 0% | 0% | 26% | 0% |
| 12.5 | 115 | 0.95 | 0.99-1.09 | 0% | 0% | 34% | 0% |
| 13.8 | 113 | 0.93 | 1.00-1.10 | 0% | 0% | 33% | 0% |
| 15.5 | 124 | 1.00 | 0.99-1.00 | 0% | 0% | 9% | 0% |
| 19.0 | 114 | 0.94 | 0.98-0.99 | 0% | 0% | 0% | 0% |
| 25.8 | 126 | 1.01 | 1.00-1.04 | 0% | 0% | 0% | 0% |

- **Daylight did not read as water in this room**: the two dry towels stayed at 0% in every picture, also in the brightest hour (found in the live log).
- **Stored pictures do show real water**, and its drying, on C and D.
- **No picture was dark.** The mean was 113 to 126 at every hour, during sleeps too. So the dark case is designed but not seen.
- One room, one day, one camera.

**The transfer, 15 times:** 1.3 to 2.6 s each, code 100 each time, files of 300 s. The clock offset was 3597 to 3600 s. The first keyframe's own time stamp was -2 to +9 s from the `StartTime` sent, at places from 0 to 280 s inside a file, so the stamp can prove the time.
**Overlap:** no new failed grab in the live watch's log during the fetches.

## P6: can the floor around a towel tell light from water? No

The check compares the median brightness of the floor within 20 pixels of a towel with what the wall patch predicts. 1.00 means "as expected"; the band tried was 0.92 to 1.20. Slopes of light were laid over the dry picture, with no water.

| Case | Result |
|---|---|
| 15 real pictures | 0.95 to 1.11, all accepted |
| 84 slopes: 10% to 40% darker at the far end, in 12 directions (24 for 25%) | 12 read at least 35% wet on a towel; **4 of the 12 were accepted** |
| the 4 accepted: 25% at 120 degrees, 30% at 150, 40% at 150 and at 180 | 46%, 41%, 100% and 45% wet; lowest floor 0.93, 0.97, 0.95 and 1.05 |
| real water on the floor (made up by the reviewer): all of it 10% darker, or half of it 30% darker | refused at four and at three towels: a real leak would have been held back |
| each side of a towel measured apart | a harmful slope had 0.99 on its darkest side, a real picture with water 0.89; sunlight beside a towel gave up to 1.95 in real pictures. No limit separates them |

An earlier version of this page claimed that the band refuses every harmful slope. That was wrong: only four directions had been tried.
