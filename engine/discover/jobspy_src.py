"""LinkedIn (public search), Indeed and Naukri through the JobSpy library. No login is used.

JobSpy paces its own LinkedIn requests. Each query is isolated so one refusal costs one query.
"""


def _scrape(site, profile, log, *, results, **kwargs):
    from jobspy import scrape_jobs
    for term in profile["search"]["seed_titles"]:
        try:
            frame = scrape_jobs(site_name=[site], search_term=term, results_wanted=results,
                                hours_old=24 * profile["search"].get("max_age_days", 30), verbose=0, **kwargs)
        except Exception as exc:
            log(f"'{term}': {type(exc).__name__}: {str(exc)[:120]}")
            continue
        for _, r in frame.iterrows():
            val = lambda key: None if r.get(key) is None or r.get(key) != r.get(key) else r.get(key)
            if not val("job_url"):
                continue
            pay = f"{val('min_amount')}-{val('max_amount')} {val('currency') or ''}".strip() if val("min_amount") else None
            yield {"source": site, "source_id": val("id") or val("job_url"),
                   "url": val("job_url_direct") or val("job_url"), "title": val("title"),
                   "company": val("company"), "location": val("location") or "",
                   "remote": None if val("is_remote") is None else bool(val("is_remote")),
                   "description": val("description"), "posted_at": str(val("date_posted") or "") or None,
                   "salary": pay}
        log(f"'{term}': {len(frame)} rows")


def linkedin(con, profile, log):
    yield from _scrape("linkedin", profile, log, results=15, location="Worldwide", is_remote=True,
                       linkedin_fetch_description=True)
    yield from _scrape("linkedin", profile, log, results=15, location="India", linkedin_fetch_description=True)


def indeed(con, profile, log):
    yield from _scrape("indeed", profile, log, results=25, location="India", country_indeed="india")
    yield from _scrape("indeed", profile, log, results=25, location="Remote", country_indeed="usa", is_remote=True)


def glassdoor(con, profile, log):
    """Glassdoor India (added 10 Dec for more jobs): India-wide plus remote, no login."""
    yield from _scrape("glassdoor", profile, log, results=25, location="India", country_indeed="india")
    yield from _scrape("glassdoor", profile, log, results=15, location="India", country_indeed="india", is_remote=True)


def naukri(con, profile, log):
    yield from _scrape("naukri", profile, log, results=25, location="India")
