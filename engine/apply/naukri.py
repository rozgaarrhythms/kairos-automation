"""Naukri autopilot: search (past week), filter with profile rules, Apply, answer the recruiter chatbot, verify.

    jobs naukri-apply --target 10

Learned by hand on 20 Nov 2026 (GMO GlobalSign, Senior Product Designer, New Delhi):
- Search: https://www.naukri.com/<slug>-jobs?k=<words>&l=<city>&jobAge=1&experience=5 ; cards are
  .srp-jobtuple-wrapper[data-job-id] with a.title (href), .comp-name, .locWdth.
- Job page: button#apply-button "Apply" = Naukri apply. "Apply on company site" = external, skipped for now.
- After Apply, a chatbot drawer may ask the recruiter's questions one by one: the question is the last <span>
  in .chatbot_MessageContainer, the answer box is a contenteditable div [id^=userInput__][id$=InputBox] (some
  questions show radio or checkbox options instead), and div.sendMsg ("Save") sends it.
- Success: the address becomes /myapply/saveApply... and the page says 'Applied to "<title>"'.
Teach mode is stopped while this runs (two Playwright clients on one Chrome hang).
"""
import json
import random
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import quote

from engine.apply import answer, chrome
from engine.apply.autopilot import Run, mark_searched, recently_searched, search_words, title_fits, title_maybe
from engine.core import db
from engine.match.rank import UNPAID, where
from engine.profile import profile as prof

CARDS = r"""() => [...document.querySelectorAll('.srp-jobtuple-wrapper[data-job-id], [data-job-id]')]
  .filter(c => c.getBoundingClientRect().width > 0 && c.querySelector('a.title')).map(c => ({
    id: c.getAttribute('data-job-id'), title: c.querySelector('a.title').innerText.trim(), href: c.querySelector('a.title').href,
    company: (c.querySelector('.comp-name') || {}).innerText || '', location: (c.querySelector('.locWdth, .loc-wrap, .location') || {}).innerText || '',
    applied: /\bApplied\b/.test(c.innerText) }))"""
CHAT = r"""() => { const c=[...document.querySelectorAll('.chatbot_MessageContainer')].find(e=>e.getBoundingClientRect().width>0);
  if (!c) return null; let root=c; for (let i=0;i<4&&root;i++) root=root.parentElement;
  const opts=[...root.querySelectorAll('input[type=radio],input[type=checkbox]')].map(r=>{const l=r.id&&document.querySelector(`label[for="${CSS.escape(r.id)}"]`); return {id:r.id, type:r.type, text:l?l.innerText.trim():r.value};});
  const optText=new Set(opts.map(o=>o.text));
  const spans=[...c.querySelectorAll('span')].filter(s=>!s.closest('label')).map(s=>s.innerText.trim()).filter(t=>t && t!=='Skip this question' && !optText.has(t));
  const box=root.querySelector('[id^=userInput__][id$=InputBox]');
  return {question: spans[spans.length-1]||'', all: spans, options: opts, box: !!box && box.getBoundingClientRect().width>0}; }"""


def pause(a=1.0, b=2.2):
    time.sleep(random.uniform(a, b))


def ev(page, js, *args, tries=3):
    """page.evaluate that survives a navigation in the middle (Naukri redirects after Apply)."""
    for i in range(tries):
        try:
            return page.evaluate(js, *args)
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(1.5)


def applied_before(con, job_id) -> bool:
    """Sent before, or a company link already judged not to be a form (homepage, search page, contact form)."""
    return con.execute("SELECT 1 FROM events WHERE source IN ('apply:naukri','apply:company') AND message LIKE ? AND "
                       "(message LIKE '%\"result\": \"sent\"%' OR message LIKE '%\"result\": \"skipped\"%' OR message LIKE '%CAPTCHA%')",
                       (f'%{job_id}%',)).fetchone() is not None


def search_urls(profile, con):
    loc = profile["search"]["location"]
    cities = loc.get("office_priority") or ["Gurugram", "Delhi", "Noida"]
    for kw in search_words(profile, con):
        slug = re.sub(r"[^a-z0-9]+", "-", kw.lower()).strip("-")
        years = int(str(profile.get("identity", {}).get("years_experience") or 5).strip() or 5)
        base = f"https://www.naukri.com/{slug}-jobs?k={quote(kw)}&jobAge=7&experience={years}"   # past week, candidate years
        yield kw, "remote", base + "&wfhType=2"
        for city in cities:
            yield kw, city, base + f"&l={quote(city)}"


def suitable(profile, card, page_text) -> str | None:
    if card["applied"]:
        return "already applied"
    if not title_fits(card["title"], page_text):
        return "title is not one of the roles, and the description does not show the work"
    for name in profile["search"].get("exclude_companies", []):
        if re.search(rf"\b{re.escape(name)}\b", card["company"], re.I):
            return f"do-not-apply company ({name})"
    if UNPAID.search(page_text):
        return "unpaid or internship"
    remote = 1 if re.search(r"remote|work from home|wfh", card["location"], re.I) else 0
    return where({"title": card["title"], "location": card["location"], "remote": remote}, profile["search"]["location"])[2]


def answer_chat(page, con, profile, cv, job, run, used) -> str | None:
    """Answer the recruiter chatbot until it closes. Returns None when done, else why it stopped."""
    asked = set()
    for _ in range(15):
        chat = ev(page, CHAT)
        if not chat:
            return None
        q = chat["question"]
        if not q or q in asked and q in [u["a"] for u in used]:
            time.sleep(1.5)
            continue
        if q in asked:
            return f"question repeated, answer rejected: {q[:70]}"
        asked.add(q)
        opts = [o["text"] for o in chat["options"]] or None
        kind = chat["options"][0]["type"] if chat["options"] else "text"
        val, src = answer.resolve(con, profile, cv, job, q, kind, opts)
        if not val:
            return f"needs you: {q[:80]}" + (f" (options: {' / '.join(o[:20] for o in opts[:6])})" if opts else "")
        used.append({"q": q[:90], "a": str(val)[:120], "src": src})
        if src in ("ollama", "gemini"):
            run.s["ai_answers"] += 1
        if opts:
            hit = next((o for o in chat["options"] if o["text"] == val), None)
            if hit and hit["id"]:
                page.locator(f"label[for='{hit['id']}']").first.click()
        else:
            box = page.locator("[id^=userInput__][id$=InputBox]").first
            box.click()
            page.keyboard.insert_text(str(val))
        pause(0.4, 0.8)
        page.locator("div.sendMsg").first.click()
        pause(2.2, 3.2)
    return "too many questions"


def apply_card(page, con, profile, cv, card, r):
    page.goto(card["href"], timeout=60000)
    pause(3, 4.5)
    text = ev(page, "document.body.innerText")
    job = {"title": card["title"], "company": card["company"].strip(), "location": card["location"],
           "description": text[:4000], "company_size": "", "url": card["href"]}
    r.s["current"] = {"title": job["title"], "company": job["company"], "location": job["location"], "step": "reading"}
    reason = suitable(profile, card, text) or \
        ("its site stole desktop focus previously" if chrome.pulls_focus(job["company"]) else None) or \
        ("already applied to this role at this company" if answer.same_role_sent(con, job["company"], job["title"]) else None)
    btn = page.locator("#apply-button")
    if not reason and not btn.count():
        if page.locator("#company-site-button").count():
            return apply_company_site(page, con, profile, cv, card, job, r)
        reason = "no apply button"
    if reason:
        r.s["skipped"] += 1
        r.job(job, "skipped", reason)
        r.log(f"skip  {job['title'][:45]} · {job['company'][:28]}: {reason}")
        return
    r.log(f"apply {job['title'][:45]} · {job['company'][:28]} · {job['location'][:25]}")
    used = []
    btn.first.click()
    pause(3, 4)
    why = answer_chat(page, con, profile, cv, job, r, used)
    pause(2, 3)
    ok = "saveApply" in page.url or bool(re.search(r'Applied to\s+"', ev(page, "document.body.innerText")))
    result = "sent" if ok else "stuck"
    why = "" if ok else (why or "no confirmation page")
    r.s["applied" if ok else "stuck"] += 1
    r.job(job, result, why, used)
    r.log(f"{result:6} {job['company'][:30]}{': ' + why if why else ''}", "ok" if ok else "warn")
    con.execute("INSERT INTO events (at, level, source, message) VALUES (?,?,?,?)", (db.now(), "info", "apply:naukri",
                json.dumps({"result": result, "why": why, "by": "autopilot", "job_id": card["id"], "company": job["company"],
                            "title": job["title"], "url": card["href"], "location": job["location"], "answers": used})))
    con.commit()
    pause(6, 12)


JOB_HEAD = r"""() => { const t=(document.querySelector('h1')||{}).innerText||document.title;
  const co=(document.querySelector('[class*=comp-name], a[href*="-jobs-careers-"]')||{}).innerText||'';
  const loc=(document.querySelector('[class*=location], [class*=loc]')||{}).innerText||'';
  return {title:t.trim(), company:co.trim(), location:loc.trim()}; }"""


def retry(urls, log=print):
    """Apply again to specific jobs (for example the ones parked as 'needs you' after their answers were added)."""
    from playwright.sync_api import sync_playwright
    con, profile = db.connect(), prof.load()
    cv = Path(db.ROOT / profile["cv"]["source"]).read_text()
    r = Run(len(urls), "auto", False)
    subprocess.run(["pkill", "-f", "engine.cli teach"], check=False)
    chrome.start("https://www.naukri.com/")
    with sync_playwright() as p:
        page = chrome.new_page(chrome.connect(p).contexts[0])
        try:
            for url in urls:
                page.goto(url, timeout=60000)
                pause(3, 4)
                head = ev(page, JOB_HEAD)
                card = {"id": re.search(r"(\d{9,})", url).group(1), "href": url, "applied": False, **head}
                try:
                    apply_card(page, con, profile, cv, card, r)
                except Exception as exc:
                    r.log(f"error {card['title'][:45]}: {type(exc).__name__}: {str(exc)[:80]}", "warn")
        finally:
            page.close()
            r.s["running"] = False
            r.log(f"Retry finished: {r.s['applied']} sent, {r.s['stuck']} need you, {r.s['skipped']} skipped.")


def apply_company_site(page, con, profile, cv, card, job, r):
    """'Apply on company site': the company's own form opens in a new tab; the site-agnostic filler handles it."""
    from engine.apply import generic_form
    r.log(f"apply {job['title'][:45]} · {job['company'][:28]} · company site")
    target = None
    try:                                       # the company's own form address is in Naukri's job details (applyRedirectUrl)
        with page.expect_response(lambda x: "/jobapi/v4/job/" in x.url, timeout=20000) as resp:
            page.reload()
        m = re.search(r'"applyRedirectUrl"\s*:\s*"([^"]+)"', resp.value.text())
        target = m.group(1).replace("\\/", "/") if m else None
        pause(2, 3)
    except Exception:
        pass
    site = chrome.open_behind(page, lambda: page.locator("#company-site-button").first.click())   # Naukri logs the apply; no popup
    if site is None and target:
        site = chrome.new_page(page.context)   # background tab, never a popup
        site.goto(target, timeout=60000)
    if site is None:
        r.s["skipped"] += 1
        r.log(f"skipped {job['company'][:30]}: company site did not open", "warn")
        return
    site.wait_for_load_state("domcontentloaded")
    pause(4, 6)
    used = []
    cv_pdf = Path(db.ROOT / profile["cv"]["pdf"])
    try:
        result, why = generic_form.apply(site, con, profile, cv, cv_pdf, job, used, submit=True)
    except Exception as exc:
        result, why = "stuck", f"{type(exc).__name__}: {str(exc)[:80]}"
    host = re.sub(r"^https?://([^/]+).*", r"\1", site.url)
    r.s["applied" if result == "sent" else ("skipped" if result == "skipped" else "stuck")] += 1
    r.job(job, result, f"{host}: {why}" if why else host, used)
    r.log(f"{result:6} {job['company'][:30]} ({host}){': ' + why if why else ''}", "ok" if result == "sent" else "warn")
    con.execute("INSERT INTO events (at, level, source, message) VALUES (?,?,?,?)", (db.now(), "info", "apply:company",
                json.dumps({"result": result, "why": why, "by": "autopilot", "via": f"Naukri -> {host}", "job_id": card["id"],
                            "company": job["company"], "title": job["title"], "url": site.url, "answers": used})))
    con.commit()
    if "CAPTCHA" in (why or ""):
        chrome.keep_captcha_tab(site, {**job, "job_id": card["id"], "via": "Naukri"})           # stays open once per form for manual CAPTCHA solve
    else:
        site.close()
    pause(6, 12)


def run(target=10, mode="auto", log=print):
    from playwright.sync_api import sync_playwright
    con = db.connect()
    profile = prof.load()
    cv = Path(db.ROOT / profile["cv"]["source"]).read_text()
    cap = profile["limits"]["per_platform"].get("naukri", 50)
    done_today = con.execute("SELECT COUNT(*) FROM events WHERE source='apply:naukri' AND message LIKE '%\"result\": \"sent\"%' AND at >= date('now')").fetchone()[0]
    target = max(0, min(target, cap - done_today))
    r = Run(target, mode, False)
    subprocess.run(["pkill", "-f", "engine.cli teach"], check=False)
    if not chrome.start("https://www.naukri.com/")["healthy"]:
        r.log("The dedicated Chrome did not start.", "error")
        return
    r.log(f"Naukri autopilot: target {target} applications.")
    seen = set()
    with sync_playwright() as p:
        ctx = chrome.connect(p).contexts[0]
        chrome.tidy(ctx)
        page = chrome.new_page(ctx)
        try:
            for kw, where_, url in search_urls(profile, con):
                if r.s["applied"] >= target or (db.DATA / "STOP").exists():
                    break
                if recently_searched(url):
                    continue
                mark_searched(url)
                try:
                    page.goto(url, timeout=60000)
                    pause(4, 6)
                    if "login" in page.url:
                        r.log("Naukri wants a login: log in by hand in the dedicated Chrome.", "error")
                        break
                    cards = [c for c in ev(page, CARDS) if c["id"] not in seen]
                except Exception as exc:
                    r.log(f"search failed '{kw}' · {where_}: {type(exc).__name__}", "warn")
                    continue
                r.log(f"Searching '{kw}' · {where_}: {len(cards)} new results")
                for card in cards:
                    if r.s["applied"] >= target or (db.DATA / "STOP").exists():
                        break
                    seen.add(card["id"])
                    if applied_before(con, card["id"]) or not title_maybe(card["title"]):
                        continue
                    try:
                        apply_card(page, con, profile, cv, card, r)
                    except Exception as exc:
                        r.s["stuck"] += 1
                        r.log(f"error {card['title'][:45]}: {type(exc).__name__}: {str(exc)[:80]}", "warn")
        finally:
            page.close()
            r.s["running"], r.s["current"] = False, None
            r.log(f"Naukri autopilot finished: {r.s['applied']} sent, {r.s['stuck']} need you, {r.s['skipped']} skipped.")
