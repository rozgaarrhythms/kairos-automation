"""Teach mode: the user applies by hand in the dedicated Chrome and the app learns from what they do.

What is kept: for each application step he completes (pressing Next, Review, Submit ...), the
form's questions, the answers he gave, and the button he pressed. Nothing is kept from pages
that are not application forms, and passwords, one-time codes and card details are never read.
Everything stays in the local database.
"""
import asyncio
import json
import re
import signal
import time
from pathlib import Path
from urllib.parse import urlparse

from engine.apply import chrome
from engine.apply.intents import intent_of
from engine.core import db

AGENT_JS = Path(__file__).resolve().parent / "page_agent.js"
SENSITIVE = re.compile(r"pass(word|code)?\b|passwd|\botp\b|one[-\s]?time|\bcvv\b|\bcvc\b|card[-\s]?(number|no\b)|credit card|"
                       r"debit card|\biban\b|routing|\bssn\b|social security|aadhaar|\bpan (number|no|card)|\bpin\b|"
                       r"security (code|answer|question)|verification code|captcha", re.I)
APPLY_PAGE = re.compile(r"apply|application|career|job|greenhouse|lever\.co|ashbyhq|workday|smartrecruiters|workable|"
                        r"naukri|wellfound|instahyre|recruit|hiring|talent|forms\.gle|docs\.google\.com/forms", re.I)
ATS_HOSTS = ("greenhouse.io", "lever.co", "ashbyhq.com", "myworkdayjobs.com", "workable.com", "smartrecruiters.com")


def fingerprint(label: str, company_words=()) -> str:
    """Normalised wording, so 'Phone number *' and 'phone number (required)' are one question."""
    s = label.lower()
    for word in company_words:
        if len(word) > 2:
            s = re.sub(rf"\b{re.escape(word.lower())}\b", "{company}", s)
    s = re.sub(r"\((required|optional)\)|\b(required|optional)\b", " ", s)
    s = re.sub(r"[^a-z0-9{} ]+", " ", s)
    return " ".join(s.split())[:200]


def company_words(url: str) -> list[str]:
    """Best guess at the employer's name from the address, to mask it inside questions."""
    parsed = urlparse(url)
    host = parsed.netloc.lower().removeprefix("www.")
    if any(host.endswith(ats) for ats in ATS_HOSTS):
        first = parsed.path.strip("/").split("/")[0]
        sub = host.split(".")[0]
        return [w for w in (first, sub) if w and w not in ("boards", "job-boards", "jobs", "apply", "careers")]
    parts = host.split(".")
    return [parts[-2]] if len(parts) >= 2 and parts[-2] not in ("linkedin", "naukri", "indeed", "google") else []


def answer_text(value) -> str:
    if isinstance(value, list):
        return " | ".join(str(v) for v in value if v)
    return str(value or "").strip()


def is_secret(field: dict) -> bool:
    """Checked here as well as in the page, so a value the page failed to flag is still never stored."""
    hint = " ".join(str(field.get(k) or "") for k in ("label", "name", "id", "autocomplete"))
    return bool(field.get("secret")) or field.get("kind") == "password" or bool(SENSITIVE.search(hint))


def usable(field: dict) -> bool:
    """A field whose answer is worth remembering."""
    if not field or is_secret(field) or len(field.get("label") or "") < 2:
        return False
    return bool(answer_text(field.get("value")))


def is_application(url: str, trigger: str, answered: list) -> bool:
    """Only application forms are saved. A search box or a chat message is not one."""
    if any(f["kind"] == "file" for f in answered) or len(answered) >= 2:
        return True
    return bool(APPLY_PAGE.search(url)) and (len(answered) >= 1 or bool(re.search(r"apply", trigger, re.I)))


def remember(con, field: dict, host: str, url: str) -> bool:
    """Store or update one question and answer. Returns True when it is new."""
    fp = fingerprint(field["label"], company_words(url))
    answer = answer_text(field["value"])[:4000]
    if not fp:
        return False
    row = con.execute("SELECT answer, hosts, times FROM qa_memory WHERE fingerprint=?", (fp,)).fetchone()
    stamp = db.now()
    if row is None:
        con.execute("INSERT INTO qa_memory (fingerprint, question, kind, options, answer, intent, hosts, first_seen, last_seen)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (fp, field["label"], field["kind"], json.dumps(field.get("options")) if field.get("options") else None,
                     answer, intent_of(field["label"]), json.dumps([host]), stamp, stamp))
        return True
    hosts = sorted(set(json.loads(row["hosts"])) | {host})
    con.execute("UPDATE qa_memory SET answer=?, question=?, hosts=?, times=times+1, varies=MAX(varies, ?), last_seen=?"
                " WHERE fingerprint=?",
                (answer, field["label"], json.dumps(hosts), int(row["answer"] != answer), stamp, fp))
    return False


class Recorder:
    """Turns page events into stored steps and answers. Kept separate from the browser so it can be tested alone."""

    def __init__(self, con, session_id, log=print):
        self.con, self.session, self.log = con, session_id, log
        self.pending = {}                 # page -> {fingerprint: field} seen since the last saved step
        self.counted = set()              # (fingerprint, page) already counted this session
        self.last_step = {}               # page -> when its last step was saved

    def handle(self, event: dict):
        url = event.get("url") or ""
        host = urlparse(url).netloc.lower().removeprefix("www.")
        page = url.split("?")[0].split("#")[0]
        if event.get("kind") == "field":
            field = event.get("field") or {}
            if usable(field):
                self.pending.setdefault(page, {})[fingerprint(field["label"])] = field
                self.log(f"saw    {field['label'][:60]}")
            return
        if event.get("kind") != "step":
            return
        trigger = (event.get("trigger") or "")[:80]
        fields = {fingerprint(f.get("label") or ""): f for f in event.get("fields") or [] if f}
        if trigger == "submit" and time.time() - self.last_step.get(page, 0) < 3:
            return                                                # the button press already saved this step
        for fp, field in self.pending.pop(page, {}).items():      # values the form reader could not read itself
            if fp in fields and not answer_text(fields[fp].get("value")):
                fields[fp] = field
        answered = [f for f in fields.values() if usable(f)]
        if not is_application(url, trigger, answered):
            return
        stored = [{**f, "value": None, "secret": True} if is_secret(f) else f for f in fields.values() if f.get("label")]
        self.last_step[page] = time.time()
        self.con.execute("INSERT INTO teach_steps (session_id, at, host, url, trigger, fields) VALUES (?,?,?,?,?,?)",
                         (self.session, db.now(), host, page, trigger, json.dumps(stored)))
        new = 0
        for field in answered:
            key = (fingerprint(field["label"]), page)
            if key in self.counted:
                continue
            self.counted.add(key)
            new += remember(self.con, field, host, url)
        self.con.execute("UPDATE teach_sessions SET steps=steps+1, answers=answers+? WHERE id=?", (new, self.session))
        self.con.commit()
        self.log(f"saved  '{trigger}' on {host}: {len(answered)} answers, {new} new")


async def _record(port, con, session_id, log, stop):
    from playwright.async_api import async_playwright
    recorder = Recorder(con, session_id, log)
    script = AGENT_JS.read_text()

    def on_event(source, raw):
        try:
            recorder.handle(json.loads(raw))
        except Exception as exc:                 # one odd page must never stop the recording
            log(f"skipped an event: {type(exc).__name__}: {exc}")

    async with async_playwright() as p:
        browser = await chrome.aconnect(p, port)
        context = browser.contexts[0]
        await context.expose_binding("__jobsTeach", on_event)
        await context.add_init_script(script)
        for page in context.pages:               # pages that were already open
            for frame in page.frames:
                try:
                    await frame.evaluate(script)
                except Exception:
                    pass
        log(f"recording in the dedicated Chrome ({len(context.pages)} page(s) open). Apply as you normally would.")
        while not stop.is_set():
            con.execute("UPDATE teach_sessions SET beat_at=? WHERE id=?", (db.now(), session_id))
            con.commit()
            try:
                await asyncio.wait_for(stop.wait(), timeout=2)
            except asyncio.TimeoutError:
                pass
        # leaving the block disconnects from Chrome; the browser itself stays open


def run(port=chrome.PORT, log=print, open_url="about:blank"):
    """Record until interrupted (Ctrl+C, or the dashboard's Stop button)."""
    con = db.connect()
    state = chrome.status(port)
    if not state["healthy"]:
        if port != chrome.PORT:
            raise SystemExit(f"no Chrome is listening on port {port}")
        log("starting the dedicated Chrome")
        state = chrome.start(open_url, port)
        if not state["healthy"]:
            raise SystemExit("the dedicated Chrome did not start")
    session_id = con.execute("INSERT INTO teach_sessions (started_at, beat_at) VALUES (?, ?)", (db.now(), db.now())).lastrowid
    con.commit()

    async def main():
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        await _record(port, con, session_id, log, stop)

    try:
        asyncio.run(main())
    finally:
        con.execute("UPDATE teach_sessions SET ended_at=? WHERE id=?", (db.now(), session_id))
        con.commit()
        row = con.execute("SELECT steps, answers FROM teach_sessions WHERE id=?", (session_id,)).fetchone()
        log(f"stopped. This session: {row['steps']} steps saved, {row['answers']} new answers learned.")


def learned(con) -> list[dict]:
    return [dict(r) | {"hosts": json.loads(r["hosts"]), "options": json.loads(r["options"]) if r["options"] else None}
            for r in con.execute("SELECT * FROM qa_memory ORDER BY last_seen DESC")]


def sites(con) -> list[dict]:
    """Per site: how many steps were taught and the buttons pressed, in order."""
    out = []
    for r in con.execute("SELECT host, COUNT(*) n, MAX(at) last FROM teach_steps GROUP BY host ORDER BY last DESC"):
        triggers = [t["trigger"] for t in con.execute(
            "SELECT trigger FROM teach_steps WHERE host=? ORDER BY id", (r["host"],))]
        out.append({"host": r["host"], "steps": r["n"], "last": r["last"],
                    "buttons": list(dict.fromkeys(triggers))[:8]})
    return out


def forget(con, fp: str):
    con.execute("DELETE FROM qa_memory WHERE fingerprint=?", (fp,))
    con.commit()
