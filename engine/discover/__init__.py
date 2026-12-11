"""Discovery: every source yields plain job dicts; this module gates, de-duplicates and stores them.

A source is a function `(con, profile, log) -> iterable of dict` with keys:
  source, source_id, url, title, company, and optionally location, remote, description,
  posted_at, salary.
One failing source never stops the run.
"""
import re

from engine.core import db
from engine.core.text import age_days, apply_via, clean, company_key, iso_date, job_id, title_key

# Wide net: anything matching the candidate's configured roles or seed titles is stored and ranked later.
WIDE = re.compile(r"\b(design\w*|creative|ux|ui|motion|animat\w+|video|brand|visual|art director|"
                  r"content|ai|genai|generative|prompt|technologist|prototyp\w+|storytell\w+|film\w*|"
                  r"producer|editor|automation|no-?code|builder|generalist|multimedia|"
                  r"advisor|consultant|strategist|solution\w*|llm\w*|agent\w*)\b", re.I)
NOISE = re.compile(r"\b(engineer\w*|developer|scientist|researcher|sales|account executive|accountant|"
                   r"recruit\w+|nurse|attorney|counsel|legal|finance|payroll|analyst|architect|devops|"
                   r"sre|qa|support|success|security|compliance|driver|warehouse|clinical|medical|"
                   r"instructional|interior|fashion|industrial|mechanical|electrical|hardware|"
                   r"curriculum|learning|game|level|sound|lighting|packaging|floral|kitchen)\b", re.I)
KEEP_ANYWAY = re.compile(r"\b(design engineer|ux engineer|creative engineer|design technologist|"
                         r"creative technologist|ai builder|product builder|prompt engineer|"
                         r"ai advisor|ai consultant|genai consultant|gen ai consultant|generative ai consultant|"
                         r"ai solution\w* consultant|solutions? consultant|ai strategist|ai architect|"
                         r"genai architect|forward deployed ai|ai transformation|ai adoption)\b", re.I)


def plausible(title: str, profile: dict | None = None) -> bool:
    """Title-level gate for firehose sources. Uses profile title rules when provided; falls back to WIDE/NOISE."""
    if profile and (profile.get("search") or {}).get("title_must_have"):
        search = profile["search"]
        must = search.get("title_must_have", []) + search.get("seed_titles", [])
        never = search.get("title_never", []) + search.get("exclude_title_words", [])
        tl = title or ""
        if never and any(re.search(rf"\b{re.escape(w)}\b", tl, re.I) for w in never):
            return False
        if must and any(re.search(rf"\b{re.escape(w)}", tl, re.I) for w in must):
            return True
        return False
    if KEEP_ANYWAY.search(title):
        return True
    return bool(WIDE.search(title)) and not NOISE.search(title)


def upsert(con, job: dict, max_age_days=60) -> str:
    """Store or merge one job. Returns 'new', 'seen' or 'skipped'."""
    title, company = (job.get("title") or "").strip(), (job.get("company") or "").strip()
    url = job.get("url") or ""
    if not title or not company or not url:
        return "skipped"
    posted = iso_date(job.get("posted_at"))
    age = age_days(posted)
    if age is not None and age > max_age_days:
        return "skipped"
    jid, stamp = job_id(company, title), db.now()
    via, rank = apply_via(url)
    desc = clean(job.get("description"))[:12000]
    remote = job.get("remote")
    remote = None if remote is None else int(bool(remote))
    row = con.execute("SELECT description, apply_url, location, remote, posted_at FROM jobs WHERE id=?",
                      (jid,)).fetchone()
    if row is None:
        con.execute("INSERT INTO jobs (id, title, title_key, company, company_key, location, remote, description,"
                    " apply_url, apply_via, salary, posted_at, first_seen, last_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (jid, title[:200], title_key(title), company[:120], company_key(company),
                     (job.get("location") or "")[:160], remote, desc, url, via, job.get("salary"),
                     posted, stamp, stamp))
        result = "new"
    else:
        better_url = rank < apply_via(row["apply_url"])[1]
        con.execute("UPDATE jobs SET last_seen=?, description=?, apply_url=?, apply_via=?, location=?, remote=?,"
                    " posted_at=? WHERE id=?",
                    (stamp, desc if len(desc) > len(row["description"] or "") else row["description"],
                     url if better_url else row["apply_url"],
                     via if better_url else apply_via(row["apply_url"])[0],
                     row["location"] or (job.get("location") or "")[:160],
                     row["remote"] if row["remote"] is not None else remote,
                     row["posted_at"] or posted, jid))
        result = "seen"
    con.execute("INSERT INTO job_sources (source, source_id, job_id, url, seen_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT(source, source_id) DO UPDATE SET seen_at=excluded.seen_at, job_id=excluded.job_id",
                (job["source"], str(job.get("source_id") or url)[:200], jid, url, stamp))
    return result


def sources() -> dict:
    from engine.discover import ats, boards, freehire, jobspy_src
    return {
        "ats": ats.fetch,                 # Greenhouse, Lever, Ashby company boards
        "freehire": freehire.fetch,       # open search API over hundreds of sources
        "remotive": boards.remotive,
        "himalayas": boards.himalayas,
        "jobicy": boards.jobicy,
        "workingnomads": boards.workingnomads,
        "arbeitnow": boards.arbeitnow,
        "weworkremotely": boards.weworkremotely,
        "remoteok": boards.remoteok,
        "jobspresso": boards.jobspresso,
        # "linkedin" (JobSpy public search) is OFF since 9 Dec: no Kairos traffic to linkedin.com at all.
        # LinkedIn jobs now come from the alert emails (engine/discover/linkedin_alerts.py).
        "indeed": jobspy_src.indeed,
        "glassdoor": jobspy_src.glassdoor,
        "naukri": jobspy_src.naukri,
    }


def run(con, profile, names=None) -> dict:
    """Run the named sources (all by default). Returns per-source counts."""
    run_log = db.Run(con, "discover")
    available = sources()
    totals = {}
    for name in names or list(available):
        if name not in available:
            run_log.log(f"unknown source '{name}'", level="error")
            continue
        counts = {"fetched": 0, "new": 0, "seen": 0, "gated": 0}
        try:
            for job in available[name](con, profile, lambda m, n=name: run_log.log(m, source=n)):
                counts["fetched"] += 1
                if not plausible(job.get("title") or "", profile):
                    counts["gated"] += 1
                    continue
                outcome = upsert(con, job)
                if outcome in counts:
                    counts[outcome] += 1
                con.commit()                # never hold the write lock while a source waits on the network
            con.commit()
            run_log.log(f"{counts['fetched']} fetched, {counts['new']} new, {counts['seen']} already known, "
                        f"{counts['gated']} outside the net", source=name)
        except Exception as exc:            # one bad source must not stop the sweep
            con.commit()
            counts["error"] = f"{type(exc).__name__}: {exc}"[:200]
            run_log.log(f"failed: {counts['error']}", source=name, level="error")
        totals[name] = counts
    run_log.stats = totals
    run_log.finish()
    return totals
