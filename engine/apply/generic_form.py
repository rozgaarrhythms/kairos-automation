"""Fill any company application form (Manatal, Greenhouse, Lever, Ashby, plain HTML): read every field with
page_agent.js, answer it with the answer ladder, upload the CV, step through Next pages, submit, verify.

Learned on 20 Nov 2026: Manatal (*.careers-page.com) has name, CV upload, phone with a country picker (type the
number with +91 so the picker switches to India), email, then screening questions on the same page.
Learned on 20 Nov 2026 (Antigravity, Syfe "Staff Product Designer - India", sent):
- The form lives in a shadow root; the dropdown options render in a portal on the page (role=option).
- Pay questions are compound: Salary + Currency (default US Dollar) + Frequency (default Monthly). Fill as
  INR + Annually from the pay rules (current 13,00,000; expected from answer.expected_pay). See pay_blocks.
- Location is an autocomplete: typed text is not enough, "Apply now" stays disabled until a suggestion
  ("Bengaluru, India") is clicked.
- Element ids are random and change on every re-render; never cache them.
- An open dropdown covers the fields under it; close it (Escape) before clicking anything else.
"""
import re
import time
from pathlib import Path

from engine.apply import answer, mailer
from engine.apply.field_classifier import classify
from engine.core import db

AGENT = Path(__file__).resolve().parent / "page_agent.js"
OPEN_APPLY = re.compile(r"^\W*(apply( (now|here|online|today))?|apply for (this|the) (job|role|position|opening)|start (your )?application|"
                        r"i'?m interested|submit (your )?(cv|resume|application))\W*$", re.I)
NEXT = re.compile(r"^\s*(next|continue|save and continue|proceed)\s*$", re.I)
SUBMIT = re.compile(r"^\s*(submit( application)?|apply( now)?|send( application)?|finish|complete application)\s*$", re.I)
DONE = re.compile(r"thank you|thanks for (applying|your application)|application (has been |was )?(submitted|received|sent)|"
                  r"we('ve| have) received|successfully (applied|submitted)|you('ve| have) applied|"
                  r"your (resume|details|form) (has been |have been )?(submitted|sent|received)|"
                  r"submitted successfully|successfully (sent|received)|submission (was )?successful|"
                  r"received your (application|resume|cv|details)|we('ll| will) (get back|be in touch|contact you|review)|"
                  r"application (is )?complete|(message|form) (has been |was )?(sent|submitted)", re.I)
SUBMIT_JS = r"""() => {
  const vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== 'hidden'; };
  const text = e => (e.innerText || e.value || e.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ');
  const filled = [...document.querySelectorAll('input:not([type=hidden]):not([type=submit]):not([type=button]), textarea, select')]
    .filter(e => vis(e) && (e.type === 'checkbox' || e.type === 'radio' ? e.checked : e.value));
  const count = new Map();
  for (const f of filled) { const fm = f.closest('form') || document.body; count.set(fm, (count.get(fm) || 0) + 1); }
  const best = [...count.entries()].sort((a, b) => b[1] - a[1])[0];
  const scope = best ? best[0] : document.body;
  const RX = /^\W*(submit|send|apply|finish|complete)\b(\s+(now|form|application|your application|my application|resume|cv|details|profile|request))?\W*$/i;
  const cands = [...scope.querySelectorAll('button, input[type=submit], input[type=button], [role=button], a, div[onclick], span[onclick]')].filter(vis);
  let pick = cands.find(e => /submit|send/i.test(text(e)) && RX.test(text(e)));
  if (!pick && scope !== document.body) pick = cands.find(e => RX.test(text(e)));         // "Apply" only inside the form itself
  if (!pick) { const subs = [...scope.querySelectorAll('[type=submit]')].filter(vis); if (subs.length === 1) pick = subs[0]; }
  for (let up = scope.parentElement, k = 0; !pick && up && k < 6; up = up.parentElement, k++)   // Angular footer outside the <form>
    pick = [...up.querySelectorAll('button, input[type=submit], [role=button], a')].filter(vis).find(e => /submit|send/i.test(text(e)) && RX.test(text(e)));
  document.querySelectorAll('[data-kairos-submit]').forEach(e => e.removeAttribute('data-kairos-submit'));
  if (!pick) return null;
  pick.setAttribute('data-kairos-submit', '1');
  return text(pick) || '(submit)'; }"""
ERRORS_JS = ("[...document.querySelectorAll('[class*=error i],[class*=danger i],[class*=invalid i],[role=alert],.text-red-500,.text-red-600,[aria-invalid=true]')]"
             ".filter(e=>e.getBoundingClientRect().width>0).map(e=>(e.innerText||e.validationMessage||'').trim()).filter(Boolean).slice(0,3)")
FILLED_JS = ("[...document.querySelectorAll('input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=checkbox]):not([type=radio]),textarea')]"
             ".filter(e=>e.getBoundingClientRect().width>0 && e.value).length")
WATCH_JS = """() => { window.__kairosSeen = ''; if (window.__kairosObs) window.__kairosObs.disconnect();
  window.__kairosObs = new MutationObserver(ms => { for (const m of ms) { for (const n of m.addedNodes) window.__kairosSeen += ' ' + (n.textContent || '');
    if (m.type === 'characterData') window.__kairosSeen += ' ' + (m.target.textContent || ''); } });
  window.__kairosObs.observe(document.body, {childList: true, subtree: true, characterData: true}); }"""
INVALID_JS = r"""() => { const out = []; let i = 0;
  for (const e of document.querySelectorAll('input:not([type=hidden]),textarea,select')) {
    const r = e.getBoundingClientRect(); if (!(r.width > 0) || e.checkValidity()) continue;
    e.setAttribute('data-kairos-invalid', String(i));
    const lab = ((e.labels && e.labels[0] && e.labels[0].innerText) || e.getAttribute('aria-label') || '').trim();
    out.push({i: i++, label: lab.slice(0, 80), placeholder: (e.placeholder || '').slice(0, 80), type: e.type, msg: e.validationMessage}); }
  return out; }"""
LINKS = re.compile(r"linkedin|github|behance|dribbble|portfolio|website|\blinks?\b|url", re.I)
JOB_HINT = re.compile(r"resume|curriculum|apply|career|job|position|notice period|salary|experience|linkedin|portfolio", re.I)


def read_fields(page):
    page.evaluate("delete window.__jobsAgent")          # teach mode may have loaded an older copy
    page.evaluate(AGENT.read_text())
    fields = page.evaluate("window.__jobsAgent.fields()")
    within = getattr(page, "_jobs_within", None)       # e.g. "dialog[open]": never touch the page behind a dialog
    if within and fields:
        keep = page.evaluate("""([sel, ids]) => ids.map(i => { const e = document.querySelector(`[data-jobs-idx="${i}"]`);
                                 return !!(e && e.closest(sel)); })""", [within, [f["idx"] for f in fields]])
        fields = [f for f, k in zip(fields, keep) if k]
    return fields


def detect_blocker(page, fields) -> str | None:
    """Detect CAPTCHAs, login walls, or non-job contact forms before touching anything."""
    has_captcha = page.evaluate("""() => {
      const vis = e => { const r = e.getBoundingClientRect(); return r.width > 10 && r.height > 10; };
      if ([...document.querySelectorAll('input[id*=captcha i],input[name*=captcha i],input[placeholder*=captcha i]')].some(vis)) return 'captcha input';
      for (const f of document.querySelectorAll('iframe')) {
        const s = (f.src || '').toLowerCase();
        if (!vis(f)) continue;
        if (s.includes('hcaptcha') || s.includes('challenges.cloudflare.com') || (s.includes('recaptcha') && !s.includes('size=invisible'))) return 'captcha widget';
      }
      return '';
    }""")
    if has_captcha:
        return f"captcha present ({has_captcha}) — needs you"
    real = [f for f in fields if not re.match(r"^(display language|language|search)$", f.get("label", ""), re.I)]
    labels = " ".join((f.get("label") or "") + " " + (f.get("placeholder") or "") for f in real).lower()
    if not any(f["kind"] == "file" for f in real) and re.search(r"keyword|job (title|number)|search jobs", labels) \
            and not re.search(r"email|phone|first name|full name", labels):
        return "careers search page, not an application form"
    if len(real) <= 1:
        login = page.evaluate("""() => [...document.querySelectorAll('button,a')].some(b =>
          b.getBoundingClientRect().width > 0 && /^\\s*(sign in|log in|login \\/ sign up|create account)\\s*$/i.test(b.innerText||''))""")
        if login:
            return "requires company account login"
        return "no application form on page"
    blob = " ".join(f.get("label", "") for f in real)            # the fields themselves, not the address
    if not any(f["kind"] == "file" for f in real) and not JOB_HINT.search(blob):
        return "not a job application form (contact/marketing page)"
    return None


def open_form(page, job=None):
    """If the page is a job-details landing page (Keka, Rippling, Ashby, etc.), click its Apply button. On a careers
    page listing several jobs, clicks the Apply button next to this job's title."""
    fields = read_fields(page)
    real = [f for f in fields if not re.match(r"^(display language|language|search)$", f.get("label", ""), re.I)]
    if len(real) >= 2:
        return
    words = [w for w in re.findall(r"[a-z]{2,}", ((job or {}).get("title") or "").lower()) if w not in ("and", "the", "for")]
    hit = page.evaluate("""([src, words]) => { const rx = new RegExp(src, 'i');
      const vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
      const all = [...document.querySelectorAll('button, input[type=submit], a, [role=button]')].filter(vis)
        .filter(e => rx.test((e.innerText || e.value || '').trim().replace(/\\s+/g, ' ')));
      document.querySelectorAll('[data-kairos-open]').forEach(e => e.removeAttribute('data-kairos-open'));
      if (!all.length) return null;
      const score = e => { let c = e; for (let i = 0; i < 6 && c && (c.innerText || '').length < 60; i++) c = c.parentElement;
        const t = ((c && c.innerText) || '').toLowerCase().slice(0, 400); return words.filter(w => t.includes(w)).length; };
      const best = all.length === 1 ? all[0] : all.map(e => [score(e), e]).sort((a, b) => b[0] - a[0])[0][1];
      best.setAttribute('data-kairos-open', '1'); return true; }""", [OPEN_APPLY.pattern, words])
    if hit:
        press(page, page.locator("[data-kairos-open]").first)
        time.sleep(3.5)


def into_form_frame(page):
    """iCIMS and some ATS embed the form in an iframe: if the page has no form but a frame does, open the frame."""
    try:
        if page.evaluate("document.querySelectorAll('input:not([type=hidden]),textarea,select').length") >= 3:
            return
        best, most = None, 2
        for fr in page.frames[1:]:
            try:
                n = fr.evaluate("document.querySelectorAll('input:not([type=hidden]),textarea,select').length")
            except Exception:
                continue
            if n > most and fr.url.startswith("http"):
                best, most = fr, n
        if best:
            page.goto(best.url, timeout=60000)
            time.sleep(3)
            open_form(page)
    except Exception:
        pass


def upload_cv_first(page, cv_pdf, used) -> bool:
    """Upload the CV before filling text fields so ATS resume-parsers autofill first without clobbering our edits."""
    if any(u["a"] == cv_pdf.name for u in used):
        return False
    for f in read_fields(page):
        if f["kind"] != "file" or f.get("value"):
            continue
        label = f.get("label") or ""
        if re.search(r"cover|photo|picture|transcript|portfolio|sample|writing", label, re.I):
            continue
        try:
            page.locator(f'[data-jobs-idx="{f["idx"]}"]').first.set_input_files({"name": Path(cv_pdf).name, "mimeType": "application/pdf", "buffer": Path(cv_pdf).read_bytes()})
            used.append({"q": (label or "Resume")[:90], "a": cv_pdf.name, "src": "rules"})
            time.sleep(3.5)                               # let ATS resume parser populate fields
            return True
        except Exception:
            continue
    return False


CANONICAL = {  # what to ask the answer ladder for each classified intent
    "first_name": "first name", "last_name": "last name", "full_name": "full name", "email": "email",
    "phone": "phone", "linkedin": "linkedin", "portfolio": "portfolio", "github": "github",
    "current_company": "current company", "current_title": "current title", "notice_period": "notice period",
    "relocation": "willing to relocate", "how_heard": "how did you hear about us", "consent": "i agree",
    "previously_employed": "have you ever been employed here", "age_check": "are you over 18",
}
CURRENCY = {"INR": ["Indian Rupee", "INR", "Rupee", "₹"], "USD": ["US Dollar", "USD", "$"], "GBP": ["British Pound", "GBP", "£"],
            "EUR": ["Euro", "EUR", "€"], "AED": ["UAE Dirham", "AED", "Dirham"], "SGD": ["Singapore Dollar", "SGD"]}


def value_for(c, f, con, profile, cv_text, job, options):
    """-> (value, source) for a classified field. Binding facts come from the profile, never from a model."""
    intent, side, ans = c["intent"], c["side"], profile["answers"]
    question = f"{f.get('label') or ''} {f.get('context') or ''}".strip()
    if intent == "applied_role":
        title = job.get("title") or "UI/UX Designer"
        if not options:
            return title, "rules"
        words = set(re.findall(r"[a-z]{2,}", title.lower().replace("/", " "))) - {"senior", "junior", "lead", "sr", "jr", "and", "the"}
        scored = sorted(((len(words & set(re.findall(r"[a-z]{2,}", o.lower().replace("/", " ")))), o) for o in options), reverse=True)
        if scored and scored[0][0]:
            return scored[0][1], "rules"
        for want in ("ui/ux", "product design", "ux", "ui", "graphic design", "designer", "design"):
            hit = next((o for o in options if want in o.lower()), None)
            if hit:
                return hit, "rules"
        return None, "rules"
    if intent == "pay_fixed":
        return str(ans.get("current_fixed_inr") or ans.get("current_ctc_inr") or ""), "rules"
    if intent == "pay_variable":
        return str(ans.get("current_bonus_inr") or "0"), "rules"
    if intent == "pay_equity":
        return "0", "rules"
    if intent in ("pay_amount", "pay_currency", "pay_frequency"):
        if side == "expected":
            pay = answer.expected_pay(profile, job)
            amount, cur, per = pay["amount"], pay["currency"], pay["per"]
        else:
            amount, cur, per = int(ans["current_ctc_inr"]), "INR", "year"
        if intent == "pay_amount":
            return str(amount), "rules"
        wanted = CURRENCY[cur] if intent == "pay_currency" else (
            ["Yearly", "Annually", "Annual", "Per year", "Year"] if per == "year" else ["Monthly", "Per month", "Month"])
        for w in wanted:
            hit = next((o for o in options or [] if w.lower() in o.lower()), None)
            if hit:
                return hit, "rules"
        return (wanted[0] if not options else None), "rules"
    if intent == "phone_country":
        exact = next((o for o in options or [] if o.strip() in ("+91", "91", "IN +91", "+91 India")), None)
        return (exact or answer.pick(options, "India") or answer.pick(options, "+91") or "India (+91)"), "rules"
    if intent in ("city", "location"):
        if re.search(r"country", question, re.I) and not re.search(r"city", question, re.I):
            return ans.get("country", "India"), "rules"
        city_only = ans.get("city_only") or profile["identity"]["city"]
        if options:
            hit = answer.pick(options, city_only) or (answer.pick(options, "Bangalore") if city_only == "Bengaluru" else None)
            return (hit or city_only), "rules"      # no match in a typeahead list: type it and pick the suggestion
        return (ans.get("city_full") or ans.get("city") or city_only), "rules"
    if intent == "country":
        val = ans.get("country", "India")
        return (answer.pick(options, val) if options else val), "rules"
    if intent in ("address", "address2", "postal_code", "state"):
        return {"address": ans.get("address"), "address2": None, "postal_code": ans.get("postal_code"),
                "state": ans.get("state")}[intent], "rules"
    if intent == "school_board":
        lab = f"{f.get('label') or ''} {question}"
        if re.search(r"12th|xii|hsc|senior", lab, re.I) and not re.search(r"10th|\bx\b|ssc|matric", lab, re.I):
            return None, "parked"                    # 12th board not on file
        m = re.search(r"\(([A-Z]{3,5})\)", ans.get("school_10th") or "")
        return (m.group(1) if m else None), "rules"
    if intent == "middle_name" or intent == "post_graduation" or intent == "not_a_field":
        return None, "rules"                     # none; left empty (parked only if the form insists)
    if intent == "skills":
        skills = profile["pitch"]["key_skills"]
        lab = (f.get("label") or "").lower()
        part = skills[8:16] if "second" in lab else skills[16:] if re.search(r"other|additional", lab) else skills[:8]
        return ", ".join(part or skills[:8]), "rules"
    if intent.startswith("education_"):
        return ans.get(intent), "rules"
    if intent == "school_marks":
        lab = f"{f.get('label') or ''} {question}".lower()
        key = "marks_12th" if re.search(r"12th|xii|hsc|intermediate|senior secondary", lab) else "marks_10th"
        return (ans.get(key) or None), ("rules" if ans.get(key) else "parked")
    if intent == "start_date":                      # earliest start = today + notice days
        import datetime
        days = int(str(ans.get("notice_period_days") or 60))
        when = datetime.date.today() + datetime.timedelta(days=days)
        if options:
            for o in options:
                if re.search(rf"\b{days}\b|{days // 30} months?|1\s*-\s*2 months?|within 2 months", o, re.I):
                    return o, "rules"
            return None, "parked"
        if f.get("type") == "date":
            return when.isoformat(), "rules"
        if re.search(r"date|dd|mm", f"{f.get('label') or ''} {f.get('placeholder') or ''}", re.I):
            return when.strftime("%d/%m/%Y"), "rules"
        return f"In {days} days ({when.strftime('%d %b %Y')}), after my notice period", "rules"
    if intent == "date_of_birth":
        dob = ans.get("date_of_birth")             # stored as YYYY-MM-DD
        if not dob:
            return None, "parked"
        y, m, d = dob.split("-")
        return (dob if f.get("type") == "date" else f"{d}/{m}/{y}"), "rules"
    q = question if re.match(r"\s*(are|have|do|did|is|will|can) (you|your)\b", question, re.I) else CANONICAL.get(intent, question)  # a yes/no keeps its words
    unit = re.sub(r"\(?\b(in|of)\s+(years?|yrs|months?)\b\)?", "", f.get("label") or "", flags=re.I)   # "(in years)" is a unit, not a skill
    unit = re.sub(r"\bof\s+(?:(?:total|overall|work|professional|relevant)\s+)*experience\b", "", unit, flags=re.I)   # "years of experience" names no skill (8 Dec: answered 0)
    if intent == "years_experience" and not re.search(r"\b(in|with|of)\s+\w", unit, re.I):
        q = "total years of experience"            # bare "Experience" box: the total, not a story
    elif intent == "years_experience":
        skill = re.split(r"\b(?:in|with|of|on)\s+", unit, maxsplit=1, flags=re.I)[-1].strip(" *?:()")
        q = f"How many years of experience do you have with {skill}?"   # a number, never a story (6 Dec)
    kind = f.get("kind", "text")
    if intent == "open_question" and kind == "text" and not options and len(question) < 45 and "?" not in question:
        row = con.execute("SELECT answer FROM qa_memory WHERE fingerprint=?", (answer.fingerprint(question),)).fetchone()
        if row and row["answer"]:
            return row["answer"], "memory"         # answered on the dashboard's "Need more info" (7 Dec)
        from engine.apply import coach
        coach.escalate(job, question, kind, None, None, "a short box Kairos does not know; never guessed")
        return None, "parked"                    # short factual box the classifier does not know: never let a model guess
    return answer.resolve(con, profile, cv_text, job, q, "select" if options else kind, options)


def open_options(page, sel):
    page.keyboard.press("Escape")                   # close any list still open, so its options are not read as ours
    time.sleep(0.3)
    click_field(page, sel)
    time.sleep(0.9)
    opts = page.evaluate("""() => [...document.querySelectorAll('[role=option]')]
      .filter(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; })
      .map(e => (e.innerText || '').trim()).filter(Boolean).slice(0, 80)""")
    return opts or None


def click_field(page, sel):
    """A sticky header or a floating label sits over the box on Angular/MUI forms: centre it, then click through."""
    el = page.locator(sel).first
    el.evaluate("e => e.scrollIntoView({block: 'center'})")
    try:
        el.click(timeout=3000)
    except Exception:
        el.click(force=True, timeout=3000)


def option_matching(page, value):
    """The open list's entry for this value: same text first, then one that starts with it (\"Bengaluru\" / \"Bengaluru, KA\")."""
    v = re.escape(str(value).split(",")[0].strip())
    for rx in (rf"^\s*{re.escape(str(value))}\s*$", rf"^\s*{v}\s*$", rf"^\s*{v}\b"):
        hit = page.locator("[role=option]:visible", has_text=re.compile(rx, re.I)).first
        if hit.count():
            return hit
    return None


def pick_suggestion(page, typed):
    """Any autocomplete list that appears after typing: click the entry that starts like what was typed."""
    time.sleep(1.4)
    first = re.escape(str(typed).split(",")[0].strip())
    for loc in (page.locator("[role=option]"), page.locator("ul li")):
        hit = loc.filter(has_text=re.compile(first, re.I)).first
        try:
            if hit.count() and hit.is_visible():
                hit.click()
                time.sleep(0.4)
                return True
        except Exception:
            continue
    return False


def put(page, f, sel, value, options):
    """One handler per kind of widget, the same on every site."""
    kind, el = f["kind"], page.locator(sel).first
    if kind in ("select", "multiselect"):
        el.select_option(label=value)
    elif kind in ("radio", "checkboxes") or (kind == "checkbox" and f.get("options")):
        box = page.locator(f'input[name="{f["name"]}"]') if f.get("name") else el
        for i in range(box.count()):
            opt = box.nth(i)
            oid = opt.get_attribute("id")
            text = page.locator(f'label[for="{oid}"]').first.inner_text() if oid else ""
            if text.strip().lower() == str(value).strip().lower():
                opt.check(force=True)
                break
    elif kind == "checkbox":
        if str(value).lower() in ("yes", "true"):
            el.check(force=True)
    elif kind == "radiogroup":
        page.locator(f"{sel} [role=radio]", has_text=str(value)).first.click()
    elif kind == "combobox" and options and option_matching(page, value):
        option_matching(page, value).click()
        time.sleep(0.4)
    else:
        try:
            el.click(timeout=3000)
            if el.evaluate("e => e.tagName === 'INPUT' || e.tagName === 'TEXTAREA'"):
                el.fill("", timeout=3000)
            # Type only into a box that really has focus: on Keka a select2 <span> took the click, focus stayed on
            # Last Name and phone fields stayed confused if select2 span captured click without moving focus.
            if not el.evaluate("""e => { const a = document.activeElement; if (!a) return false;
                    const editable = a.tagName === 'INPUT' || a.tagName === 'TEXTAREA' || a.isContentEditable;
                    return editable && (a === e || e.contains(a) || a.closest('.select2-container, [role=listbox], [role=dialog]') !== null); }"""):
                if not el.evaluate("e => e.tagName === 'INPUT' || e.tagName === 'TEXTAREA' || e.isContentEditable"):
                    return                                  # a display element, not a field: nothing to type into
                raise RuntimeError("field did not take focus")
            page.keyboard.insert_text(str(value))
        except Exception:
            # covered or unusual input (PyjamaHR and friends): set the value the way React expects, then fire events
            el.evaluate("""(e, v) => { const proto = e.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
                Object.getOwnPropertyDescriptor(proto, 'value').set.call(e, v);
                e.dispatchEvent(new Event('input', {bubbles: true})); e.dispatchEvent(new Event('change', {bubbles: true}));
                e.dispatchEvent(new Event('blur', {bubbles: true})); }""", str(value))
        if kind == "combobox" or f.get("intent") in ("city", "location") or el.get_attribute("aria-autocomplete") not in (None, "none"):
            pick_suggestion(page, value)


GOOGLE = re.compile(r"(continue|sign in|log in|apply|sign up) with google", re.I)
CREATE = re.compile(r"^\s*(create (an )?account|sign up|register|new user|don.t have an account)", re.I)
ACCOUNT_SUBMIT = re.compile(r"^\s*(create account|sign up|register|continue|submit|next|sign in|log in)\s*$", re.I)


def portal_password():
    """Optional portal password stored in the macOS Keychain, never hardcoded in files."""
    import subprocess
    out = subprocess.run(["security", "find-generic-password", "-s", "find-anything-job-portals", "-w"],
                         capture_output=True, text=True)
    return out.stdout.strip() or None


def account_step(page, profile, used):
    """Company portal wants an account: Google sign-in first (the dedicated Chrome is signed in), else sign up."""
    g = button(page, GOOGLE, "button, a, div[role=button], span")
    if g:
        from engine.apply import chrome
        try:
            page.evaluate(chrome.CATCH_OPEN)
            page.evaluate("window.__kairosOpen = null")
        except Exception:
            pass
        g.click()
        time.sleep(2.5)
        try:
            popup = page.evaluate("window.__kairosOpen")
        except Exception:
            popup = None                        # the page navigated: same-tab Google flow
        if not popup:
            time.sleep(4)
            used.append({"q": "account", "a": "signed in with Google", "src": "rules"})
            return "google"
        # Google wanted a popup window that could pull desktop focus, so sign up with the portal password instead
        page.evaluate("window.__kairosOpen = null")
    pw = portal_password()
    if not pw:
        return None
    if not page.locator("input[type=password]").count():
        link = button(page, CREATE, "a, button, span, div[role=button]")
        if not link:
            return None
        link.click()
        time.sleep(3)
    if not page.locator("input[type=password]").count():
        return None
    email = profile["identity"]["email"]
    for box in page.locator("input[type=email], input[name*=email i], input[id*=email i], input[autocomplete=email]").all():
        if box.is_visible():
            box.fill(email)
    for box in page.locator("input[type=password]").all():
        if box.is_visible():
            box.fill(pw)
    for c in page.locator("input[type=checkbox]").all():
        try:
            if c.is_visible() and not c.is_checked():
                c.check(force=True)
        except Exception:
            pass
    b = button(page, ACCOUNT_SUBMIT)
    if b:
        b.click()
        time.sleep(5)
    used.append({"q": "account", "a": f"created with {email} and the general portal password", "src": "rules"})
    if re.search(r"verify (your )?email|verification (link|code|email)|check your (email|inbox)", page_text(page), re.I):
        return "verify-email"
    return "created"


def note_captcha(page, job, missing):
    """CAPTCHA forms are filled completely and left open for the user to press Submit; this logs them."""
    try:
        with (db.DATA / "captcha_pending.md").open("a") as f:
            f.write(f"- {db.now()[:16]} | {job.get('company', '')} | {job.get('title', '')} | {page.url}"
                    + (f" | not filled: {'; '.join(missing[:3])}" if missing else "") + "\n")
    except OSError:
        pass


def generic_fixes(page, used):
    """Rules that hold on every site: hidden dial-code dropdowns -> +91, one-choice required dropdowns, consent boxes."""
    done = page.evaluate("""(within) => { const out=[];
      const roots = within ? [...document.querySelectorAll(within)] : [document]; const walk=r=>{ for (const e of r.querySelectorAll('*')) if (e.shadowRoot) { roots.push(e.shadowRoot); walk(e.shadowRoot); } }; walk(document);
      const all = sel => roots.flatMap(r => [...r.querySelectorAll(sel)]);
      for (const s of all('select')) {
        const opts=[...s.options].map(o=>o.text.trim()).filter(Boolean);
        if (opts.length>20 && opts.filter(o=>/^\\+\\d/.test(o)).length>0.8*opts.length && !/\\+91/.test(s.options[s.selectedIndex]?.text||'')) {
          const o=[...s.options].find(o=>o.text.trim()==='+91'); if (o) { s.value=o.value; s.dispatchEvent(new Event('change',{bubbles:true})); out.push('dial code +91'); } continue; }
        const real=[...s.options].filter(o=>o.value && !/^(select|choose|--)/i.test(o.text.trim()));
        if (real.length===1 && (!s.value || /^(select|choose)/i.test(s.options[s.selectedIndex]?.text||''))) {
          s.value=real[0].value; s.dispatchEvent(new Event('change',{bubbles:true})); out.push('only choice: '+real[0].text.trim()); } }
      for (const c of all('input[type=checkbox]:not([aria-hidden=true]), [role=checkbox]')) {
        const t=((c.closest('label,div')||c.parentElement).innerText||'');
        const off = c.getAttribute('role')==='checkbox' ? c.getAttribute('aria-checked')!=='true' : !c.checked;
        if (off && /privacy|consent|terms|i agree|i accept|acknowledge/i.test(t) && t.length<400) { c.click(); out.push('consent ticked'); } }
      return out; }""", getattr(page, "_jobs_within", None))
    for d in done:
        used.append({"q": "form rule", "a": d, "src": "rules"})


def fill(page, con, profile, cv_text, cv_pdf, job, used) -> list:
    """Classify every field (field_classifier), get its value, fill it with the widget handler. Same for every site."""
    missing, seen = [], set()
    upload_cv_first(page, cv_pdf, used)
    generic_fixes(page, used)
    for f in read_fields(page):
        if f.get("secret"):
            continue
        sel = f'[data-jobs-idx="{f["idx"]}"]'
        c = classify(f)
        f["intent"] = c["intent"]
        key = (c["intent"], c["side"], f.get("label"))
        if f["kind"] == "toggle" and key in seen:
            continue
        seen.add(key)
        if f["kind"] == "file":
            if not f.get("value") and f.get("required") and c["intent"] != "resume_file":
                missing.append(f"{f.get('label') or 'file'} (file upload needed)")
            continue
        if f.get("value") not in ("", None, [], "no", "-") and f["kind"] not in ("checkbox",) and c["intent"] != "phone_country":
            continue
        if c["intent"] == "phone_country" and "+91" in str(f.get("value")):
            continue
        if c["intent"] in ("resume", "cover_letter") and f["kind"] != "textarea":
            continue
        if not (f.get("label") or f.get("context")) and c["intent"] == "open_question":
            continue
        if c["intent"] == "phone_country" and f["kind"] == "select" and str(f.get("value") or "").strip() == "+91":
            continue
        try:
            options = f.get("options")
            if f["kind"] == "combobox":
                options = open_options(page, sel)
            value, src = value_for(c, f, con, profile, cv_text, job, options)
            if not value:
                if f.get("required"):
                    missing.append((f.get("label") or f.get("context"))[:80])
                    if src != "parked" and (f.get("label") or f.get("context")):   # resolve() escalates its own parks
                        from engine.apply import coach
                        coach.escalate(job, (f.get("label") or f.get("context"))[:300], f["kind"], options, None,
                                       "required field Kairos has no answer for")
                if f["kind"] == "combobox":
                    page.keyboard.press("Escape")
                continue
            if c["intent"] == "phone" and any(x.get("intent") == "phone_country" for x in used):
                value = re.sub(r"^\+?91\s*", "", str(value))
            elif c["intent"] == "phone" and el_has_flag(page, sel):
                value = "+91 " + re.sub(r"^\+?91\s*", "", str(value))
            put(page, f, sel, value, options)
            used.append({"q": (f.get("label") or f.get("context"))[:90], "a": str(value)[:120], "src": src,
                         "intent": c["intent"], "how": c["how"]})
            time.sleep(0.3)
        except Exception as exc:
            if f.get("required"):                   # an optional box that will not take input (footer newsletter) never blocks
                missing.append(f"{(f.get('label') or '')[:60]} ({type(exc).__name__})")
    return missing


def el_has_flag(page, sel) -> bool:
    """A phone box with an inline country picker (flag button) wants the number with +91."""
    try:
        return page.locator(sel).first.evaluate("""e => { let n = e;
          for (let i = 0; i < 3 && n.parentElement; i++) { n = n.parentElement;
            if (n.querySelector('input:not([type=hidden]):not([type=tel]):not([type=phone]), textarea') && i > 0) break;
            if (n.querySelector('button, [class*=flag i], [class*=iti], [class*=country i]')) return true; }
          return false; }""")
    except Exception:
        return False


COOKIE = re.compile(r"^\s*(accept( all)?( cookies)?|allow( all)?( cookies)?|i accept|got it|ok(ay)?|agree( and close)?)\s*$", re.I)


def clear_overlays(page):
    """Cookie and consent banners sit over the form and swallow clicks: accept them."""
    b = button(page, COOKIE, "button, a[role=button], [role=button]")
    if b:
        try:
            b.click(timeout=2000)
            time.sleep(0.5)
        except Exception:
            pass


def press(page, b, follow=True):
    """Click that survives overlays and off-screen buttons: normal click, then clear banners and scroll, then a DOM click.
    A button that opens a new window is followed in this same background tab (no popup, desktop stays put)."""
    from engine.apply import chrome
    try:
        page.evaluate(chrome.CATCH_OPEN)              # also on pages opened before the hook existed
    except Exception:
        pass
    _press(page, b)
    time.sleep(1.2)
    if follow:
        chrome.follow_popup(page)
    else:
        try:
            page.evaluate("window.__kairosOpen = null")   # a share/social link the Submit click set off: ignore it
        except Exception:
            pass


def _press(page, b):
    try:
        b.click()
        return
    except Exception:
        pass
    clear_overlays(page)
    try:
        b.scroll_into_view_if_needed(timeout=2000)
        b.click(timeout=3000)
        return
    except Exception:
        pass
    b.evaluate("e => e.click()")


def button(page, pattern, selector="button, input[type=submit], a[role=button]"):
    for b in page.locator(selector).all():
        try:
            if b.is_visible() and pattern.search((b.inner_text() or b.get_attribute("value") or "").strip()):
                return b
        except Exception:
            continue
    return None


def submit_button(page):
    """The form's own submit control, wherever and however it is built ('SUBMIT NOW', 'Submit Application →', a div)."""
    try:
        return page.locator("[data-kairos-submit]").first if page.evaluate(SUBMIT_JS) else None
    except Exception:
        return None


def repair_invalid(page, profile, used) -> list:
    """Fields the browser itself would refuse (its warning is a tooltip, not page text, so a submit just does nothing).
    Link boxes get LinkedIn + portfolio; anything else is named so the reason is not 'no confirmation' (Polopan, 6 Dec)."""
    try:
        bad = page.evaluate(INVALID_JS)
    except Exception:
        return []
    ident, left = profile.get("identity", {}), []
    for b in bad:
        hint = f"{b['label']} {b['placeholder']}"
        if b["type"] in ("text", "url", "textarea") and LINKS.search(hint):
            val = ident.get("linkedin") if re.search(r"linkedin", hint, re.I) and not re.search(r"github|portfolio|behance", hint, re.I) \
                else " · ".join(x for x in (ident.get("linkedin"), ident.get("portfolio")) if x)
            if b["type"] == "url":
                val = ident.get("portfolio") or ident.get("linkedin")
            el = page.locator(f'[data-kairos-invalid="{b["i"]}"]').first
            try:
                el.fill(val, timeout=4000)
                used.append({"q": hint.strip()[:90], "a": val[:120], "src": "rules", "intent": "links", "how": "browser validation"})
                continue
            except Exception:
                pass
        left.append(f"{(b['label'] or b['placeholder'] or b['type'])[:60]} ({b['msg'][:40]})")
    return left


def confirmed(page, before_url, before_n):
    """After Submit: True on a thank-you message or success address; a reason string when the form simply closed with
    no error; None when it still looks unsent. Polls for 18 s: many sites post first and show the message later."""
    for _ in range(18):
        time.sleep(1)
        try:
            text = page_text(page) + " ".join(f.evaluate("document.body ? document.body.innerText : ''")
                                              for f in page.frames[1:] if f.url.startswith("http"))
        except Exception:
            continue                                   # mid-navigation
        try:
            text += " " + (page.evaluate("window.__kairosSeen || ''") or "")   # a toast that came and went
        except Exception:
            pass
        if DONE.search(text):
            return True
        if page.url != before_url and re.search(r"thank|success|confirm|applied|submitted|complete", page.url, re.I):
            return True
    try:
        same_site = re.sub(r"^https?://(www\.)?([^/]+).*", r"\2", page.url) == re.sub(r"^https?://(www\.)?([^/]+).*", r"\2", before_url)
        gone = same_site and before_n >= 3 and page.evaluate(FILLED_JS) <= 1 and not page.evaluate(ERRORS_JS)
    except Exception:
        gone = False
    return "form cleared or closed after Submit, no error shown" if gone else None


def page_text(page) -> str:
    """Visible text including any open shadow roots (Manatal puts its confirmation in a shadow root)."""
    return page.evaluate("""() => { let out = document.body.innerText || '';
      const walk = r => { for (const e of r.querySelectorAll('*')) if (e.shadowRoot) { out += ' ' + (e.shadowRoot.textContent || ''); walk(e.shadowRoot); } };
      walk(document); return out; }""")


def apply(page, con, profile, cv_text, cv_pdf, job, used, submit=True) -> tuple[str, str]:
    """-> (result, why). result: sent | stuck | prepared | skipped. A form already sent or waiting at a CAPTCHA is not
    opened again."""
    from engine.apply import chrome
    start = page.url
    done = chrome.form_done(start)
    if done and submit:
        return "skipped", f"same form handled before ({done}), not opened again"
    result, why = _apply(page, con, profile, cv_text, cv_pdf, job, used, submit)
    if result != "sent" and not job.get("no_email") and re.search(r"no application form|no submit button|not a job|no apply", why or ""):
        try:                                       # handle careers pages that say "mail your CV to hr@..."
            mailto = page.evaluate("() => [...document.querySelectorAll('a[href^=\"mailto:\" i]')].map(a => a.href.slice(7).split('?')[0]).join(' ')")
            to = mailer.hiring_email(f"{page_text(page)} hiring {mailto}")
        except Exception:
            to = None
        if to and submit:
            result, why = mailer.apply_by_email(page.context, profile, job, to)
        elif to:
            why = f"{why}; would email {to}"
    if submit and result in ("sent", "stuck") and "CAPTCHA" not in (why or ""):
        for u in {start, page.url}:
            chrome.remember_form(u, result, job)
    return result, why


def _apply(page, con, profile, cv_text, cv_pdf, job, used, submit=True) -> tuple[str, str]:
    page.set_default_timeout(6000)                 # a hidden or covered field must not cost 30 s
    clear_overlays(page)
    open_form(page, job)
    into_form_frame(page)
    blocker = detect_blocker(page, read_fields(page))
    if blocker and re.search(r"login|account", blocker):
        how = account_step(page, profile, used)
        if not how:
            return "stuck", blocker + " (no Google sign-in or sign-up found)"
        if how == "verify-email":
            return "stuck", "account created; the site wants the email verified first"
        time.sleep(3)
        open_form(page, job)
        blocker = detect_blocker(page, read_fields(page))
    if blocker and "captcha" in blocker:
        missing = fill(page, con, profile, cv_text, cv_pdf, job, used)
        note_captcha(page, job, missing)
        return "stuck", "CAPTCHA: everything filled, tab left open, press Submit" + (f" (also: {'; '.join(missing[:2])})" if missing else "")
    if blocker:
        return ("skipped" if re.search(r"not a job|no application form|search page", blocker) else "stuck"), blocker
    for _ in range(6):
        missing = fill(page, con, profile, cv_text, cv_pdf, job, used)
        if missing:
            return "stuck", "needs you: " + "; ".join(missing[:3])
        sub, nxt = submit_button(page), button(page, NEXT)
        if sub and not nxt:
            if not submit:
                return "prepared", "filled, not sent"
            blocked = repair_invalid(page, profile, used)
            if blocked:
                return "stuck", "needs you: " + "; ".join(blocked[:3])
            sub = submit_button(page) or sub
            for attempt in range(2):
                before_url, before_n = page.url, page.evaluate(FILLED_JS)
                try:
                    page.evaluate(WATCH_JS)
                except Exception:
                    pass
                press(page, sub, follow=False)
                verdict = confirmed(page, before_url, before_n)
                if verdict:
                    return "sent", ("" if verdict is True else verdict)
                errors = page.evaluate(ERRORS_JS)
                if not errors or attempt:
                    break
                missing = fill(page, con, profile, cv_text, cv_pdf, job, used)   # the site flagged fields: fill them, press again
                if missing:
                    return "stuck", "needs you: " + "; ".join(missing[:3])
                sub = submit_button(page)
                if not sub:
                    break
            errors = page.evaluate(ERRORS_JS)
            return "stuck", "submitted but no confirmation" + (": " + "; ".join(errors) if errors else "")
        if nxt:
            press(page, nxt)
            time.sleep(3)
            continue
        return "stuck", "no submit button found"
    return "stuck", "too many pages"
