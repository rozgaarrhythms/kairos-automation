-- One row per real job. The same role seen on several boards collapses here.
CREATE TABLE jobs (
  id          TEXT PRIMARY KEY,           -- hash of company_key + title_key
  title       TEXT NOT NULL,
  title_key   TEXT NOT NULL,
  company     TEXT NOT NULL,
  company_key TEXT NOT NULL,
  location    TEXT,
  remote      INTEGER,                    -- 1 remote, 0 not, NULL unknown
  description TEXT,
  apply_url   TEXT,                       -- best place to apply found so far
  apply_via   TEXT,                       -- greenhouse | lever | ashby | linkedin | naukri | ...
  salary      TEXT,
  posted_at   TEXT,
  first_seen  TEXT NOT NULL,
  last_seen   TEXT NOT NULL,
  status      TEXT NOT NULL DEFAULT 'new' -- new | shortlisted | rejected | queued | applied | closed
);
CREATE INDEX idx_jobs_company ON jobs(company_key);

-- Every place a job was seen.
CREATE TABLE job_sources (
  source    TEXT NOT NULL,
  source_id TEXT NOT NULL,
  job_id    TEXT NOT NULL REFERENCES jobs(id),
  url       TEXT,
  seen_at   TEXT NOT NULL,
  PRIMARY KEY (source, source_id)
);
CREATE INDEX idx_sources_job ON job_sources(job_id);

CREATE TABLE matches (
  job_id        TEXT PRIMARY KEY REFERENCES jobs(id),
  score         REAL NOT NULL,            -- 0 to 100
  title_score   REAL,
  keyword_score REAL,
  semantic_score REAL,
  family        TEXT,
  reasons       TEXT,                     -- JSON list, shown in UI
  flags         TEXT,                     -- JSON list of soft penalties
  blockers      TEXT,                     -- JSON list; non-empty means filtered out
  scored_at     TEXT NOT NULL,
  profile_hash  TEXT
);

-- Titles that match the candidate's target role. Grows by itself.
CREATE TABLE title_map (
  title_key TEXT PRIMARY KEY,
  title     TEXT NOT NULL,
  family    TEXT NOT NULL,
  origin    TEXT NOT NULL,                -- seed | discovered | manual
  enabled   INTEGER NOT NULL DEFAULT 1,
  added_at  TEXT NOT NULL,
  evidence_job TEXT                       -- job that taught us this title
);

-- Company career boards we read directly.
CREATE TABLE boards (
  ats        TEXT NOT NULL,               -- greenhouse | lever | ashby
  slug       TEXT NOT NULL,
  company    TEXT,
  ok         INTEGER NOT NULL DEFAULT 1,
  jobs       INTEGER,
  checked_at TEXT,
  PRIMARY KEY (ats, slug)
);

-- The answer bank. Phase 2 adds wording fingerprints on top of this.
CREATE TABLE answers (
  intent     TEXT PRIMARY KEY,
  answer     TEXT,
  state      TEXT NOT NULL DEFAULT 'inferred',  -- confirmed | inferred | missing | sensitive
  source     TEXT,
  updated_at TEXT NOT NULL
);

CREATE TABLE feedback (
  job_id  TEXT PRIMARY KEY REFERENCES jobs(id),
  verdict TEXT NOT NULL,                  -- yes | no
  note    TEXT,
  at      TEXT NOT NULL
);

CREATE TABLE embeddings (
  key   TEXT PRIMARY KEY,                 -- kind:id:texthash
  vec   BLOB NOT NULL
);

CREATE TABLE runs (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  kind        TEXT NOT NULL,
  started_at  TEXT NOT NULL,
  finished_at TEXT,
  stats       TEXT
);

CREATE TABLE events (
  id      INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id  INTEGER,
  at      TEXT NOT NULL,
  level   TEXT NOT NULL,
  source  TEXT,
  message TEXT NOT NULL
);
