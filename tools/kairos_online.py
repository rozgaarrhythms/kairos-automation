"""Kairos online: keeps every configured dashboard reachable through Cloudflare Workers & quick tunnels.

For each user it makes sure the local dashboard runs, opens a Cloudflare quick tunnel to it, and registers
the tunnel URL with the Kairos front door Worker. A tunnel that dies is reopened and re-registered within a minute.
Configure users via ~/.kairos/people.json (or KAIROS_FRONT_URL / KAIROS_PEOPLE env vars). Log: ~/.kairos/online.log
"""
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOME = Path.home() / ".kairos"
FRONT = os.environ.get("KAIROS_FRONT_URL", "https://your-kairos-worker.workers.dev")
_conf_people = (HOME / "people.json")
if _conf_people.exists():
    _cfg = json.loads(_conf_people.read_text())
    PEOPLE = _cfg.get("dashboards", {"default": 8791})
    CDP_PORTS = _cfg.get("cdp_ports", {"default": 9222})
else:
    PEOPLE = {"default": 8791}
    CDP_PORTS = {"default": 9222}
CLOUDFLARED = "/opt/homebrew/bin/cloudflared"
UA = {"User-Agent": "kairos-online/1"}


def log(msg):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    with open(HOME / "online.log", "a") as f:
        f.write(line + "\n")


def dashboard_up(port):
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/api/task", timeout=5)
        return True
    except Exception:
        return False


def start_dashboard(person):
    subprocess.run(["bash", str(ROOT / "tools" / "person.sh"), person], cwd=ROOT, check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def open_tunnel(person, port):
    out = HOME / f"tunnel-{person}.log"
    out.write_text("")
    proc = subprocess.Popen([CLOUDFLARED, "tunnel", "--url", f"http://localhost:{port}", "--protocol", "http2",
                             "--no-autoupdate"], stdout=subprocess.DEVNULL, stderr=open(out, "a"))
    for _ in range(60):
        m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", out.read_text())
        if m:
            return proc, m.group(0)
        time.sleep(1)
    proc.kill()
    return None, None


def register(person, url):
    req = urllib.request.Request(f"{FRONT}/_kairos/origin", method="POST",
                                 data=json.dumps({"person": person, "origin": url}).encode(),
                                 headers={**UA, "Content-Type": "application/json",
                                          "X-Kairos-Key": (HOME / "key").read_text().strip()})
    urllib.request.urlopen(req, timeout=20).read()


def tunnel_alive(url):
    """A healthy tunnel reaches the dashboard, which refuses us (403) because we do not send the Kairos key."""
    try:
        urllib.request.urlopen(urllib.request.Request(f"{url}/api/task", headers=UA), timeout=15)
        return True
    except urllib.error.HTTPError as e:
        return e.code == 403
    except Exception:
        return False


def sync_replies(person):
    """Each person's Gmail (if they have an app password in the Keychain) is read for replies every 30 minutes."""
    env = dict(os.environ, JOBS_PERSON=person, JOBS_CDP_PORT=str(CDP_PORTS.get(person, 9222)))
    if (ROOT / "people" / person).is_dir():
        env["JOBS_HOME"] = str(ROOT / "people" / person)
    r = subprocess.run([str(ROOT / ".venv" / "bin" / "jobs"), "replies-sync"], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=300)
    out = (r.stdout or r.stderr).strip().splitlines()
    if out and "skipped" not in out[-1]:
        log(f"{person}: replies {out[-1][:160]}")


def main():
    HOME.mkdir(exist_ok=True)
    subprocess.Popen(["caffeinate", "-dims", "-w", str(os.getpid())])
    tunnels = {}                           # person -> [process, url, started_at, last_registered]
    log("Kairos online starting")
    last_mail = 0
    while True:
        if time.time() - last_mail > 1800:
            last_mail = time.time()
            for person in PEOPLE:
                try:
                    sync_replies(person)
                except Exception as exc:
                    log(f"{person}: replies {type(exc).__name__}: {exc}")
        for person, port in PEOPLE.items():
            try:
                if not dashboard_up(port):
                    log(f"{person}: dashboard down, starting it")
                    start_dashboard(person)
                    time.sleep(4)
                t = tunnels.get(person)
                grace = t and time.time() - t[2] < 45
                if t and (t[0].poll() is not None or (not grace and not tunnel_alive(t[1]))):
                    log(f"{person}: tunnel {t[1]} lost, reopening")
                    t[0].kill()
                    t = tunnels.pop(person)
                    t = None
                if not t:
                    proc, url = open_tunnel(person, port)
                    if not url:
                        log(f"{person}: could not open a tunnel, retrying next round")
                        continue
                    t = tunnels[person] = [proc, url, time.time(), 0]
                    log(f"{person}: tunnel {url}")
                if time.time() - t[3] > 600:
                    register(person, t[1])
                    t[3] = time.time()
            except Exception as exc:
                log(f"{person}: {type(exc).__name__}: {exc}")
        time.sleep(60)


if __name__ == "__main__":
    main()
