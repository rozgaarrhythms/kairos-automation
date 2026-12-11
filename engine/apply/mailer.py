"""Careers pages that only give an email ("send your CV to hr@..."): a short, plain application from the person's own
Gmail, CV attached (plain, genuine phrasing without em-dashes).

Sent from Gmail in the person's own Kairos Chrome (a background tab), never from another account: the compose page must
show the profile's address. One email per address, ever, and at most DAILY_CAP a day.
"""
import json
import re
import time
from pathlib import Path
from urllib.parse import quote

from engine.apply import chrome
from engine.core import db

DAILY_CAP = 20
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
HIRING_BOX = re.compile(r"^(hr|careers?|jobs?|talent|recruit\w*|hiring|people|resumes?|cv|join|apply|work)[._-]?\w*@", re.I)
# Only an address the page asks CVs to be sent to (7 Dec: Adobe's accommodations@ inbox was emailed by mistake).
HIRING_NEAR = re.compile(r"(send|e-?mail|mail|share|forward|drop)\W+(us\W+)?(your|the|an?|updated)?\W*(cv|resume|résumé|portfolio|application)"
                         r"|(cv|resume|résumé)s?\W+(to|at|on)\b", re.I)
NEVER_BOX = re.compile(r"no-?reply|support|sales|billing|privacy|legal|abuse|press|media|accommodat|accessib|disab|ethic|"
                       r"complian|security|investor|grievance|feedback|help|contact|dpo|data.?protection|whistle|fraud|marketing|"
                       r"partner|events?@|webmaster|admin@|info@.*(wix|wordpress)", re.I)


def hiring_email(text: str) -> str | None:
    """The address a careers page asks applicants to write to, if any."""
    best = None
    for m in EMAIL.finditer(text or ""):
        addr = m.group(0).strip(".").lower()
        if NEVER_BOX.search(addr) or re.search(r"\.(png|jpe?g|gif|svg|webp)$", addr) or "example" in addr:
            continue
        if HIRING_BOX.search(addr):
            return addr
        near = text[max(0, m.start() - 120): m.end() + 20]
        if best is None and HIRING_NEAR.search(near):
            best = addr
    return best


def _log():
    return db.DATA / "emails_sent.json"


def _sent() -> dict:
    try:
        return json.loads(_log().read_text())
    except (OSError, ValueError):
        return {}


def can_send(addr) -> str | None:
    """None when allowed, else why not."""
    sent = _sent()
    if addr in sent:
        return "already emailed this address"
    today = time.strftime("%Y-%m-%d")
    if sum(1 for v in sent.values() if v.get("day") == today) >= DAILY_CAP:
        return f"daily email cap ({DAILY_CAP}) reached"
    return None


def compose(profile, job) -> tuple[str, str]:
    """(subject, body). Plain words, short lines, no dashes as punctuation."""
    ident, pitch, ans = profile["identity"], profile.get("pitch", {}), profile.get("answers", {})
    company = (job.get("company") or "").strip() or "your team"
    title = (job.get("title") or "").strip() or pitch.get("email_role") or ident.get("headline", "")
    subject = f"Application for {title}" + (f" | {ident['name']}" if ident.get("name") else "")
    points = pitch.get("email_highlights") or []
    notice = str(ans.get("notice_period_days") or "60")
    lines = [f"Hi {company} team,", "",
             f"I came across the {title} opening at {company} and would like to apply.", "",
             pitch.get("email_intro") or f"I am a {ident.get('headline', '')} with {ident.get('years_experience', '')}+ years of experience.",
             ]
    if points:
        lines += ["", "A few things I have done recently:"] + [f"- {p}" for p in points]
    lines += ["", pitch.get("email_close") or "I would be glad to talk about how I could help your team.", "",
              "My resume is attached." + (f" My work is here: {ident['portfolio']}" if ident.get("portfolio") else "")]
    if ident.get("linkedin"):
        lines.append(f"LinkedIn: {ident['linkedin']}")
    lines += ["", f"I am based in {ident.get('city', '')}, open to relocating, and my notice period is {notice} days.", "",
              "Thank you for your time,", ident.get("name", ""), ident.get("phone", "")]
    body = "\n".join(lines)
    body = body.replace("—", ",").replace("–", "-")      # never an em or en dash
    return subject, body


def send(ctx, profile, to, subject, body, pdf: Path) -> tuple[bool, str]:
    """Compose in Gmail (background tab), attach the CV, send, confirm. -> (ok, note)."""
    me = profile["identity"]["email"].lower()
    pg = chrome.new_page(ctx)
    try:
        pg.goto(f"https://mail.google.com/mail/?view=cm&fs=1&tf=1&to={quote(to)}&su={quote(subject)}&body={quote(body)}",
                timeout=60000)
        pg.wait_for_selector("input[name=Filedata], input[type=file]", state="attached", timeout=40000)
        time.sleep(2)
        if me not in (pg.title() or "").lower() and me not in (pg.content() or "").lower()[:400000]:
            return False, f"Gmail in this Chrome is not {me}"
        pg.locator("input[name=Filedata], input[type=file]").first.set_input_files(str(pdf))
        for _ in range(60):                       # uploaded: the chip shows the size, e.g. "CV.pdf (142K)"
            time.sleep(1)
            chip = pg.evaluate("n => [...document.querySelectorAll('div,span,a')].some(e => e.childElementCount < 4 && "
                               "(e.innerText||'').includes(n) && /\\(\\d+(\\.\\d+)?\\s?[KM]\\)/.test(e.innerText||''))", pdf.name[:25])
            if chip:
                break
        else:
            return False, "CV did not attach"
        time.sleep(2)
        pg.locator("[role=button][data-tooltip^='Send'], [role=button][aria-label^='Send']").first.click()
        for _ in range(90):                       # closing the tab before Gmail says so leaves only a draft (7 Dec)
            time.sleep(1)
            if pg.evaluate("() => /Message sent/.test(document.body.innerText)"):
                time.sleep(2)
                return True, "sent from Gmail"
        return False, "Gmail did not confirm sending (left as a draft)"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {str(exc)[:80]}"
    finally:
        try:
            pg.close()
        except Exception:
            pass


def apply_by_email(ctx, profile, job, to) -> tuple[str, str]:
    """-> (result, why) like generic_form.apply."""
    why_not = can_send(to)
    if why_not:
        return "skipped", f"email {to}: {why_not}"
    subject, body = compose(profile, job)
    ok, note = send(ctx, profile, to, subject, body, Path(db.ROOT / profile["cv"]["pdf"]))
    if not ok:
        return "stuck", f"email to {to} not sent: {note}"
    sent = _sent()
    sent[to] = {"day": time.strftime("%Y-%m-%d"), "company": job.get("company"), "title": job.get("title"), "subject": subject}
    _log().write_text(json.dumps(sent, indent=1))
    return "sent", f"emailed {to} with CV"
