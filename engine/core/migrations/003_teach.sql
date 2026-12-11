-- Teach mode: what the app learned by watching the user apply by hand in the dedicated Chrome.

CREATE TABLE teach_sessions (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at TEXT NOT NULL,
  beat_at    TEXT,                        -- updated every few seconds while recording
  ended_at   TEXT,
  steps      INTEGER NOT NULL DEFAULT 0,
  answers    INTEGER NOT NULL DEFAULT 0
);

-- One row per application step the user completed (Next, Review, Submit ...).
-- The ordered steps for a site are the raw material for that site's recipe.
CREATE TABLE teach_steps (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id INTEGER NOT NULL REFERENCES teach_sessions(id),
  at         TEXT NOT NULL,
  host       TEXT NOT NULL,
  url        TEXT NOT NULL,
  trigger    TEXT NOT NULL,               -- the button he pressed
  fields     TEXT NOT NULL                -- JSON: every field on the form at that moment, secrets removed
);
CREATE INDEX idx_teach_steps_host ON teach_steps(host);

-- Question and answer memory: the same question is never asked twice.
CREATE TABLE qa_memory (
  fingerprint TEXT PRIMARY KEY,           -- the question's wording, normalised
  question    TEXT NOT NULL,              -- as last seen on a page
  kind        TEXT NOT NULL,              -- text | textarea | select | radio | checkbox | file ...
  options     TEXT,                       -- JSON list when the form offered choices
  answer      TEXT NOT NULL,
  intent      TEXT,                       -- what the question is really asking, when recognised
  hosts       TEXT NOT NULL DEFAULT '[]', -- JSON list of sites it was seen on
  times       INTEGER NOT NULL DEFAULT 1,
  varies      INTEGER NOT NULL DEFAULT 0, -- 1 when different answers were given on different forms
  state       TEXT NOT NULL DEFAULT 'confirmed',
  first_seen  TEXT NOT NULL,
  last_seen   TEXT NOT NULL
);
