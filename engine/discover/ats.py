"""Company career boards read as open data: Greenhouse, Lever, Ashby. No login, no account."""
import concurrent.futures as cf
import json
import re

from engine.core import db
from engine.core.text import get

SEED = db.PROFILE_DIR / "boards.seed.json"
DEFAULT_SEED = db.CODE / "profile" / "boards.seed.json"
REMOTE = re.compile(r"\b(remote|anywhere|distributed|work from home|wfh)\b", re.I)


def seed_boards(con) -> int:
    """Load the starting company list once."""
    path = SEED if SEED.exists() else DEFAULT_SEED
    if not path.exists():
        return 0
    added = 0
    for ats, slugs in json.loads(path.read_text()).items():
        for slug in slugs:
            added += con.execute("INSERT OR IGNORE INTO boards (ats, slug, company) VALUES (?,?,?)",
                                 (ats, slug, slug)).rowcount
    con.commit()
    return added


def _greenhouse(slug):
    data = get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", params={"content": "true"}).json()
    for j in data.get("jobs", []):
        loc = (j.get("location") or {}).get("name") or ""
        yield {"source": "greenhouse", "source_id": f"{slug}:{j['id']}", "url": j.get("absolute_url"),
               "title": j.get("title"), "company": j.get("company_name") or slug, "location": loc,
               "remote": True if REMOTE.search(loc) else None, "description": j.get("content"),
               "posted_at": j.get("first_published") or j.get("updated_at")}


def _lever(slug):
    for j in get(f"https://api.lever.co/v0/postings/{slug}", params={"mode": "json"}).json():
        cats = j.get("categories") or {}
        body = "\n".join(filter(None, [j.get("descriptionPlain"),
                                       *(f"{l.get('text')}\n{l.get('content')}" for l in j.get("lists") or []),
                                       j.get("additionalPlain")]))
        yield {"source": "lever", "source_id": f"{slug}:{j['id']}", "url": j.get("hostedUrl"),
               "title": j.get("text"), "company": slug, "location": cats.get("location") or "",
               "remote": True if j.get("workplaceType") == "remote" else (False if j.get("workplaceType") else None),
               "description": body, "posted_at": j.get("createdAt")}


def _ashby(slug):
    data = get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}",
               params={"includeCompensation": "true"}).json()
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        pay = ((j.get("compensation") or {}).get("scrapeableCompensationSalarySummary")
               or (j.get("compensation") or {}).get("compensationTierSummary"))
        yield {"source": "ashby", "source_id": f"{slug}:{j['id']}", "url": j.get("jobUrl"),
               "title": j.get("title"), "company": slug, "location": j.get("location") or "",
               "remote": bool(j.get("isRemote")) if j.get("isRemote") is not None else None,
               "description": j.get("descriptionPlain") or j.get("descriptionHtml"),
               "posted_at": j.get("publishedAt"), "salary": pay}


READERS = {"greenhouse": _greenhouse, "lever": _lever, "ashby": _ashby}


def _read(board):
    try:
        return board, list(READERS[board["ats"]](board["slug"])), None
    except Exception as exc:
        return board, [], exc


def fetch(con, profile, log):
    seed_boards(con)
    boards = [dict(r) for r in con.execute("SELECT ats, slug FROM boards WHERE ok=1")]
    dead = 0
    with cf.ThreadPoolExecutor(max_workers=8) as pool:
        for board, jobs, error in pool.map(_read, boards):
            gone = error is not None and "404" in str(error)
            dead += gone
            con.execute("UPDATE boards SET ok=?, jobs=?, checked_at=? WHERE ats=? AND slug=?",
                        (0 if gone else 1, len(jobs), db.now(), board["ats"], board["slug"]))
            if error is not None and not gone:
                log(f"{board['ats']}/{board['slug']}: {type(error).__name__}")
            yield from jobs
    log(f"read {len(boards)} company boards" + (f", {dead} no longer exist" if dead else ""))
