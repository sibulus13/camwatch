#!/usr/bin/env bash
# Stop the Home Assistant that lives in the folder this script lies in, and confirm the process is gone.
set -euo pipefail
S="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PIDFILE="$S/hass.pid"
TERM_TIMEOUT_S=60
KILL_TIMEOUT_S=10

pids=$(pgrep -u "$USER" -f "$S/venv/bin/hass" || true)
if [ -z "$pids" ]; then rm -f "$PIDFILE"; echo "STOPPED: nothing was running"; exit 0; fi

gone() { ! pgrep -u "$USER" -f "$S/venv/bin/hass" > /dev/null; }
kill -TERM $pids
for _ in $(seq "$TERM_TIMEOUT_S"); do gone && break; sleep 1; done
if ! gone; then
  kill -KILL $(pgrep -u "$USER" -f "$S/venv/bin/hass") 2>/dev/null || true
  for _ in $(seq "$KILL_TIMEOUT_S"); do gone && break; sleep 1; done
fi
if gone; then rm -f "$PIDFILE"; echo "STOPPED: pid $(echo $pids) gone"; exit 0; fi
echo "FAILED: still running: $(pgrep -u "$USER" -f "$S/venv/bin/hass" | tr '\n' ' ')"; exit 1
