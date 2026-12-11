"""freehire.me: a free, keyless search API over millions of postings from hundreds of sources.

Queries come from the title map (five titles per request, joined with OR) plus the profile's
core skill phrases, so jobs are found both by title family and by the work they describe.
"""
import time

from engine.core.text import age_days, get, iso_date

API = "https://freehire.me/api/v1/jobs/search"
PAGE = 50
PAGES_PER_QUERY = 2


def _queries(con, profile):
    titles = [r["title"] for r in con.execute(
        "SELECT title FROM title_map WHERE enabled=1 ORDER BY CASE origin WHEN 'seed' THEN 0 ELSE 1 END, title")]
    for i in range(0, len(titles), 5):
        yield " OR ".join(f'title:"{t}"' for t in titles[i:i + 5])
    core = [phrase for phrase, weight in profile["search"]["skills"].items() if weight >= 2]
    for phrase in core:
        yield f'"{phrase}" designer'


def fetch(con, profile, log):
    max_age = profile["search"].get("max_age_days", 30)
    modes = [{"work_mode": "remote"}, {"countries": "in"}]
    seen, ignored = set(), set()
    for query in _queries(con, profile):
        for mode in modes:
            if set(mode) & ignored:
                continue
            for page in range(PAGES_PER_QUERY):
                data = get(API, params={"q": query, "limit": PAGE, "offset": page * PAGE, **mode}).json()
                ignored |= {p.get("param") for p in (data.get("meta") or {}).get("ignored_params") or []}
                rows = data.get("data") or []
                for j in rows:
                    key = j.get("public_slug") or j.get("url")
                    posted = iso_date(j.get("posted_at"))
                    if key in seen or j.get("closed_at") or (age_days(posted) or 0) > max_age:
                        continue
                    seen.add(key)
                    yield {"source": "freehire", "source_id": key, "url": j.get("url"),
                           "title": j.get("title"), "company": j.get("company"),
                           "location": j.get("location") or ", ".join(j.get("countries") or []),
                           "remote": True if j.get("work_mode") == "remote" else (
                               False if j.get("work_mode") in ("onsite", "hybrid") else None),
                           "description": j.get("description"), "posted_at": posted}
                time.sleep(0.6)             # stay polite: under two requests a second
                if len(rows) < PAGE:
                    break
    if ignored:
        log(f"the API ignored these filters: {', '.join(sorted(x for x in ignored if x))}")
