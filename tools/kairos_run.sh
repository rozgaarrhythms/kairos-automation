#!/bin/zsh
# Start / pause / resume / stop continuous Kairos runs and the macOS desktop focus guard.
#   zsh tools/kairos_run.sh start <person|all>
#   zsh tools/kairos_run.sh pause <person|all>   (finishes current job, then waits)
#   zsh tools/kairos_run.sh resume <person|all>
#   zsh tools/kairos_run.sh stop <person|all>    (stops loops and active runs)
cd "$(dirname "$0")/.."
home() { [ -d "$PWD/people/$1" ] && echo "$PWD/people/$1" || echo "${JOBS_HOME:-$PWD}"; }
if [ "$2" = "all" ]; then
  who=(default)
  for d in "$PWD/people"/*(/N); do who+=("${d:t}"); done
else
  who=("${2:-default}")
fi
for p in $who; do
  H=$(home $p)
  case "$1" in
    start)
      rm -f "$H/data/PAUSE" "$H/data/STOP"
      f=$(cat "$H/data/forever.pid" 2>/dev/null)
      if [ -n "$f" ] && ps -p "$f" >/dev/null 2>&1; then echo "$p: already running"; else
        nohup zsh tools/forever.sh $p >/dev/null 2>&1 & echo "$p: started"; fi ;;
    pause)  touch "$H/data/PAUSE" "$H/data/STOP"; echo "$p: pausing after the current job" ;;
    resume) rm -f "$H/data/PAUSE" "$H/data/STOP"; echo "$p: resumed" ;;
    stop)   touch "$H/data/STOP"; kill $(cat "$H/data/forever.pid" 2>/dev/null) 2>/dev/null; sleep 2
            kill $(cat "$H/data/autopilot.pid" 2>/dev/null) 2>/dev/null; echo "$p: stopped" ;;
  esac
done
if [ "$1" = "start" ] || [ "$1" = "resume" ]; then
  pgrep -f "tools/focus_guard.sh" >/dev/null || { nohup zsh tools/focus_guard.sh >> data/focus_guard.log 2>&1 & echo "focus guard started"; }
fi
