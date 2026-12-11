"""Import LinkedIn job alert emails from Gmail for manual apply/tracking without automating linkedin.com.

The person sets LinkedIn job alerts on their phone. LinkedIn emails the matches; this module reads those emails in the
person's own signed-in Gmail tab (the Kairos Chrome), stores every job and ranks it, so the tracker can list them in the
"LinkedIn - apply yourself" tab. The person applies by hand. Nothing here ever loads a linkedin.com page: Gmail shows
the email, and its images come through Google's proxy.
"""
import json
import re

from engine.core import db

SENDERS = "jobalerts-noreply@linkedin.com OR jobs-noreply@linkedin.com OR jobs-listings@linkedin.com"
SEARCH = "https://mail.google.com/mail/u/0/#search/" + re.sub(r"\s+", "+", f"from:({SENDERS}) newer_than:{{days}}d")
SOURCE = "linkedin_alert"
SEEN = "linkedin_alert_threads"
THREADS = """() => [...document.querySelectorAll('div[role=main] tr.zA [data-legacy-thread-id]')]
  .map(e => e.getAttribute('data-legacy-thread-id'))"""
# One card per job id: climb from a job link to the largest block that still holds only that job, read its lines.
CARDS = r"""() => {
  const id = a => (a.href.match(/\/jobs\/view\/(\d+)/) || [])[1];
  const out = {};
  for (const body of document.querySelectorAll('div.a3s')) {
    for (const a of body.querySelectorAll('a[href*="/jobs/view/"]')) {
      const j = id(a); if (!j) continue;
      let box = a, up = a.parentElement;
      while (up && up !== body && new Set([...up.querySelectorAll('a[href*="/jobs/view/"]')].map(id)).size === 1) { box = up; up = up.parentElement; }
      const lines = box.innerText.split('\n').map(s => s.trim()).filter(Boolean);
      const title = a.innerText.trim();
      const o = out[j] || {id: j, title: '', lines: []};
      if (title.length > o.title.length) o.title = title;
      if (lines.length > o.lines.length) o.lines = lines;
      out[j] = o;
    }
  }
  return Object.values(out);
}"""
JUNK = re.compile(r"^(view job|apply|easy apply|see all jobs|actively recruiting|promoted|new|\d+ (applicants?|connections?)|"
                  r"\d+ (school|company) alum\w*|.*ago$|be an early applicant|.*match(es)? your|top applicant)", re.I)


def parse(card: dict) -> dict | None:
    """Card lines -> title, company, location. LinkedIn writes 'Company · Location' or the two on separate lines."""
    title = (card["title"] or "").strip().split("\n")[0].strip()   # a whole card is often one link: first line is the title
    lines = [l for l in card["lines"] if not JUNK.match(l)]
    if not title and lines:
        title = lines[0]
    rest = lines[lines.index(title) + 1:] if title in lines else lines[1:]
    if not title or not rest:
        return None
    first = rest[0]
    if " · " in first:
        company, location = (x.strip() for x in first.split(" · ", 1))
    else:
        company, location = first, (rest[1] if len(rest) > 1 and not JUNK.match(rest[1]) else "")
    return {"source": SOURCE, "source_id": card["id"], "url": f"https://www.linkedin.com/jobs/view/{card['id']}/",
            "title": title[:200], "company": company[:120], "location": location[:160],
            "remote": True if re.search(r"\bremote\b", location, re.I) else None}


def sync(con, days: int = 3, max_threads: int = 25) -> dict:
    """Read new alert emails in the person's Gmail tab, store and rank their jobs. Safe to call every round."""
    from playwright.sync_api import sync_playwright
    from engine import discover, service
    from engine.apply import chrome
    from engine.track import browser_mail
    if not chrome.status()["healthy"]:
        return {"skipped": "Chrome is not running"}
    if browser_mail.run_active():
        return {"skipped": "a run is using this Chrome; alerts are read when it ends"}
    seen = set(json.loads(service.setting(con, SEEN) or "[]"))
    cards, opened = [], 0
    with sync_playwright() as p:
        ctx = chrome.connect(p).contexts[0]
        page = chrome.new_page(ctx)
        try:
            page.goto(SEARCH.format(days=days), timeout=60000)
            page.wait_for_selector("div[role=main] tr.zA, div[role=main] td.TC", timeout=30000)
            page.wait_for_timeout(1500)
            from engine.profile import profile as prof
            address = prof.load()["identity"]["email"].lower()
            if address not in (page.evaluate("document.title") or "").lower():
                return {"skipped": f"Gmail in this Chrome is not {address}"}
            todo = [t for t in dict.fromkeys(page.evaluate(THREADS)) if t and t not in seen][:max_threads]
            for t in todo:
                page.goto(f"https://mail.google.com/mail/u/0/#all/{t}", timeout=60000)
                try:
                    page.wait_for_selector("div.a3s", timeout=20000)
                except Exception:
                    continue
                page.wait_for_timeout(800)
                cards += page.evaluate(CARDS)
                seen.add(t)
                opened += 1
        finally:
            page.close()
    counts = {"emails": opened, "jobs": 0, "new": 0}
    for card in cards:
        job = parse(card)
        if not job:
            continue
        counts["jobs"] += 1
        counts["new"] += discover.upsert(con, job) == "new"
    con.commit()
    service.setting(con, SEEN, json.dumps(sorted(seen)[-2000:]))
    if counts["jobs"]:
        from engine.match import rank
        from engine.profile import profile as prof
        run = db.Run(con, "match")
        run.stats = rank.match_all(con, prof.load(), run.log)
        run.finish()
    return counts
