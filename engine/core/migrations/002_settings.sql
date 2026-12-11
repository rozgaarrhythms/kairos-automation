-- Small facts the app remembers between runs (current CV file, ranking freshness).
CREATE TABLE settings (
  key   TEXT PRIMARY KEY,
  value TEXT
);
