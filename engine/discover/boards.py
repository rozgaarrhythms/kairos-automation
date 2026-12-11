"""Remote job boards with open APIs or feeds. Each was verified live before being wired in."""
import xml.etree.ElementTree as ET

from engine.core.text import get


def remotive(con, profile, log):
    seen = set()
    for term in ("ai", "llm", "consultant", "advisor", "product designer", "automation", "prompt", "creative"):
        for j in get("https://remotive.com/api/remote-jobs", params={"search": term}).json().get("jobs", []):
            if j["id"] in seen:
                continue
            seen.add(j["id"])
            yield {"source": "remotive", "source_id": j["id"], "url": j.get("url"), "title": j.get("title"),
                   "company": j.get("company_name"), "location": j.get("candidate_required_location") or "",
                   "remote": True, "description": j.get("description"), "posted_at": j.get("publication_date"),
                   "salary": j.get("salary") or None}


def himalayas(con, profile, log):
    for offset in range(0, 400, 20):
        jobs = get("https://himalayas.app/jobs/api", params={"limit": 20, "offset": offset}).json().get("jobs", [])
        for j in jobs:
            yield {"source": "himalayas", "source_id": j.get("guid"), "url": j.get("applicationLink") or j.get("guid"),
                   "title": j.get("title"), "company": j.get("companyName"),
                   "location": ", ".join(j.get("locationRestrictions") or []) or "Worldwide",
                   "remote": True, "description": j.get("description") or j.get("excerpt"),
                   "posted_at": j.get("pubDate")}
        if len(jobs) < 20:
            break


def jobicy(con, profile, log):
    seen = set()
    for tag in ("ai", "generative-ai", "product", "design", "automation"):   # tags must be 3 to 20 characters
        for j in get("https://jobicy.com/api/v2/remote-jobs", params={"count": 50, "tag": tag}).json().get("jobs", []):
            if j["id"] in seen:
                continue
            seen.add(j["id"])
            pay = f"{j.get('salaryMin')}-{j.get('salaryMax')} {j.get('salaryCurrency')}" if j.get("salaryMin") else None
            yield {"source": "jobicy", "source_id": j["id"], "url": j.get("url"), "title": j.get("jobTitle"),
                   "company": j.get("companyName"), "location": j.get("jobGeo") or "", "remote": True,
                   "description": j.get("jobDescription") or j.get("jobExcerpt"), "posted_at": j.get("pubDate"),
                   "salary": pay}


def workingnomads(con, profile, log):
    for j in get("https://www.workingnomads.com/api/exposed_jobs/").json():
        yield {"source": "workingnomads", "source_id": j.get("url"), "url": j.get("url"), "title": j.get("title"),
               "company": j.get("company_name"), "location": j.get("location") or "", "remote": True,
               "description": j.get("description"), "posted_at": j.get("pub_date")}


def arbeitnow(con, profile, log):
    for page in (1, 2, 3):
        rows = get("https://www.arbeitnow.com/api/job-board-api", params={"page": page}).json().get("data", [])
        for j in rows:
            yield {"source": "arbeitnow", "source_id": j.get("slug"), "url": j.get("url"), "title": j.get("title"),
                   "company": j.get("company_name"), "location": j.get("location") or "",
                   "remote": bool(j.get("remote")), "description": j.get("description"),
                   "posted_at": j.get("created_at")}


def weworkremotely(con, profile, log):
    for category in ("remote-design-jobs", "remote-product-jobs", "remote-sales-and-marketing-jobs",
                     "remote-programming-jobs", "all-other-remote-jobs"):
        root = ET.fromstring(get(f"https://weworkremotely.com/categories/{category}.rss").content)
        for item in root.iter("item"):
            field = lambda tag: (item.findtext(tag) or "").strip()
            company, _, title = field("title").partition(":")
            yield {"source": "weworkremotely", "source_id": field("guid") or field("link"), "url": field("link"),
                   "title": title.strip() or field("title"), "company": company.strip(),
                   "location": field("region") or "", "remote": True, "description": field("description"),
                   "posted_at": field("pubDate")}


def remoteok(con, profile, log):
    for j in get("https://remoteok.com/api", timeout=45).json()[1:]:   # first row is their legal notice
        if isinstance(j, dict) and j.get("url"):
            yield {"source": "remoteok", "source_id": j.get("id"), "url": j["url"], "title": j.get("position"),
                   "company": j.get("company"), "location": j.get("location") or "", "remote": True,
                   "description": f"{' '.join(j.get('tags') or [])}\n{j.get('description') or ''}",
                   "posted_at": j.get("date")}


def jobspresso(con, profile, log):
    root = ET.fromstring(get("https://jobspresso.co/feed/?post_type=job_listing").content)
    for item in root.iter("item"):
        field = lambda tag: (item.findtext(tag) or "").strip()
        raw = field("title")
        company, _, title = raw.partition(" – ")
        if not title:
            company, _, title = raw.partition(" - ")
        if not title:
            company, title = "Jobspresso", raw
        yield {"source": "jobspresso", "source_id": field("guid") or field("link"), "url": field("link"),
               "title": title.strip(), "company": company.strip(),
               "location": "Remote", "remote": True, "description": field("description"),
               "posted_at": field("pubDate")}
