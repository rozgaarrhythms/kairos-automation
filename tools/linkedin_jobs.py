"""LinkedIn jobs helper for manual applying: pulls alert emails & (if opted in) public searches,
then ranks matches locally so the user can review and apply by hand.
    .venv/bin/python tools/linkedin_jobs.py              # all configured workspaces
    .venv/bin/python tools/linkedin_jobs.py default      # one workspace
"""
import os
import random
import subprocess
import sys
import time
from pathlib import Path

JOBS = Path(__file__).resolve().parents[1]
PRIMARY = Path(os.environ.get("JOBS_HOME") or JOBS)
PEOPLE = {"default": (PRIMARY, int(os.environ.get("JOBS_CDP_PORT", "9222")))}
if (JOBS / "people").is_dir():
    for _i, _d in enumerate(sorted((JOBS / "people").iterdir()), start=1):
        if _d.is_dir():
            PEOPLE[_d.name] = (_d, 9222 + _i)
SOURCE = "linkedin_search"
HOURS = 48                # a little overlap between 5-hour runs; repeats are merged
PER_SEARCH = 25


def one_person():
    sys.path.insert(0, str(JOBS))
    from jobspy import scrape_jobs
    from engine import discover
    from engine.core import db
    from engine.match import rank
    from engine.profile import profile as prof
    con, p = db.connect(), prof.load()
    li = p["search"].get("linkedin", {})
    places = []
    for s in li.get("searches", []):
        remote = s.get("work_mode") == "remote"
        places.append((s["location"], remote))
    counts = {"searches": 0, "rows": 0, "new": 0, "errors": 0}
    # Public search is OFF by default to avoid rate limits; alert emails are read by default.
    # Set KAIROS_LI_SEARCH=1 to opt in to public search.
    for kw in (li.get("keywords", []) if os.environ.get("KAIROS_LI_SEARCH") == "1" else []):
        for loc, remote in places:
            try:
                frame = scrape_jobs(site_name=["linkedin"], search_term=kw, location=loc, is_remote=remote,
                                    results_wanted=PER_SEARCH, hours_old=HOURS, verbose=0)
            except Exception as exc:
                counts["errors"] += 1
                print(f"  {kw} @ {loc}: {type(exc).__name__}: {str(exc)[:80]}", flush=True)
                if "429" in str(exc):                       # LinkedIn says slow down: stop this run, try in 5 hours
                    print("  rate-limited, stopping this run", flush=True)
                    return finish(con, p, rank, db, counts)
                continue
            counts["searches"] += 1
            if frame.empty and counts["searches"] >= 3 and counts["rows"] == 0:   # JobSpy logs 429s instead of raising
                print("  no rows from 3 searches: LinkedIn is probably blocking, stopping this run", flush=True)
                return finish(con, p, rank, db, counts)
            for _, r in frame.iterrows():
                val = lambda k: None if r.get(k) is None or r.get(k) != r.get(k) else r.get(k)
                if not val("job_url") or not val("title") or not val("company"):
                    continue
                counts["rows"] += 1
                job = {"source": SOURCE, "source_id": val("id") or val("job_url"), "url": val("job_url"),
                       "title": val("title"), "company": val("company"), "location": val("location") or loc,
                       "remote": True if remote else None, "posted_at": str(val("date_posted") or "") or None}
                counts["new"] += discover.upsert(con, job) == "new"
            con.commit()
            time.sleep(random.uniform(4, 9))                # slow and uneven, like a person browsing
    try:
        from engine.discover import linkedin_alerts
        counts["alerts"] = linkedin_alerts.sync(con)
    except Exception as exc:
        counts["alerts"] = f"{type(exc).__name__}: {str(exc)[:80]}"
    return finish(con, p, rank, db, counts)


def finish(con, p, rank, db, counts):
    run = db.Run(con, "match")
    run.stats = rank.match_all(con, p, lambda *a, **k: None)
    run.finish()
    print(f"  {counts}", flush=True)
    return counts


if __name__ == "__main__":
    if os.environ.get("KAIROS_LI_CHILD"):
        one_person()
        sys.exit(0)
    who = sys.argv[1:] or list(PEOPLE)
    for name in who:
        home, port = PEOPLE[name]
        print(f"{time.strftime('%Y-%m-%d %H:%M')} LinkedIn jobs for {name}", flush=True)
        env = {**os.environ, "KAIROS_LI_CHILD": "1", "JOBS_HOME": str(home), "JOBS_PERSON": name, "JOBS_CDP_PORT": str(port)}
        if name == "default" and not os.environ.get("JOBS_HOME"):
            env.pop("JOBS_HOME", None)
        subprocess.run([sys.executable, __file__], env=env, cwd=JOBS)
    subprocess.run([sys.executable, str(JOBS / "tools" / "tracker.py")], cwd=JOBS)
