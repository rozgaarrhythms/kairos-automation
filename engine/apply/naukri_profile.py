"""Keep the Naukri profile in line with profile.yaml (`pitch`), without Claude. Learned by hand on 20 Nov 2026.

    jobs naukri-profile --check      show what differs, change nothing
    jobs naukri-profile              update headline, summary and key skills

How Naukri's profile page works (www.naukri.com/mnjuser/profile):
- Every section has a heading (span.widgetTitle: "Resume headline", "Key skills", "Profile summary") and an `.edit` icon on the
  same row. Class names are generic, so the icon is found by position, not by a selector.
- Headline: textarea#resumeHeadlineTxt (250 chars). Summary: textarea#profileSummaryTxt (1,000 chars).
  Each drawer has its own Save button; old drawers stay in the DOM hidden, so always pick the visible one.
- Key skills: input#keySkillSugg. Only skills from Naukri's own list are accepted; suggestions appear as
  div.Sbtn after REAL key presses (pasted text shows nothing). Each chip has a "Cross" child to remove it.
  Not in Naukri's list (so they live in the headline and summary instead): ComfyUI, n8n, HeyGen, AI video,
  AI avatars. Suggestions can be wrong ("Design Systems" -> "Design Control Systems"), so pick exact matches.
Header card (pencil next to the name, em.icon.edit), learned 20 Nov:
- Every input exists TWICE (a hidden copy and the visible one, same id): always act on the visible one.
- Salary boxes (#totalAbsCtc_id, #fixedCtc_id, #variableCtc_id) are formatted; key-by-key typing empties them,
  select-all then insert text works. Total experience needs BOTH years and months (#exp-months-droopeFor),
  or Save silently does nothing. Notice period chips are span.chip-item ("2 Months").
- Save: find the drawer's visible Save button, scrollIntoView, then button.click() in the page. A synthetic mouse
  click at its centre is often ignored on the Employment drawer (it worked on the header once, not reliably).
- The headline title ("X at Company") and the notice period shown on top come from the CURRENT job in Employment.
Employment drawer rules: keep one current employer marked current before adding or switching roles. Required: company
(#companySugg, pick from suggestions rendered as <strong> matches), title (#designationSugg), joining year/month dropdowns, salary breakdown,
"Skills used" (Naukri-list skills, required), notice period (#noticePeriodFor dropdown).
Teach mode is stopped while this runs: two Playwright clients on one Chrome hang.
"""
import re
import subprocess
import time

from engine.apply import chrome
from engine.profile import profile as prof

PROFILE_URL = "https://www.naukri.com/mnjuser/profile"
# Naukri's own spelling for skills it knows (learned 20 Nov); anything else is tried exactly as written.
NAUKRI_NAMES = {"ui/ux design": "Ui/Ux", "ux design": "UX Design", "ai agents": "Agentic Ai", "lora fine-tuning": "Lora",
                "motion design": "Motion Designing", "python automation": "Python"}
NOT_IN_NAUKRI = {"comfyui", "n8n", "heygen", "ai video generation", "ai avatars", "ai ugc", "ai product design", "design systems"}

EDIT_ICON = r"""(title) => { const h=[...document.querySelectorAll('.widgetTitle')].find(e=>[...e.childNodes]
  .some(n=>n.nodeType===3&&n.textContent.trim()===title)&&e.getBoundingClientRect().width>0);
  if (!h) return null; h.scrollIntoView({block:'center'}); const hr=h.getBoundingClientRect();
  const eds=[...document.querySelectorAll('.edit')].map(e=>[e,e.getBoundingClientRect()])
    .filter(([e,r])=>r.width>0&&Math.abs((r.y+r.height/2)-(hr.y+hr.height/2))<20&&r.x>hr.x).sort((a,b)=>a[1].x-b[1].x);
  if (!eds.length) return null; const r=eds[0][1]; return {x:r.x+r.width/2, y:r.y+r.height/2}; }"""
CHIPS = r"""() => [...document.querySelectorAll('[class*=chip],[class*=tag]')].filter(c=>c.getBoundingClientRect().width>0
  && /Cross$/.test(c.innerText.trim()) && !/Cross./.test(c.innerText.trim())).map(c=>c.innerText.trim().replace(/Cross$/,''))"""
SECTION_TEXT = r"""(title) => { const b=document.body.innerText; const i=b.lastIndexOf(title); return i<0?'':b.slice(i+title.length, i+title.length+1200); }"""


def open_editor(page, title):
    pt = page.evaluate(EDIT_ICON, title)
    if not pt:
        raise RuntimeError(f"no edit icon for '{title}'")
    page.mouse.click(pt["x"], pt["y"])
    time.sleep(1.8)


def save_near(page, element_id):
    page.evaluate("""(id) => { let p=document.getElementById(id); for (let i=0;i<10&&p;i++) { p=p.parentElement;
        const b=p&&[...p.querySelectorAll('button')].find(b=>b.innerText.trim()==='Save'&&b.getBoundingClientRect().width>0);
        if (b) { b.click(); return true; } } return false; }""", element_id)
    time.sleep(2.5)


def set_text(page, title, element_id, text, log):
    open_editor(page, title)
    box = page.locator(f"#{element_id}")
    box.click()
    box.fill("")
    page.keyboard.insert_text(text)
    save_near(page, element_id)
    log(f"saved {title}")


def set_skills(page, wanted, log):
    open_editor(page, "Key skills")
    target = [NAUKRI_NAMES.get(s.lower(), s) for s in wanted if s.lower() not in NOT_IN_NAUKRI]
    for chip in page.evaluate(CHIPS):
        if chip.lower() not in {t.lower() for t in target}:
            page.evaluate("""(t) => { const c=[...document.querySelectorAll('[class*=chip],[class*=tag]')].find(c=>c.getBoundingClientRect().width>0&&c.innerText.trim()===t+'Cross');
                const x=c&&[...c.querySelectorAll('*')].find(x=>x.innerText.trim()==='Cross'||/cross/i.test(x.className)); if (x) x.click(); }""", chip)
            log(f"removed skill {chip}")
            time.sleep(0.5)
    have = {c.lower() for c in page.evaluate(CHIPS)}
    for skill in target:
        if skill.lower() in have:
            continue
        box = page.locator("#keySkillSugg")
        box.click()
        box.fill("")
        page.keyboard.type(skill, delay=40)
        time.sleep(1.5)
        exact = page.locator("div.Sbtn", has_text=re.compile(rf"^\s*{re.escape(skill)}\s*$", re.I))
        if exact.count():
            exact.first.click()
        else:
            page.keyboard.press("Enter")
        time.sleep(0.8)
        added = skill.lower() in {c.lower() for c in page.evaluate(CHIPS)}
        log(f"{'added' if added else 'NOT accepted by Naukri'}: {skill}")
    save_near(page, "keySkillSugg")


def run(check=False, log=print):
    from playwright.sync_api import sync_playwright
    pitch = prof.load()["pitch"]
    subprocess.run(["pkill", "-f", "engine.cli teach"], check=False)
    if not chrome.start(PROFILE_URL)["healthy"]:
        raise SystemExit("the dedicated Chrome did not start")
    with sync_playwright() as p:
        ctx = chrome.connect(p).contexts[0]
        page = next((pg for pg in ctx.pages if "naukri.com/mnjuser/profile" in pg.url), None) or chrome.new_page(ctx)
        if "mnjuser/profile" not in page.url:
            page.goto(PROFILE_URL, timeout=60000)
        time.sleep(4)
        if "login" in page.url:
            raise SystemExit("Naukri wants a login: log in by hand in the dedicated Chrome first")
        current = {"headline": page.evaluate(SECTION_TEXT, "Resume headline"),
                   "summary": page.evaluate(SECTION_TEXT, "Profile summary")}
        todo = []
        if pitch["headline"] not in current["headline"]:
            todo.append("headline")
        if pitch["summary"][:120] not in current["summary"]:
            todo.append("summary")
        open_editor(page, "Key skills")
        chips = {c.lower() for c in page.evaluate(CHIPS)}
        page.keyboard.press("Escape")
        target = {NAUKRI_NAMES.get(s.lower(), s).lower() for s in pitch["key_skills"] if s.lower() not in NOT_IN_NAUKRI}
        if chips != target:
            todo.append("key skills")
        log("Naukri differs from your profile in: " + (", ".join(todo) if todo else "nothing, it is up to date"))
        if check or not todo:
            return todo
        page.reload()
        time.sleep(4)
        if "headline" in todo:
            set_text(page, "Resume headline", "resumeHeadlineTxt", pitch["headline"], log)
        if "summary" in todo:
            set_text(page, "Profile summary", "profileSummaryTxt", pitch["summary"], log)
        if "key skills" in todo:
            set_skills(page, pitch["key_skills"], log)
        return todo
