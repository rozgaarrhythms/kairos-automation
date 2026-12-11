"""Sort application emails into confirmation, rejection or next step, and store them for the dashboard.

Today the emails come from Claude's Gmail connector (`jobs replies-import file.json`). An offline reader
(IMAP with a Google app password kept in the macOS Keychain) can feed the same function later.
"""
import json
import re

from engine.core import db

REJECT = re.compile(r"unfortunately|not (be )?moving forward|other candidates|not selected|regret to|decided not to|position has been filled", re.I)
NEXT = re.compile(r"interview|assignment|assessment|schedule (a|your)|next (round|step)|shortlisted for|phone screen|availability", re.I)
CONFIRM = re.compile(r"application was sent|received your application|thank you for (applying|your interest|your application)|application (received|submitted)", re.I)
COMPANY = re.compile(r"(?:sent to|application at|applying to|interest in|career at)\s+(.+?)(?:[!.]|$| for )", re.I)


def classify(subject: str, snippet: str) -> str:
    text = f"{subject} {snippet}"
    if REJECT.search(text):
        return "rejection"
    if NEXT.search(text) and not CONFIRM.search(subject):
        return "next_step"
    if CONFIRM.search(text):
        return "confirmation"
    return "other"


def applied_companies(con) -> list[str]:
    names = set()
    for (msg,) in con.execute("SELECT message FROM events WHERE source LIKE 'apply:%'"):
        try:
            names.add(json.loads(msg).get("company", "").lower())
        except ValueError:
            pass
    return [n for n in names if len(n) > 2]


def applied_names(con) -> list[str]:
    names = set()
    for (msg,) in con.execute("SELECT message FROM events WHERE source LIKE 'apply:%' AND message LIKE '%\"result\": \"sent\"%'"):
        try:
            n = json.loads(msg).get("company", "").strip()
            if len(n) > 2:
                names.add(n)
        except ValueError:
            pass
    return list(names)


NOISE_SENDER = re.compile(r"redditmail\.com|ambitionbox\.com|quora\.com|medium\.com|substack\.com|glassdoor\.com|naukri\.com.*alert", re.I)


def record(con, items: list[dict]) -> dict:
    """Rejections and next steps only count when they mention a company already applied to: course ads say 'shortlisted' too."""
    added = {"confirmation": 0, "rejection": 0, "next_step": 0, "other": 0}
    known = [c for c in applied_companies(con) if c not in ("remote", "india", "will disclose later")]
    sent_names = [n for n in applied_names(con) if n.lower() not in ("remote", "india", "will disclose later")]
    for m in items:
        if NOISE_SENDER.search(m.get("sender", "")):
            continue
        kind = classify(m.get("subject", ""), m.get("snippet", ""))
        text = f"{m.get('subject', '')} {m.get('snippet', '')} {m.get('sender', '')} {m.get('company', '')}".lower()
        matched = [n for n in sent_names if re.search(rf"\b{re.escape(n.lower())}\b", text)]
        if kind in ("rejection", "next_step") and not matched and not any(re.search(rf"\b{re.escape(c)}\b", text) for c in known):
            kind = "other"
        if kind == "other":
            continue
        company = m.get("company") or (max(matched, key=len) if matched else "") or \
            (COMPANY.search(m.get("subject", "")) or COMPANY.search(m.get("snippet", "")) or [None, ""])[1]
        cur = con.execute("INSERT OR IGNORE INTO replies (thread_id, at, company, subject, sender, kind, url) VALUES (?,?,?,?,?,?,?)",
                          (m["thread_id"], m["date"], company.strip()[:80], m.get("subject", "")[:200], m.get("sender", ""), kind, m.get("url")))
        added[kind] += cur.rowcount
    con.commit()
    return added


def recent(con, limit=100) -> list[dict]:
    return [dict(r) for r in con.execute("SELECT * FROM replies ORDER BY at DESC LIMIT ?", (limit,))]
