"""Kairos agent: runs on a partner/secondary computer so applications go out from their own Chrome,
their own logins and their own residential connection, while the engine stays on the primary host.

It keeps three things alive and repairs them every 30 s:
  1. Chrome with a dedicated Kairos profile and DevTools on 127.0.0.1:9223 (the person logs in there once).
  2. A gate on 127.0.0.1:9324 that lets a request through to Chrome only with this person's Kairos key.
  3. A free Cloudflare quick tunnel to the gate, whose address is reported to the Kairos front door.
Standard library only, so it ships as one file. Config: ~/Library/Application Support/Kairos/agent.json
"""
import hmac
import http.client
import json
import os
import re
import socket
import socketserver
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

APP = Path(os.environ.get("KAIROS_APP") or Path.home() / "Library" / "Application Support" / "Kairos")
CONF = json.loads((APP / "agent.json").read_text())
KEY = CONF["key"]
FRONT = CONF.get("front", os.environ.get("KAIROS_FRONT_URL", "https://your-kairos-worker.workers.dev"))
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
PROFILE = Path(os.environ.get("KAIROS_PROFILE") or Path.home() / ".kairos-chrome")
CDP, GATE = 9223, 9324
CLOUDFLARED = str(APP / "cloudflared")
UA = {"User-Agent": "kairos-agent/1"}


def log(msg):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    with open(APP / "agent.log", "a") as f:
        f.write(line + "\n")


# ---- 1. Chrome --------------------------------------------------------------------------------------------------
def chrome_up():
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{CDP}/json/version", timeout=3)
        return True
    except Exception:
        return False


def start_chrome(first=False):
    PROFILE.mkdir(exist_ok=True)
    pages = ["https://www.naukri.com/nlogin/login", FRONT] if first else [FRONT]
    subprocess.Popen([CHROME, f"--remote-debugging-port={CDP}", f"--user-data-dir={PROFILE}", "--no-first-run",
                      "--no-default-browser-check", *pages],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


# ---- 2. Gate ----------------------------------------------------------------------------------------------------
def read_head(sock):
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(65536)
        if not chunk:
            return None, b""
        data += chunk
        if len(data) > 256 * 1024:
            return None, b""
    head, rest = data.split(b"\r\n\r\n", 1)
    return head.decode("latin-1"), rest


def pipe(src, dst):
    try:
        while True:
            chunk = src.recv(65536)
            if not chunk:
                break
            dst.sendall(chunk)
    except OSError:
        pass
    finally:
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class Gate(socketserver.BaseRequestHandler):
    """One request per connection (Connection: close), except WebSocket upgrades, which stay open as DevTools."""

    def handle(self):
        client = self.request
        head, rest = read_head(client)
        if not head:
            return
        lines = head.split("\r\n")
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        if not hmac.compare_digest(headers.get("x-kairos-gate", ""), KEY):
            client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 9\r\nConnection: close\r\n\r\nforbidden")
            return
        upgrade = headers.get("upgrade", "").lower() == "websocket"
        if not upgrade:
            return self.one_request(client, lines[0], headers, rest)
        drop = {"x-kairos-gate", "host", "origin", "connection"} | {k for k in headers if k.startswith("cf-")}
        out = [lines[0], f"Host: localhost:{CDP}", "Connection: Upgrade" if upgrade else "Connection: close"]
        out += [f"{k}: {v}" for k, v in headers.items() if k not in drop]
        try:
            upstream = socket.create_connection(("127.0.0.1", CDP), timeout=10)
        except OSError:
            client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        upstream.settimeout(None)
        client.settimeout(None)
        upstream.sendall(("\r\n".join(out) + "\r\n\r\n").encode("latin-1") + rest)
        t = threading.Thread(target=pipe, args=(upstream, client), daemon=True)
        t.start()
        pipe(client, upstream)
        t.join()


    @staticmethod
    def one_request(client, first_line, headers, rest):
        """Plain HTTP: answer exactly one request and close, so a reused tunnel connection never skips the key check."""
        length = int(headers.get("content-length") or 0)
        body = rest
        while len(body) < length:
            chunk = client.recv(65536)
            if not chunk:
                break
            body += chunk
        method, path = first_line.split(" ")[:2]
        try:
            conn = http.client.HTTPConnection("127.0.0.1", CDP, timeout=30)
            conn.request(method, path, body=body or None, headers={"Host": f"localhost:{CDP}"})
            r = conn.getresponse()
            data = r.read()
            conn.close()
            head = (f"HTTP/1.1 {r.status} {r.reason}\r\nContent-Type: {r.getheader('Content-Type', 'text/plain')}\r\n"
                    f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n")
            client.sendall(head.encode("latin-1") + data)
        except OSError:
            client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")


class GateServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


# ---- 3. Tunnel --------------------------------------------------------------------------------------------------
def open_tunnel():
    out = APP / "tunnel.log"
    out.write_text("")
    proc = subprocess.Popen([CLOUDFLARED, "tunnel", "--url", f"http://localhost:{GATE}", "--protocol", "http2",
                             "--no-autoupdate"], stdout=subprocess.DEVNULL, stderr=open(out, "a"))
    for _ in range(60):
        m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", out.read_text())
        if m:
            return proc, m.group(0)
        time.sleep(1)
    proc.kill()
    return None, None


def register(url):
    req = urllib.request.Request(f"{FRONT}/_kairos/agent", method="POST", data=json.dumps({"origin": url}).encode(),
                                 headers={**UA, "Content-Type": "application/json", "X-Kairos-Agent": KEY})
    urllib.request.urlopen(req, timeout=20).read()


def tunnel_alive(url):
    try:
        urllib.request.urlopen(urllib.request.Request(f"{url}/json/version", headers=UA), timeout=15)
        return False                                  # the gate must refuse us; an open answer means something is wrong
    except urllib.error.HTTPError as e:
        return e.code == 403
    except Exception:
        return False


def main():
    APP.mkdir(parents=True, exist_ok=True)
    log("Kairos agent starting")
    subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])     # no idle sleep while Kairos runs; screen may sleep
    threading.Thread(target=GateServer(("127.0.0.1", GATE), Gate).serve_forever, daemon=True).start()
    first = not PROFILE.exists()
    tunnel = None                                     # [process, url, started_at, registered_at]
    while True:
        try:
            if not chrome_up():
                log("Chrome is not running, starting it")
                start_chrome(first)
                first = False
                time.sleep(5)
            if tunnel and (tunnel[0].poll() is not None or
                           (time.time() - tunnel[2] > 45 and not tunnel_alive(tunnel[1]))):
                log(f"tunnel {tunnel[1]} lost, reopening")
                tunnel[0].kill()
                tunnel = None
            if not tunnel:
                proc, url = open_tunnel()
                if url:
                    tunnel = [proc, url, time.time(), 0]
                    log(f"tunnel {url}")
            if tunnel and time.time() - tunnel[3] > 300:
                register(tunnel[1])
                if not tunnel[3]:
                    log("reported to Kairos")
                tunnel[3] = time.time()
        except Exception as exc:
            log(f"{type(exc).__name__}: {exc}")
        time.sleep(30)


if __name__ == "__main__":
    sys.exit(main())
