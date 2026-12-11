"""Fill (and optionally submit) a company-site application in an open tab of the dedicated Chrome.
    .venv/bin/python tools/company_apply.py <url-part> [--submit]
Teach mode is paused for the run and switched back on after."""
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright

from engine import service
from engine.apply import chrome, generic_form
from engine.core import db
from engine.profile import profile as prof

part, submit = sys.argv[1], "--submit" in sys.argv
con = db.connect()
service.setting(con, "teach_auto", "off")
subprocess.run(["pkill", "-f", "engine.cli teach"], check=False)
time.sleep(1)
p_ = prof.load()
cv_text = Path(db.ROOT / p_["cv"]["source"]).read_text()
cv_pdf = Path(db.ROOT / p_["cv"]["pdf"])
try:
    with sync_playwright() as p:
        ctx = chrome.connect(p).contexts[0]
        page = next(pg for pg in ctx.pages if part in pg.url)
        title = page.title()
        job = {"title": title.split(" - ")[0].split(" | ")[0], "company": json.loads(sys.argv[3]) if len(sys.argv) > 3 and not sys.argv[3].startswith("--") else "",
               "location": "Gurugram, Haryana, India", "description": page.evaluate("document.body.innerText")[:4000], "company_size": ""}
        used = []
        result, why = generic_form.apply(page, con, p_, cv_text, cv_pdf, job, used, submit=submit)
        print(json.dumps({"result": result, "why": why, "answers": used}, indent=1))
        page.screenshot(path=str(db.DATA / "company_apply.png"), full_page=True)
finally:
    service.setting(con, "teach_auto", "on")
