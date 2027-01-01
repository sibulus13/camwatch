#!/usr/bin/env bash
# Check the robot-meet package against your Home Assistant config, install it, restart Home Assistant.
# Usage: apply.sh <folder> [--no-restart]
# <folder> is the Home Assistant folder, relative to your Linux home. It holds venv/ and config/.
# Your secrets.yaml, configuration.yaml and automations.yaml are only read.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CHECK_TIMEOUT_S=180
SHOWN_LINES=20
PACKAGES_LINE='packages: !include_dir_named packages'

refuse() { echo "REFUSED: $1"; exit 1; }

[[ "${1:-}" =~ ^[A-Za-z0-9._/-]+$ && $# -le 2 && "${2:---no-restart}" == --no-restart ]] ||
  refuse "usage: apply.sh <folder> [--no-restart]; the folder holds only letters, digits and . _ - /"
S="$HOME/$1"
C="$S/config"
[ -d "$C" ] || refuse "no config folder in $1"
[ -d "$S/venv" ] || refuse "no venv folder in $1"

# A line that starts with # does not count.
if ! grep -qE "^[[:space:]]+$PACKAGES_LINE[[:space:]]*(#.*)?$" "$C/configuration.yaml"; then
  printf 'Add these two lines to configuration.yaml:\nhomeassistant:\n  %s\n' "$PACKAGES_LINE"
  refuse "configuration.yaml has no packages line"
fi
# Home Assistant's own check accepts any text here.
for key in robot_meet_x robot_meet_y robot_meet_tolerance_mm; do
  line="$(grep "^$key:" "$C/secrets.yaml" | tail -n 1 || true)"
  [[ "$line" =~ ^$key:[[:space:]]+-?[0-9]+[[:space:]]*(#.*)?$ ]] ||
    refuse "$key is missing from secrets.yaml or is not a whole number"
done

# Check a temporary folder, so that a refused package never reaches the live one.
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
for file in "$C"/*; do  # without the hidden folders: they hold the robot account's tokens
  [ "${file##*/}" = packages ] || ln -s "$file" "$tmp/"
done
if [ -d "$C/packages" ]; then cp -RL "$C/packages" "$tmp/packages"; else mkdir "$tmp/packages"; fi
cp "$HERE/robot_meet.yaml" "$tmp/packages/robot_meet.yaml"

export PATH="$S/venv/bin:$PATH" XDG_CACHE_HOME="$S/cache"
code=0
out="$(timeout -k 10 "$CHECK_TIMEOUT_S" "$S/venv/bin/hass" --script check_config -c "$tmp" --info automation 2>&1)" || code=$?
out="$(sed $'s/\x1b\\[[0-9;]*m//g' <<< "$out")"  # no colour codes
# What comes before the list of accepted automations: the list would push the messages out of view.
messages="$(sed '/^Successful config/,$d' <<< "$out")"
if [ "$code" -ne 0 ]; then
  tail -n "$SHOWN_LINES" <<< "$messages"
  refuse "the config check ended with exit code $code (124: it took longer than $CHECK_TIMEOUT_S s)"
fi
# The exit code is also 0 for these.
if bad="$(grep -m 1 -oE 'Failed config|Incorrect config|ERROR' <<< "$messages")"; then
  grep -m 1 -A 4 "$bad" <<< "$messages"  # the cause comes first; a copy of the settings can follow it
  refuse "the config check reports: $bad"
fi
grep -qE '^[[:space:]]+id: robot_meet([[:space:]]|$)' <<< "$out" ||
  refuse "Home Assistant does not see the automation robot_meet; is the packages line under homeassistant: ?"

mkdir -p "$C/packages"
cp "$HERE/robot_meet.yaml" "$C/packages/.robot_meet.yaml.new"  # Home Assistant skips hidden files
mv -f "$C/packages/.robot_meet.yaml.new" "$C/packages/robot_meet.yaml"
cp "$HERE/start.sh" "$HERE/stop.sh" "$S/"
echo "INSTALLED: packages/robot_meet.yaml"

if [ "${2:-}" != --no-restart ]; then
  bash "$S/stop.sh"
  bash "$S/start.sh"
fi
