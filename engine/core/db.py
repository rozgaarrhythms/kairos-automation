"""SQLite store: one file, WAL mode, numbered migrations, and the run/event ledger."""
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

CODE = Path(__file__).resolve().parents[2]                   # the engine itself (shared by every person)
ROOT = Path(os.environ.get("JOBS_HOME") or CODE)             # workspace home: holds data/ and profile/ (set JOBS_HOME per user)
DATA = ROOT / "data"
DB_PATH = DATA / "jobs.db"
PROFILE_DIR = ROOT / "profile"
MIGRATIONS = Path(__file__).resolve().parent / "migrations"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    DATA.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=30000")
    con.execute("PRAGMA foreign_keys=ON")
    migrate(con)
    return con


def migrate(con) -> int:
    """Apply every migration newer than the database's version. Returns the version."""
    version = con.execute("PRAGMA user_version").fetchone()[0]
    for path in sorted(MIGRATIONS.glob("*.sql")):
        number = int(path.name.split("_")[0])
        if number > version:
            con.executescript(path.read_text())
            con.execute(f"PRAGMA user_version = {number}")
            con.commit()
            version = number
    return version


class Run:
    """One pipeline run: writes a row to `runs`, events to `events`, and echoes to the terminal."""

    def __init__(self, con, kind):
        self.con, self.kind, self.stats = con, kind, {}
        self.id = con.execute("INSERT INTO runs (kind, started_at) VALUES (?, ?)", (kind, now())).lastrowid
        con.commit()

    def log(self, message, source=None, level="info"):
        self.con.execute("INSERT INTO events (run_id, at, level, source, message) VALUES (?,?,?,?,?)",
                         (self.id, now(), level, source, message))
        self.con.commit()
        prefix = f"[{source}] " if source else ""
        print(f"{'! ' if level == 'error' else ''}{prefix}{message}", file=sys.stderr if level == "error" else sys.stdout,
              flush=True)

    def finish(self):
        self.con.execute("UPDATE runs SET finished_at=?, stats=? WHERE id=?",
                         (now(), json.dumps(self.stats), self.id))
        self.con.commit()
