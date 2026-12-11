"""Make the person's profile on a job portal with "Continue with Google", in a background tab of their Kairos Chrome
(automatically creates a portal account using profile data and Keychain password when sign-up is enabled).

Popups never open: the Google window is loaded in the same background tab (chrome.CATCH_OPEN), the person's Google
account is chosen, consent is given, and the result is kept in data/portal_accounts.json. Portals that need a phone
OTP are left for the person (the dashboard's Job portals tab links to their sign-up page).
"""
import json
import re
import time
from urllib.parse import urlparse

from engine.apply import chrome
from engine.core import db
from engine.profile import profile as prof

ACCOUNTS = db.DATA / "portal_accounts.json"
GOOGLE_BTN = re.compile(r"google", re.I)
ENTRY = re.compile(r"^(sign ?up|register|log ?in|sign ?in|join( now| free)?|get started|create (an )?account|i'?m looking for a job|job ?seekers?|candidates?( login)?|for (job seekers|talent|candidates))$", re.I)
SIGNED_IN = re.compile(r"\b(log ?out|sign ?out|my profile|my account|dashboard|my jobs|applied jobs|edit profile)\b", re.I)


def accounts() -> dict:
    try:
        return json.loads(ACCOUNTS.read_text())
    except (OSError, ValueError):
        return {}


def _save(name, status, why=""):
    a = accounts()
    a[name] = {"status": status, "why": why, "at": db.now()}
    ACCOUNTS.write_text(json.dumps(a, indent=1))


def _click_entry(page, tried) -> bool:
    """A Sign up / Log in / job-seeker link, to reach the page that has the Google button."""
    for el in page.query_selector_all("a, button, [role=button]"):
        try:
            t = re.sub(r"\s+", " ", (el.inner_text() or "").strip())
            if t and ENTRY.search(t) and t.lower() not in tried and el.is_visible():
                tried.add(t.lower())
                el.click()
                time.sleep(4)
                chrome.follow_popup(page)
                return True
        except Exception:
            continue
    return False


def _click_google(page) -> bool:
    """The portal's own Google button, or Google's sign-in button inside its iframe."""
    for frame in page.frames:
        try:
            for el in frame.query_selector_all("button, a, [role=button], div[tabindex]"):
                t = (el.inner_text() or el.get_attribute("aria-label") or "").strip()
                if t and len(t) < 45 and GOOGLE_BTN.search(t) and not re.search(r"play|store|maps|apple", t, re.I) and el.is_visible():
                    el.scroll_into_view_if_needed()
                    el.click()
                    return True
        except Exception:
            continue
    return False


def _google_flow(page, email, wait=40) -> None:
    """On accounts.google.com: pick the person's account, then Continue / Allow."""
    end = time.time() + wait
    while time.time() < end:
        chrome.follow_popup(page)
        if "accounts.google.com" not in page.url:
            time.sleep(1.5)
            if "accounts.google.com" not in page.url:
                return
        pressed = False
        for name in ("Continue", "Allow", "I agree", "Confirm"):
            try:
                b = page.get_by_role("button", name=name, exact=True)
                if b.count() and b.first.is_visible():
                    b.first.click()
                    pressed = True
                    break
            except Exception:
                pass
        if not pressed:
            try:
                el = page.query_selector(f"[data-identifier='{email}']")
                if el and el.is_visible():
                    el.click()
            except Exception:
                pass
        time.sleep(2)


def make(ctx, portal, log=print) -> str:
    name, url = portal["name"], portal.get("signup") or portal["search"]
    email = prof.load()["identity"]["email"]
    page = chrome.new_page(ctx)
    try:
        page.goto(url, timeout=45000)
        time.sleep(5)
        if SIGNED_IN.search(page.evaluate("document.body.innerText")[:20000]):
            _save(name, "ready", "already signed in")
            return "ready"
        tried = set()
        while not _click_google(page):
            if len(tried) >= 3 or not _click_entry(page, tried):
                _save(name, "failed", "no Continue with Google button")
                return "failed"
        time.sleep(3)
        chrome.follow_popup(page)
        _google_flow(page, email)
        time.sleep(4)
        host = urlparse(page.url).netloc
        text = page.evaluate("document.body.innerText")[:20000]
        if "accounts.google.com" in host:
            _save(name, "failed", "stuck on Google sign-in")
            return "failed"
        status = "ready" if SIGNED_IN.search(text) or not re.search(r"\b(log ?in|sign ?in)\b", text[:3000], re.I) else "check"
        _save(name, status, f"ended on {host}")
        return status
    except Exception as exc:
        _save(name, "failed", f"{type(exc).__name__}: {str(exc)[:80]}")
        return "failed"
    finally:
        log(f"profile {name}: {accounts().get(name, {}).get('status')} {accounts().get(name, {}).get('why', '')}")
        page.close()


def run(names=None, log=print):
    from playwright.sync_api import sync_playwright
    from engine.apply import companies
    todo = [p for p in companies.portals() if p.get("login") == "google" and (not names or p["name"] in names)
            and accounts().get(p["name"], {}).get("status") != "ready"]
    with sync_playwright() as p:
        ctx = chrome.connect(p).contexts[0]
        for portal in todo:
            make(ctx, portal, log)
