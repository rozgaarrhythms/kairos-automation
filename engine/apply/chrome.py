"""The dedicated Chrome that every apply adapter attaches to.

Rules: uses its own user-data-dir so the user signs in manually;
the engine never handles credentials. Chrome 136+ silently ignores the debugging port on the
default profile, so a dedicated profile is not optional.
"""
import json
import re
import subprocess
import time
from pathlib import Path

import requests

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
import os
PROFILE_DIR = Path.home() / ".chrome-automation" / os.environ.get("JOBS_PERSON", "default")   # one Chrome per user
PORT = int(os.environ.get("JOBS_CDP_PORT", "9222"))
PERSON = os.environ.get("JOBS_PERSON", "default")
REMOTE = os.environ.get("JOBS_CHROME") == "remote"   # this user's Chrome runs on their own computer via Kairos agent
FRONT = os.environ.get("KAIROS_FRONT_URL", "https://your-kairos-worker.workers.dev")
KAIROS = Path.home() / ".kairos"
_remote_cache = {"at": 0, "base": None}


def where(port=PORT):
    """-> (base http(s) URL of the DevTools endpoint, headers to send). Remote = the person's own Mac via Kairos."""
    if not REMOTE:
        return f"http://127.0.0.1:{port}", {}
    import json
    headers = {"X-Kairos-Gate": json.loads((KAIROS / "agents.json").read_text())[PERSON]}
    if time.time() - _remote_cache["at"] > 60 or not _remote_cache["base"]:
        try:
            r = requests.get(f"{FRONT}/_kairos/cdp/{PERSON}", timeout=10,
                             headers={"X-Kairos-Key": (KAIROS / "key").read_text().strip()})
            _remote_cache.update(at=time.time(), base=r.json().get("origin"))
        except (requests.RequestException, ValueError):
            pass
    return _remote_cache["base"] or "https://offline.invalid", headers


def _ws_endpoint(port=PORT):
    base, headers = where(port)
    path = requests.get(f"{base}/json/version", headers=headers, timeout=15).json()["webSocketDebuggerUrl"]
    path = "/" + path.split("/", 3)[3]                 # ws://localhost:9223/devtools/browser/<id> -> /devtools/...
    return base.replace("https://", "wss://").replace("http://", "ws://") + path, headers


def connect(p):
    """Playwright Browser for this person's Chrome, local or on their own Mac."""
    if not REMOTE:
        return p.chromium.connect_over_cdp(f"http://127.0.0.1:{PORT}")
    ws, headers = _ws_endpoint()
    return p.chromium.connect_over_cdp(ws, headers=headers, timeout=60000)


async def aconnect(p, port=PORT):
    if not REMOTE:
        return await p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
    ws, headers = _ws_endpoint(port)
    return await p.chromium.connect_over_cdp(ws, headers=headers, timeout=60000)


def status(port=PORT) -> dict:
    """healthy = the port answers AND a real page target exists (a zombie Chrome answers with none)."""
    base, headers = where(port)
    wait = 12 if REMOTE else 3
    try:
        version = requests.get(f"{base}/json/version", headers=headers, timeout=wait).json()
        pages = [t for t in requests.get(f"{base}/json/list", headers=headers, timeout=wait).json()
                 if t.get("type") == "page"]
        return {"running": True, "healthy": bool(pages), "browser": version.get("Browser"),
                "headless": "Headless" in (version.get("User-Agent") or ""), "pages": len(pages),
                "remote": REMOTE}
    except (requests.RequestException, ValueError):
        return {"running": False, "healthy": False, "pages": 0}


def new_page(ctx):
    """A new tab opened in the background: Chrome is never activated, so the user's desktop and focus stay put.
    Playwright's ctx.new_page() opens a foreground window, which pulls macOS to Chrome's desktop."""
    cdp = ctx.browser.new_browser_cdp_session()
    try:
        with ctx.expect_page(timeout=20000) as info:
            cdp.send("Target.createTarget", {"url": "about:blank", "background": True})
        page = info.value
        hook(page)                                       # nothing in this tab may ever open a foreground popup
        return page
    finally:
        try:
            cdp.detach()
        except Exception:
            pass


CATCH_OPEN = r"""() => { if (window.__kairosHooked) return; window.__kairosHooked = true; window.__kairosOpen = null; const keep = v => { try { window.__kairosOpen = new URL(String(v), location.href).href; } catch (e) {} };
  const loc = {assign: keep, replace: keep}; Object.defineProperty(loc, 'href', {set: keep, get: () => window.__kairosOpen || ''});
  const fake = {closed: false, focus() {}, blur() {}, close() {}, postMessage() {}, opener: window, document: {write() {}, close() {}, open() {}}};
  Object.defineProperty(fake, 'location', {get: () => loc, set: keep});
  window.open = (u) => { if (u) keep(u); return fake; };
  window.focus = () => {}; window.alert = () => {}; window.confirm = () => true; window.prompt = (m, d) => d || '';   // these raise Chrome
  if (Element.prototype.requestFullscreen) Element.prototype.requestFullscreen = () => Promise.reject(new Error('blocked'));
  const click = HTMLAnchorElement.prototype.click;               // a detached <a target=_blank> clicked from script
  HTMLAnchorElement.prototype.click = function () { if (this.target && this.target !== '_self' && this.href) { keep(this.href); return; } return click.call(this); };
  const submit = HTMLFormElement.prototype.submit;
  HTMLFormElement.prototype.submit = function () {
    if (/facebook\.com|google-analytics|doubleclick|googletagmanager|linkedin\.com\/px|bing\.com\/action/i.test(this.action || '')) return;  // tracking pixels (Adobe → facebook.com/tr, 7 Dec)
    const t = this.target;
    const frame = t && [...document.querySelectorAll('iframe[name], frame[name]')].some(f => f.name === t);
    if (t && !frame && !['_self', '_parent', '_top'].includes(t)) this.target = '_self';   // only a new window becomes same-tab
    return submit.call(this); };
  document.addEventListener('click', e => { const a = e.target.closest && e.target.closest('a[target]');
    if (a && a.href && a.target !== '_self') { e.preventDefault(); keep(a.href); } }, true); }"""


def hook(page):
    """Every document this tab loads gets the popup catcher: window.open / target=_blank only record the address."""
    if getattr(page, "_kairos_hooked", False):
        return
    page.add_init_script(f"({CATCH_OPEN})()")
    page.on("filechooser", lambda fc: None)        # intercept: the macOS file picker never opens (CV goes in by set_input_files)
    page.on("dialog", lambda d: d.dismiss() if d.type != "beforeunload" else d.accept())
    page._kairos_hooked = True


def follow_popup(page) -> bool:
    """A click on this tab wanted to open a new window: load that address here instead, in the background tab."""
    try:
        url = page.evaluate("window.__kairosOpen")
    except Exception:
        return False
    if not url or url.startswith("about:") or url == page.url:
        return False
    page.evaluate("window.__kairosOpen = null")
    page.goto(url, timeout=60000)
    return True


CAPTCHA_TAB_JS = r"""() => { const vis = e => { const r = e.getBoundingClientRect(); return r.width > 10 && r.height > 10; };
  return [...document.querySelectorAll('input[id*=captcha i],input[name*=captcha i],input[placeholder*=captcha i]')].some(vis) ||
    [...document.querySelectorAll('iframe')].some(f => vis(f) && /hcaptcha|challenges.cloudflare|recaptcha/.test(f.src) && !/size=invisible/.test(f.src)); }"""
MAX_CAPTCHA_TABS = 25          # held open for the user to solve when free; beyond this the oldest closes (kept in captcha_pending.md)


def _key(url):
    return re.sub(r"[?#].*$", "", url or "")


def _is_captcha_tab(pg) -> bool:
    try:
        return bool(pg.evaluate(CAPTCHA_TAB_JS))
    except Exception:
        return False


def _jload(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _forms_file():
    from engine.core import db
    return db.DATA / "forms.json"


def form_done(url) -> str | None:
    """A form Kairos (or the user) already finished: never opened again for another job of the same company.
    "you are opening the same job portals again and again"). A stuck form gets one more try a day later."""
    d = _jload(_forms_file()).get(_key(url))
    if not d:
        return None
    if d["result"] in ("sent", "captcha"):
        return d["result"]
    return d["result"] if time.time() - d.get("at", 0) < 86400 else None


def remember_form(url, result, job=None):
    data = _jload(_forms_file())
    data[_key(url)] = {"result": result, "at": time.time(), "company": (job or {}).get("company"), "title": (job or {}).get("title")}
    _forms_file().write_text(json.dumps(data, indent=0))


def _tabs_file():
    from engine.core import db
    return db.DATA / "captcha_tabs.json"


def _chrome_pid(ctx):
    try:
        info = ctx.browser.new_browser_cdp_session().send("SystemInfo.getProcessInfo")["processInfo"]
        return next((p["id"] for p in info if p.get("type") == "browser"), None)
    except Exception:
        return None


def _untrack(url):
    data = _jload(_tabs_file())
    if data.pop(_key(url), None) is not None:
        _tabs_file().write_text(json.dumps(data, indent=0))


def user_finished(ctx) -> int:
    """A CAPTCHA tab Kairos left open that the user closed, or that no longer shows a CAPTCHA, counts as submitted.
    If Chrome itself was restarted (another browser pid) the tabs were lost, not submitted: nothing is marked."""
    from engine.core import db
    data = _jload(_tabs_file())
    if not data:
        return 0
    pid = _chrome_pid(ctx)
    open_now = {}
    for pg in ctx.pages:
        if not pg.is_closed():
            open_now.setdefault(_key(pg.url), pg)
    done = 0
    con = db.connect()
    for k, d in list(data.items()):
        pg = open_now.get(k)
        if pg is not None and _is_captcha_tab(pg):
            continue
        del data[k]
        if not pid or d.get("pid") != pid:
            continue
        how = "closed the CAPTCHA tab" if pg is None else "CAPTCHA gone from the tab"
        con.execute("INSERT INTO events (at, level, source, message) VALUES (?,?,?,?)", (db.now(), "info", "apply:company",
                    json.dumps({"result": "sent", "why": f"submitted by user ({how})", "by": "user", "via": d.get("via") or k,
                                "job_id": d.get("job_id"), "company": d.get("company"), "title": d.get("title"), "url": k})))
        remember_form(k, "sent", d)
        done += 1
    con.commit()
    _tabs_file().write_text(json.dumps(data, indent=0))
    return done


def keep_captcha_tab(site, job=None):
    """A form paused at a CAPTCHA stays open for manual solving once; older copies close and total waiting tabs are capped."""
    user_finished(site.context)
    others = [pg for pg in site.context.pages if pg is not site and not pg.is_closed()]
    for pg in others:
        if _key(pg.url) == _key(site.url):
            pg.close()
    waiting = [pg for pg in site.context.pages if pg is not site and not pg.is_closed() and _is_captcha_tab(pg)]
    for pg in waiting[:max(0, len(waiting) + 1 - MAX_CAPTCHA_TABS)]:
        _untrack(pg.url)                             # closed by Kairos, not user
        pg.close()                                   # oldest first
    data = _jload(_tabs_file())
    job = job or {}
    data[_key(site.url)] = {"pid": _chrome_pid(site.context), "at": time.time(), "company": job.get("company"),
                            "title": job.get("title"), "job_id": job.get("job_id") or job.get("id"), "via": job.get("via")}
    _tabs_file().write_text(json.dumps(data, indent=0))
    remember_form(site.url, "captcha", job)


def tidy(ctx):
    """Start of a run: close whatever a stopped run left behind. CAPTCHA forms waiting for the user stay (one per form),
    and one tab always stays, so Chrome never has to open a new (foreground) window."""
    user_finished(ctx)                               # first: check tabs submitted or closed since the last run
    pages = [pg for pg in ctx.pages if not pg.is_closed()]
    seen, closed = set(), 0
    for pg in reversed(pages):                       # newest copy of a form wins
        if len(ctx.pages) <= 1:
            break
        k = _key(pg.url)
        if _is_captcha_tab(pg) and k not in seen:
            seen.add(k)
            continue
        if pg is pages[0] and not any(_is_captcha_tab(x) for x in ctx.pages if x is not pg):
            continue
        try:
            pg.close()
            closed += 1
        except Exception:
            pass
    return closed


def pulls_focus(company) -> bool:
    """Companies whose site brought Chrome to the front and jumped desktop focus (the guard records them): skip them."""
    from engine.core import db
    f = db.DATA / "focus_blocklist.txt"
    names = [l.strip().lower() for l in f.read_text().splitlines() if l.strip()] if f.exists() else []
    return bool(company) and company.strip().lower() in names


def open_behind(page, click, wait=10):
    """Click something that opens a new tab/window (company-site Apply), but open that address in a BACKGROUND tab
    instead: a foreground popup brings Chrome to the front and steals desktop focus. -> page or None.
    The catcher is installed for every document this tab loads: Naukri first goes to its own /myapply page, and
    that page opens the company site."""
    hook(page)
    page.evaluate(CATCH_OPEN)
    page.evaluate("window.__kairosOpen = null")
    host = lambda u: re.sub(r"^https?://([^/]+).*", r"\1", u or "")
    start = page.url
    click()
    deadline = time.time() + wait
    url = None
    while time.time() < deadline:
        try:
            url = page.evaluate("window.__kairosOpen")
        except Exception:
            url = None                                   # mid-navigation
        if url:
            break
        if page.url != start and host(page.url) != host(start) and not re.search(r"naukri|linkedin", host(page.url)):
            url = page.url                               # the company site loaded in this tab: move it to its own tab
            try:
                page.go_back(timeout=20000)
            except Exception:
                pass
            break
        time.sleep(0.5)
    if not url:
        return None
    site = new_page(page.context)
    try:
        site.goto(url, timeout=60000)
    except Exception:
        site.close()                                 # never leave a dead tab behind
        raise
    return site


def open_tab(url, port=PORT) -> bool:
    """New tab in the dedicated Chrome, brought to the front."""
    from urllib.parse import quote
    base, headers = where(port)
    target = requests.put(f"{base}/json/new?{quote(url, safe=':/?&=%#')}", headers=headers, timeout=15).json()
    requests.get(f"{base}/json/activate/{target['id']}", headers=headers, timeout=15)
    return True


def stop(port=PORT):
    if REMOTE:
        return                                         # never quit Chrome on someone else's Mac
    subprocess.run(["pkill", "-f", f"user-data-dir={PROFILE_DIR}"], check=False)
    time.sleep(2)


def start(url="about:blank", port=PORT, wait=20, headless=None) -> dict:
    """headless=None keeps whatever is running; True/False restarts Chrome in that mode (same profile, same logins)."""
    st = status(port)
    if REMOTE:
        if not st["healthy"] and url != "about:blank":
            try:
                open_tab(url, port)
            except (requests.RequestException, ValueError, KeyError):
                pass
        return status(port) if not st["healthy"] else st
    if st["healthy"] and (headless is None or bool(st.get("headless")) == headless):
        return st
    if st["running"]:
        stop(port)
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    args = [CHROME, f"--remote-debugging-port={port}", f"--user-data-dir={PROFILE_DIR}",
            "--no-first-run", "--no-default-browser-check"]
    if headless:
        args += ["--headless=new", "--window-size=1440,1000"]
        subprocess.Popen(args + [url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    else:
        # Keep desktop focus intact: launch Chrome hidden in the background (-g -j) and reuse if already running.
        bg = ["--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
              "--disable-background-timer-throttling"]
        subprocess.run(["open", "-n", "-g", "-j", "-a", str(Path(CHROME).parents[2]), "--args"] + args[1:] + bg + [url],
                       capture_output=True, timeout=30)
    deadline = time.time() + wait
    while time.time() < deadline:
        if status(port)["healthy"]:
            break
        time.sleep(1)
    return status(port)
