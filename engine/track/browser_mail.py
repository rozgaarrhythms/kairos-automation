"""Read a person's Gmail through their own Kairos Chrome, where they are already signed in (no app password needed).
Opens one background tab on a Gmail search, reads the result rows and hands them to gmail.record."""
import re
from datetime import datetime, timezone, timedelta

from engine.track import gmail

IST = timezone(timedelta(hours=5, minutes=30))
SEARCH = ("https://mail.google.com/mail/u/0/#search/newer_than%3A{days}d+(application+OR+applied+OR+applying+OR+"
          "interview+OR+shortlisted+OR+unfortunately+OR+assessment)")
ROWS = """() => [...document.querySelectorAll('div[role=main] tr.zA')].map(r => {
  const q = s => r.querySelector(s);
  return { sender: q('.yW span[email]') ? q('.yW span[email]').getAttribute('email') : '',
           name: q('.yW span[email]') ? q('.yW span[email]').getAttribute('name') : '',
           subject: q('.bog') ? q('.bog').innerText : '', snippet: q('.y2') ? q('.y2').innerText : '',
           thread: q('[data-legacy-thread-id]') ? q('[data-legacy-thread-id]').getAttribute('data-legacy-thread-id') : '',
           date: q('td.xW span[title]') ? q('td.xW span[title]').getAttribute('title') : '' }; })"""


def _when(text: str) -> str:
    for fmt in ("%a, %d %b %Y, %H:%M", "%a, %b %d, %Y, %I:%M %p", "%a, %d %b %Y, %I:%M %p"):
        try:
            return datetime.strptime(text.strip(), fmt).replace(tzinfo=IST).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            continue
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_active() -> bool:
    import os
    import subprocess
    from engine.core import db
    try:
        pid = int((db.DATA / "autopilot.pid").read_text())
        if pid == os.getpid():
            return False                           # called by the run itself at its end
        os.kill(pid, 0)
        return "engine.cli run-all" in subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout
    except (OSError, ValueError):
        return False


def sync(con, address: str, days: int = 14) -> dict:
    from playwright.sync_api import sync_playwright
    from engine.apply import chrome
    if not chrome.status()["healthy"]:
        return {"skipped": "Chrome is not running or has no open page"}
    if run_active():
        return {"skipped": "a run is using this Chrome; Gmail is read when it ends"}   # two Playwright clients hang Chrome
    with sync_playwright() as p:
        ctx = chrome.connect(p).contexts[0]
        page = chrome.new_page(ctx)
        try:
            page.goto(SEARCH.format(days=days), timeout=60000)
            page.wait_for_selector("div[role=main] tr.zA, div[role=main] td.TC", timeout=30000)
            page.wait_for_timeout(1500)
            signed_in = page.evaluate("document.title")
            if address.lower() not in (signed_in or "").lower():
                return {"skipped": f"Gmail in this Chrome is not {address}"}
            rows = page.evaluate(ROWS)
        finally:
            page.close()
    items = [{
        "thread_id": r["thread"] or f"{r['sender']}|{r['subject']}"[:120],
        "date": _when(r["date"]),
        "sender": f"{r['name']} <{r['sender']}>" if r["name"] else r["sender"],
        "subject": r["subject"],
        "snippet": re.sub(r"^[\s\xa0-]+", "", r["snippet"]),
        "url": f"https://mail.google.com/mail/u/0/#all/{r['thread']}" if r["thread"] else None,
    } for r in rows]
    return {"read": len(items), "via": "chrome", **gmail.record(con, items)}
