"""P1: top companies scanned on their own careers sites daily before job boards.

For each company in profile/top_companies.yaml (tier 1 first), each query in search.company_queries is run on the
company's careers search. Job links whose title could fit are opened; the description decides (title_fits with the
JD route), the location must be an office city or remote, then the shared form filler applies. A careers page that
only gives an email gets the HR email. Every company is scanned once a day; a job judged once is not opened again.
"""
import json
import re
import time
from pathlib import Path
from urllib.parse import quote, urlparse

import yaml

from engine.apply import chrome, generic_form
from engine.apply.autopilot import handled_before, title_fits, title_maybe
from engine.core import db
from engine.profile import profile as prof

LIST = db.PROFILE_DIR / "top_companies.yaml"
SCAN = db.DATA / "companies_scan.json"
SEEN = db.DATA / "top_seen.json"
PORTALS = db.PROFILE_DIR / "portals.yaml"
PORTAL_SCAN = db.DATA / "portals_scan.json"
PORTAL_SEEN = db.DATA / "portals_seen.json"
ATS = r"greenhouse|lever\.co|ashby|myworkdayjobs|eightfold|smartrecruiters|darwinbox|taleo|icims|phenom|workable|recruitee|bamboohr|breezy|jazzhr|teamtailor|personio|zohorecruit|keka|freshteam"
PER_COMPANY = 12                 # job pages opened per company per day, at most
LINKS = r"""() => { const vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const out = [];
  for (const a of document.querySelectorAll('a[href]')) {
    if (!vis(a) || !/^https?:/.test(a.href)) continue;
    const t = (a.innerText || a.getAttribute('aria-label') || '').trim().split('\n')[0].replace(/\s+/g, ' ');
    if (t.length < 4 || t.length > 140) continue;
    let row = a; for (let i = 0; i < 5 && row.parentElement; i++) { row = row.parentElement; if ((row.innerText || '').length > t.length + 25) break; }
    out.push({t, href: a.href.split('#')[0], row: (row.innerText || '').replace(/\s+/g, ' ').slice(0, 300)});
  }
  return out; }"""
REMOTE = re.compile(r"\b(remote|work from home|wfh|anywhere)\b", re.I)
NAV = re.compile(r"\b\d+ of \d+\b|^skip to|^learn more$|^(home|about|careers?|jobs?|search|sign in|log ?in|apply|life at|benefits|students?|teams?|locations?|"
                 r"privacy|cookies?|terms|contact|blog|news|faq|help|view all|see all|load more|next|previous)\b", re.I)


def _jload(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def companies(path=None, key="companies") -> list[dict]:
    path = path or LIST
    if not path.exists():
        return []
    items = (yaml.safe_load(path.read_text()) or {}).get(key) or []
    return sorted([c for c in items if c.get("search")], key=lambda c: c.get("tier", 2))


def portals() -> list[dict]:
    """Job portals beyond the primary boards (profile/portals.yaml)."""
    return companies(PORTALS, "portals")


def search_url(template, q) -> str:
    """{q} = URL-encoded words, {slug} = words joined with hyphens."""
    return template.replace("{q}", quote(q)).replace("{slug}", re.sub(r"[^a-z0-9]+", "-", q.lower()).strip("-"))


def location_ok(profile, text) -> str | None:
    """None when the posting is remote or names one of the office cities, else why not."""
    loc = profile["search"]["location"]
    if loc.get("remote_ok") and REMOTE.search(text or "") and not re.search(r"\b(no|not) remote|non-remote|remote(-| )friendly|hybrid|in[- ]office", text or "", re.I):
        return None
    cities = loc.get("office_cities") or []
    if any(re.search(rf"\b{re.escape(c)}\b", text or "", re.I) for c in cities):
        return None
    return f"not in {', '.join(cities[:3])} and not remote"


def candidates(page, company, query) -> list[dict]:
    """Job links on the company's search results that could be one of the roles."""
    host = urlparse(page.url).netloc
    big = company.get("tier") is not None and not company.get("kind")      # P1 list: broader role match allowed
    for _ in range(3):                                   # lazy lists load on scroll
        page.mouse.wheel(0, 4000)
        time.sleep(1.2)
    out, seen = [], set()
    for l in page.evaluate(LINKS):
        l["t"] = re.sub(r"^(learn more about|view job:?|apply for|apply now:?)\s+", "", l["t"], flags=re.I).strip()
        if NAV.search(l["t"]) or l["href"] in seen:
            continue
        if not title_maybe(l["t"], big):
            continue
        net = urlparse(l["href"]).netloc.lower()
        same = net.split(".")[-2:] == host.split(".")[-2:]
        ats = re.search(ATS, net)
        if not (same or ats) or re.search(r"facebook|twitter|linkedin\.com/share|x\.com|whatsapp|mailto", l["href"], re.I):
            continue                                     # share buttons carry the job URL in their query (Adobe, 7 Dec)
        if not (ats or re.search(r"job|career|position|opening|requisition|posting|vacanc|/role|/apply|/viewjob|/rc/clk|/pagead/clk", urlparse(l["href"]).path, re.I)):
            continue                                     # a product or nav page, not a posting
        seen.add(l["href"])
        out.append(l)
    return sorted(out, key=lambda l: not title_fits(l["t"], big=big))     # sure fits first, then the ones the JD must decide


def run_portals(target=30, log=print, minutes=180) -> int:
    """Secondary lane: every portal in profile/portals.yaml, searched daily."""
    q = prof.load()["search"]
    return run(target, log, minutes, items=portals(), scan_path=PORTAL_SCAN, seen_path=PORTAL_SEEN,
               queries=q.get("portal_queries") or q.get("company_queries"), label="Job portals")


def run(target=30, log=print, minutes=150, items=None, scan_path=SCAN, seen_path=SEEN, queries=None, label="Top companies") -> int:
    """Scan today's companies (or portals) and apply. Returns how many were sent."""
    from playwright.sync_api import sync_playwright
    profile = prof.load()
    queries = queries or profile["search"].get("company_queries") or profile["search"].get("seed_titles", [])[:3] or ["software"]
    items = companies() if items is None else items
    cv = Path(db.ROOT / profile["cv"]["source"]).read_text()
    cv_pdf = Path(db.ROOT / profile["cv"]["pdf"])
    con = db.connect()
    scan, seen = _jload(scan_path), _jload(seen_path)
    today = time.strftime("%Y-%m-%d")
    todo = [c for c in items if scan.get(c["name"], {}).get("day") != today and not chrome.pulls_focus(c["name"])]
    log(f"{label}: {len(todo)} to scan today ({len(items) - len(todo)} already done today)")
    sent = 0
    with sync_playwright() as p:
        browser = chrome.connect(p)
        ctx = browser.contexts[0]
        chrome.tidy(ctx)
        page = chrome.new_page(ctx)
        try:
            until = time.time() + minutes * 60          # the rest carry over: LinkedIn, Naukri and boards still get the night
            for c in todo:
                if sent >= target or (db.DATA / "STOP").exists() or time.time() > until:
                    break
                links, fits, opened = 0, 0, 0
                for q in (queries if re.search(r"\{(q|slug)\}", c["search"]) else queries[:1]):   # a fixed list page is read once
                    try:
                        page.goto(search_url(c["search"], q), timeout=45000)
                        time.sleep(5)
                        found = candidates(page, c, q)
                    except Exception as exc:
                        log(f"  {c['name']}: search failed ({type(exc).__name__})")
                        continue
                    links += len(found)
                    for l in found:
                        if sent >= target or opened >= PER_COMPANY:
                            break
                        if l["href"] in seen or chrome.form_done(l["href"]) or handled_before(con, c["name"], l["t"]):
                            continue
                        opened += 1
                        verdict = apply_one(ctx, con, profile, cv, cv_pdf, c, l, log)
                        seen[l["href"]] = {"at": today, "title": l["t"], "verdict": verdict}
                        seen_path.write_text(json.dumps(seen))
                        fits += verdict in ("sent", "stuck", "captcha")
                        sent += verdict == "sent"
                scan[c["name"]] = {"day": today, "links": links, "fits": fits}
                scan_path.write_text(json.dumps(scan, indent=1))
                log(f"  {c['name']}: {links} possible roles, {fits} fit")
        finally:
            page.close()
    broken = [n for n, v in scan.items() if v.get("day") == today and not v.get("links")]
    if broken:
        log(f"{label} with no results today (search link may need fixing): {', '.join(broken[:30])}")
    return sent


def apply_one(ctx, con, profile, cv, cv_pdf, company, link, log, check_location=True) -> str:
    """Open one job page, judge it on its description and location, apply. -> sent | stuck | captcha | skipped."""
    (db.DATA / "current.json").write_text(json.dumps({"company": company["name"], "title": link["t"], "at": time.time()}))
    site = chrome.new_page(ctx)
    used, why = [], ""
    try:
        site.goto(link["href"], timeout=45000)
        time.sleep(4)
        text = generic_form.page_text(site)
        job = {"title": link["t"], "company": company["name"], "location": "", "description": text[:6000], "job_id": link["href"],
               "no_email": company.get("tier") is not None and not company.get("kind")}   # big companies apply through their ATS, never by email (7 Dec); portal jobs may give one
        if not title_fits(link["t"], text, big=company.get("tier") is not None and not company.get("kind")):
            result, why = "skipped", "description shows none of the work"
        elif check_location and location_ok(profile, f"{link['row']} {text[:1200]}"):   # the header, not the benefits text
            result, why = "skipped", location_ok(profile, f"{link['row']} {text[:1200]}")       # (Figma SF/NY sent as "remote", 7 Dec)
        else:
            try:
                result, why = generic_form.apply(site, con, profile, cv, cv_pdf, job, used, submit=True)
            except Exception as exc:
                result, why = "stuck", f"{type(exc).__name__}: {str(exc)[:80]}"
        host = urlparse(site.url).netloc
        log(f"{result:6} {company['name'][:24]} | {link['t'][:50]} ({host}){': ' + why if why else ''}")
        if result != "skipped" or "description" not in why:
            con.execute("INSERT INTO events (at, level, source, message) VALUES (?,?,?,?)", (db.now(), "info", "apply:top",
                        json.dumps({"result": result, "why": why, "by": "autopilot", "via": f"{'Portal ' + company['name'] if company.get('kind') else 'Top company'} -> {host}",
                                    "job_id": link["href"], "company": company["name"], "title": link["t"], "url": site.url,
                                    "answers": used})))
            con.commit()
        if "CAPTCHA" in (why or ""):
            chrome.keep_captcha_tab(site, {**job, "via": "Job portal" if company.get("kind") else "Top company"})
            return "captcha"
        return result
    except Exception as exc:
        log(f"error  {company['name'][:24]} | {link['t'][:50]}: {type(exc).__name__}")
        return "error"
    finally:
        if not site.is_closed() and "CAPTCHA" not in (why or ""):
            site.close()


def run_boards(target=30, min_score=40, log=print) -> int:
    """Discovery lane: jobs found on company ATS boards (Greenhouse, Lever, Ashby)
    and the remote boards (Himalayas, RemoteOK, We Work Remotely ...), refreshed daily, ranked against the profile, and
    applied to on their own pages, best first."""
    from engine import discover, service
    from engine.match import rank
    from playwright.sync_api import sync_playwright
    profile = prof.load()
    con = db.connect()
    last = service.setting(con, "boards_swept") or ""
    if last[:10] != time.strftime("%Y-%m-%d"):
        log("Boards: refreshing every source (about 20 minutes)")
        try:
            discover.run(con, profile, [n for n in discover.sources() if n not in ("linkedin", "naukri")])
            run = db.Run(con, "match")
            run.stats = rank.match_all(con, profile, run.log)
            run.finish()
            service.setting(con, "boards_swept", db.now())
        except Exception as exc:
            log(f"Boards: refresh failed ({type(exc).__name__}: {str(exc)[:80]}), using what is ranked")
    rows = con.execute(
        "SELECT j.id, j.title, j.company, j.location, j.description, j.apply_url, m.score, m.flags FROM matches m "
        "JOIN jobs j ON j.id=m.job_id WHERE (m.blockers='[]' OR m.blockers IS NULL) AND j.status='new' AND m.score>=? "
        "AND j.apply_url IS NOT NULL AND j.apply_url NOT LIKE '%linkedin.com%' AND j.apply_url NOT LIKE '%naukri.com%' "
        "ORDER BY m.score DESC LIMIT 120", (min_score,)).fetchall()
    log(f"Boards: {len(rows)} ranked jobs at {min_score}+")
    cv = Path(db.ROOT / profile["cv"]["source"]).read_text()
    cv_pdf = Path(db.ROOT / profile["cv"]["pdf"])
    sent = 0
    with sync_playwright() as p:
        ctx = chrome.connect(p).contexts[0]
        chrome.tidy(ctx)
        for row in rows:
            if sent >= target or (db.DATA / "STOP").exists():
                break
            if "remote, but limited" in (row["flags"] or "") or chrome.form_done(row["apply_url"]) \
                    or handled_before(con, row["company"], row["title"]) or chrome.pulls_focus(row["company"]):
                continue
            if not title_fits(row["title"], row["description"]):
                continue
            v = apply_one(ctx, con, profile, cv, cv_pdf, {"name": row["company"]},
                          {"t": row["title"], "href": row["apply_url"], "row": row["location"] or "remote"}, log, check_location=False)
            if v in ("sent", "captcha", "stuck"):
                con.execute("UPDATE jobs SET status=? WHERE id=?", ("applied" if v == "sent" else "hold", row["id"]))
                con.commit()
            sent += v == "sent"
    return sent
