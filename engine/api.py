"""Local web server: serves the dashboard page and a small JSON API. Bound to this Mac only."""
import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from engine import service
from engine.core import db

WEB = Path(__file__).resolve().parent / "web"
PORT = 8791
MAX_UPLOAD = 15 * 1024 * 1024
GATE_FILE = Path.home() / ".kairos" / "key"


def gate_key():
    if os.environ.get("KAIROS_KEY"):
        return os.environ["KAIROS_KEY"]
    return GATE_FILE.read_text().strip() if GATE_FILE.exists() else ""


class Handler(BaseHTTPRequestHandler):
    server_version = "jobs-engine"

    def log_message(self, *args):       # keep the terminal quiet
        pass

    def send(self, payload, status=200, kind="application/json"):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        """Local visits pass. Anything that came through Cloudflare (the Kairos tunnel) must carry the Kairos key,
        which only the Kairos front door adds after its login, so a leaked tunnel address alone opens nothing."""
        if not (self.headers.get("Cf-Connecting-Ip") or self.headers.get("Cf-Ray")):
            return True
        key = gate_key()
        return bool(key) and hmac.compare_digest(self.headers.get("X-Kairos-Gate", ""), key)

    def handle_api(self, method):
        url = urlparse(self.path)
        parts = [unquote(p) for p in url.path.strip("/").split("/")][1:]      # after "api"
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_UPLOAD:
            return self.send({"error": "file too large"}, 413)
        raw = self.rfile.read(length) if length else b""
        con = db.connect()
        try:
            if method == "GET":
                if parts == ["state"]:
                    return self.send(service.state(con))
                if parts == ["roles"]:
                    return self.send(service.roles(con))
                if parts == ["jobs"]:
                    return self.send(service.jobs(con, **query))
                if len(parts) == 2 and parts[0] == "jobs":
                    found = service.job(con, parts[1])
                    return self.send(found or {"error": "no such job"}, 200 if found else 404)
                if parts == ["task"]:
                    return self.send(service.task_status(con))
                if parts == ["teach"]:
                    return self.send(service.teach_status(con))
                if parts == ["autopilot"]:
                    return self.send(service.autopilot_status(con))
                if parts == ["filters"]:
                    return self.send(service.filters_get(con))
                if parts == ["replies"]:
                    return self.send(service.replies(con))
                if parts == ["needinfo"]:
                    return self.send(service.needinfo(con))
                if parts in (["companies"], ["portals"]):
                    return self.send(service.companies_get(con, parts[0]))
            else:
                # a custom header that other websites cannot send without permission we never grant
                if self.headers.get("X-Jobs") != "1":
                    return self.send({"error": "forbidden"}, 403)
                if parts == ["cv"]:
                    return self.send(service.save_cv(con, self.headers.get("X-Filename", "cv.pdf"), raw))
                body = json.loads(raw or b"{}")
                if parts == ["needinfo"]:
                    return self.send(service.needinfo_answer(con, body["q"], body.get("a"), bool(body.get("dismiss"))))
                if parts == ["roles"]:
                    service.set_role(con, body["key"], body["enabled"])
                    return self.send({"ok": True})
                if parts == ["roles", "add"]:
                    return self.send({"added": service.add_role(con, body["title"], body.get("family", ""))})
                if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "open":
                    return self.send(service.open_in_chrome(con, parts[1]))
                if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "mark":
                    service.mark(con, parts[1], body["verdict"])
                    return self.send({"ok": True})
                if parts == ["task"]:
                    return self.send(service.start_task(con, body["name"]))
                if parts == ["teach"]:
                    action = {"start": service.teach_start, "stop": service.teach_stop}[body["action"]]
                    return self.send(action(con))
                if parts == ["autopilot"]:
                    if body.get("action") == "stop":
                        return self.send(service.autopilot_stop(con))
                    return self.send(service.autopilot_start(con, body.get("target", 10), body.get("mode", "auto"),
                                                             bool(body.get("headless")), body.get("platforms", "companies,naukri,indeed,portals,boards")))
                if parts in (["companies"], ["portals"]):
                    return self.send(service.companies_edit(con, body["action"], body["name"], body.get("search", ""), body.get("tier", 2), parts[0]))
                if parts == ["filters"]:
                    return self.send(service.filters_set(con, body["key"], body["items"]))
                if parts == ["teach", "forget"]:
                    service.teach_forget(con, body["fingerprint"])
                    return self.send({"ok": True})
            self.send({"error": "not found"}, 404)
        except (ValueError, KeyError) as exc:
            self.send({"error": str(exc)}, 400)
        except Exception as exc:
            self.send({"error": f"{type(exc).__name__}: {exc}"}, 500)
        finally:
            con.close()

    def do_GET(self):
        if not self.allowed():
            return self.send({"error": "sign in through Kairos"}, 403)
        if self.path.startswith("/api/"):
            return self.handle_api("GET")
        self.send((WEB / "index.html").read_bytes(), kind="text/html; charset=utf-8")

    def do_POST(self):
        if not self.allowed():
            return self.send({"error": "sign in through Kairos"}, 403)
        self.handle_api("POST")


def _watch_teach():
    import time
    con = db.connect()
    while True:
        try:
            if service.teach_autostart(con):
                print("dedicated Chrome is up: Teach mode started recording", flush=True)
        except Exception as exc:
            print(f"teach watcher: {type(exc).__name__}: {exc}", flush=True)
        time.sleep(5)


def serve(port=PORT):
    import threading
    threading.Thread(target=_watch_teach, daemon=True).start()
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"Jobs dashboard: http://localhost:{port}   (Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
