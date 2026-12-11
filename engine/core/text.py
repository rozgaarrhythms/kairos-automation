"""Text helpers shared by every stage: cleaning, keys for de-duplication, dates, HTTP."""
import hashlib
import html
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/150 Safari/537.36",
      "Accept": "application/json, text/xml, */*"}

_session = requests.Session()
_session.headers.update(UA)


def get(url, params=None, timeout=30, tries=3):
    """GET with polite backoff on 429 and 5xx. Raises on final failure."""
    for attempt in range(tries):
        resp = _session.get(url, params=params, timeout=timeout)
        if resp.status_code in (429, 500, 502, 503, 504) and attempt < tries - 1:
            time.sleep(4 * (attempt + 1))
            continue
        resp.raise_for_status()
        return resp
    raise RuntimeError("unreachable")


def clean(text) -> str:
    """HTML (possibly entity-escaped twice) to plain text."""
    if not text:
        return ""
    text = html.unescape(html.unescape(str(text)))
    text = re.sub(r"<(br|/p|/li|/h\d|/div)[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


_SUFFIX = re.compile(r"\b(inc|llc|ltd|limited|gmbh|corp|corporation|co|pvt|private|plc|sa|bv|ag|technologies|labs)\b\.?")


def company_key(name) -> str:
    s = re.sub(r"[\(\[].*?([\)\]]|$)", " ", (name or "").lower())
    s = _SUFFIX.sub("", s)
    return re.sub(r"[^a-z0-9]", "", s) or "unknown"


def title_key(title) -> str:
    """Lowercase title without brackets, emoji, or trailing location/remote notes."""
    s = (title or "").lower()
    s = re.sub(r"[\(\[\{].*?[\)\]\}]", " ", s)
    s = re.split(r"\s[-–—|@]\s|\s+-\s*remote|,\s*remote", s)[0]
    s = re.sub(r"[^a-z0-9+/&.# ]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


_LEVEL = re.compile(r"\b(senior|sr|staff|principal|lead|junior|jr|mid|associate|intermediate|"
                    r"i{1,3}|iv|v|1|2|3|l\d|contract|freelance|part[- ]time|full[- ]time|remote)\b\.?")


def core_title(title) -> str:
    """Title with seniority and contract words removed: 'Senior Product Designer II' -> 'product designer'."""
    s = _LEVEL.sub(" ", title_key(title))
    return re.sub(r"\s+", " ", s).strip(" ,/&-")


_UPPER = {"ai": "AI", "ui": "UI", "ux": "UX", "genai": "GenAI", "ugc": "UGC", "vfx": "VFX", "2d": "2D", "3d": "3D",
          "ui/ux": "UI/UX", "ux/ui": "UX/UI", "llm": "LLM", "gtm": "GTM"}


def pretty_title(core) -> str:
    return " ".join(_UPPER.get(w, w.capitalize()) for w in core.split())


def job_id(company, title) -> str:
    return hashlib.sha1(f"{company_key(company)}|{title_key(title)}".encode()).hexdigest()[:16]


# Where an application actually happens, best first. Lower rank wins when sources disagree.
_VIA = [("greenhouse", "greenhouse.io"), ("lever", "lever.co"), ("ashby", "ashbyhq.com"),
        ("workable", "workable.com"), ("smartrecruiters", "smartrecruiters.com"),
        ("workday", "myworkdayjobs.com"), ("wellfound", "wellfound.com"), ("instahyre", "instahyre.com"),
        ("naukri", "naukri.com"), ("linkedin", "linkedin.com"), ("indeed", "indeed.com"),
        ("glassdoor", "glassdoor.")]
_AGGREGATORS = ("remotive.com", "remoteok.com", "himalayas.app", "jobicy.com", "workingnomads.com",
                "arbeitnow.com", "weworkremotely.com", "freehire.me", "google.com")


def apply_via(url):
    """-> (system name, rank). Company sites and career systems outrank aggregators."""
    host = urlparse(url or "").netloc.lower()
    for rank, (name, needle) in enumerate(_VIA):
        if needle in host:
            return name, rank if name not in ("naukri", "linkedin", "indeed", "glassdoor") else rank + 10
    if any(a in host for a in _AGGREGATORS):
        return "aggregator", 30
    return ("company" if host else "unknown"), (8 if host else 99)


def iso_date(value):
    """Best-effort conversion of the many date shapes job APIs return to an ISO string."""
    if value in (None, "", "None") or value != value:
        return None
    try:
        if isinstance(value, (int, float)) or re.fullmatch(r"\d{9,13}", str(value)):
            n = float(value)
            return datetime.fromtimestamp(n / 1000 if n > 1e11 else n, timezone.utc).isoformat(timespec="seconds")
        s = str(value).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(s) if "T" in s or len(s) == 10 else datetime.fromisoformat(s.replace(" ", "T"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat(timespec="seconds")
    except (ValueError, OverflowError, OSError):
        try:
            from email.utils import parsedate_to_datetime
            return parsedate_to_datetime(str(value)).astimezone(timezone.utc).isoformat(timespec="seconds")
        except (TypeError, ValueError):
            return None


def age_days(iso):
    if not iso:
        return None
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds() / 86400
    except ValueError:
        return None
