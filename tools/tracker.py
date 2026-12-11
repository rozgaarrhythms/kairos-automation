"""Kairos Applications Tracker: Excel workbook (Dashboard + per-user sheets), rebuilt from workspace
databases and optionally synced to a shared folder via KAIROS_TRACKER_DIR.

Plain Python, zero LLM tokens:
    .venv/bin/python tools/tracker.py            # build once
"""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.chart import BarChart, LineChart, PieChart, Reference
from openpyxl.chart.label import DataLabelList
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

JOBS = Path(__file__).resolve().parents[1]
PRIMARY = Path(os.environ.get("JOBS_HOME") or JOBS)
PEOPLE = {"Primary": PRIMARY}
if (JOBS / "people").is_dir():
    for _d in sorted((JOBS / "people").iterdir()):
        if _d.is_dir() and (_d / "data").exists():
            PEOPLE[_d.name.title()] = _d
DRIVE = Path(os.environ["KAIROS_TRACKER_DIR"]) if os.environ.get("KAIROS_TRACKER_DIR") else (PRIMARY / "data")
NAME = "Kairos Applications Tracker.xlsx"
IST = timezone(timedelta(hours=5, minutes=30))
RANK = {"sent": 4, "captcha": 3, "stuck": 2, "skipped": 1}

INK, MUTED, BG, CARD, LINE = "0F172A", "64748B", "F1F5F9", "FFFFFF", "E2E8F0"
_PALETTE = ["2563EB", "DB2777", "059669", "7C3AED"]
ACCENT = {name: _PALETTE[i % len(_PALETTE)] for i, name in enumerate(PEOPLE)}
STATUS_FILL = {"Sent": "DCFCE7", "CAPTCHA (you)": "FEF3C7", "Needs answer": "FEE2E2"}


def _top_names(home):
    try:
        import yaml
        return {c["name"] for c in (yaml.safe_load((home / "profile" / "top_companies.yaml").read_text()) or {}).get("companies", [])}
    except Exception:
        return set()


def platform(source, via, company, tops):
    s = source.split(":", 1)[1]
    if s == "linkedin":
        return "LinkedIn"
    if s == "naukri":
        return "Naukri"
    if s == "company":
        return "Company site (via Naukri)"
    if s == "top":
        if (via or "").startswith("Portal"):
            return "Job portal"
        return "Top company" if company in tops else "Job board"
    return s.title()


def rows_for(person, home):
    db = home / "data" / "jobs.db"
    if not db.exists():
        return [], {}
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    tops = _top_names(home)
    best = {}
    for at, source, msg in con.execute("SELECT at, source, message FROM events WHERE source LIKE 'apply:%' ORDER BY at"):
        try:
            m = json.loads(msg)
        except ValueError:
            continue
        why = m.get("why") or ""
        result = "captcha" if "CAPTCHA" in why and m.get("result") != "sent" else m.get("result")
        if result not in ("sent", "captcha", "stuck"):
            continue
        key = (m.get("company") or "").lower(), (m.get("title") or "").lower()
        when = datetime.fromisoformat(at).astimezone(IST)
        row = {"when": when, "company": m.get("company") or "", "title": m.get("title") or "", "result": result,
               "platform": platform(source, m.get("via"), m.get("company"), tops), "location": m.get("location") or "",
               "why": why[:160], "url": m.get("url") or m.get("job_id") or ""}
        old = best.get(key)
        if not old or RANK[result] > RANK[old["result"]] or (result == old["result"] and when > old["when"]):
            best[key] = row
    replies = Counter(k for (k,) in con.execute("SELECT kind FROM replies"))
    con.close()
    return sorted(best.values(), key=lambda r: r["when"], reverse=True), replies


def label(result):
    return {"sent": "Sent", "captcha": "CAPTCHA (you)", "stuck": "Needs answer"}[result]


thin = Side(style="thin", color=LINE)
BOX = Border(left=thin, right=thin, top=thin, bottom=thin)


def person_sheet(wb, person, rows):
    ws = wb.create_sheet(person)
    ws.sheet_properties.tabColor = ACCENT[person]
    head = ["Date", "Time (IST)", "Company", "Role", "Platform", "Status", "Location", "Note", "Link"]
    ws.append(head)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor=ACCENT[person])
        c.alignment = Alignment(vertical="center")
    for r in rows:
        ws.append([r["when"].strftime("%Y-%m-%d"), r["when"].strftime("%H:%M"), r["company"], r["title"], r["platform"],
                   label(r["result"]), r["location"], r["why"] if r["result"] != "sent" else "", r["url"]])
    for i, w in enumerate([12, 10, 28, 44, 24, 15, 30, 50, 46], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:I{max(2, ws.max_row)}"
    rng = f"F2:F{max(2, ws.max_row)}"
    for text, color in STATUS_FILL.items():
        ws.conditional_formatting.add(rng, CellIsRule(operator="equal", formula=[f'"{text}"'], fill=PatternFill("solid", fgColor=color)))
    ws.row_dimensions[1].height = 22


def dashboard(wb, data):
    ws = wb.active
    ws.title = "Dashboard"
    ws.sheet_properties.tabColor = INK
    ws.sheet_view.showGridLines = False
    for col in range(1, 30):
        ws.column_dimensions[get_column_letter(col)].width = 13
    for r in range(1, 120):
        for c in range(1, 18):
            ws.cell(r, c).fill = PatternFill("solid", fgColor=BG)
    now = datetime.now(IST)
    today = now.date()
    ws.merge_cells("B2:O2")
    ws["B2"] = "KAIROS  ·  Job Applications Dashboard"
    ws["B2"].font = Font(size=22, bold=True, color=INK)
    ws.merge_cells("B3:O3")
    ws["B3"] = f"{', '.join(PEOPLE)}  ·  updated {now.strftime('%d %b %Y, %I:%M %p')}  ·  tracker export"
    ws["B3"].font = Font(size=10, color=MUTED)

    # KPI cards: one row per person
    kpis = ["Sent, all time", "Sent today", "Sent, last 7 days", "CAPTCHA, all time", "Stuck, all time", "Next steps", "Rejections"]
    r0 = 5
    for i, (person, (rows, replies)) in enumerate(data.items()):
        top = r0 + i * 4
        ws.merge_cells(start_row=top, start_column=2, end_row=top + 2, end_column=2)
        cell = ws.cell(top, 2, person)
        cell.font = Font(size=14, bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=ACCENT[person])
        cell.alignment = Alignment(horizontal="center", vertical="center")
        sent = [r for r in rows if r["result"] == "sent"]
        values = [len(sent), sum(r["when"].date() == today for r in sent),
                  sum(r["when"].date() > today - timedelta(days=7) for r in sent),
                  sum(r["result"] == "captcha" for r in rows), sum(r["result"] == "stuck" for r in rows),
                  replies.get("next_step", 0), replies.get("rejection", 0)]
        for j, (k, v) in enumerate(zip(kpis, values)):
            col = 3 + j * 2
            ws.merge_cells(start_row=top, start_column=col, end_row=top, end_column=col + 1)
            ws.merge_cells(start_row=top + 1, start_column=col, end_row=top + 2, end_column=col + 1)
            t, n = ws.cell(top, col, k.upper()), ws.cell(top + 1, col, v)
            t.font, n.font = Font(size=8, bold=True, color=MUTED), Font(size=24, bold=True, color=ACCENT[person] if j < 3 else INK)
            for rr in range(top, top + 3):
                for cc in (col, col + 1):
                    ws.cell(rr, cc).fill = PatternFill("solid", fgColor=CARD)
            t.alignment = n.alignment = Alignment(horizontal="center", vertical="center")

    # chart data block (right side, kept visible but quiet)
    d0 = 14
    days = [today - timedelta(days=k) for k in range(13, -1, -1)]
    ws.cell(d0 - 1, 20, "Data for the charts").font = Font(bold=True, color=MUTED)
    ws.cell(d0, 20, "Day")
    for j, person in enumerate(data):
        ws.cell(d0, 21 + j, person)
    per_day = {p: Counter(r["when"].date() for r in rows if r["result"] == "sent") for p, (rows, _) in data.items()}
    for i, d in enumerate(days, 1):
        ws.cell(d0 + i, 20, d.strftime("%d %b"))
        for j, p in enumerate(data):
            ws.cell(d0 + i, 21 + j, per_day[p].get(d, 0))
    cum0 = d0 + len(days) + 2
    ws.cell(cum0, 20, "Day")
    for j, person in enumerate(data):
        ws.cell(cum0, 21 + j, f"{person} total")
    totals = {p: sum(v for d, v in per_day[p].items() if d < days[0]) for p in data}
    for i, d in enumerate(days, 1):
        ws.cell(cum0 + i, 20, d.strftime("%d %b"))
        for j, p in enumerate(data):
            totals[p] += per_day[p].get(d, 0)
            ws.cell(cum0 + i, 21 + j, totals[p])
    plat0 = cum0 + len(days) + 2
    plats = sorted({r["platform"] for rows, _ in data.values() for r in rows if r["result"] == "sent"})
    ws.cell(plat0, 20, "Platform")
    for j, person in enumerate(data):
        ws.cell(plat0, 21 + j, person)
    for i, pl in enumerate(plats, 1):
        ws.cell(plat0 + i, 20, pl)
        for j, (p, (rows, _)) in enumerate(data.items()):
            ws.cell(plat0 + i, 21 + j, sum(r["platform"] == pl and r["result"] == "sent" for r in rows))
    st0 = plat0 + len(plats) + 2
    ws.cell(st0, 20, "Status")
    for j, person in enumerate(data):
        ws.cell(st0, 21 + j, person)
    for i, s in enumerate(["sent", "captcha", "stuck"], 1):
        ws.cell(st0 + i, 20, label(s))
        for j, (p, (rows, _)) in enumerate(data.items()):
            ws.cell(st0 + i, 21 + j, sum(r["result"] == s for r in rows))
    for rr in range(d0 - 1, st0 + 4):
        for cc in range(20, 23):
            ws.cell(rr, cc).font = Font(size=9, color=MUTED)

    colors = [ACCENT[p] for p in data]
    bar = BarChart()
    bar.type, bar.grouping, bar.overlap = "col", "clustered", -10
    bar.title, bar.y_axis.title = "Applications sent per day (last 14 days)", "Sent"
    bar.add_data(Reference(ws, min_col=21, max_col=20 + len(data), min_row=d0, max_row=d0 + len(days)), titles_from_data=True)
    bar.set_categories(Reference(ws, min_col=20, min_row=d0 + 1, max_row=d0 + len(days)))
    for s, c in zip(bar.series, colors):
        s.graphicalProperties.solidFill = c
        s.graphicalProperties.line.solidFill = c
    bar.height, bar.width = 8.5, 17
    ws.add_chart(bar, "B14")

    line = LineChart()
    line.title, line.y_axis.title = "Total applications over time", "Sent"
    line.add_data(Reference(ws, min_col=21, max_col=20 + len(data), min_row=cum0, max_row=cum0 + len(days)), titles_from_data=True)
    line.set_categories(Reference(ws, min_col=20, min_row=cum0 + 1, max_row=cum0 + len(days)))
    for s, c in zip(line.series, colors):
        s.graphicalProperties.line.solidFill = c
        s.graphicalProperties.line.width = 32000
        s.smooth = False
    line.height, line.width = 8.5, 13
    ws.add_chart(line, "K14")

    for j, person in enumerate(data):
        pie = PieChart()
        pie.title = f"{person}: where applications went"
        pie.add_data(Reference(ws, min_col=21 + j, min_row=plat0, max_row=plat0 + len(plats)), titles_from_data=True)
        pie.set_categories(Reference(ws, min_col=20, min_row=plat0 + 1, max_row=plat0 + len(plats)))
        pie.dataLabels = DataLabelList()
        pie.dataLabels.showPercent = True
        pie.height, pie.width = 8.5, 13 if j else 17
        ws.add_chart(pie, "B32" if j == 0 else "K32")

    status = BarChart()
    status.type, status.grouping = "bar", "clustered"
    status.title = "Sent vs waiting on CAPTCHA vs needs an answer"
    status.add_data(Reference(ws, min_col=21, max_col=20 + len(data), min_row=st0, max_row=st0 + 3), titles_from_data=True)
    status.set_categories(Reference(ws, min_col=20, min_row=st0 + 1, max_row=st0 + 3))
    for s, c in zip(status.series, colors):
        s.graphicalProperties.solidFill = c
    status.height, status.width = 7.5, 30
    ws.add_chart(status, "B50")

    # latest sends, both people
    l0 = 66
    ws.cell(l0, 2, "Latest applications sent").font = Font(size=13, bold=True, color=INK)
    hdr = ["When (IST)", "Who", "Company", "Role", "Platform"]
    spans = [(2, 3), (4, 4), (5, 7), (8, 13), (14, 15)]
    for (a, b), h in zip(spans, hdr):
        ws.merge_cells(start_row=l0 + 1, start_column=a, end_row=l0 + 1, end_column=b)
        c = ws.cell(l0 + 1, a, h)
        c.font, c.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor=INK)
    latest = sorted(((r, p) for p, (rows, _) in data.items() for r in rows if r["result"] == "sent"), key=lambda x: x[0]["when"], reverse=True)[:25]
    for i, (r, p) in enumerate(latest, 2):
        vals = [r["when"].strftime("%d %b %H:%M"), p, r["company"], r["title"], r["platform"]]
        for (a, b), v in zip(spans, vals):
            ws.merge_cells(start_row=l0 + i, start_column=a, end_row=l0 + i, end_column=b)
            c = ws.cell(l0 + i, a, v)
            c.fill = PatternFill("solid", fgColor=CARD)
            c.font = Font(color=ACCENT[p] if a == 4 else INK, bold=a == 4)


# ---- Unanswered questions: answers typed in the sheet are taught to Kairos on the next rebuild ----
QTAB = "Unanswered questions"
QHEAD = ["Person", "Asked on", "Company", "Role", "Question", "Type", "Options", "Kairos guessed", "Your answer", "Link"]
JUNK = re.compile(r"filter|subscribe|toggle theme|skip to|rate this page|chatbot|leave (this field )?empty|^disable |slider|"
                  r"want to level up|apply now$|captcha|newsletter|follow us|drop a query|courses|cookie|search jobs|"
                  r"find your perfect job|translate|i.ll do it later|^try again$|^none$|^photo$|^india \(\+91\)$|switch account", re.I)


def harvest_answers():
    """Answers typed in the sheet -> `jobs coach` for that person (exact reuse next time, escalation closed)."""
    f = DRIVE / NAME
    if not f.exists():
        return 0
    try:
        wb = load_workbook(f, read_only=True, data_only=True)
    except Exception:
        return 0
    if QTAB not in wb.sheetnames:
        return 0
    done = 0
    for row in wb[QTAB].iter_rows(min_row=2, values_only=True):
        row = dict(zip(QHEAD, row))
        ans = str(row.get("Your answer") or "").strip()
        home = PEOPLE.get(str(row.get("Person") or "").strip())
        if not ans or not home or not row.get("Question"):
            continue
        env = {**os.environ, "JOBS_HOME": str(home)}
        r = subprocess.run([str(JOBS / ".venv/bin/python"), "-m", "engine.cli", "coach", str(row["Question"]), ans,
                            "--kind", str(row.get("Type") or "text"), "--why", "tracker sheet"],
                           cwd=JOBS, env=env, capture_output=True, text=True)
        done += r.returncode == 0
    return done


def open_questions(person, home):
    f = home / "data" / "escalations.jsonl"
    if not f.exists():
        return []
    out, seen = [], set()
    for line in f.read_text().splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        q = (e.get("q") or "").strip()
        if e.get("status") != "open" or e["fp"] in seen or len(q) < 6 or len(q) > 220 or JUNK.search(q) \
                or e.get("kind") in ("toggle", "checkbox") and not e.get("options"):
            continue
        seen.add(e["fp"])
        opts = [o for o in (e.get("options") or []) if o and not re.match(r"^(select|choose|--)", o, re.I)]
        out.append({"Person": person, "Asked on": e.get("at", "")[:10], "Company": e.get("company", ""), "Role": e.get("title", ""),
                    "Question": q, "Type": e.get("kind", "text"), "Options": " | ".join(opts)[:300],
                    "Kairos guessed": e.get("local") or "", "Your answer": "", "Link": e.get("url", ""), "_opts": opts})
    return sorted(out, key=lambda r: r["Asked on"], reverse=True)


def questions_sheet(wb):
    ws = wb.create_sheet(QTAB)
    ws.sheet_properties.tabColor = "DC2626"
    ws.append(QHEAD)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor=INK)
        c.alignment = Alignment(vertical="center", wrap_text=True)
    people = DataValidation(type="list", formula1=f'"{",".join(PEOPLE)}"', allow_blank=False)
    ws.add_data_validation(people)
    rows = [r for p, home in PEOPLE.items() for r in open_questions(p, home)]
    for i, r in enumerate(rows, start=2):
        ws.append([r[h] for h in QHEAD])
        people.add(ws.cell(i, 1))
        ws.cell(i, 1).font = Font(bold=True, color=ACCENT[r["Person"]])
        ws.cell(i, 9).fill = PatternFill("solid", fgColor="FEF9C3")
        opts = '"' + ",".join(o.replace('"', "'").replace(",", ";") for o in r["_opts"]) + '"'
        if r["_opts"] and len(opts) <= 250:
            dv = DataValidation(type="list", formula1=opts, allow_blank=True)
            ws.add_data_validation(dv)
            dv.add(ws.cell(i, 9))
        if r["Link"]:
            ws.cell(i, 10).hyperlink = r["Link"]
        for c in ws[i]:
            c.alignment = Alignment(vertical="top", wrap_text=True)
            c.border = BOX
    for col, w in zip("ABCDEFGHIJ", [12, 11, 22, 28, 60, 9, 34, 22, 44, 30]):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:J{max(2, len(rows) + 1)}"
    return len(rows)


# ---- LinkedIn: manual apply: jobs from LinkedIn alert emails; Kairos never opens LinkedIn ----
LTAB = "LinkedIn - apply yourself"
LHEAD = ["Person", "Found", "Fit", "Company", "Role", "Location", "From", "Why it fits", "Applied? (type yes)", "Link", "Job ID"]


def harvest_linkedin():
    """'yes' typed in the LinkedIn tab -> that job is marked applied (and counted as a LinkedIn send) for that person."""
    f = DRIVE / NAME
    if not f.exists():
        return 0
    try:
        wb = load_workbook(f, read_only=True, data_only=True)
    except Exception:
        return 0
    if LTAB not in wb.sheetnames:
        return 0
    done = 0
    rows = wb[LTAB].iter_rows(values_only=True)
    head = [str(h or "") for h in next(rows, [])]
    for row in rows:
        row = dict(zip(head, row))
        home = PEOPLE.get(str(row.get("Person") or "").strip())
        if not home or not str(row.get("Applied? (type yes)") or "").strip().lower().startswith(("y", "done", "applied")):
            continue
        con = sqlite3.connect(home / "data" / "jobs.db", timeout=30)
        hit = con.execute("UPDATE jobs SET status='applied' WHERE id=? AND status NOT IN ('applied','closed')", (row.get("Job ID"),)).rowcount
        if hit:
            msg = {"result": "sent", "company": row.get("Company"), "title": row.get("Role"), "location": row.get("Location") or "",
                   "url": row.get("Link"), "via": "LinkedIn, applied by hand"}
            con.execute("INSERT INTO events (at, level, source, message) VALUES (?,?,?,?)",
                        (datetime.now(timezone.utc).isoformat(timespec="seconds"), "info", "apply:linkedin", json.dumps(msg)))
        con.commit()
        con.close()
        done += hit
    return done


def linkedin_rows(person, home, days=14):
    db = home / "data" / "jobs.db"
    if not db.exists():
        return []
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "SELECT j.id, j.company, j.title, j.location, MIN(s.seen_at), s.url, m.score, m.reasons, m.blockers, GROUP_CONCAT(DISTINCT s.source) FROM job_sources s "
            "JOIN jobs j ON j.id=s.job_id LEFT JOIN matches m ON m.job_id=j.id WHERE s.source IN ('linkedin_alert','linkedin_search') "
            "AND j.status NOT IN ('applied','closed') AND s.seen_at >= ? GROUP BY j.id",
            ((datetime.now(timezone.utc) - timedelta(days=days)).isoformat(),)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    con.close()
    out = []
    for jid, company, title, loc, seen, url, score, reasons, blockers, srcs in rows:
        if blockers and blockers != "[]":
            continue
        why = "; ".join((json.loads(reasons) if reasons else [])[:2])
        out.append({"Person": person, "Found": datetime.fromisoformat(seen).astimezone(IST).strftime("%Y-%m-%d"),
                    "Fit": round(score or 0), "Company": company, "Role": title, "Location": loc or "",
                    "From": " + ".join(x for x in ("Search" if "search" in srcs else "", "Alert" if "alert" in srcs else "") if x), "Why it fits": why[:200],
                    "Applied? (type yes)": "", "Link": url, "Job ID": jid})
    return out


def linkedin_sheet(wb):
    ws = wb.create_sheet(LTAB, 1)
    ws.sheet_properties.tabColor = "0A66C2"
    ws.append(LHEAD)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="0A66C2")
        c.alignment = Alignment(vertical="center", wrap_text=True)
    rows = sorted((r for p, home in PEOPLE.items() for r in linkedin_rows(p, home)), key=lambda r: (r["Person"], -r["Fit"]))
    for i, r in enumerate(rows, start=2):
        ws.append([r[h] for h in LHEAD])
        ws.cell(i, 1).font = Font(bold=True, color=ACCENT[r["Person"]])
        ws.cell(i, 9).fill = PatternFill("solid", fgColor="FEF9C3")
        ws.cell(i, 10).hyperlink = r["Link"]
        ws.cell(i, 10).font = Font(color="0A66C2", underline="single")
        for c in ws[i]:
            c.alignment = Alignment(vertical="top", wrap_text=True)
            c.border = BOX
    for col, w in zip("ABCDEFGHIJK", [12, 11, 6, 26, 40, 24, 10, 48, 14, 44, 10]):
        ws.column_dimensions[col].width = w
    ws.column_dimensions["K"].hidden = True
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:K{max(2, len(rows) + 1)}"
    return len(rows)


def build():
    taught = harvest_answers()                       # read sheet answers before rewriting
    marked = harvest_linkedin()                      # LinkedIn jobs marked as applied by hand
    data = {p: rows_for(p, home) for p, home in PEOPLE.items()}
    wb = Workbook()
    dashboard(wb, data)
    for p, (rows, _) in data.items():
        person_sheet(wb, p, rows)
    asked = questions_sheet(wb)
    li = linkedin_sheet(wb)
    local = PRIMARY / "data" / NAME
    local.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False, dir=local.parent) as tmp:
        wb.save(tmp.name)
    shutil.move(tmp.name, local)
    if DRIVE != local.parent and DRIVE.parent.exists():
        DRIVE.mkdir(exist_ok=True)
        shutil.copy2(local, DRIVE / (NAME + ".part"))
        (DRIVE / (NAME + ".part")).replace(DRIVE / NAME)
    sent = {p: sum(r["result"] == "sent" for r in rows) for p, (rows, _) in data.items()}
    print(f"{datetime.now(IST):%H:%M} tracker: {sent}, questions open {asked}, answers taught {taught}, linkedin to apply {li}, marked applied {marked}", flush=True)


if __name__ == "__main__":
    build()
