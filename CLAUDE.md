# homecue (named camwatch until 2027-01-01)

deploymentTier: pre-traffic

This repo is public. Everything committed here is published.

- Test gate: `python -m pytest -q`.
- Keep out of this repo: real camera addresses, passwords, pictures or video of a real home, local paths and names of private projects. Site settings live in the git-ignored `config.json`; `config.example.json` holds neutral values only.
- Only `camera.py` talks to a camera. Only `config.py` reads settings. A new device is a new adapter behind the same seven methods (`README.md`, "Other cameras and devices").
- Anything started on a PC (viewer, leak check) runs one instance, shows no window, has a stop, and ends by itself (`view.py` is the pattern). The leak check is one run per start, never a loop; its schedule is the task of `scripts/register-task.ps1`, and `-Remove` is its stop.
- `robot-meet/` is a Home Assistant package (a scheduled robot go-to with one alert per outcome). A user's values live only in their own `secrets.yaml`; `robot-meet/secrets.example.yaml` holds neutral values only. Its live checks run with `ROBOT_MEET_LIVE=<distro>:<folder>` and only read.
- Commit with the GitHub no-reply address.
