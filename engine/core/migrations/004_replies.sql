-- Emails about applications, read from Gmail: confirmations, rejections, next steps.
CREATE TABLE IF NOT EXISTS replies (
  thread_id  TEXT PRIMARY KEY,
  at         TEXT NOT NULL,
  company    TEXT,
  subject    TEXT,
  sender     TEXT,
  kind       TEXT NOT NULL,                -- confirmation | rejection | next_step | other
  url        TEXT
);
