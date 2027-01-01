# Decisions

```mermaid
flowchart LR
    spike[spike: one camera,<br/>paper towels] --> split[split: camera, detector,<br/>watch, notify, config]
    split --> public[public repo, MIT]
    public --> next[second detector,<br/>then a shared watch base]
```

| id | date | decision | status | rationale | revisit-when |
|---|---|---|---|---|---|
| D1 | 2026-12-30 | Judge wetness by brightness against a dry reference picture, per hand-marked zone, 16 sections per towel | assumed | proven on real wet and dry towels; no training data needed | false alarms from lighting or moving objects that thresholds cannot remove |
| D2 | 2026-12-30 | A refreshed picture for the live look, not video | assumed | wetness changes over minutes; video adds decoding work and no information | a detector that needs motion |
| D3 | 2026-12-30 | Site settings in one git-ignored `config.json`; password from the environment or a `.env` file, never in the config | confirmed | one home's addresses and zones must not be published | a second site or a shared deployment |
| D4 | 2026-12-30 | Public repository under MIT | confirmed | the maintainer approved; no secrets, addresses or home imagery in the tree | never (cannot be undone once cloned) |
| D5 | 2026-12-30 | Only the Xiongmai control port is implemented for light, volume and speaker; other brands are named, not built | assumed | one camera on hand to verify against | a second camera brand is available to test |
| D6 | 2026-12-30 | Built as a spike without a written work item; the leak watch's shared steps stay inside `watch.py` | assumed | one use case is not enough to know the shared shape | a second detector starts: write its work item first, then lift the shared watch steps |
| D7 | 2026-12-30 | The contracts between the parts are frozen in the [camwatch-v1 work item](work/camwatch-v1/README.md) | confirmed | separate builders can work on the parts at the same time without reading each other's code | a second camera brand is added |
| D8 | 2026-12-30 | `config.py` checks the settings against `contracts/config.v1.json` when it loads them | assumed | one off-the-shelf validator (`jsonschema`) instead of hand-written checks | the extra dependency causes trouble |
| D9 | 2027-01-01 | `robot-meet/` is one Home Assistant package file; its settings are read with `!secret` from the live `secrets.yaml`, and no copy lies in this folder ([work item](work/robot-meet-v1/README.md)) | assumed | both are Home Assistant's own mechanisms; installing touches no user file and no home's values are published | a second robot or a second meeting point |
| D10 | 2027-01-01 | While the leak watch is armed, the camera light stays on, all night included ([work item](work/watch-replay-v1/README.md#the-light)) | confirmed (owner 2027-01-01: light on whenever the picture is dark; the room is assumed always dark) | the camera has no infrared, so a recording made in a dark room shows nothing and the time the PC slept could not be checked | the light disturbs someone, or a camera that sees in the dark is used |
| D11 | 2027-01-01 | The leak watch never holds back an alert because the light changed, and no alarm ends it; it runs until `--reset` or 14 days ([decision](work/watch-replay-v1/README.md#decision-light-or-water)) | confirmed (owner 2027-01-01: yes to keep watching and repeat every 6 hours) | no check tried could tell light from water, and a missed leak is worse than a false alarm | two false alarms from light within one watch, or a detector that does not use brightness |
