"""What is this form field asking? One classifier for every site (no per-site recipes), in the spirit of Jev.

Signals, strongest first:
  1. the HTML autocomplete attribute (given-name, email, tel, postal-code ...): a standard every ATS honours
  2. the input type (email, tel, file, url)
  3. rules on the label, then on the question the field sits under (page_agent `context`)
  4. nearest example by meaning (local embedding model, offline) when the wording is new
  5. otherwise an open question, answered by the answer ladder (ready answers, knowledge, local model)
Compound pay questions (amount + currency + frequency under "current" or "expected") are recognised from the
context, whatever the site.
"""
import functools
import re

import numpy as np

from engine.apply.intents import intent_of

AUTOCOMPLETE = {
    "given-name": "first_name", "family-name": "last_name", "name": "full_name", "email": "email",
    "tel": "phone", "tel-national": "phone", "tel-country-code": "phone_country", "address-level2": "city",
    "address-level1": "state", "postal-code": "postal_code", "country": "country", "country-name": "country",
    "street-address": "address", "address-line1": "address", "address-line2": "address2",
    "organization": "current_company", "organization-title": "current_title", "url": "portfolio",
}
PAY_PART = re.compile(r"^\s*(salary|amount|compensation|ctc|pay|currency|frequency|period|per)\b", re.I)
EXAMPLES = {
    "first_name": ["first name", "given name", "forename"],
    "last_name": ["last name", "surname", "family name"],
    "full_name": ["full name", "your name", "legal name", "candidate name"],
    "email": ["email address", "e-mail", "primary email"],
    "phone": ["phone number", "mobile number", "contact number", "whatsapp number"],
    "phone_country": ["country code", "dialling code", "phone country"],
    "city": ["current city", "city of residence", "where are you based", "current location city and country"],
    "postal_code": ["postal code", "zip code", "pin code"],
    "country": ["country of residence", "which country do you live in"],
    "address": ["street address", "address line 1", "residential address"],
    "linkedin": ["linkedin profile url", "link to your linkedin"],
    "portfolio": ["portfolio link", "personal website", "behance or dribbble", "link to your work"],
    "github": ["github profile"],
    "current_company": ["current company", "current employer", "present organisation"],
    "current_title": ["current job title", "current designation", "current role"],
    "years_experience": ["years of experience", "total experience in years", "how many years have you worked"],
    "notice_period": ["notice period", "how soon can you join", "earliest joining date in days"],
    "current_salary": ["current salary", "current ctc", "present compensation"],
    "expected_salary": ["expected salary", "expected ctc", "salary expectation", "desired compensation"],
    "work_authorization": ["are you legally authorized to work", "do you have the right to work", "work permit"],
    "sponsorship": ["will you require visa sponsorship", "do you need sponsorship"],
    "relocation": ["are you willing to relocate", "open to relocation"],
    "how_heard": ["how did you hear about us", "where did you find this job", "source of application"],
    "previously_employed": ["have you worked for us before", "were you previously employed here"],
    "gender": ["gender", "sex"], "veteran": ["veteran status"], "disability": ["disability status"],
    "ethnicity": ["race or ethnicity"], "pronouns": ["pronouns"],
    "consent": ["i agree to the terms", "privacy policy consent", "i acknowledge"],
    "education": ["highest degree", "university or college", "education qualification"],
}


@functools.lru_cache(maxsize=1)
def _example_vectors():
    from engine.match import embed
    names, texts = [], []
    for intent, exs in EXAMPLES.items():
        for e in exs:
            names.append(intent)
            texts.append(e)
    return names, embed.embed(texts)


def by_meaning(text: str, threshold=0.82):
    from engine.match import embed
    names, vecs = _example_vectors()
    sims = vecs @ embed.embed([text])[0]
    i = int(np.argmax(sims))
    return (names[i], float(sims[i])) if sims[i] >= threshold else (None, float(sims[i]))


def classify(field: dict) -> dict:
    """-> {intent, side, how}. side is 'current' or 'expected' for pay parts."""
    label = (field.get("label") or "").strip()
    context = (field.get("context") or "").strip()
    kind, ftype = field.get("kind"), field.get("type") or ""
    ac = (field.get("autocomplete") or "").lower().split()
    ac = ac[-1] if ac else ""
    if kind == "file":
        return {"intent": "cover_letter_file" if re.search(r"cover", label, re.I) else
                ("other_file" if re.search(r"photo|picture|transcript|portfolio|sample|writing", label, re.I) else "resume_file"),
                "side": None, "how": "type"}
    if PAY_PART.search(label) and re.search(r"salary|compensation|ctc|pay", f"{label} {context}", re.I):
        side = "expected" if re.search(r"expect|desired", context or label, re.I) else \
               "current" if re.search(r"current|present", context or label, re.I) else None
        part = "pay_currency" if re.match(r"\s*currency", label, re.I) else \
               "pay_frequency" if re.match(r"\s*(frequency|period|per)\b", label, re.I) else "pay_amount"
        if side:
            return {"intent": part, "side": side, "how": "context"}
    if ac in AUTOCOMPLETE:
        return {"intent": AUTOCOMPLETE[ac], "side": None, "how": "autocomplete"}
    if ftype == "email":
        return {"intent": "email", "side": None, "how": "type"}
    if ftype == "tel":
        return {"intent": "phone", "side": None, "how": "type"}
    opts = field.get("options") or []
    if (kind == "combobox" and re.match(r"^\+\d", str(field.get("value") or ""))) or \
            (len(opts) > 20 and sum(bool(re.match(r"^\s*\+\d", o)) for o in opts) > 0.8 * len(opts)):
        return {"intent": "phone_country", "side": None, "how": "options are dial codes"}
    roles = sum(bool(re.search(r"developer|designer|engineer|manager|writer|specialist|analyst|executive|strategist|marketer", o, re.I)) for o in opts)
    if kind in ("select", "combobox") and roles >= 3 and not re.search(r"current|present|last|previous", label, re.I):
        return {"intent": "applied_role", "side": None, "how": "options are job roles"}     # Admagneto "category", Agicent (6 Dec)
    specific = [
        (r"position (applied|you are applying)|applying for|(role|post|position) applied|job (role|category) applied", "applied_role"),
        (r"^\s*search\b|search (jobs|roles|openings|keyword)|keyword", "not_a_field"),     # careers-page search, not the form (6 Dec)
        (r"middle name", "middle_name"),
        (r"^\s*(john|jane) (doe|smith)\s*$", "full_name"),                                  # placeholder used as the label
        (r"\bcontact (no|number|num)\b|\bmobile( no)?\b", "phone"),
        (r"\bboard\b", "school_board"),                                                   # "10th & 12th Board" (6 Dec)
        (r"^\s*(postal|zip|pin)(\s*code)?\b", "postal_code"),
        (r"^\s*state(\s*/\s*province)?\b", "state"),
        (r"^\s*(relevant |total |work )?experience (in|with|of|on)\s+\S", "years_experience"),
        (r"date of birth|birth ?date|\bdob\b", "date_of_birth"),
        (r"\b(primary|secondary|key|other|technical|core|additional)?\s*skills?\b", "skills"),
        (r"^\s*(total |work |relevant )?experience\s*(\(.*\))?\s*$", "years_experience"),
        (r"(10th|12th|class x|class xii|ssc|hsc|high school).{0,20}(percent|marks|score|grade|%)", "school_marks"),
        (r"(cgpa|gpa|percentage|grade|marks|%)", "education_cgpa"),
        (r"(post ?graduation|masters?|pg)\b", "post_graduation"),
        (r"(graduation|passing|completion) year|year of (graduation|passing)", "education_year"),
        (r"\b(branch|stream|specialization|specialisation|field of study|major)\b", "education_field"),
        (r"\b(college|university|institute|school name)\b", "education_school"),
        (r"\b(degree|qualification)\b", "education_degree"),
        (r"employer'?s? name|company name|organi[sz]ation name", "current_company"),
        (r"^\s*(country|country\s*/\s*region|country of residence|nationality)\s*$", "country"),
        (r"^\s*(fixed|base)(\s*(salary|ctc|pay|comp|component))?\s*$", "pay_fixed"),
        (r"^\s*(variable|bonus)(\s*(pay|component|salary))?\s*$", "pay_variable"),
        (r"^\s*(esops?|equity|stock|rsu)\b", "pay_equity"),
        (r"\b(rupee|inr|usd|dollar|currency)\b", "pay_currency"),
    ]
    for pattern, intent in specific:
        if re.search(pattern, label, re.I):
            side = None
            if intent == "pay_currency":
                side = "expected" if re.search(r"expect|desired", f"{label} {context}", re.I) else "current"
            return {"intent": intent, "side": side, "how": "rules"}
    for text, how in ((label, "rules"), (context, "rules:context")):
        intent = intent_of(text) if text else None
        if intent == "location" and re.search(r"city|location|based", text, re.I):
            intent = "city"
        if intent:
            return {"intent": intent, "side": None, "how": how}
    if label or context:
        intent, score = by_meaning(f"{label} {context}".strip())
        if intent:
            return {"intent": intent, "side": None, "how": f"meaning {score:.2f}"}
    return {"intent": "open_question", "side": None, "how": "none"}
