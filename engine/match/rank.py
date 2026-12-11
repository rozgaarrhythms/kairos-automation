"""Ranking. Titles only cast the net; the score comes from the work the posting describes.

score = 100 x (0.35 title + 0.25 keywords + 0.40 meaning) x recency x soft penalties
Hard filters ("blockers") remove a job from the shortlist but keep it in the database with the reason.
Everything here is free and runs offline: no language model is called.
"""
import json
import math
import re

import numpy as np

from engine.core import db
from engine.core.text import age_days, core_title, pretty_title
from engine.match import embed, titles

W_TITLE, W_KEYWORD, W_MEANING = 0.35, 0.25, 0.40
STEMS = {"creative technolog": "creative technology", "prototyp": "prototyping", "vibe cod": "vibe coding"}

REMOTE = re.compile(r"\b(remote|anywhere|distributed|work from home|wfh|telecommut\w+)\b", re.I)
INDIA = re.compile(r"\b(india|bengaluru|bangalore|mumbai|delhi|ncr|gurgaon|gurugram|noida|hyderabad|pune|"
                   r"chennai|kolkata|ahmedabad|jaipur|kochi|indore|chandigarh)\b", re.I)
GLOBAL = re.compile(r"\b(worldwide|world wide|anywhere|global|globally|international|any location|"
                    r"all countries|apac|asia)\b", re.I)
LOCAL_ONLY = re.compile(r"(authori[sz]ed to work in (the )?(u\.?s|united states|uk|united kingdom|eu|canada)|"
                        r"(must|need to) (be|reside|live) (based |located )?in (the )?(u\.?s|united states|uk|"
                        r"united kingdom|eu|europe|canada)|u\.?s\.? citizens?|without (visa )?sponsorship|"
                        r"(no|not offer\w*|unable to( provide)?) (visa )?sponsorship|security clearance)", re.I)
SENIOR = re.compile(r"\b(director|vp|vice president|head of|chief|principal)\b", re.I)
YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:-\s*\d{1,2}\s*)?(?:years|yrs)", re.I)
FOREIGN = re.compile(r"\b(und|der|für|mit|wir|sie|oder|les|des|pour|avec|nous|vous|para|con|los|una|que|het|een|voor)\b", re.I)


HYBRID = re.compile(r"\bhybrid\b", re.I)
UNPAID = re.compile(r"\bunpaid\b|\(\s*unpaid|\bintern\b|internship (role|position|opportunity|program)|"
                    r"pay range[^\n]{0,40}\bunpaid", re.I)


def where(job, loc):
    """-> (multiplier, flag or None, blocker or None) from the job's location.

    Location matrix: remote roles pass anywhere; hybrid, on-site, or unstated mode require a match in office_cities.
    means an office, and an office must be in one of loc["office_cities"] (Gurugram, Delhi, Noida ...).
    """
    loc = loc if isinstance(loc, dict) else {"onsite_abroad": loc}
    cities = [c.lower() for c in loc.get("office_cities") or []]
    place = (job["location"] or "").strip()
    text = f"{job['title']} {place}"
    hybrid = bool(HYBRID.search(text))
    remote = not hybrid and (job["remote"] == 1 or (job["remote"] is None and bool(REMOTE.search(text))))
    if remote:
        bare = not place or not re.sub(REMOTE, "", place).strip(" ,-/()")
        if bare or GLOBAL.search(place) or INDIA.search(text):
            return 1.0, None, None
        return 0.6, f"remote, but limited to {place[:40]}", None
    mode = "hybrid" if hybrid else "on-site"
    if not place or not re.sub(HYBRID, "", place).strip(" ,-/()"):
        return 0.9, "location not stated", None
    if cities:
        low = place.lower()
        if any(re.search(rf"\b{re.escape(c)}\b", low) for c in cities):
            return 1.0, None, None
        if re.fullmatch(r"(india|in)", re.sub(HYBRID, "", low).strip(" ,-/()")):
            return 0.7, f"{mode}, city not stated", None
        return 0.0, None, f"{mode} in {place[:40]} (offices only in {', '.join(loc['office_cities'][:3])})"
    if INDIA.search(text):
        return 1.0, None, None
    policy = loc.get("onsite_abroad", "penalise")
    if policy == "block":
        return 0.0, None, f"on-site in {place[:40]} (relocation is off)"
    if policy == "penalise":
        return 0.5, f"on-site in {place[:40]}", None
    return 1.0, None, None


def title_fit(core, vec, entries, entry_vecs):
    """-> (score 0..1, family, matched title, how). Exact, then contained, then closeness in meaning."""
    tokens = frozenset(core.split())
    best = (0.0, None, None, "none")
    for e in entries:
        if e["key"] == core:
            cand = (e["weight"], e["family"], e["title"], "exact")
        elif e["tokens"] and e["tokens"] <= tokens:
            cand = (0.9 * e["weight"], e["family"], pretty_title(e["key"]), "contains")
        else:
            continue
        best = max(best, cand, key=lambda c: c[0])
    if best[0] == 0 and len(entries):
        sims = entry_vecs @ vec
        i = int(np.argmax(sims))
        closeness = max(0.0, min(1.0, (float(sims[i]) - 0.72) / 0.20))   # 0.72 unrelated, 0.92 near-identical
        if closeness > 0:
            best = (0.8 * closeness * entries[i]["weight"], entries[i]["family"], entries[i]["title"], "similar")
    return best


def match_all(con, profile, log=print) -> dict:
    search = profile["search"]
    jobs = [dict(r) for r in con.execute("SELECT * FROM jobs WHERE status != 'closed'")]
    if not jobs:
        return {"jobs": 0}

    # keyword hits and how rare each phrase is across the corpus
    skills = {k.lower(): float(v) for k, v in search["skills"].items()}
    hits = {j["id"]: {p for p in skills if p in f"{j['title']} {j['description'] or ''}".lower()} for j in jobs}
    df = {p: sum(p in h for h in hits.values()) for p in skills}
    idf = {p: math.log((len(jobs) + 1) / (df[p] + 1)) + 1 for p in skills}
    full = sum(sorted((skills[p] * idf[p] for p in skills), reverse=True)[:6])

    # meaning: postings against what the candidate wants and has done
    log(f"reading {len(jobs)} postings")
    job_vecs = embed.cached(con, {f"job:{j['id']}": f"{j['title']}. {(j['description'] or '')[:1500]}" for j in jobs})
    cores = {j["id"]: core_title(j["title"]) for j in jobs}
    core_vecs = embed.cached(con, {f"title:{c}": c for c in set(cores.values()) if c})
    entries = titles.entries(con)
    entry_vecs = np.array(list(embed.cached(con, {f"title:{e['key']}": e["key"] for e in entries}).values()))
    roles = embed.embed(search["role_statements"])
    evidence = embed.embed(profile["evidence"]) if profile["evidence"] else roles

    raw = {}
    for j in jobs:
        v = job_vecs[f"job:{j['id']}"]
        raw[j["id"]] = 0.6 * float(np.max(roles @ v)) + 0.4 * float(np.mean(np.sort(evidence @ v)[-3:]))
    described = [raw[j["id"]] for j in jobs if j["description"]] or list(raw.values())
    lo, hi = np.percentile(described, 20), np.percentile(described, 97)

    loc = search["location"]
    max_age = search.get("max_age_days", 30)
    banned = [w.lower() for w in search.get("exclude_title_words", [])]
    my_years = int(profile["identity"].get("years_experience", 0))
    stamp, discovered, shortlisted = db.now(), [], 0

    for j in jobs:
        title, desc = j["title"], j["description"] or ""
        core = cores[j["id"]]
        reasons, flags, blockers, penalty = [], [], [], 1.0

        t_score, family, matched, how = title_fit(core, core_vecs.get(f"title:{core}", roles[0]), entries, entry_vecs)
        if how != "none":
            reasons.append({"exact": f"title is one of your roles ({titles.family_labels().get(family, family)})",
                            "contains": f"title includes '{matched}'",
                            "similar": f"title is close to '{matched}'"}[how])

        mine = sorted(hits[j["id"]], key=lambda p: -skills[p] * idf[p])
        k_score = min(1.0, sum(skills[p] * idf[p] for p in mine) / full) if full else 0.0
        if mine:
            reasons.append("mentions " + ", ".join(STEMS.get(p, p) for p in mine[:5]))

        m_score = float(np.clip((raw[j["id"]] - lo) / (hi - lo + 1e-9), 0, 1))
        if desc and m_score >= 0.6:
            reasons.append("the work described reads like yours")

        if desc:
            base = W_TITLE * t_score + W_KEYWORD * k_score + W_MEANING * m_score
        else:
            base = 0.55 * t_score            # a title alone proves little: "Design Engineer" can mean pipes
            flags.append("no description yet")

        for word in banned:
            if re.search(rf"\b{re.escape(word)}\b", title.lower()):
                blockers.append(f"title says '{word}'")
        if any(re.search(rf"\b{re.escape(c)}\b", j["company"] or "", re.I) for c in search.get("exclude_companies", [])):
            blockers.append("do-not-apply company")
        if UNPAID.search(desc):                    # titles hide it: "User Experience Designer" was an unpaid internship
            blockers.append("description says unpaid or internship")
        age = age_days(j["posted_at"])
        if age is not None and age > max_age:
            blockers.append(f"posted {int(age)} days ago")
        if sum(c.isalpha() and ord(c) > 127 for c in desc[:800]) > 15 or len(FOREIGN.findall(desc[:1500])) >= 8:
            blockers.append("not in English")

        mult, flag, blocker = where(j, loc)
        penalty *= mult or 1.0
        if flag:
            flags.append(flag)
        if blocker:
            blockers.append(blocker)
        if LOCAL_ONLY.search(desc) and not INDIA.search(f"{title} {j['location'] or ''}"):
            penalty *= 0.75
            flags.append("asks for local work authorisation")
        if SENIOR.search(title):
            penalty *= 0.75
            flags.append("more senior than your profile")
        asked = [int(n) for n in YEARS.findall(desc[:4000]) if 1 <= int(n) <= 20]
        if asked and min(asked) >= my_years + 3:
            penalty *= 0.8
            flags.append(f"asks for {min(asked)}+ years")

        recency = 1.0 if age is None or age <= 7 else max(0.75, 1 - 0.25 * (age - 7) / max(1, max_age - 7))
        if age is not None:
            reasons.append("posted today" if age < 1 else "posted yesterday" if age < 2 else f"posted {int(age)} days ago")
        score = round(100 * base * recency * penalty, 1)

        con.execute("INSERT OR REPLACE INTO matches (job_id, score, title_score, keyword_score, semantic_score, family,"
                    " reasons, flags, blockers, scored_at, profile_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (j["id"], score, round(t_score, 3), round(k_score, 3), round(m_score, 3), family,
                     json.dumps(reasons), json.dumps(flags), json.dumps(blockers), stamp, profile["_hash"]))
        shortlisted += not blockers

        # a strong job under a title we do not know yet teaches the map
        if (how in ("none", "similar") and not blockers and desc and m_score >= 0.7 and k_score >= 0.35
                and 2 <= len(core.split()) <= 5 and not re.search(r"\d", core)):
            discovered.append((core, title, family or "creative_tech", j["id"]))

    con.commit()
    # learned titles are suggestions: they count only after the user approves them
    learned = [d for d in discovered if titles.add(con, pretty_title(d[0]), d[2], "discovered", d[3], enabled=0)]
    return {"jobs": len(jobs), "shortlisted": shortlisted, "filtered": len(jobs) - shortlisted,
            "titles_learned": len(learned), "meaning_scale": [round(float(lo), 3), round(float(hi), 3)]}
