#!/usr/bin/env bash
# Start the one Home Assistant that lives in the folder this script lies in. Refuses a second copy.
set -euo pipefail
S="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PIDFILE="$S/hass.pid"
PORT=8123
START_TIMEOUT_S=300

is_ours() { [ -r "/proc/$1/cmdline" ] && tr '\0' ' ' < "/proc/$1/cmdline" | grep -q "$S/venv/bin/hass"; }

if [ -f "$PIDFILE" ] && is_ours "$(cat "$PIDFILE")"; then
  echo "REFUSED: already running, pid $(cat "$PIDFILE")"; exit 1
fi
if pgrep -u "$USER" -f "$S/venv/bin/hass" > /dev/null; then
  echo "REFUSED: a hass process from $S runs without a pid file: $(pgrep -u "$USER" -f "$S/venv/bin/hass" | tr '\n' ' ')"; exit 1
fi
rm -f "$PIDFILE"

# Keep runtime pip installs and caches inside that folder.
export XDG_CACHE_HOME="$S/cache" UV_CACHE_DIR="$S/cache/uv" UV_NO_CONFIG=1
export PATH="$S/venv/bin:$PATH"
setsid nohup "$S/venv/bin/python" "$S/venv/bin/hass" -c "$S/config" > "$S/hass.stdout.log" 2>&1 < /dev/null &
echo $! > "$PIDFILE"
pid=$(cat "$PIDFILE")

for _ in $(seq "$START_TIMEOUT_S"); do
  if ! is_ours "$pid"; then echo "FAILED: process $pid exited; see $S/hass.stdout.log"; rm -f "$PIDFILE"; exit 2; fi
  if curl -s -o /dev/null --max-time 2 "http://127.0.0.1:$PORT/"; then
    echo "STARTED: pid $pid, http://localhost:$PORT"; exit 0
  fi
  sleep 1
done
echo "TIMEOUT: pid $pid alive but port $PORT silent after ${START_TIMEOUT_S}s (first start installs packages; run stop.sh, then check $S/config/home-assistant.log)"
exit 3
