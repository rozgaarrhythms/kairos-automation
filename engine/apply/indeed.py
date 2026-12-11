"""Indeed autopilot: search remote and target cities (past 7 days), filter with profile rules,
apply via external company site or native Indeed Apply (smartapply), log.

Never bypasses Cloudflare / CAPTCHA / login walls: if Indeed asks for sign-in or human verification, stops cleanly
and reports so the user can sign in once in the dedicated Chrome.
"""
import json
import random
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import quote, urlparse

from engine.apply import answer, chrome, generic_form
from engine.apply.autopilot import (
    Run,
    handled_before,
    mark_searched,
    recently_searched,
    search_words,
    title_fits,
    title_maybe,
)
from engine.core import db
from engine.match.rank import LOCAL_ONLY, UNPAID, where
from engine.profile import profile as prof

CARDS = r"""(host) => {
  const seen = new Set(), out = [];
  for (const el of document.querySelectorAll('[data-jk]')) {
    const jk = el.getAttribute('data-jk');
    if (!jk || seen.has(jk)) continue;
    const card = el.closest('li, td.resultContent, div.job_seen_beacon, div.slider_item') || el;
    const a = card.querySelector('h2 a, a.jcs-JobTitle, a[data-jk]') || (el.tagName === 'A' ? el : null);
    const title = ((card.querySelector('h2, .jobTitle') || a || {}).innerText || '').replace(/\s+/g, ' ').trim();
    if (!title) continue;
    seen.add(jk);
    const company = ((card.querySelector('[data-testid="company-name"], .companyName') || {}).innerText || '').trim();
    const location = ((card.querySelector('[data-testid="text-location"], .companyLocation') || {}).innerText || '').trim();
    const txt = (card.innerText || '');
    out.push({
      id: jk,
      title,
      company,
      location,
      href: `https://${host}/viewjob?jk=${jk}`,
      applied: /\bApplied\b/i.test(txt),
    });
  }
  return out;
}"""

LOGIN_WALL = re.compile(r"(sign in to (indeed|apply)|continue with google|enter an email address.{0,60}sign in)", re.I | re.S)
CAPTCHA_WALL = re.compile(r"(additional verification required|verify you are human|cloudflare|just a moment|ray id|hcaptcha|turnstile)", re.I)
APPLIED_DONE = re.compile(r"application (has been )?submitted|you'?ve applied|your application was sent|thank you for applying", re.I)
CONTINUE_BTN = re.compile(r"^\s*(continue|next|review your application|save and continue|proceed)\s*$", re.I)
SUBMIT_BTN = re.compile(r"^\s*(submit your application|submit application|submit)\s*$", re.I)


def pause(a=1.2, b=2.5):
    time.sleep(random.uniform(a, b))


def detect_wall(url: str, text: str) -> str | None:
    """Return 'needs_login' | 'captcha' | None if Indeed shows a sign-in gate or anti-bot challenge."""
    u = (url or "").lower()
    t = text or ""
    if "secure.indeed.com/auth" in u or "/account/login" in u:
        return "needs_login"
    if CAPTCHA_WALL.search(t[:4000]):
        return "captcha"
    if len(t.strip()) < 900 and LOGIN_WALL.search(t):
        return "needs_login"
    return None


def search_urls(profile, con, max_keywords=8):
    """Yield (keyword, label, url) for India Remote, Global Remote, and NCR office cities."""
    loc = profile["search"]["location"]
    cities = loc.get("office_priority") or ["Gurugram", "Delhi", "Noida"]
    for kw in search_words(profile, con)[:max_keywords]:
        q = quote(kw)
        yield kw, "India Remote", f"https://in.indeed.com/jobs?q={q}&l=Remote&fromage=7"
        yield kw, "Global Remote", f"https://www.indeed.com/jobs?q={q}&l=Remote&fromage=7"
        for city in cities:
            yield kw, city, f"https://in.indeed.com/jobs?q={q}&l={quote(city)}&fromage=7"


def suitable(profile, card, page_text, where_label="") -> str | None:
    """Apply profile filters, location matrix, and remote-region checks before opening/submitting."""
    if card.get("applied"):
        return "already applied"
    if not title_fits(card["title"], page_text):
        return "title is not one of the roles, and the description does not show the work"
    for name in profile["search"].get("exclude_companies", []):
        if re.search(rf"\b{re.escape(name)}\b", card.get("company") or "", re.I):
            return f"do-not-apply company ({name})"
    if UNPAID.search(page_text):
        return "unpaid or internship"
    loc_text = card.get("location") or ""
    is_remote = 1 if ("remote" in where_label.lower() or re.search(r"\b(remote|work from home|wfh|anywhere)\b", loc_text, re.I)) else None
    _, flag, blocker = where({"title": card["title"], "location": loc_text, "remote": is_remote}, profile["search"]["location"])
    if blocker:
        return blocker
    if flag and "remote, but limited" in flag and LOCAL_ONLY.search(page_text or ""):
        return flag
    if "global" in where_label.lower() and LOCAL_ONLY.search(page_text or ""):
        return "remote role requires local work authorization"
    return None


def _applied_before(con, jk: str, company: str, title: str) -> bool:
    if con.execute(
        "SELECT 1 FROM events WHERE source IN ('apply:indeed','apply:company','apply:top') "
        "AND message LIKE ? AND (message LIKE '%\"result\": \"sent\"%' OR message LIKE '%\"result\": \"skipped\"%' OR message LIKE '%CAPTCHA%')",
        (f"%{jk}%",),
    ).fetchone():
        return True
    return handled_before(con, company, title) or answer.same_role_sent(con, company, title)


def _record_event(con, result: str, why: str, card: dict, job: dict, url: str, used: list):
    con.execute(
        "INSERT INTO events (at, level, source, message) VALUES (?,?,?,?)",
        (db.now(), "info", "apply:indeed", json.dumps({
            "result": result,
            "why": why,
            "by": "autopilot",
            "via": f"Indeed -> {urlparse(url).netloc}",
            "job_id": card["id"],
            "company": job["company"],
            "title": job["title"],
            "url": url,
            "location": job["location"],
            "answers": used,
        })),
    )
    con.commit()


def _native_indeed_apply(site, con, profile, cv, cv_pdf, job, used) -> tuple[str, str]:
    """Handle smartapply.indeed.com multi-step forms."""
    for _ in range(10):
        pause(2, 3.5)
        text = generic_form.page_text(site)
        wall = detect_wall(site.url, text)
        if wall == "needs_login":
            return "stuck", "needs_login: Indeed requires sign-in"
        if wall == "captcha":
            return "stuck", "CAPTCHA: Indeed verification required — needs you"
        if APPLIED_DONE.search(text) or generic_form.DONE.search(text):
            return "sent", ""
        blocker = generic_form.detect_blocker(site, generic_form.read_fields(site))
        if blocker and "captcha" in blocker:
            missing = generic_form.fill(site, con, profile, cv, cv_pdf, job, used)
            generic_form.note_captcha(site, job, missing)
            return "stuck", "CAPTCHA: everything filled, tab left open, press Submit"
        missing = generic_form.fill(site, con, profile, cv, cv_pdf, job, used)
        if missing:
            return "stuck", "needs you: " + "; ".join(missing[:3])
        sub = generic_form.button(site, SUBMIT_BTN)
        if sub:
            generic_form.press(site, sub, follow=False)
            pause(3, 5)
            after = generic_form.page_text(site)
            if APPLIED_DONE.search(after) or generic_form.DONE.search(after):
                return "sent", ""
            return "stuck", "submitted on Indeed but no confirmation"
        nxt = generic_form.button(site, CONTINUE_BTN)
        if nxt:
            generic_form.press(site, nxt, follow=False)
            continue
        return "stuck", "no Continue or Submit button on Indeed Apply"
    return "stuck", "too many steps on Indeed Apply"


def _apply_one(page, ctx, con, profile, cv, cv_pdf, card, where_label, r) -> str | None:
    """Open one Indeed job page, judge it, and apply. Returns 'abort_wall' if blocked by login/captcha."""
    page.goto(card["href"], timeout=60000)
    pause(3, 4.5)
    text = page.evaluate("document.body ? document.body.innerText : ''") or ""
    wall = detect_wall(page.url, text)
    if wall:
        r.log(f"Indeed stopped ({wall}) on {page.url[:60]}", "error")
        return wall
    job = {
        "title": card["title"],
        "company": (card.get("company") or "").strip(),
        "location": card.get("location") or where_label,
        "description": text[:6000],
        "job_id": card["id"],
        "url": card["href"],
    }
    r.s["current"] = {"title": job["title"], "company": job["company"], "location": job["location"], "step": "reading"}
    reason = suitable(profile, card, text, where_label) or (
        "its site stole desktop focus previously" if chrome.pulls_focus(job["company"]) else None
    )
    if reason:
        r.s["skipped"] += 1
        r.job(job, "skipped", reason)
        r.log(f"skip  {job['title'][:45]} · {job['company'][:26]}: {reason}")
        return None

    ext = page.locator("a:has-text('Apply on company site'), button:has-text('Apply on company site')")
    indeed_btn = page.locator("#indeedApplyButton, button:has-text('Apply now')")
    used = []

    if ext.count() and ext.first.is_visible():
        r.log(f"apply {job['title'][:45]} · {job['company'][:26]} · company site")
        site = chrome.open_behind(page, lambda: ext.first.click())
        if site is None:
            href = ext.first.get_attribute("href")
            if href:
                site = chrome.new_page(ctx)
                site.goto(href, timeout=60000)
        if site is None:
            r.s["skipped"] += 1
            r.log(f"skip  {job['company'][:26]}: external apply link did not open", "warn")
            return None
        try:
            site.wait_for_load_state("domcontentloaded")
            pause(3, 5)
            result, why = generic_form.apply(site, con, profile, cv, cv_pdf, job, used, submit=True)
        except Exception as exc:
            result, why = "stuck", f"{type(exc).__name__}: {str(exc)[:80]}"
        final_url = site.url
        if "CAPTCHA" in (why or ""):
            chrome.keep_captcha_tab(site, {**job, "via": "Indeed"})
        else:
            site.close()
    elif indeed_btn.count() and indeed_btn.first.is_visible():
        r.log(f"apply {job['title'][:45]} · {job['company'][:26]} · Indeed Apply")
        site = chrome.open_behind(page, lambda: indeed_btn.first.click())
        if site is None and "smartapply.indeed.com" in page.url:
            site = page
        if site is None:
            r.s["stuck"] += 1
            r.log(f"stuck {job['company'][:26]}: Indeed Apply did not open", "warn")
            return None
        try:
            result, why = _native_indeed_apply(site, con, profile, cv, cv_pdf, job, used)
        except Exception as exc:
            result, why = "stuck", f"{type(exc).__name__}: {str(exc)[:80]}"
        final_url = site.url
        if site is not page:
            if "CAPTCHA" in (why or ""):
                chrome.keep_captcha_tab(site, {**job, "via": "Indeed"})
            else:
                site.close()
        if "needs_login" in (why or "") or "CAPTCHA" in (why or ""):
            _record_event(con, result, why, card, job, final_url, used)
            r.s["stuck"] += 1
            return "needs_login" if "needs_login" in why else "captcha"
    else:
        r.s["skipped"] += 1
        r.job(job, "skipped", "no Apply button on Indeed page")
        return None

    r.s["applied" if result == "sent" else ("skipped" if result == "skipped" else "stuck")] += 1
    r.job(job, result, why, used)
    r.log(f"{result:6} {job['company'][:28]} ({urlparse(final_url).netloc}){': ' + why if why else ''}", "ok" if result == "sent" else "warn")
    _record_event(con, result, why, card, job, final_url, used)
    pause(5, 10)
    return None


def run(target=25, mode="auto", log=print) -> int:
    """Run Indeed lane (India Remote, Global Remote, NCR cities) up to daily cap."""
    from playwright.sync_api import sync_playwright
    con = db.connect()
    profile = prof.load()
    cv = Path(db.ROOT / profile["cv"]["source"]).read_text()
    cv_pdf = Path(db.ROOT / profile["cv"]["pdf"])
    cap = profile["limits"]["per_platform"].get("indeed", 25)
    done_today = con.execute(
        "SELECT COUNT(*) FROM events WHERE source='apply:indeed' AND message LIKE '%\"result\": \"sent\"%' AND at >= date('now')"
    ).fetchone()[0]
    target = max(0, min(target, cap - done_today))
    if target <= 0:
        log("Indeed: daily cap already reached.")
        return 0
    r = Run(target, mode, False)
    subprocess.run(["pkill", "-f", "engine.cli teach"], check=False)
    if not chrome.start("about:blank")["healthy"]:
        r.log("The dedicated Chrome did not start.", "error")
        return 0
    r.log(f"Indeed autopilot: target {target} applications.")
    seen = set()
    with sync_playwright() as p:
        ctx = chrome.connect(p).contexts[0]
        chrome.tidy(ctx)
        page = chrome.new_page(ctx)
        try:
            for kw, where_, url in search_urls(profile, con):
                if r.s["applied"] >= target or (db.DATA / "STOP").exists():
                    break
                if recently_searched(url):
                    continue
                mark_searched(url)
                try:
                    page.goto(url, timeout=60000)
                    pause(4, 6)
                    body = page.evaluate("document.body ? document.body.innerText : ''") or ""
                    wall = detect_wall(page.url, body)
                    if wall:
                        r.log(f"Indeed stopped on search ({wall}): sign in once at https://secure.indeed.com/auth in Kairos Chrome.", "error")
                        break
                    host = urlparse(page.url).netloc or "in.indeed.com"
                    cards = [c for c in page.evaluate(CARDS, host) if c["id"] not in seen]
                except Exception as exc:
                    r.log(f"search failed '{kw}' · {where_}: {type(exc).__name__}", "warn")
                    continue
                r.log(f"Searching Indeed '{kw}' · {where_}: {len(cards)} results")
                for card in cards:
                    if r.s["applied"] >= target or (db.DATA / "STOP").exists():
                        break
                    seen.add(card["id"])
                    if _applied_before(con, card["id"], card["company"], card["title"]) or not title_maybe(card["title"]):
                        continue
                    try:
                        abort = _apply_one(page, ctx, con, profile, cv, cv_pdf, card, where_, r)
                        if abort:
                            r.log(f"Indeed lane paused ({abort}).", "error")
                            return r.s["applied"]
                    except Exception as exc:
                        r.s["stuck"] += 1
                        r.log(f"error {card['title'][:45]}: {type(exc).__name__}: {str(exc)[:80]}", "warn")
        finally:
            if not page.is_closed():
                page.close()
            r.s["running"], r.s["current"] = False, None
            r.log(f"Indeed autopilot finished: {r.s['applied']} sent, {r.s['stuck']} need you, {r.s['skipped']} skipped.")
    return r.s["applied"]
