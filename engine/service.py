"""What the dashboard, the CLI and (later) the MCP server all call. Plain data in, plain data out."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import numpy as np

from engine.core import db
from engine.core.text import core_title
from engine.match.titles import FAMILY_NAMES, family_labels
from engine.profile import profile as prof

STRONG, GOOD = 60, 40
TASKS = {"sweep": ["sweep"], "rank": ["match"]}
_task = {"proc": None, "name": None, "started": None}


def setting(con, key, value=None):
    if value is None:
        row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None
    con.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, str(value)))
    con.commit()


def state(con) -> dict:
    p = prof.load()
    one = lambda sql: con.execute(sql).fetchone()[0]
    last = lambda kind: one(f"SELECT MAX(finished_at) FROM runs WHERE kind='{kind}'")
    limits = p.get("limits", {})
    ident = p.get("identity") or {}
    return {
        "profile": {"name": ident.get("preferred_name") or ident.get("name", "Candidate"),
                    "headline": ident.get("headline", ""),
                    "city": ident.get("city", ""), "portfolio": ident.get("portfolio", ""),
                    "cv_file": setting(con, "cv_file") or Path(p["cv"]["source"]).name,
                    "evidence": p["evidence"], "seed_titles": p["search"]["seed_titles"],
                    "families": family_labels(),
                    "simple": bool((p.get("dashboard") or {}).get("simple"))},
        "counts": {
            "jobs": one("SELECT COUNT(*) FROM jobs"),
            "available": one(f"SELECT COUNT(*) FROM matches WHERE blockers='[]' AND score>={GOOD}"),
            "strong": one(f"SELECT COUNT(*) FROM matches WHERE blockers='[]' AND score>={STRONG}"),
            "new_today": one("SELECT COUNT(*) FROM jobs WHERE first_seen >= datetime('now','-1 day')"),
            "applied": one("SELECT COUNT(*) FROM events WHERE source LIKE 'apply:%' AND message LIKE '%\"result\": \"sent\"%'"),
            "applied_today": one("SELECT COUNT(*) FROM events WHERE source LIKE 'apply:%' AND message LIKE '%\"result\": \"sent\"%' AND at >= date('now')"),
            "replies": one("SELECT COUNT(*) FROM replies WHERE kind IN ('next_step','rejection')"),
            "next_steps": one("SELECT COUNT(*) FROM replies WHERE kind='next_step'"),
            "rejections": one("SELECT COUNT(*) FROM replies WHERE kind='rejection'"),
            "confirmed": one("SELECT COUNT(*) FROM replies WHERE kind='confirmation'"),
            "liked": one("SELECT COUNT(*) FROM feedback WHERE verdict='yes'"),
            "sources": one("SELECT COUNT(DISTINCT source) FROM job_sources"),
            "roles_on": one("SELECT COUNT(*) FROM title_map WHERE enabled=1"),
            "roles_suggested": one("SELECT COUNT(*) FROM title_map WHERE enabled=0 AND origin='discovered'"),
        },
        "last_sweep": last("discover"), "last_rank": last("match"),
        "rank_stale": setting(con, "rank_stale") == "1",
        "platforms": [{"name": name, "cap": cap, "status": "not built yet"}
                      for name, cap in (limits.get("per_platform") or {}).items()],
        "daily_cap": limits.get("total_per_day"),
        "gmail": {"connected": False},
        "task": task_status(con),
    }


def roles(con) -> list[dict]:
    """The title checklist: every title in the map with how well the CV fits it and how many live jobs carry it."""
    from engine.match import embed
    p = prof.load()
    rows = [dict(r) for r in con.execute("SELECT * FROM title_map ORDER BY family, title")]
    vecs = embed.cached(con, {f"title:{r['title_key']}": r["title_key"] for r in rows})
    proof = embed.embed(p["evidence"] or p["search"]["role_statements"])
    raw = {r["title_key"]: float(np.mean(np.sort(proof @ vecs[f"title:{r['title_key']}"])[-3:])) for r in rows}
    lo, hi = min(raw.values()), max(raw.values())
    live = {}
    for j in con.execute("SELECT j.title FROM jobs j JOIN matches m ON m.job_id=j.id WHERE m.blockers='[]'"):
        tokens = frozenset(core_title(j["title"]).split())
        for r in rows:
            if frozenset(r["title_key"].split()) <= tokens:
                live[r["title_key"]] = live.get(r["title_key"], 0) + 1
    seeds = {core_title(t) for t in p["search"]["seed_titles"]}
    out = []
    for r in rows:
        why = None
        if r["evidence_job"]:
            j = con.execute("SELECT title, company FROM jobs WHERE id=?", (r["evidence_job"],)).fetchone()
            why = f"{j['title']} at {j['company']}" if j else None
        out.append({"key": r["title_key"], "title": r["title"], "family": r["family"],
                    "family_name": FAMILY_NAMES.get(r["family"], r["family"]),
                    "origin": "yours" if r["title_key"] in seeds else r["origin"], "enabled": bool(r["enabled"]),
                    "fit": round(100 * (raw[r["title_key"]] - lo) / (hi - lo + 1e-9)),
                    "jobs": live.get(r["title_key"], 0), "learned_from": why})
    return out


def set_role(con, key, enabled):
    con.execute("UPDATE title_map SET enabled=? WHERE title_key=?", (int(bool(enabled)), key))
    setting(con, "rank_stale", "1")


def add_role(con, title, family):
    from engine.match import titles
    added = titles.add(con, title.strip(), family if family in FAMILY_NAMES else "creative_tech")
    setting(con, "rank_stale", "1")
    return added


def jobs(con, q="", family="", view="all", limit=40, offset=0) -> dict:
    where, args = ["m.blockers = '[]'", "j.status != 'closed'"], []
    if q:
        where.append("(j.title LIKE ? OR j.company LIKE ? OR j.location LIKE ?)")
        args += [f"%{q}%"] * 3
    if family:
        where.append("m.family = ?")
        args.append(family)
    if view == "clean":
        where.append("m.flags = '[]'")
    elif view == "liked":
        where.append("j.id IN (SELECT job_id FROM feedback WHERE verdict='yes')")
    elif view == "new":
        where.append("j.first_seen >= datetime('now','-1 day')")
    if view != "liked":
        where.append("j.id NOT IN (SELECT job_id FROM feedback WHERE verdict='no')")
    sql = (f" FROM jobs j JOIN matches m ON m.job_id=j.id LEFT JOIN feedback f ON f.job_id=j.id"
           f" WHERE {' AND '.join(where)}")
    total = con.execute("SELECT COUNT(*)" + sql, args).fetchone()[0]
    rows = con.execute("SELECT j.id, j.title, j.company, j.location, j.remote, j.apply_url, j.apply_via, j.salary,"
                       " j.posted_at, j.status, m.score, m.family, m.reasons, m.flags, f.verdict,"
                       " (SELECT COUNT(*) FROM job_sources s WHERE s.job_id=j.id) AS seen_on"
                       + sql + " ORDER BY m.score DESC LIMIT ? OFFSET ?", args + [int(limit), int(offset)]).fetchall()
    items = [dict(r) | {"reasons": json.loads(r["reasons"]), "flags": json.loads(r["flags"]),
                        "family_name": FAMILY_NAMES.get(r["family"], "")} for r in rows]
    return {"total": total, "items": items}


def job(con, job_id) -> dict | None:
    r = con.execute("SELECT j.*, m.score, m.title_score, m.keyword_score, m.semantic_score FROM jobs j"
                    " LEFT JOIN matches m ON m.job_id=j.id WHERE j.id=?", (job_id,)).fetchone()
    if not r:
        return None
    sources = [s["source"] for s in con.execute("SELECT source FROM job_sources WHERE job_id=?", (job_id,))]
    return dict(r) | {"sources": sources}


def open_in_chrome(con, job_id) -> dict:
    """Open a job's application page in the dedicated Chrome, where Teach mode records, not in the user's personal browser."""
    from engine.apply import chrome
    r = con.execute("SELECT apply_url FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not r or not r["apply_url"]:
        raise ValueError("this job has no application link")
    if not chrome.status()["healthy"]:
        chrome.start()
    return {"opened": chrome.open_tab(r["apply_url"])}


def mark(con, job_id, verdict):
    if verdict == "clear":
        con.execute("DELETE FROM feedback WHERE job_id=?", (job_id,))
        con.execute("UPDATE jobs SET status='new' WHERE id=?", (job_id,))
    else:
        con.execute("INSERT OR REPLACE INTO feedback (job_id, verdict, at) VALUES (?,?,?)", (job_id, verdict, db.now()))
        con.execute("UPDATE jobs SET status=? WHERE id=?", ("shortlisted" if verdict == "yes" else "rejected", job_id))
    con.commit()


def save_cv(con, filename, data: bytes) -> dict:
    """Store an uploaded CV, rebuild the proof statements, and flag the ranking as out of date."""
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", Path(filename).name)[:80] or "cv.pdf"
    if Path(name).suffix.lower() not in (".pdf", ".md", ".txt"):
        raise ValueError("please upload a PDF (or a .md or .txt file)")
    prof.CV_DIR.mkdir(parents=True, exist_ok=True)
    path = prof.CV_DIR / name
    path.write_bytes(data)
    chunks = prof.import_cv(path)
    setting(con, "cv_file", name)
    setting(con, "rank_stale", "1")
    return {"file": name, "evidence": chunks}


def start_task(con, name) -> dict:
    if name not in TASKS:
        raise ValueError(f"unknown task '{name}'")
    if _task["proc"] is not None and _task["proc"].poll() is None:
        raise ValueError(f"'{_task['name']}' is still running")
    log = open(db.DATA / "task.log", "w")
    _task.update(proc=subprocess.Popen([sys.executable, "-m", "engine.cli", *TASKS[name]], cwd=db.CODE,
                                       stdout=log, stderr=subprocess.STDOUT), name=name, started=db.now())
    return task_status(con)


def task_status(con) -> dict:
    proc = _task["proc"]
    running = proc is not None and proc.poll() is None
    events = []
    if _task["started"]:
        events = [dict(r) for r in con.execute(
            "SELECT at, level, source, message FROM events WHERE at >= ? ORDER BY id DESC LIMIT 8", (_task["started"],))]
    return {"running": running, "name": _task["name"], "started": _task["started"],
            "exit": None if proc is None or running else proc.returncode, "events": events}


# ---- Teach mode ----
_teach = {"proc": None}


def teach_status(con) -> dict:
    from datetime import datetime, timezone
    from engine.apply import chrome, teach
    proc = _teach["proc"]
    alive = proc is not None and proc.poll() is None
    last = con.execute("SELECT * FROM teach_sessions ORDER BY id DESC LIMIT 1").fetchone()
    beating = False
    if last and last["beat_at"] and not last["ended_at"]:
        beating = (datetime.now(timezone.utc) - datetime.fromisoformat(last["beat_at"])).total_seconds() < 8
    answers = teach.learned(con)
    return {"recording": beating, "starting": alive and not beating,
            "session": dict(last) if last and beating else None,
            "chrome": chrome.status(), "answers": answers[:300], "sites": teach.sites(con),
            "totals": {"answers": len(answers), "recognised": sum(1 for a in answers if a["intent"]),
                       "steps": con.execute("SELECT COUNT(*) FROM teach_steps").fetchone()[0]}}


def teach_autostart(con) -> bool:
    """Called every few seconds by the dashboard server: whenever the dedicated Chrome is up, it is being recorded.
    Only clicking Stop turns this off. Never starts a second recorder: two Playwright clients on one Chrome hang."""
    from engine.apply import chrome
    if setting(con, "teach_auto") == "off" or autopilot_running():
        return False
    proc = _teach["proc"]
    if (proc is not None and proc.poll() is None) or teach_status(con)["recording"]:
        return False
    if not chrome.status()["healthy"]:
        return False
    teach_start(con)
    return True


def teach_start(con) -> dict:
    if setting(con, "teach_auto") != "on":
        setting(con, "teach_auto", "on")
    proc = _teach["proc"]
    if proc is None or proc.poll() is not None:
        log = open(db.DATA / "teach.log", "w")
        _teach["proc"] = subprocess.Popen([sys.executable, "-u", "-m", "engine.cli", "teach"], cwd=db.CODE,
                                          stdout=log, stderr=subprocess.STDOUT)
    return teach_status(con)


def teach_stop(con) -> dict:
    setting(con, "teach_auto", "off")
    proc = _teach["proc"]
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    return teach_status(con)


def teach_forget(con, fp):
    from engine.apply import teach
    teach.forget(con, fp)


# ---- Autopilot ----
_auto = {"proc": None}


def autopilot_running() -> bool:
    proc = _auto["proc"]
    if proc is not None:
        return proc.poll() is None
    try:                                       # a run started before this dashboard restarted is still a run
        pid = int((db.DATA / "autopilot.pid").read_text())
        os.kill(pid, 0)
        out = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout
        return "engine.cli run-all" in out
    except (OSError, ValueError):
        return False


def _kill_recorders():
    """Teach mode and Autopilot cannot both hold the Chrome; the recorder steps aside while Autopilot runs."""
    proc = _teach["proc"]
    if proc is not None and proc.poll() is None:
        proc.terminate()
    subprocess.run(["pkill", "-f", "engine.cli teach"], check=False)


def autopilot_start(con, target=10, mode="auto", headless=False, platforms="companies,naukri,indeed,portals,boards") -> dict:
    if not autopilot_running():
        (db.DATA / "STOP").unlink(missing_ok=True)
        _kill_recorders()
        log = open(db.DATA / "autopilot.log", "w")
        cmd = [sys.executable, "-u", "-m", "engine.cli", "run-all", "--target", str(int(target)), "--mode", mode,
               "--platforms", platforms] + (["--headless"] if headless else ["--visible"])
        _auto["proc"] = subprocess.Popen(cmd, cwd=db.CODE, stdout=log, stderr=subprocess.STDOUT)
        (db.DATA / "autopilot.pid").write_text(str(_auto["proc"].pid))
    return autopilot_status(con)


def autopilot_stop(con) -> dict:
    (db.DATA / "STOP").write_text("stop")
    proc = _auto["proc"]
    if proc is not None and proc.poll() is None:
        try:
            proc.wait(timeout=40)
        except subprocess.TimeoutExpired:
            proc.terminate()
    return autopilot_status(con)


def autopilot_status(con) -> dict:
    path = db.DATA / "autopilot.json"
    state = json.loads(path.read_text()) if path.exists() else {"running": False, "log": [], "jobs": []}
    state["running"] = autopilot_running()
    prof_ = prof.load()
    state["cap"] = prof_["limits"]["per_platform"].get("linkedin", 10)
    state["sent_today"] = con.execute("SELECT COUNT(*) FROM events WHERE source LIKE 'apply:%' AND message LIKE '%\"result\": \"sent\"%'"
                                      " AND at >= date('now')").fetchone()[0]
    if not state["running"] and (db.DATA / "autopilot.log").exists():
        tail = (db.DATA / "autopilot.log").read_text().strip().splitlines()[-3:]
        state["tail"] = tail
    return state


# ---- Filters (dashboard flowchart) ----
EDITABLE = {  # key in profile.yaml (single-line list) -> how it is shown
    "keywords": "Search words on LinkedIn",
    "title_must_have": "Title must contain one of",
    "title_never": "Title must not contain",
    "exclude_title_words": "Never these job types",
    "exclude_companies": "Never these companies",
    "office_cities": "Office cities (hybrid, on-site, unstated)",
}


def filters_get(con) -> dict:
    p = prof.load()
    s, li, loc, pay = p["search"], p["search"].get("linkedin", {}), p["search"]["location"], p.get("expected_pay", {})
    lists = {"keywords": li.get("keywords", []), "title_must_have": s.get("title_must_have", []),
             "title_never": s.get("title_never", []), "exclude_title_words": s.get("exclude_title_words", []),
             "exclude_companies": s.get("exclude_companies", []), "office_cities": loc.get("office_cities", [])}
    return {"lists": lists, "labels": EDITABLE, "roles": con.execute("SELECT COUNT(*) FROM title_map WHERE enabled=1").fetchone()[0],
            "searches": li.get("searches", []), "date_posted": li.get("date_posted"),
            "cap": p["limits"]["per_platform"].get("linkedin"), "pay": pay.get("india", {}),
            "abroad": pay.get("abroad_remote_from_india", {}), "notice": p["answers"].get("notice_period_days"),
            "current": p["answers"].get("current_comp_text")}


def filters_set(con, key, items) -> dict:
    """Rewrite one single-line list in profile.yaml, leaving every comment and other line as it is."""
    if key not in EDITABLE:
        raise ValueError("that filter cannot be edited here")
    items = [re.sub(r"[\[\],#:]", "", str(i)).strip() for i in items]
    items = list(dict.fromkeys(i for i in items if i))
    path = prof.PROFILE
    text = path.read_text()
    pattern = re.compile(rf"^(\s*{re.escape(key)}:\s*)\[[^\]\n]*\]", re.M)
    if len(pattern.findall(text)) != 1:
        raise ValueError(f"could not find exactly one '{key}' list in the profile")
    text = pattern.sub(lambda m: m.group(1) + "[" + ", ".join(items) + "]", text)
    path.write_text(text)
    setting(con, "rank_stale", "1")
    return filters_get(con)


def companies_get(con, which="companies") -> dict:
    """The P1 top-companies list (or the job portals) with today's scan result for each, and the cities a job may be in."""
    import json as _j
    from engine.apply import companies as co
    portals = which == "portals"
    scan = co._jload(co.PORTAL_SCAN if portals else co.SCAN)
    seen = co._jload(co.PORTAL_SEEN if portals else co.SEEN)
    accounts = co._jload(db.DATA / "portal_accounts.json")
    sent = {}
    for r in con.execute("SELECT message FROM events WHERE source='apply:top' AND at >= date('now','-1 day')"):
        try:
            m = _j.loads(r[0])
        except ValueError:
            continue
        c = sent.setdefault(m.get("company"), {"sent": 0, "captcha": 0, "stuck": 0})
        for k in ("sent", "stuck"):
            c[k] += m.get("result") == k
        c["captcha"] += "CAPTCHA" in (m.get("why") or "")
    items = [{"name": c["name"], "tier": c.get("tier", 2), "search": c["search"], "scan": scan.get(c["name"]),
              "results": sent.get(c["name"]), "kind": c.get("kind"), "login": c.get("login"), "signup": c.get("signup"),
              "account": accounts.get(c["name"])} for c in (co.portals() if portals else co.companies())]
    s = prof.load()["search"]
    return {"companies": items, "cities": s["location"].get("office_cities", []), "which": which,
            "queries": s.get("portal_queries" if portals else "company_queries", []) or s.get("company_queries", []),
            "judged": len(seen), "max_years": s.get("max_years_required")}


def companies_edit(con, action, name, search="", tier=2, which="companies") -> dict:
    """Add a company (name + careers search URL with {q}) or remove one. Rewrites only that line of top_companies.yaml."""
    from engine.apply import companies as co
    name = re.sub(r"[{}\[\],:#\"]", "", str(name)).strip()
    if not name:
        raise ValueError("a company needs a name")
    path = co.PORTALS if which == "portals" else co.LIST
    lines = path.read_text().splitlines()
    mine = [i for i, l in enumerate(lines) if re.match(rf"\s*- \{{name: {re.escape(name)},", l)]
    if action == "remove":
        lines = [l for i, l in enumerate(lines) if i not in mine]
    elif action == "add":
        if mine:
            raise ValueError(f"{name} is already on the list")
        if not re.match(r"https?://", search or ""):
            raise ValueError("give the careers search link (https://...), with {q} where the search word goes")
        lines.append(f'  - {{name: {name}, tier: {int(tier)}, ' + ('kind: other, login: none, ' if which == "portals" else '') + f'search: "{search.strip()}"}}')
    else:
        raise ValueError("unknown action")
    path.write_text("\n".join(lines) + "\n")
    return companies_get(con, which)


def replies(con) -> list[dict]:
    from engine.track import gmail
    return gmail.recent(con)


def needinfo(con) -> list[dict]:
    """Questions Kairos could not answer from the profile, waiting for user clarification.
    Newest first, one per question."""
    from engine.apply import coach
    out, seen = [], set()
    for e in reversed(coach.open_items()):
        if e["fp"] in seen:
            continue
        seen.add(e["fp"])
        out.append({"q": e["q"], "options": e.get("options"), "guess": e.get("local"), "company": e.get("company"),
                    "title": e.get("title"), "at": e.get("at")})
    return out[:80]


def needinfo_answer(con, q, a=None, dismiss=False) -> dict:
    """Save the person's answer: used on every later form with this question; the escalation closes."""
    from engine.apply import coach
    if dismiss:
        fp = coach.fingerprint(q)
        items = coach._read(coach.ESC())
        for e in items:
            if e["fp"] == fp and e["status"] == "open":
                e["status"] = "dismissed"
        coach.ESC().write_text("".join(json.dumps(e) + "\n" for e in items))
        return {"ok": True}
    if not (a or "").strip():
        return {"error": "empty answer"}
    coach.teach(con, q, a.strip(), why="answered on the dashboard")
    return {"ok": True}
