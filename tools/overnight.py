"""Overnight watcher: keep the one-button autopilot running until the day's target is sent.
    nohup .venv/bin/python tools/overnight.py --target 100 --port 8791 &
- keeps the Mac awake (caffeinate), starts the run through the dashboard API (same path as the button),
- restarts it whenever it stops, every 5 min checks progress, writes data/watcher.log,
- after 3 checks (15 min) with no new application it writes data/STALLED (for Claude/Antigravity to look at) and keeps trying.
"""
import argparse, json, subprocess, sys, time, urllib.request
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--target", type=int, default=100)
ap.add_argument("--port", type=int, default=8791)
ap.add_argument("--platforms", default="naukri")
ap.add_argument("--hours", type=float, default=9)
a = ap.parse_args()
DATA = Path(__file__).resolve().parents[1] / "data"
LOG = DATA / "watcher.log"
API = f"http://localhost:{a.port}/api"


def log(msg):
    with LOG.open("a") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")


def call(path, body=None):
    req = urllib.request.Request(f"{API}/{path}", data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-Jobs": "1", "Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=60))


subprocess.Popen(["caffeinate", "-dimsu", "-t", str(int(a.hours * 3600))])
end, last_sent, idle = time.time() + a.hours * 3600, -1, 0
last_chrome = time.time()
log(f"watcher started: target {a.target} on {a.platforms}")
while time.time() < end:
    try:
        st = call("autopilot")
        sent = st.get("sent_today", 0)
        if sent >= a.target:
            log(f"target reached: {sent} sent today")
            break
        if not st.get("running"):
            (DATA / "STOP").unlink(missing_ok=True)
            if time.time() - last_chrome > 2 * 3600:         # long runs degrade Chrome (pitfall 12): fresh one every 2 h
                subprocess.run([str(Path(__file__).resolve().parents[1] / ".venv/bin/python"), "-c",
                                "from engine.apply import chrome; chrome.stop(); chrome.start('about:blank')"],
                               cwd=str(Path(__file__).resolve().parents[1]), timeout=120)
                last_chrome = time.time()
                log("restarted Chrome (fresh browser every 2 h)")
            call("autopilot", {"action": "start", "target": a.target - sent, "platforms": a.platforms})
            log(f"started run: {sent} sent today, asking for {a.target - sent} more")
        idle = idle + 1 if sent == last_sent else 0
        if idle >= 3:
            (DATA / "STALLED").write_text(f"{time.ctime()}: no new application for 15 min at {sent} sent\n" + json.dumps(st.get("log", [])[-15:], indent=1))
            log(f"STALLED at {sent} sent (see data/STALLED)")
            idle = 0
        last_sent = sent
    except Exception as exc:
        log(f"watcher error: {type(exc).__name__}: {exc}")
    time.sleep(300)
log("watcher finished")
