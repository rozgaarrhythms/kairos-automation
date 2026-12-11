"""Autopilot: search LinkedIn (past week, Easy Apply), filter, apply, log. One process, one browser client.

Run by the dashboard (`jobs autopilot --target N`) or by hand. Live state goes to data/autopilot.json every step,
which the dashboard polls. Teach mode is paused while this runs (two Playwright clients on one Chrome hang).
Stops at the target, at the daily LinkedIn cap in the profile, on the STOP file, or on a login wall.
"""
import json
import random
import re
import time
from pathlib import Path
from urllib.parse import quote

from engine.apply import answer, chrome
from engine.apply.intents import intent_of
from engine.core import db
from engine.match.rank import UNPAID, where
from engine.profile import profile as prof

STATE = db.DATA / "autopilot.json"
STOP = db.DATA / "STOP"
HOLD = db.DATA / "linkedin_hold"   # written when LinkedIn shows a login wall or a checkpoint; LinkedIn rests 12 h
WALL = ("login", "authwall", "checkpoint", "challenge")
WT = {"remote": "2", "hybrid": "3", "on-site": "1"}
def _words(items, whole=True):
    """whole=False matches word beginnings, so 'design' also finds 'Designer'."""
    if not items:
        return re.compile(r"$^")
    return re.compile(r"\b(" + "|".join(re.escape(w) for w in items) + (r")\b" if whole else ")"), re.I)


def title_rules():
    """Editable on the dashboard's Filters tab (profile search.title_must_have / title_never)."""
    search = prof.load()["search"]
    never = search.get("title_never", []) + search.get("exclude_title_words", [])
    return _words(search.get("title_must_have", []), whole=False), _words(never)


YEARS = re.compile(r"(\d{1,2})\s*(?:\+|\s*(?:-|to)\s*\d{1,2})?\s*(?:years?|yrs?)\b", re.I)


def years_asked(description) -> int:
    """The smallest years-of-experience the description asks for ("8+ years of experience" -> 8), 0 when it names none."""
    text = re.sub(r"<[^>]+>", " ", description or "")
    found = [int(m.group(1)) for m in YEARS.finditer(text) if re.search(r"experience|exp\b", text[max(0, m.start() - 70):m.end() + 70], re.I)]
    return min(found) if found else 0


def too_senior(description) -> bool:
    cap = prof.load()["search"].get("max_years_required")
    return bool(cap and description and years_asked(description) > cap)


PAY_RANGE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:-|to|–)\s*(\d+(?:\.\d+)?)\s*(lacs?|lakhs?|lpa|l\b)", re.I)
PAY_MONTH = re.compile(r"(?:₹|rs\.?|inr)\s*(\d{1,3}(?:,\d{2,3})+|\d{4,6})\s*(?:-|to|–)?\s*(?:(?:₹|rs\.?|inr)?\s*(\d{1,3}(?:,\d{2,3})+|\d{4,6}))?\s*(?:/|per|a|p\.?)\s*(?:month|mo\b|m\b)", re.I)
RANGE_YEARS = re.compile(r"(\d{1,2})\s*(?:-|to|–)\s*(\d{1,2})\s*(?:\+\s*)?(?:years?|yrs?)", re.I)


def pay_too_low(text) -> bool:
    """The posting names its pay and even the top of it is under search.min_pay_lpa.
    Postings that name no pay pass."""
    floor = prof.load()["search"].get("min_pay_lpa")
    if not floor or not text:
        return False
    text = re.sub(r"<[^>]+>", " ", text)
    tops = [float(m.group(2)) for m in PAY_RANGE.finditer(text) if 0 < float(m.group(2)) < 200]
    tops += [int((m.group(2) or m.group(1)).replace(",", "")) * 12 / 100000 for m in PAY_MONTH.finditer(text)]
    return bool(tops) and max(tops) < floor


def too_junior(description) -> bool:
    """The JD's experience range tops out at search.max_years_floor or less ("0-2 years", "1-3 years"):
    below the candidate's target level."""
    top = prof.load()["search"].get("max_years_floor")
    if not top or not description:
        return False
    text = re.sub(r"<[^>]+>", " ", description)
    if re.search(r"\bfreshers?\b(?! (?:need not|cannot|not eligible))", text[:3000], re.I) and not RANGE_YEARS.search(text):
        return True
    tops = [int(m.group(2)) for m in RANGE_YEARS.finditer(text)
            if re.search(r"experience|exp\b", text[max(0, m.start() - 70):m.end() + 70], re.I) and int(m.group(1)) < int(m.group(2))]
    return bool(tops) and max(tops) <= top


def off_track(title, big=False) -> bool:
    """Titles matching search.off_track_words pull away from target work; allowed only at big companies on P1."""
    return not big and bool(_words(prof.load()["search"].get("off_track_words", []), whole=False).search(title or ""))


def title_fits(title, description=None, big=False) -> bool:
    """Matches search.title_must_have words, or (search.ai_route) an AI title whose JD shows relevant work.
    Never matches a job above search.max_years_required, below max_years_floor, under pay floor, or off-track."""
    if off_track(title, big) or too_senior(description) or too_junior(description) or pay_too_low(description):
        return False
    must, never = title_rules()
    route, gate = _route()
    ai = _words(route.get("title_ai", [])).search(title)
    if not ai and _words(prof.load()["search"].get("needs_ai_jd", []), whole=False).search(title) and not ai_work(description, route):
        return False          # e.g. Solution Consultant without matching domain keywords in the JD
    if must.search(title) and not never.search(title):
        return True
    if ai and not _hard()(title) and gate(title):
        return True
    if ai and not _hard()(title) and _words(route.get("ai_roles", []), whole=False).search(title):
        # "AI Specialist", "GenAI Content Lead": once the JD is read it must show creative AI work, so a plain
        # Confirm required domain signals in JD when needed
        return description is None or jd_hits(description) >= route.get("min_jd_hits", 3)
    if not gate(title):
        return False
    if route.get("jd_ai_words") and not ai and not ai_work(description, route):
        return False          # broad title needs domain work signals in the JD
    return bool(description) and jd_hits(description) >= route.get("min_jd_hits", 3)


def ai_work(description, route) -> bool:
    """The JD names AI work at least min_jd_ai_hits times (search.ai_route.jd_ai_words). True when no such list is set."""
    words = route.get("jd_ai_words")
    if not words:
        return True
    text = re.sub(r"<[^>]+>", " ", description or "")
    return bool(description) and sum(1 for w in words if re.search(rf"\b{re.escape(w)}", text, re.I)) >= route.get("min_jd_ai_hits", 2)


def _hard():
    search = prof.load()["search"]
    route = search.get("ai_route") or {}
    unlock = {w.lower() for w in route.get("unlocks", [])}
    full = _words(search.get("title_never", []) + search.get("exclude_title_words", []))
    hard = _words([w for w in search.get("title_never", []) + search.get("exclude_title_words", []) if w.lower() not in unlock])
    ai = _words(route.get("title_ai", []))
    return lambda t: bool((hard if ai.search(t) else full).search(t))


def _route():
    """(ai_route settings, title gate): a creative/domain word in the title and no hard 'never' word.
    Allows unlocked terms only when the title itself matches."""
    search = prof.load()["search"]
    route = search.get("ai_route") or {}
    creative = _words(route.get("title_creative", []), whole=False)
    hard = _hard()
    return route, (lambda t: bool(route) and bool(creative.search(t)) and not hard(t))


def jd_hits(description) -> int:
    """How many different work signals from search.ai_route.jd_words the job description names."""
    words = (_route()[0].get("jd_words") or [])
    text = re.sub(r"<[^>]+>", " ", description or "")
    return sum(1 for w in words if re.search(rf"\b{re.escape(w)}", text, re.I))


def title_maybe(title, big=False) -> bool:
    """Card stage: worth opening, because its description may qualify it (title_fits decides once the JD is read)."""
    route, gate = _route()
    ai = _words(route.get("title_ai", [])).search(title)
    roles = ai and not _hard()(title) and _words(route.get("ai_roles", []), whole=False).search(title) \
        and prof.load()["search"].get("off_track_words")
    return title_fits(title, big=big) or (not off_track(title, big) and (gate(title) or bool(roles)) and bool(route.get("jd_words")))


SHADOW = r"""(pat) => { const out=[]; const walk=(r,d)=>{ for (const el of r.querySelectorAll('button,a,[role=button]')) {
  const t=(el.innerText||el.getAttribute('aria-label')||'').trim().replace(/\s+/g,' ');
  if (new RegExp(pat,'i').test(t)) { const b=el.getBoundingClientRect(); if (b.width>0 && b.y>0 && b.y<innerHeight)
    out.push({t:t.slice(0,60), x:b.x+b.width/2, y:b.y+b.height/2}); } }
  for (const el of r.querySelectorAll('*')) if (el.shadowRoot && d<6) walk(el.shadowRoot,d+1); };
  walk(document,0); return out; }"""
CARD_TITLES = r"""() => [...document.querySelectorAll('button[aria-label]')].filter(b => /^Dismiss .+ job$/.test(b.getAttribute('aria-label')))
  .map(b => { let c=b; for (let i=0;i<8&&c;i++) { c=c.parentElement; if (c && c.getBoundingClientRect().height>80) break; }
    const lines=(c?c.innerText:'').split('\n').map(x=>x.trim()).filter(Boolean); const title=b.getAttribute('aria-label').slice(8,-4);
    let i=lines.lastIndexOf(title); if (i<0) i=lines.findIndex(l=>l.startsWith(title));
    const company=i>=0?(lines[i+1]||''):'', c2=i>=0?(lines[i+2]||''):'';
    const city=/connection|alumni|ago|Posted|Viewed|Applied|Saved|Easy Apply|review|applicant|\/yr|INR|\$/i.test(c2)?'':c2;
    return {title, company, applied:lines.includes('Applied'),
            place:lines.slice(i+1).find(l=>/\((Remote|Hybrid|On-site)\)/.test(l))||'', city}; })"""
CARD_AT = r"""(title) => { const b=[...document.querySelectorAll('button[aria-label]')].find(b=>b.getAttribute('aria-label')===`Dismiss ${title} job`);
  if (!b) return null; let c=b; for (let i=0;i<8&&c;i++) { c=c.parentElement; if (c && c.getBoundingClientRect().height>80) break; }
  c.scrollIntoView({block:'center'}); const r=c.getBoundingClientRect(); return {x:r.x+Math.min(120,r.width/3), y:r.y+22}; }"""
CARDS_OLD = r"""() => { const ids=new Set(); const walk=(r,d)=>{ for (const a of r.querySelectorAll('a[href*="/jobs/view/"]')) {
  const m=a.href.match(/jobs\/view\/(\d+)/); if (m) ids.add(m[1]); }
  for (const el of r.querySelectorAll('*')) if (el.shadowRoot && d<6) walk(el.shadowRoot,d+1); };
  walk(document,0); const u=new URL(location.href).searchParams.get('currentJobId'); if (u) ids.add(u);
  const body=document.body.innerText; const cut=body.indexOf('We found more results'); return {ids:[...ids], padded:cut>0}; }"""
FIELDS = r"""() => { const d=[...document.querySelectorAll('dialog')].find(x=>x.open); if (!d) return null;
  const lab = e => { const rn=e.getRootNode(); let t='';
    if (e.id) { const l=rn.querySelector(`label[for="${CSS.escape(e.id)}"]`); if (l) t=l.innerText; }
    if (!t) { const fs=e.closest('fieldset'); if (fs) { const lg=fs.querySelector('legend'); if (lg) t=lg.innerText; } }
    if (!t) { let p=e; for (let i=0;i<5&&p;i++) { p=p.parentElement; const l=p&&p.querySelector('label'); if (l&&l.innerText.trim()) { t=l.innerText; break; } } }
    return (t||e.getAttribute('aria-label')||e.placeholder||'').replace(/\s+/g,' ').replace(/\*/g,'').trim(); };
  const out=[]; const seen=new Set();
  for (const e of d.querySelectorAll('input,select,textarea')) {
    if (e.type==='hidden' || e.type==='file') continue;
    if (e.type==='radio' || e.type==='checkbox') {
      const grp = e.name ? [...d.querySelectorAll(`input[name="${CSS.escape(e.name)}"]`)] : [e];
      const key = e.name || e.id; if (seen.has(key)) continue; seen.add(key);
      const fs = e.closest('fieldset'); const lg = fs && fs.querySelector('legend');
      const shared = grp.length>1 && grp.every(r=>r.getAttribute('aria-label') && r.getAttribute('aria-label')===grp[0].getAttribute('aria-label')) ? grp[0].getAttribute('aria-label') : '';
      const opts = grp.map(r=>{const l=(r.id&&r.getRootNode().querySelector(`label[for="${CSS.escape(r.id)}"]`))||r.closest('label');
        let t=((l&&l.textContent)||'').replace(/\s+/g,' ').trim();
        if (!t) { let p=r; for (let i=0;i<4&&p.parentElement;i++) { p=p.parentElement; if (grp.filter(x=>p.contains(x)).length>1) break;
          const s=(p.innerText||'').replace(/\s+/g,' ').trim(); if (s) { t=s; break; } } }
        if (!t) t=((shared ? '' : r.getAttribute('aria-label')) || r.value || '').replace(/\s+/g,' ').trim();
        return {id:r.id, text:t, checked:r.checked};});
      if (opts.some(o=>/\.(pdf|docx?)\b/i.test(o.text))) continue;
      const g = ((lg ? lg.textContent : '') || (fs && fs.getAttribute('aria-label')) || shared || (grp.length>1 ? lab(fs||e.parentElement.parentElement) : lab(e)) || '').replace(/\*/g,'').replace(/\s+/g,' ').replace(/(.{20,}?)\s*\1/, '$1').trim();
      out.push({kind:e.type, label:g, id:e.id, options:opts.map(o=>o.text), ids:opts.map(o=>o.id), value:opts.filter(o=>o.checked).map(o=>o.text).join(' | ')}); continue; }
    out.push({kind:e.tagName==='SELECT'?'select':e.tagName==='TEXTAREA'?'textarea':(e.getAttribute('aria-autocomplete')?'typeahead':'text'),
      label:lab(e), id:e.id, value:e.tagName==='SELECT'?(e.selectedIndex>0?e.options[e.selectedIndex].text:''):e.value,
      options:e.tagName==='SELECT'?[...e.options].map(o=>o.text.trim()):null});
  }
  const btns=[...d.querySelectorAll('button')].map(b=>(b.innerText||b.getAttribute('aria-label')||'').trim()).filter(Boolean);
  const head=(d.innerText.match(/\d+\/\d+ pages|\d+%/)||[''])[0];
  const errors=[...d.querySelectorAll('[role=alert],[class*=error]')].map(e=>e.innerText.trim()).filter(Boolean);
  return {fields:out, buttons:btns, page:head, errors, text:d.innerText.slice(0,300)}; }"""


class Run:
    def __init__(self, target, mode, headless):
        self.s = {"running": True, "mode": mode, "headless": headless, "target": target, "applied": 0, "skipped": 0,
                  "stuck": 0, "ai_answers": 0, "seen": 0, "started": db.now(), "current": None, "log": [], "jobs": []}
        self.save()

    def save(self):
        STATE.write_text(json.dumps(self.s))

    def log(self, msg, kind="info"):
        self.s["log"] = (self.s["log"] + [{"at": time.strftime("%H:%M:%S"), "kind": kind, "msg": msg}])[-60:]
        print(msg, flush=True)
        self.save()

    def job(self, job, result, why="", answers=None):
        self.s["jobs"] = ([{"title": job.get("title"), "company": job.get("company"), "location": job.get("location"),
                            "result": result, "why": why, "answers": answers or []}] + self.s["jobs"])[:40]
        self.save()


def pause(a=1.2, b=2.6):
    time.sleep(random.uniform(a, b))


PACE = {"per_day": 40, "per_hour": 8, "gap_s": [60, 240], "break_every": [4, 8], "break_min": [8, 20], "quiet_hours": [1, 7]}


def pacing(profile) -> dict:
    """Keep LinkedIn pace low and human-paced.
    limits.linkedin_pacing in the profile overrides these defaults."""
    return {**PACE, **((profile.get("limits") or {}).get("linkedin_pacing") or {})}


def rest(seconds):
    """Sleep like a person stepping away, but wake for a Stop."""
    end = time.time() + seconds
    while time.time() < end and not STOP.exists():
        time.sleep(min(5, max(0, end - time.time())))


def applied_last_hour(con) -> int:
    return con.execute("SELECT COUNT(*) FROM events WHERE source='apply:linkedin' AND message LIKE '%\"result\": \"sent\"%'"
                       " AND at >= strftime('%Y-%m-%dT%H:%M:%S', 'now', '-1 hour')").fetchone()[0]


def applied_today(con) -> int:
    return con.execute("SELECT COUNT(*) FROM events WHERE source='apply:linkedin' AND message LIKE '%\"result\": \"sent\"%'"
                       " AND at >= date('now')").fetchone()[0]


def already_done(con, job_id) -> bool:
    return con.execute("SELECT 1 FROM events WHERE source LIKE 'apply:%' AND message LIKE ? AND message NOT LIKE '%\"result\": \"prepared\"%'",
                       (f'%/jobs/view/{job_id}/%',)).fetchone() is not None


def read_job(page, job_id) -> dict:
    page.goto(f"https://www.linkedin.com/jobs/view/{job_id}/", timeout=60000)
    pause(3.5, 5)
    info = page.evaluate("""() => { const b=document.body.innerText; let t=document.title.split(' | ');
      if (t.length>3 && /LinkedIn/.test(t[t.length-1])) t=[t.slice(0,-2).join(' | '), t[t.length-2]];   // a '|' inside the job title
      const top=b.slice(0,3000); const i=b.indexOf('About the job');
      const mode=(top.match(/\\b(Remote|Hybrid|On-site)\\b/)||[''])[0];
      const loc=(top.match(/\\n([^\\n]{2,60}?) · [^\\n]*(ago|Reposted)/)||['',''])[1];
      return {title:t[0], company:t[1]||'', location:loc, mode, size:(b.match(/[\\d,]+(-[\\d,]+)?\\+? employees/)||[''])[0],
        description:i>0?b.slice(i,i+4000):'', closed:/No longer accepting applications/i.test(b),
        applied:/Applied \\d+ (second|minute|hour|day|week)s? ago|Application submitted/i.test(b)}; }""")
    info["url"] = f"https://www.linkedin.com/jobs/view/{job_id}/"
    info["location"] = f"{info['location']} ({info['mode']})" if info["mode"] else info["location"]
    return info


def suitable(profile, job) -> str | None:
    """None when it fits, else the reason it does not."""
    if job["closed"]:
        return "no longer accepting applications"
    if job["applied"]:
        return "already applied"
    for name in profile["search"].get("exclude_companies", []):
        if re.search(rf"\b{re.escape(name)}\b", job["company"], re.I):
            return f"do-not-apply company ({name})"
    if not title_fits(job["title"], job.get("description")):
        return "title is not one of his roles, and the description shows no GenAI work"
    if UNPAID.search(job["description"]):
        return "unpaid or internship"
    remote = 1 if job["mode"] == "Remote" else 0
    _, _, blocker = where({"title": job["title"], "location": job["location"], "remote": remote}, profile["search"]["location"])
    return blocker


NUMERIC_Q = re.compile(r"^\s*(years of )?experience (in|with|of|working with|using)\b|how many|number of|\bin (₹|rs\.?|inr|usd|\$)?\s*(lakhs?|lacs?|crores?|lpa|years?|months?|days?)\b|"
                       r"\bin (₹|rs\.?|inr)\b|percentage|whole number|decimal|numeric", re.I)


def number_only(val):
    m = re.search(r"\d+(?:\.\d+)?", str(val).replace(",", ""))
    return m.group(0) if m else val


def fill_page(page, con, profile, cv, job, run, answers_used) -> list:
    """Fill every empty field on the current Easy Apply page. Returns the questions it could not answer."""
    data = page.evaluate(FIELDS)
    missing = []
    for f in data["fields"] if data else []:
        if not f["label"] or (f["value"] and f["kind"] != "typeahead"):
            continue
        if f["kind"] == "typeahead" and f["value"]:
            continue
        kind = {"radio": "radio", "checkbox": "checkbox", "select": "select"}.get(f["kind"], f["kind"])
        numeric = f["kind"] == "text" and bool(NUMERIC_Q.search(f["label"]))
        val, src = answer.resolve(con, profile, cv, job, f["label"], "number" if numeric else kind, f.get("options"))
        if val and numeric:
            val = number_only(val)
        if not val:
            if f["kind"] == "checkbox" and not re.search(r"\*|required", f["label"]):
                continue
            missing.append(f["label"])
            continue
        answers_used.append({"q": f["label"][:90], "a": str(val)[:120], "src": src})
        if src in ("ollama", "gemini"):
            run.s["ai_answers"] += 1
        try:
            if f["kind"] in ("radio", "checkbox"):
                rid = f["ids"][f["options"].index(val)] if val in f["options"] else None
                if rid:
                    lab = page.locator(f"label[for='{rid}']")
                    try:
                        lab.first.click(timeout=3000)       # LinkedIn's newer labels are empty and cannot be clicked
                    except Exception:
                        page.locator(f"[id='{rid}']").first.check(force=True, timeout=5000)
            elif f["kind"] == "select":
                page.locator(f"[id='{f['id']}']").select_option(label=val)
            else:
                box = page.locator(f"[id='{f['id']}']")
                box.click()
                box.fill("")
                page.keyboard.insert_text(str(val))
                pause(0.4, 0.6)
                bad = box.evaluate("""e => { let n = e; for (let i = 0; i < 4 && n.parentElement; i++) { n = n.parentElement;
                    const t = n.innerText || ''; if (/invalid input|whole number|decimal number|enter a (valid )?number|larger than|between/i.test(t)) return true; } return false; }""")
                if bad:                                       # the site wants a number
                    fixed = number_only(val)
                    if not re.fullmatch(r"\d+(\.\d+)?", str(fixed)):
                        fixed = str(answer.years_for(profile, f["label"], cv)[0])   # "No" -> years for that skill
                    box.fill(str(fixed))
                if f["kind"] == "typeahead":
                    pause(1.5, 2.2)
                    opt = page.locator("[role=option]").first
                    if opt.count():
                        opt.click()
            pause(0.3, 0.7)
        except Exception as exc:
            missing.append(f"{f['label']} ({type(exc).__name__})")
    return missing


def press(btn):
    """Next / Review / Submit can sit under an open suggestion list: short click, then a direct DOM click."""
    try:
        btn.click(timeout=5000)
    except Exception:
        try:
            btn.scroll_into_view_if_needed(timeout=2000)
        except Exception:
            pass
        btn.evaluate("e => e.click()")


def click_dialog_button(page, name) -> bool:
    btn = page.locator("dialog[open] button", has_text=re.compile(rf"^\s*{name}\s*$"))
    if btn.count():
        press(btn.first)
        return True
    return False


def discard(page):
    page.keyboard.press("Escape")
    pause(0.8, 1.2)
    page.locator("button", has_text=re.compile(r"^\s*Discard\s*$")).first.click(timeout=3000) if \
        page.locator("button", has_text=re.compile(r"^\s*Discard\s*$")).count() else None


def apply_company_site(page, con, profile, cv, job, mode) -> tuple[str, str, list]:
    """LinkedIn job without Easy Apply: its 'Apply' opens the company's own form; the classifier filler handles it."""
    from engine.apply import generic_form
    ext = [h for h in page.evaluate(SHADOW, "^Apply") if re.match(r"^apply( on company (website|site))?$", h["t"].strip(), re.I)]
    if not ext:
        return "skipped", "no apply button", []
    used = []
    try:
        site = chrome.open_behind(page, lambda: page.mouse.click(ext[0]["x"], ext[0]["y"]))   # background tab, never a popup
        if site is None:
            raise RuntimeError("no new tab")
        site.wait_for_load_state("domcontentloaded")
        pause(4, 6)
    except Exception:
        return "skipped", "company site did not open", []
    try:
        result, why = generic_form.apply(site, con, profile, cv, Path(db.ROOT / profile["cv"]["pdf"]), job, used,
                                         submit=(mode != "prepare"))
    except Exception as exc:
        result, why = "stuck", f"{type(exc).__name__}: {str(exc)[:80]}"
    host = re.sub(r"^https?://([^/]+).*", r"\1", site.url)
    if "CAPTCHA" in (why or ""):
        chrome.keep_captcha_tab(site, {**job, "via": "LinkedIn"})           # stays open once per form for manual CAPTCHA solve
    else:
        site.close()
    return result, f"company site {host}" + (f": {why}" if why else ""), used


def apply_one(page, con, profile, cv, job, run, mode) -> tuple[str, str, list]:
    hits = [h for h in page.evaluate(SHADOW, "^Easy Apply") if h["t"].lower().startswith("easy apply")]
    if not hits:
        return apply_company_site(page, con, profile, cv, job, mode)
    page.mouse.click(hits[0]["x"], hits[0]["y"])
    pause(3, 4)
    used, rescued = [], False
    for _ in range(14):
        run.s["current"]["step"] = (page.evaluate(FIELDS) or {}).get("page", "")
        run.save()
        missing = fill_page(page, con, profile, cv, job, run, used)
        if missing:
            discard(page)
            return "stuck", "needs you: " + "; ".join(m[:70] for m in missing[:3]), used
        before = (page.evaluate(FIELDS) or {}).get("text", "")
        submit = page.locator("dialog[open] button", has_text=re.compile(r"^\s*Submit application\s*$"))
        if submit.count():
            if mode == "prepare":                      # check BEFORE clicking: fill-only must never send
                discard(page)
                return "prepared", "filled to Review, not sent (prepare mode)", used
            press(submit.first)
            pause(4, 5.5)
            for h in page.evaluate(SHADOW, "^Not now$")[:1]:
                page.mouse.click(h["x"], h["y"])
            pause(1, 2)
            return "sent", "", used
        if not (click_dialog_button(page, "Review") or click_dialog_button(page, "Next") or click_dialog_button(page, "Continue")):
            discard(page)
            return "stuck", "no Next or Submit button", used
        pause(2, 3.2)
        after = page.evaluate(FIELDS)
        if after and after.get("text", "") == before:
            if rescued:
                try:                                   # keep evidence so the cause can be fixed, not guessed
                    d = db.DATA / "stuck"
                    d.mkdir(exist_ok=True)
                    name = re.sub(r"[^A-Za-z0-9]+", "_", job.get("company", "job"))[:40]
                    page.screenshot(path=str(d / f"{name}.png"))
                    (d / f"{name}.json").write_text(json.dumps(page.evaluate(FIELDS), indent=1)[:20000])
                except Exception:
                    pass
                discard(page)
                return "stuck", "page would not advance" + (": " + after["errors"][0][:80] if after.get("errors") else ""), used
            # Next did nothing: an unusual field the dialog reader missed. Let the site-agnostic classifier fill it.
            from engine.apply import generic_form
            page._jobs_within = "dialog[open]"            # only the application, never the chat box or alerts behind it
            try:
                generic_form.fill(page, con, profile, cv, Path(db.ROOT / profile["cv"]["pdf"]), job, used)
            finally:
                page._jobs_within = None
            rescued = True
    discard(page)
    return "stuck", "too many pages", used


def dismiss_card(page, title) -> int:
    """Press the card's X ("Dismiss <title> job") so LinkedIn hides it from future searches."""
    try:
        btn = page.locator(f'button[aria-label="Dismiss {title} job"]').first
        if btn.count():
            btn.scroll_into_view_if_needed(timeout=3000)
            btn.click(timeout=3000)
            pause(0.6, 1.2)
            return 1
    except Exception:
        pass
    return 0


def handled_before(con, company, title) -> bool:
    """Kairos already sent, skipped or got stuck on this company's role: no need to open the card again."""
    norm = lambda t: re.sub(r"\s+", " ", re.sub(r"\(.*?\)|[^a-z0-9 ]", " ", (t or "").lower())).strip()
    c, t = norm(company), norm(title)
    if not c or not t:
        return False
    for (msg,) in con.execute("SELECT message FROM events WHERE source LIKE 'apply:%' AND message LIKE ? AND message NOT LIKE '%\"result\": \"prepared\"%'",
                              (f"%{company[:40]}%",)):
        try:
            d = json.loads(msg)
        except ValueError:
            continue
        if norm(d.get("company")) == c and norm(d.get("title")) == t:
            return True
    return False


def collect_ids(page, r, con=None, modes=()) -> list:
    """The new LinkedIn list carries no job ids: click each fitting card and read currentJobId from the address.
    Cards already applied to, or handled by Kairos before, are passed over without clicking."""
    try:
        cards = {c["title"]: c for c in page.evaluate(CARD_TITLES)}
    except Exception as exc:                        # the page navigated mid-read (a sign-in wall, a redirect)
        r.log(f"  could not read the results ({type(exc).__name__}); moving on", "warn")
        return []
    loc = prof.load()["search"]["location"]
    keep, dismissed, known = [], 0, 0
    for t, c in cards.items():
        if c.get("applied") or (con is not None and handled_before(con, c.get("company"), t)):
            known += 1
            continue
        place = c["place"]
        if place:
            remote = 1 if "(Remote)" in place else 0
        else:                                         # no mode on the card: LinkedIn's work-type filter of this search decides it
            place = c.get("city", "")
            remote = 1 if modes and set(modes) == {"remote"} else 0
        wrong_role = not title_maybe(t)
        wrong_place = bool(place) and bool(where({"title": t, "location": place, "remote": remote}, loc)[2])
        if wrong_role or wrong_place:
            dismissed += dismiss_card(page, t)        # dismiss irrelevant results so they are not repeated
            continue
        keep.append(t)
    r.log(f"  {len(cards)} results, {known} done before, {len(keep)} new that fit, {dismissed} dismissed on LinkedIn")
    ids = []
    for t in keep:
        pt = page.evaluate(CARD_AT, t)
        if not pt:
            continue
        page.mouse.click(pt["x"], pt["y"])
        pause(1.6, 2.4)
        m = re.search(r"currentJobId=(\d+)", page.url)
        if m and m.group(1) not in ids:
            ids.append(m.group(1))
    return ids


SEARCHED = db.DATA / "searched.json"


def recently_searched(url, hours=3) -> bool:
    """A restarted run continues where the last one stopped instead of re-walking finished searches."""
    try:
        seen = json.loads(SEARCHED.read_text())
    except (OSError, ValueError):
        seen = {}
    return time.time() - seen.get(url, 0) < hours * 3600


def mark_searched(url):
    try:
        seen = json.loads(SEARCHED.read_text())
    except (OSError, ValueError):
        seen = {}
    seen = {k: v for k, v in seen.items() if time.time() - v < 86400}
    seen[url] = time.time()
    SEARCHED.write_text(json.dumps(seen))


def search_words(profile, con) -> list[str]:
    """Profile keywords first, then every role ticked on the Roles tab; the start rotates daily so all roles get turns."""
    own = profile["search"].get("linkedin", {}).get("keywords", [])
    roles = [r["title"] for r in con.execute("SELECT title FROM title_map WHERE enabled=1 ORDER BY CASE origin WHEN 'seed' THEN 0 "
                                             "WHEN 'manual' THEN 1 ELSE 2 END, title")]
    roles = [t for t in dict.fromkeys(roles) if t.lower() not in {o.lower() for o in own}]
    if roles:
        k = time.localtime().tm_yday % len(roles)
        roles = roles[k:] + roles[:k]
    return own + roles


def search_urls(profile, con):
    li = profile["search"].get("linkedin", {})
    for kw in search_words(profile, con):
        for s in li.get("searches", [{"work_mode": "remote", "location": "India"}]):
            modes = s["work_mode"] if isinstance(s["work_mode"], list) else [s["work_mode"]]
            wt = "%2C".join(WT[m] for m in modes)
            yield kw, s, (f"https://www.linkedin.com/jobs/search/?keywords={quote(kw)}&location={quote(s['location'])}"
                          f"&f_TPR=r604800&f_WT={wt}")      # past week; Easy Apply and company-site jobs


def manual_only(profile) -> bool:
    """LinkedIn is manual-only by default to protect accounts from restrictions unless explicitly overridden
    by setting limits.linkedin_manual_only: false."""
    return bool((profile.get("limits") or {}).get("linkedin_manual_only", True))


def run(target=10, mode="auto", headless=False, log=print):
    from playwright.sync_api import sync_playwright
    profile = prof.load()
    if manual_only(profile):
        log("LinkedIn is manual-only: Kairos does not automate linkedin.com. Alert jobs can be tracked locally.")
        return {"running": False, "sent": 0, "skipped": "linkedin manual-only"}
    con = db.connect()
    cv = Path(db.ROOT / profile["cv"]["source"]).read_text()
    pace = pacing(profile)
    cap = min(profile["limits"]["per_platform"].get("linkedin", 10), pace["per_day"])
    target = max(0, min(target, cap - applied_today(con)))
    r = Run(target, mode, headless)
    hour = time.localtime().tm_hour
    if pace.get("quiet_hours") and pace["quiet_hours"][0] <= hour < pace["quiet_hours"][1]:
        r.log(f"LinkedIn rests between {pace['quiet_hours'][0]}:00 and {pace['quiet_hours'][1]}:00, like a person would.")
        r.s["running"] = False
        return r.save()
    if applied_last_hour(con) >= pace["per_hour"]:
        r.log(f"LinkedIn: {pace['per_hour']} sent in the last hour already; coming back next round.")
        r.s["running"] = False
        return r.save()
    if HOLD.exists() and time.time() - HOLD.stat().st_mtime < 12 * 3600:
        r.log("LinkedIn is on hold: it showed a login or security page. Sign in manually; delete data/linkedin_hold to retry sooner.", "warn")
        r.s["running"] = False
        return r.save()
    if target == 0:
        r.log(f"Daily LinkedIn cap reached ({cap}). Raise limits.per_platform.linkedin in the profile to go further.", "warn")
        r.s["running"] = False
        return r.save()
    state = chrome.start("https://www.linkedin.com/jobs/", headless=headless)
    if not state["healthy"]:
        r.log("The dedicated Chrome did not start.", "error")
        r.s["running"] = False
        return r.save()
    r.log(f"Autopilot started: target {target} applications ({mode} mode{', headless' if headless else ''}).")
    seen = set()
    next_break = random.randint(*pace["break_every"])
    with sync_playwright() as p:
        browser = chrome.connect(p)
        chrome.tidy(browser.contexts[0])
        page = chrome.new_page(browser.contexts[0])
        try:
            urls = list(search_urls(profile, con))
            random.shuffle(urls)                             # a different order every round
            for kw, s, url in urls:
                if r.s["applied"] >= target or STOP.exists():
                    break
                if recently_searched(url):
                    continue
                mark_searched(url)
                r.log(f"Searching '{kw}' · {s['location']} · {s['work_mode']} · past week")
                page.goto(url, timeout=60000)
                pause(5, 7)
                if any(w in page.url for w in WALL):
                    HOLD.write_text(page.url)
                    r.log("LinkedIn is asking for a login or a security check. Holding LinkedIn for 12 hours; sign in manually.", "error")
                    break
                modes = s["work_mode"] if isinstance(s["work_mode"], list) else [s["work_mode"]]
                for job_id in collect_ids(page, r, con, modes):
                    if r.s["applied"] >= target or STOP.exists():
                        break
                    if job_id in seen or already_done(con, job_id):
                        continue
                    seen.add(job_id)
                    r.s["seen"] += 1
                    job = read_job(page, job_id)
                    r.s["current"] = {"title": job["title"], "company": job["company"], "location": job["location"], "step": "reading"}
                    reason = suitable(profile, job) or \
                        ("its site stole desktop focus previously" if chrome.pulls_focus(job["company"]) else None) or \
                        ("already applied to this role at this company" if answer.same_role_sent(con, job["company"], job["title"]) else None)
                    if reason:
                        r.s["skipped"] += 1
                        r.job(job, "skipped", reason)
                        r.log(f"skip  {job['title'][:50]} · {job['company'][:30]}: {reason}")
                        continue
                    job["company_size"] = job["size"]
                    r.log(f"apply {job['title'][:50]} · {job['company'][:30]} · {job['location'][:30]}")
                    try:
                        result, why, used = apply_one(page, con, profile, cv, job, r, mode)
                    except Exception as exc:
                        result, why, used = "stuck", f"{type(exc).__name__}: {str(exc)[:300]}", []
                    key = {"sent": "applied", "prepared": "applied", "stuck": "stuck"}.get(result, "skipped")
                    r.s[key] += 1
                    r.job(job, result, why, used)
                    r.log(f"{result:6} {job['company'][:30]}{': ' + why if why else ''}", "ok" if result == "sent" else "warn")
                    con.execute("INSERT INTO events (at, level, source, message) VALUES (?,?,?,?)", (db.now(), "info", "apply:linkedin",
                                json.dumps({"result": result, "why": why, "by": "autopilot", "company": job["company"], "title": job["title"],
                                            "url": job["url"], "location": job["location"], "company_size": job["size"], "answers": used})))
                    con.commit()
                    if result != "sent":
                        pause(8, 16)
                        continue
                    if applied_last_hour(con) >= pace["per_hour"]:
                        r.log(f"LinkedIn: {pace['per_hour']} in the last hour; moving on, back next round.")
                        target = r.s["applied"]
                        continue
                    next_break -= 1
                    if next_break <= 0:
                        mins = random.uniform(*pace["break_min"])
                        r.log(f"Short break on LinkedIn ({mins:.0f} min), like a person would.")
                        rest(mins * 60)
                        next_break = random.randint(*pace["break_every"])
                    else:
                        rest(random.uniform(*pace["gap_s"]))
        finally:
            page.close()
            r.s["running"], r.s["current"] = False, None
            done = "prepared (not sent)" if mode == "prepare" else "sent"
            r.log(f"Autopilot finished: {r.s['applied']} {done}, {r.s['stuck']} need you, {r.s['skipped']} skipped.")
