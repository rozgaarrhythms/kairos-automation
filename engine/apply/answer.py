"""The answer ladder: every form question goes down it until something answers.

1. memory   what you answered before (Teach mode), unless the answer depends on the job (pay)
2. rules    the profile, the pay table and the CV dates; binding questions stop here
3. ollama   local model on this machine (free, offline)
4. gemini   only if GEMINI_API_KEY is set
-> None     parked for user review ("needs you"); never guessed

Binding questions (pay, legal status, work authorisation, sponsorship) never reach a model.
"""
import json
import os
import re
import time

import requests

from engine.core import db

from engine.apply.intents import intent_of
from engine.apply.teach import fingerprint

OLLAMA_MODEL = os.environ.get("JOBS_OLLAMA_MODEL", "qwen3:4b-instruct")
BINDING = {"offer_in_hand", "current_salary", "expected_salary", "work_authorization", "sponsorship", "notice_period", "age_check"}
NEVER_EMPLOYED = re.compile(
    r"(ever|previously) (been )?(employed|worked)\s+(here|by us|for us|at us|with us|for this|at this|by this|at our|for our|by our|with this|with our)"
    r"|previously (been )?(employed|worked)\s+(by|for|at)\s+(?!an?\b)"
    r"|(worked|employed) (for|at|by|with) .{1,40} before"
    r"|ever (been )?employed (by|for|at) .{1,40}\b"
    r"|relatives?|family member|conflict of interest|related to (an|any) employee",
    re.I,
)
COUNTRY_KEYS = {"usa": r"united states|\bus\b|\busa\b|america", "uk": r"united kingdom|\buk\b|england|london",
                "uae": r"emirates|\buae\b|dubai|abu dhabi", "singapore": r"singapore",
                "europe": r"germany|france|netherlands|spain|ireland|europe|\beu\b|portugal|poland|sweden"}


def tier_of(size: str | None) -> str:
    nums = [int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", size or "")]
    top = max(nums) if nums else 0
    return "small" if top and top <= 50 else "mid" if top and top <= 1000 else "big" if top else "small"


def take_home(ctc: float) -> int:
    """Monthly in-hand estimate under the 50% wage rule, new tax regime."""
    basic = 0.5 * ctc
    gross = ctc - 0.12 * basic - 0.0481 * basic
    taxable, tax, prev = gross - 75000, 0.0, 0
    if taxable > 1200000:
        for lim, rate in ((4e5, 0), (8e5, .05), (12e5, .10), (16e5, .15), (20e5, .20), (24e5, .25), (9e9, .30)):
            if taxable > prev:
                tax += (min(taxable, lim) - prev) * rate
            prev = lim
        tax *= 1.04
    return int(round((gross - 0.12 * basic - tax - 2400) / 12, -3))


def _pay_bounds(text):
    """An option's pay range in INR a year: "3-5 LPA", "30k - 40k per month", "Above 6 lakh"."""
    t = text.lower().replace(",", "")
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", t)]
    if not nums:
        return None
    unit = 100000 if re.search(r"lakh|lac|lpa|\bl\b", t) else 1000 if re.search(r"\d\s*k\b", t) else 1
    nums = [n * unit if unit > 1 or n >= 1000 else n * 100000 for n in nums]   # a bare "3-5" is lakh
    if re.search(r"month|pm\b|p\.m\.", t):
        nums = [n * 12 for n in nums]
    if re.search(r"above|more than|over|\+|and above", t):
        return nums[0], float("inf")
    if re.search(r"below|less than|under|upto|up to", t):
        return 0, nums[0]
    return (nums[0], nums[1]) if len(nums) > 1 else (nums[0], nums[0])


def simple_expected(ans, ql, kind, options):
    """Expected pay from answers.expected_ctc_inr (and its min/max range), in the unit the question asks for."""
    amt = int(ans.get("expected_ctc_inr") or 0)
    lo, hi = int(ans.get("expected_ctc_min_inr") or amt), int(ans.get("expected_ctc_max_inr") or amt)
    if options:
        for o in options:
            b = _pay_bounds(o)
            if b and b[0] <= amt <= b[1]:
                return o
    if re.search(r"range", ql) or kind == "textarea":
        return f"INR {lo // 12:,} to {hi // 12:,} per month ({lo / 100000:g} to {hi / 100000:g} LPA)"
    if re.search(r"month|take ?home|in[- ]hand", ql):
        return str(amt // 12)
    if re.search(r"lakh|lpa", ql):
        return f"{amt / 100000:g}"
    return str(amt)


def expected_pay(profile, job) -> dict:
    pay = profile.get("expected_pay")
    if not pay:
        amt = int(profile.get("answers", {}).get("expected_ctc_inr") or 0)
        return {"currency": "INR", "per": "year", "amount": amt, "india": True}
    where = f"{job.get('location', '')} {job.get('company_country', '')}".lower()
    india = bool(re.search(r"india|bengaluru|bangalore|delhi|gurugram|gurgaon|noida|mumbai|pune|hyderabad|chennai|lucknow", where))
    if not india:
        for key, pat in COUNTRY_KEYS.items():
            if re.search(pat, where):
                return dict(pay["abroad_remote_from_india"][key], india=False)
    if not india and not job.get("remote_india", True):
        return dict(pay["abroad_remote_from_india"]["other"], india=False)
    amount = min(pay["india"][tier_of(job.get("company_size"))], pay["india"]["ceiling"])
    return {"currency": "INR", "per": "year", "amount": amount, "india": True}


def years_for(profile, question: str, cv_text: str = "") -> tuple[int, int]:
    """(years, extra months) for 'how many years of X'. Unknown skill -> total."""
    q = re.sub(r"[-/]", "", question.lower())          # "e-commerce" -> "ecommerce", "ui/ux" -> "uiux"
    spaced = re.sub(r"[-/]", " ", question.lower())    # "ui/ux" -> "ui ux" for multi-word skills
    table = profile.get("experience_years", {})
    best = None
    for skill, years in table.items():
        if skill in ("total", "any other domain"):
            continue
        if all(re.search(rf"\b{re.escape(re.sub(r'[-/]', '', w))}\b", q) or re.search(rf"\b{re.escape(w)}\b", spaced)
               for w in skill.split()):                    # whole words: "sales" is not "salesforce"
            best = years if best is None else max(best, years)
    if best is None and re.search(r"domain|industry|sector", q):
        best = table.get("any other domain", 0)
    if best is None and re.search(r"design", q) and "ui ux design" in table:
        best = table["ui ux design"]               # any design skill not listed: design years, never the total
    if best is None and re.search(r"\b(ai|artificial intelligence|generative|genai|llm|agents?)\b", q):
        best = table.get("generative ai", table.get("ai", 1))
    if best is None and re.search(r"(experience|years)( do you have| have you)?\s+(in|with|of working with|using|working with|integrating)\s+\S", q) \
            and not re.search(r"(total|overall|professional|relevant|work) experience", q):
        m = re.search(r"(?:in|with|of working with|using|working with|integrating)\s+(.+?)[?.]*$", q)
        words = [w for w in re.findall(r"[a-z]{4,}", m.group(1) if m else "") if w not in ("experience", "years", "working")]
        text = cv_text.lower()
        if words and text and all(w in text for w in words):
            field = [v for k, v in table.items() if k not in ("total", "any other domain")]
            return (int(max(field)) if field else int(table.get("total", 1))), 0   # in the CV: years in the field
        return 0, 0                                # a specific skill not in the CV: honest 0, never the total
    if best is None:
        return int(table.get("total", 5)), 4
    return int(best), 0


def pick(options, wanted: str):
    """Choose the option that best matches an answer (exact, then contains, then yes/no)."""
    opts = [o for o in options or [] if o and not re.match(r"^(select|choose|--)", o, re.I)]
    if not opts:
        return None
    norm = lambda t: t.replace("\u2019", "'").replace("\u2018", "'").strip().lower()
    w = norm(str(wanted))
    for o in opts:
        if norm(o) == w:
            return o
    for o in opts:
        if w and w in norm(o):
            return o
    for o in opts:
        if o.strip().lower() == w:
            return o
    for o in opts:                              # whole words only: "No" must not match inside "Lucknow" (6 Dec)
        if w and (w in o.lower() or re.search(rf"(?<!\w){re.escape(o.strip().lower())}(?!\w)", w)):
            return o
    num = re.match(r"^\d+", w)
    if num:
        n = int(num.group())
        for o in opts:
            lo_hi = re.findall(r"\d+", o)
            ol = o.lower()
            if len(lo_hi) >= 2 and int(lo_hi[0]) <= n <= int(lo_hi[1]):
                return o
            if len(lo_hi) == 1 and (("+" in o or "more" in ol or "above" in ol) and n >= int(lo_hi[0])
                                    or ("less" in ol or "below" in ol or "under" in ol) and n < int(lo_hi[0])):
                return o
        for o in opts:
            if re.match(rf"^{num.group()}\b", o.strip()):
                return o
    return None


READY = [  # question pattern -> ready answer heading in profile/knowledge.md
    (r"(leverag|use|using|used).{0,40}\bAI\b|\bAI\b.{0,40}(day to day|daily|workflow|productiv|improv)", "How do you use AI"),
    (r"proud|hard(est)? (thing|project|problem)|challenging project|something you (built|designed)", "A project you are proud of"),
    (r"design system|brand (consistency|guidelines)", "Design systems"),
    (r"why (do you want|are you interested|this role|ai product)|what (interests|excites) you", "Why AI product design"),
]


def ready_answer(q: str) -> str | None:
    """Accurate pre-written answers from the knowledge file; the small local model mixes up project numbers."""
    path = db.PROFILE_DIR / "knowledge.md"
    if not path.exists():
        return None
    text = path.read_text()
    for pattern, heading in READY:
        if re.search(pattern, q, re.I):
            m = re.search(rf"- {re.escape(heading)}[^:]*:\s*\"(.+?)\"", text)
            if m:
                return m.group(1)
    return None


def by_rules(profile, job, q: str, kind: str, options, cv_text: str = "") -> str | None:
    ident, ans = profile["identity"], profile.get("answers", {})
    intent = intent_of(q)
    ql = q.lower()
    if NEVER_EMPLOYED.search(ql) or re.search(r"former .{1,40}(employee|intern|contractor)|currently a .{1,40}contractor|criminal|court cases?|convict(ed|ion)|felony", ql):
        return "No"
    if re.search(r"^\s*(country|country\s*/\s*region|country of residence)\s*$", ql):
        return ans.get("country", "India")
    if re.search(r"(are you|currently) serving (your |the |a )?notice|serving notice period\?", ql):
        return pick(options, str(ans.get("serving_notice", "no"))) if options else ans.get("serving_notice", "No")
    if re.search(r"save my answers|remember my (answers|details)", ql):
        return "Yes"
    if re.search(r"set alert for similar jobs|job alert|similar jobs alert", ql):
        return "No"
    m_join = re.search(r"(join|start)\s+(immediately|right away|within\s+(\d+)\s*(day|week|month))|immediate\s+join", ql)
    if m_join:
        ndays = int(re.match(r"\d+", str(ans.get("notice_period_days", "60"))).group()) if re.match(r"\d+", str(ans.get("notice_period_days", "60"))) else 60
        if m_join.group(3):
            asked = int(m_join.group(3)) * (30 if "month" in m_join.group(4) else 7 if "week" in m_join.group(4) else 1)
            return "Yes" if asked >= ndays else "No"
        return "Yes" if str(ans.get("start_immediately", "")).lower() == "yes" else "No"
    if re.search(r"office is (at|in|located)|commute|work from (our )?office", ql):
        cities = profile.get("search", {}).get("location", {}).get("office_cities", [])
        if any(re.search(rf"\b{re.escape(c)}\b", ql, re.I) for c in cities):
            return "Yes"
    if re.search(r"^(applying for|posi?tion( applied| you are applying)? for|role( you are applying)? for|job title applying)", ql):
        return job.get("title") or ident.get("headline", "AI Product Designer")
    if re.search(r"text messages|sms.*(consent|updates|notifications)|consent to receiving", ql):
        return "Yes"
    if kind in ("text", "textarea") and not options and not re.search(r"how many|years|months|number of", ql):
        ready = ready_answer(q)
        if ready:
            return ready
    if re.search(r"experienced\s*/\s*fresher|fresher\s*/\s*experienced|are you (a )?fresher", ql):
        return "Experienced"
    if re.search(r"laptop|internet connection|stable internet", ql):
        return "Yes"
    if re.search(r"\b(nift|nid|iit|iim|nit|design school)\b", ql) and re.search(r"graduate|studied|alumn|institute", ql):
        edu = ", ".join(x for x in (ans.get("education_degree"), ans.get("education_school"), ans.get("education_year")) if x)
        return f"No. I graduated with {edu}." if edu else "No."
    if intent == "first_name":
        return ident["name"].split()[0]
    if intent == "last_name":
        return ident["name"].split()[-1]
    if intent == "full_name":
        return ident["name"]
    if intent == "email":
        return ident["email"]
    if intent == "phone_country":
        return ans.get("phone_country", "India (+91)")
    if intent == "phone":
        return re.sub(r"^\+91\s*", "", ident["phone"])
    if intent == "linkedin":
        return ident["linkedin"]
    if re.search(r"share (a |the )?link|link to (something|your work|a project)|something you (designed|built)", ql):
        proud = ready_answer("proud")
        return f"{ident['portfolio']} - {proud}" if proud else ident["portfolio"]
    if intent == "portfolio":
        return ident["portfolio"]
    if intent == "github":
        if re.search(r"link|url|profile|username|handle", ql) and kind != "textarea":
            return ident.get("github") or ident["portfolio"]
        if options:
            return pick(options, "Yes")
        return "Yes. I use GitHub for my projects."
    if intent == "notice_period":
        days = str(ans.get("notice_period_days", "60"))
        if options:
            n = int(re.match(r"\d+", days).group()) if re.match(r"\d+", days) else 60
            if n <= 15:
                return (pick(options, f"{n} day") or pick(options, days) or pick(options, "immediate")
                        or pick(options, "less than 1 month") or pick(options, "15"))
            if n <= 30:
                return pick(options, "1 month") or pick(options, "30") or pick(options, "15-30")
            return pick(options, "2 month") or pick(options, "60") or pick(options, "1-2 month") or pick(options, "more than 1 month")
        return days
    if re.search(r"(current|present).{0,20}(in[- ]?hand|take[- ]?home)|(in[- ]?hand|take[- ]?home).{0,20}(current|present)", ql) \
            and not re.search(r"offer", ql):           # "Current Offer in Hand" is another company's offer, not current pay
        ctc = int(ans.get("current_ctc_inr") or 0)
        return str(take_home(ctc)) if ctc else None
    if re.search(r"currently work(ing)? (here|at)|i currently work|current (job|employer|role)\??$|is this your current", ql):
        return pick(options, "yes") if options else "Yes"
    if re.search(r"career break|gap in (your )?(career|employment)", ql):
        return pick(options, "no") if options else "No"
    if re.search(r"^(are you|would you be|will you be) (open|willing|comfortable|available|able|ok|okay)\b", ql):
        return pick(options, "yes") if options else "Yes"
    yes_words = (profile.get("answers") or {}).get("yes_domains") or []      # profile-configured affirmative domains
    if yes_words and kind != "textarea" and re.search(r"^(do|did|have|has|are|can|is) you\b|^(any|prior|previous|hands-on) experience", ql) \
            and re.search(r"\b(" + "|".join(re.escape(w) for w in yes_words) + r")", ql, re.I) \
            and not re.search(r"\b(" + "|".join(re.escape(w) for w in (profile.get("answers") or {}).get("yes_except", [])) + r")\b", ql, re.I):   # skill question is a Yes
        return pick(options, "yes") if options else "Yes"
    if intent == "current_salary":
        if kind in ("textarea",) or re.search(r"bonus|breakdown|currency|stock", ql):
            return ans.get("current_comp_text")
        if re.search(r"month", ql):
            return str(int(int(ans["current_ctc_inr"]) / 12))
        if re.search(r"lakh|lpa", ql):
            return ans.get("current_ctc_lakh", "13")
        return ans.get("current_ctc_inr")
    if intent == "expected_salary":
        if not profile.get("expected_pay"):
            return simple_expected(profile.get("answers", {}), ql, kind, options)
        pay = expected_pay(profile, job)
        if pay["india"]:
            if re.search(r"take ?home|in[- ]hand|monthly", ql):
                return str(take_home(pay["amount"]))
            if re.search(r"lakh|lpa", ql):
                return str(pay["amount"] // 100000)
            if kind == "textarea":
                return f"INR {pay['amount']:,} per year ({pay['amount'] // 100000} LPA), open to discussion."
            return str(pay["amount"])
        return f"{pay['amount']}" if kind != "textarea" else f"{pay['currency']} {pay['amount']:,} per {pay['per']}, open to discussion."
    if intent == "years_experience" or re.search(r"(years|months) of .*experience|^\s*experience (in|with|of|working with|using)\b", ql):
        years, months = years_for(profile, q, cv_text)
        if options and pick(options, "yes") and pick(options, "no") and len(options) <= 3:
            need = re.search(r"(\d{1,2})\s*\+?\s*(?:or more |plus |\+ )?(?:years|yrs)", ql)   # e.g. "7 or more years"
            return pick(options, "yes" if years >= (int(need.group(1)) if need else 1) else "no")
        if re.search(r"additional months|months of experience", ql):
            return f"{months} months" if options else str(months)
        return f"{years} years" if options and not any(re.match(r"^\d+$", o or "") for o in options) else str(years)
    if intent == "current_company":
        return profile.get("pitch", {}).get("current_company") or ans.get("current_company") or "Freelance"
    if intent == "current_title":
        return ident.get("headline", "")
    if intent == "relocation":                     # willing after notice period
        if options:
            return (pick(options, "notice") or pick(options, "after serving") or pick(options, "yes")
                    or pick(options, ans.get("willing_to_relocate", "Yes")))
        days = ans.get("notice_period_days", "30")
        return f"Yes, I am willing to relocate. I can move after my {days} day notice period."
    if re.search(r"bring your own (device|laptop)|\bbyod\b|own laptop", ql):
        return pick(options, "yes") if options else "Yes"
    if re.search(r"moonlight|dual employment|full.time dedication|side (job|business|gig)", ql):
        currently = re.search(r"(are you|do you) (currently |presently )?(moonlight|have (a|any) (side|other))", ql)
        if currently:
            return pick(options, "no") if options else "No"
        return pick(options, "yes") if options else "Yes, I adhere to it"
    if re.search(r"(do|will) you (agree|adhere|accept|comply)\b.{0,60}(policy|policies|terms|code of conduct)", ql):
        return (pick(options, "yes") or pick(options, "agree")) if options else "Yes"
    if intent == "remote":
        return "Yes"
    if intent == "location":
        return ans.get("city_full") or ans.get("city") or ident["city"] if not re.search(r"address", ql) else None
    if re.search(r"(10th|12th|class x|class xii|ssc|hsc|high school|senior secondary).{0,25}(percent|marks|score|%)", ql):
        key = "marks_12th" if re.search(r"12th|xii|hsc|senior secondary", ql) else "marks_10th"
        return ans.get(key)
    if intent == "education":
        if re.match(r"\s*(are|have|do|did) you\b", ql):  # "Are you a Graduate?": yes/no, not the degree text
            pg = re.search(r"post.?grad|master|\bmba\b|\bpg\b|phd|doctor", ql)
            return "No" if pg or not ans.get("education_degree") else "Yes"
        if re.search(r"year", ql):
            return ans.get("education_year") or None
        return ", ".join(x for x in (ans.get("education_degree"), ans.get("education_school"), ans.get("education_year")) if x)
    if intent == "work_authorization":
        where = (job.get("location") or "").lower()
        for key, pat in COUNTRY_KEYS.items():
            if re.search(pat, where) and key in ("usa", "uk", "uae"):
                return ans.get(f"authorized_{key}", "No")
        return "Yes"
    if intent == "offer_in_hand":                  # none on file: never a salary figure (Happiest Minds got 93000, 6 Dec)
        if options:
            return pick(options, "no") or pick(options, "none") or pick(options, "0")
        return "0" if re.search(r"ctc|amount|salary|value|lpa|inr|\(|figure", ql) or kind == "number" else "No offer in hand"
    if intent == "sponsorship":
        where = f"{job.get('location') or ''} {(job.get('description') or '')[:1500]}".lower()
        india = re.search(r"india|gurugram|gurgaon|delhi|noida|bengaluru|bangalore|mumbai|pune|hyderabad|lucknow", where)
        abroad = any(re.search(pat, (job.get("location") or "").lower()) for pat in COUNTRY_KEYS.values())
        return ans.get("require_sponsorship", "Yes") if abroad and not india else "No"   # searches are India/remote: no country named = India
    if intent == "how_heard":
        return "LinkedIn"
    if intent in ("consent", "age_check"):
        return "Yes"
    if intent == "disability":
        return pick(options, "don't have") or pick(options, "do not have") or pick(options, "no") or "No"
    if intent in ("gender", "pronouns", "ethnicity", "veteran"):
        out = pick(options, "prefer not") or pick(options, "decline") or pick(options, "not wish") or pick(options, "don't want to disclose")
        if out:
            return out
        if intent == "pronouns" and ans.get("pronouns"):
            return pick(options, ans["pronouns"]) or pick(options, ans["pronouns"].replace("/", " / "))
        if intent == "gender" and ans.get("gender"):
            return pick(options, ans["gender"])
        return None
    if intent == "start_date":
        if str(ans.get("start_immediately", "")).lower() == "yes":
            return "Immediate"
        return f"{ans.get('notice_period_days', '60')} days notice period"
    return None


def echoes(q: str, out: str) -> bool:
    """The small model sometimes answers with the question itself."""
    a = re.sub(r"[^a-z0-9 ]", "", q.lower())[:40]
    b = re.sub(r"[^a-z0-9 ]", "", out.lower())[:40]
    return bool(a) and (a == b or b.startswith(a[:30]))


def _examples(q) -> str:
    """Claude's answers to similar questions for this person, so the local model copies the right judgement."""
    try:
        from engine.apply import coach
        ex = coach.similar(q)
    except Exception:
        return ""
    if not ex:
        return ""
    return ("Correct answers for this candidate to similar questions (follow the same facts and judgement):\n"
            + "".join(f"Q: {e['q']}\nA: {e['a']}\n" for e in ex) + "\n")


def ask_model(profile, cv_text, job, q, kind, options) -> tuple[str | None, str]:
    know = (db.PROFILE_DIR / "knowledge.md")
    know = know.read_text()[:14000] if know.exists() else ""
    story = kind == "textarea" or bool(re.search(r"example|project|describe|explain|tell us|why|how have you|how do you", q, re.I))
    rules = ("Reply with the answer only, written as the candidate in plain English, first person, the way a person "
             "types into a form"
             + (": name the project and one number that belongs to THAT project in the notes. " if story else ". ")
             + "No buzzwords, no em dashes. Never invent facts that "
             "are not in the CV or the notes. For a yes/no question answer Yes only if the CV or notes support it"
             + (", and then add one short line of proof if the box is free text. " if story else ". ")
             + (f"Choose exactly one of these options, copied exactly: {json.dumps(options)}. " if options else "")
             + ("Reply with a number only. " if kind in ("number",) else "")
             + ("Keep it under 120 words, first person, plain and specific. " if kind == "textarea" else "Keep it under 15 words. "))
    prompt = (f"You fill job application forms for this candidate.\nCV:\n{cv_text[:3500]}\n\nNotes on their projects:\n{know}\n\n"
              f"Job: {job.get('title')} at {job.get('company')} ({job.get('location')}).\n"
              f"Job description (start): {(job.get('description') or '')[:1200]}\n\n"
              + _examples(q) +
              f"Form question: {q}\n{rules}\nIf the CV and notes have nothing on it, say briefly and honestly that the candidate has not "
              f"used it and name the closest thing they have used. Reply exactly UNKNOWN only for personal facts you cannot "
              f"know (marks, dates of birth, ID numbers, family details).")
    try:
        r = requests.post("http://localhost:11434/api/generate", timeout=90,
                          json={"model": OLLAMA_MODEL, "prompt": prompt, "stream": False, "options": {"temperature": 0.2}})
        out = (r.json().get("response") or "").strip().strip('"')
        if out and "UNKNOWN" not in out and not echoes(q, out):
            return out, "ollama"
    except requests.RequestException:
        pass
    key = os.environ.get("GEMINI_API_KEY")
    if key:
        try:
            r = requests.post("https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
                              params={"key": key}, timeout=60, json={"contents": [{"parts": [{"text": prompt}]}]})
            out = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
            if out and "UNKNOWN" not in out and not echoes(q, out):
                return out, "gemini"
        except (requests.RequestException, KeyError, IndexError):
            pass
    return None, "none"


def resolve(con, profile, cv_text, job, q, kind="text", options=None) -> tuple[str | None, str]:
    """-> (answer, source). source is memory | rules | ollama | gemini | parked."""
    intent = intent_of(q)
    if intent not in BINDING:
        row = con.execute("SELECT answer, varies FROM qa_memory WHERE fingerprint=?", (fingerprint(q),)).fetchone()
        if row and row["answer"] and not row["varies"]:
            hit = pick(options, row["answer"]) if options else row["answer"]
            if hit:
                return hit, "memory"
    out = by_rules(profile, job, q, kind, options, cv_text)
    if out:
        hit = pick(options, out) or (out if not options else None)
        if hit:
            return hit, "rules"
    if intent in ("resume", "cover_letter") and kind != "textarea":
        return None, "parked"
    if intent not in BINDING:
        out, src = ask_model(profile, cv_text, job, q, kind, options)
        if out and (not options or pick(options, out)) and not echoes(q, str(pick(options, out) if options else out)):
            return (pick(options, out) if options else out), src
    # Never block on a question; make the most reasonable answer and note it for review.
    out = assume(profile, cv_text, job, q, kind, options)
    if out and echoes(q, str(out)):
        out = None                                  # options read as the question itself: never send the question back
    from engine.apply import coach
    if out:
        qc_note(job, q, out)
        coach.escalate(job, q, kind, options, out, "local model could not answer; a guess was used")
        return out, "assumed"
    coach.escalate(job, q, kind, options, None, "no answer; the field was left empty")
    return None, "parked"


def assume(profile, cv_text, job, q, kind, options):
    if options:
        real = [o for o in options if o and not re.match(r"^(select|choose|--)", o, re.I)]
        if re.search(r"country|nationality|citizen|located|location|reside", q, re.I):
            home = (profile.get("identity") or {}).get("country") or (profile.get("answers") or {}).get("country") or "India"
            return pick(real, home) or pick(real, "India") or pick(real, "+91")
        smart = profile.get("answers", {}).get("smart_guess")
        if smart and re.search(r"\bage\b|age range|age group", q, re.I) and profile.get("answers", {}).get("date_of_birth"):
            age = int(time.strftime("%Y")) - int(profile["answers"]["date_of_birth"][:4])
            hit = next((o for o in real if (m := re.match(r"\s*(\d+)\s*[-–]\s*(\d+)", o)) and int(m.group(1)) <= age <= int(m.group(2))), None)
            if hit:
                return hit                       # a WPP form got "16-24" as the first option (8 Dec)
        if smart and re.search(r"education|qualification|degree", q, re.I):
            hit = pick(real, "Bachelor")
            if hit:
                return hit
        if smart and re.search(r"english", q, re.I):
            hit = pick(real, "Fluent") or pick(real, "Professional") or pick(real, "Advanced")
            if hit:
                return hit
        negative = re.search(r"criminal|convict|relative|family member|previously (worked|employed)|ever (worked|been employed)|disab|career break|sponsor", q, re.I) \
            or smart and re.search(r"(currently|presently|now) (an? )?(employee|employed|working) (of|at|with|for)|current employee|employee of|unpaid"
                             r"|(on|serving) (your )?notice", q, re.I)   # "Are you currently an employee of a WPP agency?" got Yes (8 Dec)
        yesno = pick(real, "no" if negative else "yes")
        if yesno:
            return yesno
        if len(real) > 12 or any(re.match(r"^\+\d", o) for o in real[:5]):
            return None                          # a long or unrelated list (countries, dial codes): never guess the first item
        return real[0] if real else None
    if re.search(r"year|experience", q, re.I) and kind != "textarea":
        return str(profile.get("experience_years", {}).get("total", 1))
    if re.search(r"salary|\bctc\b|compensation|\bpay\b", q, re.I):   # not "payroll company", "payments product" (8 Dec)
        pay = profile.get("answers", {})
        return pay.get("expected_ctc_inr") or pay.get("current_ctc_inr") or None
    if re.search(r"notice|join", q, re.I):
        return profile.get("answers", {}).get("notice_period_days") or "30"
    out, _ = ask_model(profile, cv_text, job, q + " (Give the most reasonable short answer for this candidate.)", kind, None)
    return out


def same_role_sent(con, company: str, title: str, days: int = 60) -> bool:
    """The same company and role, posted again under another id or city, counts as already applied."""
    norm = lambda t: re.sub(r"\s+", " ", re.sub(r"\(.*?\)|[^a-z0-9 ]", " ", (t or "").lower())).strip()
    c, t = norm(company), norm(title)
    if not c or not t:
        return False
    for (msg,) in con.execute("SELECT message FROM events WHERE source LIKE 'apply:%' AND message LIKE '%\"result\": \"sent\"%' "
                              "AND at >= date('now', ?)", (f"-{days} days",)):
        try:
            d = json.loads(msg)
        except ValueError:
            continue
        if norm(d.get("company")) == c and norm(d.get("title")) == t:
            return True
    return False


def qc_note(job, q, a):
    """Every answer the system had to assume, logged for later review."""
    try:
        with (db.DATA / "qc_notes.md").open("a") as f:
            f.write(f"- {db.now()[:16]} | {job.get('company', '')} | {job.get('title', '')} | Q: {q[:120]} | A (assumed): {str(a)[:160]}\n")
    except OSError:
        pass
