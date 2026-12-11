#!/bin/bash
# Start one user's dashboard (and, with "chrome", their dedicated Chrome) on the shared engine.
#   bash tools/person.sh default             -> dashboard http://localhost:8791, Chrome port 9222
#   bash tools/person.sh partner chrome      -> dashboard http://localhost:8792, Chrome port 9223, data in people/partner
#   JOBS_HOME=~/kairos-workspaces/me bash tools/person.sh me chrome
cd "$(dirname "$0")/.."
PERSON="${1:-default}"
if [ -n "${JOBS_HOME:-}" ]; then
  export JOBS_PERSON="$PERSON" JOBS_CDP_PORT="${JOBS_CDP_PORT:-9222}"
  PORT="${JOBS_DASHBOARD_PORT:-8791}"
elif [ -d "$PWD/people/$PERSON" ]; then
  export JOBS_HOME="$PWD/people/$PERSON" JOBS_PERSON="$PERSON" JOBS_CDP_PORT="${JOBS_CDP_PORT:-9223}"
  PORT="${JOBS_DASHBOARD_PORT:-8792}"
else
  export JOBS_PERSON="$PERSON" JOBS_CDP_PORT="${JOBS_CDP_PORT:-9222}"
  PORT="${JOBS_DASHBOARD_PORT:-8791}"
fi
mkdir -p "${JOBS_HOME:-$PWD}/data"
if [ "$2" = "chrome" ]; then
  .venv/bin/python -c "from engine.apply import chrome; print(chrome.start('https://mail.google.com'))"
  .venv/bin/python -c "from engine.apply import chrome; chrome.open_tab('https://www.naukri.com/nlogin/login')"
fi
nohup .venv/bin/jobs serve --port "$PORT" > "${JOBS_HOME:-$PWD}/data/serve.log" 2>&1 &
echo "dashboard for $PERSON: http://localhost:$PORT"
