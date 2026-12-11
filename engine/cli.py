"""`jobs`: the command line onto the engine. The desktop app and the MCP server call the same functions."""
import argparse
import json
import shutil
import sys
import textwrap
from pathlib import Path

from engine import __version__
from engine.core import db


def _con_profile():
    from engine.profile import profile
    return db.connect(), profile.load()


def cmd_init(args):
    """Create the database and load the profile, title map, company boards and answers."""
    from engine.discover import ats
    from engine.match import titles
    from engine.profile import profile
    con = db.connect()
    if not profile.EVIDENCE.exists():
        cv = db.ROOT / profile.load()["cv"]["source"]
        print(f"evidence: {len(profile.import_cv(cv))} proof statements from {cv.name}")
    prof = profile.load()
    profile.seed_answers(con, prof)
    print(f"title map: {titles.seed(con)} titles added")
    print(f"company boards: {ats.seed_boards(con)} added")
    print(f"database ready at {db.DB_PATH} (schema version {db.migrate(con)})")


def cmd_doctor(args):
    """Check that everything the engine needs is in place."""
    from engine.apply import chrome
    from engine.core.text import get
    from engine.profile import profile
    results = []

    def check(name, fn, required=True):
        try:
            detail = fn()
            results.append((True, name, detail, required))
        except Exception as exc:
            results.append((False, name, f"{type(exc).__name__}: {exc}"[:110], required))

    con = db.connect()
    count = lambda table, where="1": con.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0]
    check("python", lambda: sys.version.split()[0])
    check("database", lambda: f"schema v{db.migrate(con)}, {count('jobs')} jobs")
    check("profile", lambda: profile.load()["identity"]["headline"])
    check("evidence", lambda: f"{len(profile.load()['evidence']) or 1/0} proof statements")
    check("title map", lambda: f"{count('title_map') or 1/0} titles")
    check("company boards", lambda: f"{count('boards', 'ok=1') or 1/0} live")
    check("answers", lambda: f"{count('answers')} stored, {count('answers', "state='missing'")} missing")
    check("embedding model", lambda: __import__("engine.match.embed", fromlist=["x"]).embed(["ok"]).shape[1])
    check("internet: greenhouse", lambda: get("https://boards-api.greenhouse.io/v1/boards/figma/jobs", tries=1).status_code)
    check("internet: freehire", lambda: get("https://freehire.me/api/v1/jobs/search", {"q": "designer", "limit": 1}, tries=1).status_code)
    check("chrome installed", lambda: Path(chrome.CHROME).exists() or 1 / 0)
    check("chrome profile", lambda: chrome.PROFILE_DIR.exists() or 1 / 0, required=False)
    check("chrome session", lambda: chrome.status() if chrome.status()["healthy"] else 1 / 0, required=False)
    check("session watcher", lambda: shutil.which("claude-watcher") or 1 / 0, required=False)

    for ok, name, detail, required in results:
        mark = "ok  " if ok else ("FAIL" if required else "off ")
        print(f"  {mark} {name:22} {detail if ok else ('not ready' if 'ZeroDivision' in str(detail) else detail)}")
    failed = [r for r in results if not r[0] and r[3]]
    print("\ndoctor: " + ("all required checks pass" if not failed else f"{len(failed)} required check(s) failed"))
    sys.exit(1 if failed else 0)


def cmd_profile(args):
    from engine.profile import profile
    if args.action == "import":
        cv_path = Path(args.path).expanduser() if args.path else (db.ROOT / profile.load()["cv"]["source"])
        chunks = profile.import_cv(cv_path)
        print(f"{len(chunks)} proof statements written to {profile.EVIDENCE}")
        return
    prof = profile.load()
    ident, search = prof["identity"], prof["search"]
    loc = search.get("location") or {}
    print(f"{ident.get('name', '')} ({ident.get('preferred_name') or ident.get('name', '')}) · {ident.get('headline', '')} · {ident.get('city', '')}, {ident.get('country', '')}")
    print(f"portfolio: {ident.get('portfolio', '')}\nexperience: {ident.get('years_experience', '')} years")
    print(f"\nlooking for: {', '.join(search.get('seed_titles', []))}")
    print(f"location: remote, or {loc.get('home_country', ident.get('country', ''))}; on-site abroad = {loc.get('onsite_abroad', 'flag')}")
    print(f"postings up to {search.get('max_age_days', 30)} days old\n\nproof statements ({len(prof['evidence'])}):")
    for chunk in prof["evidence"]:
        print(textwrap.fill(chunk, 100, initial_indent="  - ", subsequent_indent="    "))
    print("\nanswers:")
    for key, value in prof["answers"].items():
        print(f"  {key:26} {value if value != '' else '(not set)'}")


def cmd_titles(args):
    from engine.match import titles
    con = db.connect()
    if args.action == "add":
        print("added" if titles.add(con, args.title, args.family) else "already in the map")
    elif args.action == "remove":
        from engine.core.text import core_title
        con.execute("UPDATE title_map SET enabled=0 WHERE title_key=?", (core_title(args.title),))
        con.commit()
        print("disabled")
    else:
        where = "AND origin='discovered'" if args.discovered else ""
        for r in con.execute(f"SELECT * FROM title_map WHERE enabled=1 {where} ORDER BY family, origin, title"):
            print(f"  {r['family']:15} {r['origin']:11} {r['title']}")


def cmd_discover(args):
    from engine import discover
    con, prof = _con_profile()
    totals = discover.run(con, prof, args.sources or None)
    new = sum(t.get("new", 0) for t in totals.values())
    print(f"\n{new} new jobs from {sum(1 for t in totals.values() if t.get('fetched'))} sources. "
          f"Database now holds {con.execute('SELECT COUNT(*) FROM jobs').fetchone()[0]}.")


def cmd_match(args):
    from engine.match import rank
    con, prof = _con_profile()
    run = db.Run(con, "match")
    run.stats = rank.match_all(con, prof, run.log)
    from engine import service
    service.setting(con, "rank_stale", "0")
    run.log(f"ranked {run.stats['jobs']} jobs")
    run.finish()
    s = run.stats
    print(f"{s['jobs']} jobs ranked: {s.get('shortlisted', 0)} on the shortlist, {s.get('filtered', 0)} filtered out, "
          f"{s.get('titles_learned', 0)} new titles learned")


TOP_SQL = """SELECT j.*, m.score, m.family, m.reasons, m.flags, m.blockers, m.title_score, m.keyword_score,
 m.semantic_score, (SELECT COUNT(*) FROM job_sources s WHERE s.job_id = j.id) AS seen_on,
 (SELECT verdict FROM feedback f WHERE f.job_id = j.id) AS verdict
 FROM jobs j JOIN matches m ON m.job_id = j.id"""


def cmd_top(args):
    con = db.connect()
    where = ["m.blockers = '[]'"]
    if args.family:
        where.append(f"m.family = '{args.family}'")
    if args.clean:
        where.append("m.flags = '[]'")
    if args.new_titles:
        where.append("j.id IN (SELECT evidence_job FROM title_map WHERE origin='discovered')")
    rows = con.execute(f"{TOP_SQL} WHERE {' AND '.join(where)} ORDER BY m.score DESC LIMIT ?", (args.n,)).fetchall()
    if args.json:
        print(json.dumps([dict(r) | {"description": None} for r in rows], indent=1))
        return
    for i, r in enumerate(rows, 1):
        flags = json.loads(r["flags"])
        print(f"{i:>3}. {r['score']:>5}  {r['title'][:60]}  @ {r['company'][:28]}   [{r['id']}]")
        print(f"            {(r['location'] or 'location not stated')[:50]} · apply via {r['apply_via']}"
              + (f" · seen on {r['seen_on']} boards" if r["seen_on"] > 1 else "")
              + (f" · you said {r['verdict']}" if r["verdict"] else ""))
        print(f"            why: {'; '.join(json.loads(r['reasons']))}")
        if flags:
            print(f"            watch: {'; '.join(flags)}")


def cmd_show(args):
    con = db.connect()
    r = con.execute(f"{TOP_SQL} WHERE j.id = ?", (args.id,)).fetchone()
    if not r:
        sys.exit("no such job")
    print(f"{r['title']} @ {r['company']}\n{r['location'] or 'location not stated'} · posted {r['posted_at'] or 'unknown'}"
          f"\napply: {r['apply_url']}  (via {r['apply_via']})")
    print(f"score {r['score']}  (title {r['title_score']}, keywords {r['keyword_score']}, meaning {r['semantic_score']})")
    for label, key in (("why", "reasons"), ("watch", "flags"), ("blocked", "blockers")):
        items = json.loads(r[key])
        if items:
            print(f"{label}: {'; '.join(items)}")
    print("seen on: " + ", ".join(s["source"] for s in con.execute(
        "SELECT source FROM job_sources WHERE job_id=?", (args.id,))))
    print("\n" + textwrap.shorten(r["description"] or "(no description)", 1800, placeholder=" ..."))


def cmd_mark(args):
    con = db.connect()
    if not con.execute("SELECT 1 FROM jobs WHERE id=?", (args.id,)).fetchone():
        sys.exit("no such job")
    con.execute("INSERT OR REPLACE INTO feedback (job_id, verdict, note, at) VALUES (?,?,?,?)",
                (args.id, args.verdict, args.note, db.now()))
    con.execute("UPDATE jobs SET status=? WHERE id=?", ("shortlisted" if args.verdict == "yes" else "rejected", args.id))
    con.commit()
    print(f"marked {args.verdict}")


def cmd_stats(args):
    con = db.connect()
    one = lambda sql: con.execute(sql).fetchone()[0]
    print(f"jobs: {one('SELECT COUNT(*) FROM jobs')}   shortlist: "
          f"{one("SELECT COUNT(*) FROM matches WHERE blockers='[]'")}   "
          f"strong (60+): {one("SELECT COUNT(*) FROM matches WHERE blockers='[]' AND score>=60")}")
    print("\nby source (jobs seen):")
    for r in con.execute("SELECT source, COUNT(*) n FROM job_sources GROUP BY source ORDER BY n DESC"):
        print(f"  {r['source']:16} {r['n']}")
    print("\nshortlist by title family:")
    for r in con.execute("SELECT COALESCE(family,'(none)') f, COUNT(*) n, ROUND(AVG(score),1) a FROM matches "
                         "WHERE blockers='[]' GROUP BY f ORDER BY a DESC"):
        print(f"  {r['f']:16} {r['n']:>5} jobs, average score {r['a']}")
    print("\nfiltered out because:")
    reasons = {}
    for r in con.execute("SELECT blockers FROM matches WHERE blockers != '[]'"):
        for b in json.loads(r["blockers"]):
            key = ("posted too long ago" if b.startswith("posted") else "on-site abroad" if b.startswith("on-site")
                   else "excluded word in title" if b.startswith("title says") else b)
            reasons[key] = reasons.get(key, 0) + 1
    for key, n in sorted(reasons.items(), key=lambda kv: -kv[1]):
        print(f"  {key:30} {n}")
    learned = one("SELECT COUNT(*) FROM title_map WHERE origin='discovered'")
    print(f"\ntitle map: {one('SELECT COUNT(*) FROM title_map WHERE enabled=1')} titles, {learned} learned from postings")


def cmd_chrome(args):
    from engine.apply import chrome
    state = chrome.start() if args.action == "start" else chrome.status()
    print("healthy" if state["healthy"] else ("running but no page open" if state["running"] else "not running"),
          f"· {state.get('browser') or ''} · {state['pages']} page(s) · port {chrome.PORT} · profile {chrome.PROFILE_DIR}")


def cmd_sweep(args):
    """Find new jobs everywhere, then rank. What the dashboard's main button runs."""
    from engine import discover
    from engine.match import rank
    from engine import service
    con, prof = _con_profile()
    discover.run(con, prof, args.sources or None)
    run = db.Run(con, "match")
    run.stats = rank.match_all(con, prof, run.log)
    service.setting(con, "rank_stale", "0")
    run.log(f"ranked {run.stats['jobs']} jobs, {run.stats.get('titles_learned', 0)} new role names suggested")
    run.finish()


def cmd_serve(args):
    from engine import api
    api.serve(args.port)


def cmd_teach(args):
    """Record what the user does while applying by hand in the dedicated Chrome."""
    from engine.apply import teach
    teach.run(port=args.port)


def cmd_autopilot(args):
    """Search LinkedIn (past week, Easy Apply), filter and apply, within the daily cap."""
    from engine.apply import autopilot
    autopilot.run(target=args.target, mode=args.mode, headless=args.headless)


def cmd_escalations(args):
    """Questions the local model could not answer, waiting for coach input or user answers."""
    from engine.apply import coach
    for e in coach.open_items():
        opts = f"  options: {e['options']}" if e.get("options") else ""
        print(f"[{e['at']}] {e['company'][:30]} | {e['q'][:150]}\n    local: {e.get('local')!r} ({e['reason']}){opts}")


def cmd_coach(args):
    """Teach the right answer: reused exactly next time and shown to the local model on similar questions."""
    from engine.apply import coach
    coach.teach(db.connect(), args.question, args.answer, args.kind, args.why)
    print(f"taught: {args.question[:80]} -> {args.answer[:80]}")


def cmd_replies_sync(args):
    """Read this person's Gmail directly (app password in the Keychain) and store application replies."""
    from engine.track import browser_mail, imap_reader
    from engine.profile import profile as prof
    address = prof.load()["identity"]["email"]
    if imap_reader.app_password(address):
        print(imap_reader.sync(db.connect(), address, days=args.days))
    else:                                   # no app password: read Gmail in the person's own signed-in Chrome
        print(browser_mail.sync(db.connect(), address, days=args.days))


def cmd_replies_import(args):
    """Store application emails (JSON list from the Gmail connector) as confirmations, rejections or next steps."""
    import json
    from engine.track import gmail
    print(gmail.record(db.connect(), json.load(open(args.file))))


def cmd_naukri_profile(args):
    """Bring the Naukri profile in line with profile.yaml (headline, summary, key skills)."""
    from engine.apply import naukri_profile
    naukri_profile.run(check=args.check)


def cmd_naukri_apply(args):
    """Apply on Naukri by itself: search, filter, Apply, answer the recruiter chatbot."""
    from engine.apply import naukri
    if args.retry_stuck:
        import json
        con = db.connect()
        rows = con.execute("SELECT message FROM events WHERE source='apply:naukri'").fetchall()
        sent = {json.loads(m[0]).get("url") for m in rows if json.loads(m[0]).get("result") == "sent"}
        urls = list(dict.fromkeys(json.loads(m[0]).get("url") for m in rows if json.loads(m[0]).get("result") == "stuck"))
        return naukri.retry([u for u in urls if u and u not in sent])
    naukri.run(target=args.target)


def cmd_run_all(args):
    """One button: every switched-on platform, one after another, each up to its daily cap, with the same filters."""
    from engine.apply import autopilot, indeed, naukri
    from engine.apply import chrome
    left = args.target
    headless = True if args.headless else False if args.visible else None
    if headless is not None:
        chrome.start(headless=headless)              # one Chrome mode for every platform; never opens LinkedIn (9 Dec)
    from engine.profile import profile as prof_
    li_manual = autopilot.manual_only(prof_.load())
    for platform in [p.strip() for p in args.platforms.split(",") if p.strip()]:
        if platform == "linkedin" and li_manual:
            print("=== linkedin: manual-only, skipped ===", flush=True)
            continue
        if left <= 0 or (db.DATA / "STOP").exists():
            break
        print(f"=== {platform}: up to {left} ===", flush=True)
        before = _sent_today(platform)
        if platform == "companies":                 # P1: top companies' own careers sites
            from engine.apply import companies
            companies.run(target=left, log=lambda m: print(m, flush=True))
        elif platform == "portals":                 # job portals beyond primary boards
            from engine.apply import companies
            companies.run_portals(target=left, log=lambda m: print(m, flush=True))
        elif platform == "boards":                  # company ATS boards + remote boards, ranked
            from engine.apply import companies
            companies.run_boards(target=left, log=lambda m: print(m, flush=True))
        elif platform == "linkedin":
            autopilot.run(target=left, mode=args.mode, headless=headless)
        elif platform == "naukri":
            naukri.run(target=left)
        elif platform == "indeed":
            indeed.run(target=left)
        left -= _sent_today(platform) - before
    try:                                            # read replies now, while this run still owns the Chrome
        from engine.track import browser_mail, imap_reader
        from engine.profile import profile as prof
        address = prof.load()["identity"]["email"]
        reader = imap_reader if imap_reader.app_password(address) else browser_mail
        print(f"replies: {reader.sync(db.connect(), address)}", flush=True)
    except Exception as exc:
        print(f"replies: {type(exc).__name__}: {exc}", flush=True)
    try:                                            # LinkedIn job alerts from Gmail -> tracker tab (manual apply)
        from engine.discover import linkedin_alerts
        print(f"linkedin alerts: {linkedin_alerts.sync(db.connect())}", flush=True)
    except Exception as exc:
        print(f"linkedin alerts: {type(exc).__name__}: {exc}", flush=True)


def _sent_today(platform):
    src = {"linkedin": "apply:linkedin", "naukri": "apply:naukri", "indeed": "apply:indeed",
           "companies": "apply:top", "portals": "apply:top", "boards": "apply:top"}[platform]
    con = db.connect()
    n = con.execute("SELECT COUNT(*) FROM events WHERE (source=? OR (?='apply:naukri' AND source='apply:company')) "
                    "AND message LIKE '%\"result\": \"sent\"%' AND at >= date('now')", (src, src)).fetchone()[0]
    return n


def cmd_captcha_queue(args):
    """Open every CAPTCHA form from the list, fill it again, and leave the tabs open for the user to submit."""
    import re
    import subprocess
    from pathlib import Path
    from playwright.sync_api import sync_playwright
    from engine.apply import chrome, generic_form
    from engine.profile import profile as prof
    lines = (db.DATA / "captcha_pending.md").read_text().splitlines() if (db.DATA / "captcha_pending.md").exists() else []
    urls = list(dict.fromkeys(m.group(0) for l in lines for m in [re.search(r"https?://\S+", l)] if m))[-args.limit:]
    subprocess.run(["pkill", "-f", "engine.cli teach"], check=False)
    chrome.start()
    p_ = prof.load()
    con, cv = db.connect(), Path(db.ROOT / p_["cv"]["source"]).read_text()
    with sync_playwright() as p:
        ctx = chrome.connect(p).contexts[0]
        for url in urls:
            page = chrome.new_page(ctx)
            try:
                page.goto(url, timeout=60000)
                page.wait_for_timeout(4000)
                used = []
                generic_form.open_form(page)
                generic_form.fill(page, con, p_, cv, Path(db.ROOT / p_["cv"]["pdf"]), {"title": page.title(), "company": ""}, used)
                print(f"ready for Submit: {url}")
            except Exception as exc:
                print(f"could not refill {url}: {type(exc).__name__}")


def cmd_learned(args):
    """Show what Teach mode has learned so far."""
    from engine.apply import teach
    con = db.connect()
    rows = teach.learned(con)
    for r in rows:
        mark = " (answer varies)" if r["varies"] else ""
        print(f"  {r['question'][:58]:58}  {r['answer'][:40]:40}  {r['intent'] or '-':18} {', '.join(r['hosts'])[:30]}{mark}")
    print(f"\n{len(rows)} answers remembered.")
    for s in teach.sites(con):
        print(f"  {s['host']:32} {s['steps']} steps: {' > '.join(s['buttons'])}")


def cmd_sources(args):
    from engine import discover
    print("\n".join(f"  {name}" for name in discover.sources()))


def main():
    parser = argparse.ArgumentParser(prog="jobs", description=f"Jobs engine {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_text):
        p = sub.add_parser(name, help=help_text)
        p.set_defaults(fn=fn)
        return p

    add("init", cmd_init, "create the database and load profile, titles, boards, answers")
    add("doctor", cmd_doctor, "check that everything is in place")
    p = add("profile", cmd_profile, "show the profile, or import a CV")
    p.add_argument("action", nargs="?", default="show", choices=["show", "import"])
    p.add_argument("path", nargs="?")
    p = add("titles", cmd_titles, "list or edit the title map")
    p.add_argument("action", nargs="?", default="list", choices=["list", "add", "remove"])
    p.add_argument("title", nargs="?")
    p.add_argument("--family", default="creative_tech")
    p.add_argument("--discovered", action="store_true", help="only titles learned from postings")
    p = add("discover", cmd_discover, "sweep job sources (all, or the ones named)")
    p.add_argument("sources", nargs="*")
    add("sources", cmd_sources, "list the source names")
    p = add("sweep", cmd_sweep, "discover from every source, then rank")
    p.add_argument("sources", nargs="*")
    p = add("teach", cmd_teach, "learn from manual applications in the dedicated Chrome (Ctrl+C to stop)")
    p.add_argument("--port", type=int, default=9222)
    p = add("autopilot", cmd_autopilot, "apply on LinkedIn by itself: search, filter, fill, submit, log")
    p.add_argument("--target", type=int, default=10)
    p.add_argument("--mode", choices=["auto", "prepare"], default="auto")
    p.add_argument("--headless", action="store_true")
    p = add("escalations", cmd_escalations, "questions the local model could not answer")
    p = add("coach", cmd_coach, "teach an answer (exact reuse + example for similar questions)")
    p.add_argument("question")
    p.add_argument("answer")
    p.add_argument("--kind", default="text")
    p.add_argument("--why", default="")
    p = add("replies-sync", cmd_replies_sync, "read this person's Gmail (app password in Keychain) for application replies")
    p.add_argument("--days", type=int, default=14)
    p = add("replies-import", cmd_replies_import, "store application emails read from Gmail")
    p.add_argument("file")
    p = add("naukri-profile", cmd_naukri_profile, "update the Naukri profile from profile.yaml without Claude")
    p.add_argument("--check", action="store_true", help="only report what differs")
    p = add("naukri-apply", cmd_naukri_apply, "apply on Naukri automatically using profile filters")
    p.add_argument("--target", type=int, default=10)
    p.add_argument("--retry-stuck", action="store_true", help="try again the jobs parked as 'needs you'")
    p = add("run-all", cmd_run_all, "one button: apply on every switched-on platform with the same filters")
    p.add_argument("--target", type=int, default=50)
    p.add_argument("--platforms", default="companies,naukri,indeed,portals,boards")
    p.add_argument("--mode", choices=["auto", "prepare"], default="auto")
    p.add_argument("--headless", action="store_true", help="apply in an invisible Chrome (same logins)")
    p.add_argument("--visible", action="store_true", help="make sure Chrome is visible")
    p = add("captcha-queue", cmd_captcha_queue, "re-open and fill queued CAPTCHA forms for manual submit")
    p.add_argument("--limit", type=int, default=15)
    add("learned", cmd_learned, "show the answers and site steps Teach mode has learned")
    p = add("serve", cmd_serve, "open the dashboard at http://localhost:8791")
    p.add_argument("--port", type=int, default=8791)
    add("match", cmd_match, "rank every job against the profile")
    p = add("top", cmd_top, "show the best matches")
    p.add_argument("-n", type=int, default=30)
    p.add_argument("--family")
    p.add_argument("--clean", action="store_true", help="hide jobs with any warning")
    p.add_argument("--new-titles", action="store_true", help="only jobs that taught the map a title")
    p.add_argument("--json", action="store_true")
    p = add("show", cmd_show, "show one job in full")
    p.add_argument("id")
    p = add("mark", cmd_mark, "tell the engine a job is relevant or not")
    p.add_argument("id")
    p.add_argument("verdict", choices=["yes", "no"])
    p.add_argument("note", nargs="?")
    add("stats", cmd_stats, "counts by source, family and filter")
    p = add("chrome", cmd_chrome, "the dedicated Chrome used for applying")
    p.add_argument("action", nargs="?", default="status", choices=["status", "start"])

    args = parser.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
