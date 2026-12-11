#!/bin/zsh
# Keeps one user's Kairos run going, round after round, until paused or stopped.
#   zsh tools/forever.sh [person]              (started by tools/kairos_run.sh; set JOBS_HOME / JOBS_PLATFORMS as needed)
# - waits while data/PAUSE or data/STOP exists, or while another run is alive
# - waits while system load is high (load average 25+)
cd "$(dirname "$0")/.."
PERSON="${1:-default}"
export JOBS_PERSON="$PERSON"
if [ -d "$PWD/people/$PERSON" ]; then
  export JOBS_HOME="${JOBS_HOME:-$PWD/people/$PERSON}"
  export JOBS_CDP_PORT="${JOBS_CDP_PORT:-9223}"
  T="${JOBS_TARGET:-60}"
  P="${JOBS_PLATFORMS:-companies,naukri,indeed,portals,boards}"
else
  export JOBS_CDP_PORT="${JOBS_CDP_PORT:-9222}"
  T="${JOBS_TARGET:-150}"
  P="${JOBS_PLATFORMS:-companies,naukri,indeed,portals,boards}"
fi
H="${JOBS_HOME:-$PWD}"
echo $$ > "$H/data/forever.pid"
note() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$H/data/forever.log"; }
note "forever started for $1"
while true; do
  if [ -f "$H/data/PAUSE" ] || [ -f "$H/data/STOP" ]; then sleep 60; continue; fi
  old=$(cat "$H/data/autopilot.pid" 2>/dev/null)
  if [ -n "$old" ] && ps -o command= -p "$old" 2>/dev/null | grep -q "engine.cli run-all"; then sleep 60; continue; fi
  load=$(sysctl -n vm.loadavg | awk '{print int($3)}')
  if [ "$load" -ge 25 ]; then note "Mac busy (load $load), waiting"; sleep 300; continue; fi
  echo "\n=== round started $(date '+%Y-%m-%d %H:%M') ===" >> "$H/data/autopilot.log"
  .venv/bin/python -u -m engine.cli run-all --target $T --mode auto --platforms $P --visible >> "$H/data/autopilot.log" 2>&1 &
  child=$!
  echo $child > "$H/data/autopilot.pid"
  note "round started (pid $child)"
  wait $child; code=$?
  if [ $code -eq 0 ]; then note "round finished, next one in 20 minutes"; sleep 1200
  else note "round ended with code $code, restarting in 15 s"; sleep 15; fi
done
