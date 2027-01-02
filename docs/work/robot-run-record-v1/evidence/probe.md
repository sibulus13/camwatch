# Probe: what Home Assistant shows about a past automation run

2027-01-01. Read in the public source of Home Assistant 2026.12.4 and the Dreame integration. No live request was made: no token is set up. Every line here is still to be confirmed on a real run.

| # | Fact | Where in Home Assistant's source |
|---|---|---|
| P1 | The logbook says "triggered by time" for a start by the schedule, and only "triggered" for a start by hand | `automation/logbook.py`, `homeassistant/triggers/time.py` |
| P2 | The automation's state is written when a run starts and when it ends (`current` goes 0, 1, 0). Each write is one history row, with a new `last_updated` and the old `last_changed` | `automation/entity.py`, `helpers/script.py`, `recorder/core.py` |
| P3 | `last_triggered` and `current` are left out of the stored history, so only the times of the rows tell | `automation/entity.py` |
| P4 | The history API hides such rows unless asked with `significant_changes_only=0` | `history/__init__.py` |
| P5 | The first history row is the last known state before the asked time, with its time set to the asked time; there is none when the entity did not exist | `recorder/history/__init__.py` |
| P6 | A restart or a reload writes rows whose state changed, so `last_changed` equals `last_updated` | `recorder/models/state.py` |
| P7 | The step-by-step trace of a run is on the WebSocket API only | `trace/websocket_api.py` |
| P8 | The robot is `docked`, `cleaning` (also on its way to a point), `returning`, `idle`, `paused` or `error` | Dreame integration, `vacuum.py` |
