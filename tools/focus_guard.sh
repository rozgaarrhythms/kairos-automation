#!/bin/zsh
# Per user: if macOS desktop focus jumps to an automation Chrome while the user is idle (>2 s), the active company is blocklisted
# and only that run restarts. Exits when no Kairos loop remains.

F=/Library/Frameworks/Python.framework/Versions/3.13/bin/python3
cd "$(dirname "$0")/.."
prev=$($F tools/desktop.py active)
while pgrep -f "tools/forever.sh" >/dev/null || { sleep 30; pgrep -f "tools/forever.sh" >/dev/null; }; do
  idle=$(ioreg -c IOHIDSystem | awk '/HIDIdleTime/ {print int($NF/1000000000); exit}')
  d=$($F tools/desktop.py active)
  f=$(osascript -e 'tell application "System Events" to get unix id of first process whose frontmost is true' 2>/dev/null)
  if [ "$d" != "$prev" ]; then
    if pgrep -f "chrome-automation" | grep -qx "$f" && [ "$idle" -ge 2 ]; then
      who=$(ps -o command= -p "$f" | sed -n 's|.*chrome-automation/\([^ ]*\).*|\1|p')
      [ -z "$who" ] && who="default"
      [ -d "$PWD/people/$who" ] && H="$PWD/people/$who" || H="${JOBS_HOME:-$PWD}"
      co=$($F -c "
import json,os
best=('',0)
for n in ('current.json','autopilot.json'):
    p=os.path.join('$H','data',n)
    try:
        d=json.load(open(p)); c=d.get('company') or (d.get('current') or {}).get('company','')
        if c and os.path.getmtime(p)>best[1]: best=(c,os.path.getmtime(p))
    except Exception: pass
print(best[0])" 2>/dev/null)
      [ -n "$co" ] && echo "$co" >> "$H/data/focus_blocklist.txt"
      echo "$(date +%T) SELF-JUMP desktop $prev -> $d ($who's Chrome, idle ${idle}s) on [$co]: blocked, restarting $who"
      kill $(cat "$H/data/autopilot.pid") 2>/dev/null; sleep 20   # forever.sh starts the next round in 15 s
    fi
    echo "$(date +%T) desktop $prev -> $d (idle ${idle}s) ok"
  fi
  prev=$d; sleep 1
done
echo "$(date +%T) no Kairos loop left"
