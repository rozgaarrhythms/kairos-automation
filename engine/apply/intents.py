"""What a form question is really asking. Rules first: they are free, instant and explainable.

Order matters: the first rule that matches wins, so specific questions sit above general ones.
Questions no rule recognises keep intent None and are still remembered by their wording; in
version 0.2 the classifier and the local model take those.
"""
import re

RULES = [
    ("resume", r"\b(resume|cv|curriculum vitae)\b"),
    ("cover_letter", r"cover letter|motivation letter"),
    ("first_name", r"first name|given name|forename"),
    ("last_name", r"last name|surname|family name"),
    ("full_name", r"\b(full|legal|your|candidate) name\b|^name$"),
    ("email", r"e-?mail"),
    ("phone_country", r"(country|dial(ling)?|phone) code|phone country"),
    ("phone", r"phone|mobile|contact number|whatsapp"),
    ("linkedin", r"linkedin"),
    ("portfolio", r"portfolio|website|personal site|behance|dribbble|work samples?|link to your work"),
    ("github", r"github"),
    ("sponsorship", r"sponsor|visa (support|assistance)|work permit support"),
    ("work_authorization", r"authori[sz]ed to work|legally (permitted|allowed|eligible|authori[sz]ed)|right to work|"
                           r"work (authori[sz]ation|eligibility|permit)|eligible to work|citizen(ship)?"),
    ("offer_in_hand", r"offers? in hand|holding (an?|any) (other )?offer|competing offer|other offers?|counter.?offer"),
    ("notice_period", r"notice period|how soon can you (join|start)|joining time|serving notice"),
    ("start_date", r"start date|earliest (date|start)|when can you (start|join)|available (to start|from)|date of joining"),
    ("current_salary", r"(current|present|last|previous)(\s*(/|or)\s*(last|current|previous))?\s+(drawn\s+)?(base |fixed |annual |total |monthly )?(ctc|salary|compensation|pay)|fixed ctc"),
    ("expected_salary", r"expected (base |fixed |annual |total |monthly )?(ctc|salary|compensation|pay|take ?home)|salary (expectation|requirement)|desired (salary|pay|compensation)|"
                        r"compensation expectation|expected annual"),
    ("years_experience", r"years? of (relevant |total |work |professional )?experience|how many years|total experience|"
                         r"experience \(?in years|yrs of exp"),
    ("current_company", r"current (company|employer|organi[sz]ation)|present employer|where do you (currently )?work"),
    ("current_title", r"current (title|role|designation|position)|job title"),
    ("relocation", r"relocat"),
    ("remote", r"\b(remote|work from home|hybrid|on-?site|in[- ]office)\b"),
    ("location", r"current location|where are you (based|located)|city|location|address|country of residence|time ?zone"),
    ("education", r"degree|education|university|college|graduat|qualification"),
    ("gender", r"gender|\bsex\b"),
    ("pronouns", r"pronoun"),
    ("ethnicity", r"race|ethnic|hispanic|latino"),
    ("veteran", r"veteran|military"),
    ("disability", r"disabilit|differently.abled|\bpwd\b|specially.abled"),
    ("age_check", r"18 years|over 18|legal age|at least 18"),
    ("how_heard", r"how did you (hear|find|learn)|where did you (hear|find)|referr(al|ed)|source of application"),
    ("why_company", r"why (do you want|are you interested|would you like)|what (interests|excites|attracts) you|why us|why this (role|company)"),
    ("consent", r"privacy (policy|notice)|consent|i agree|terms|acknowledge|data protection|gdpr"),
]
_COMPILED = [(intent, re.compile(pattern, re.I)) for intent, pattern in RULES]


def intent_of(question: str) -> str | None:
    question = re.sub(r"[\s:*?]+$", "", (question or "").strip())      # "Name:" / "Email *" read like "Name" / "Email"
    for intent, pattern in _COMPILED:
        if pattern.search(question or ""):
            return intent
    return None
