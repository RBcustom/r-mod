-- Volunteer test reports from R Mod Assistant.
-- payload is the validated report, re-serialised as JSON.
CREATE TABLE reports (
  id TEXT PRIMARY KEY,
  received_at TEXT NOT NULL, -- ISO 8601, UTC
  schema INTEGER NOT NULL,
  mode TEXT NOT NULL,
  model TEXT NOT NULL,
  firmware TEXT NOT NULL,
  app_version TEXT NOT NULL,
  payload TEXT NOT NULL
);

CREATE INDEX reports_model_firmware ON reports (model, firmware);
