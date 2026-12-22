-- A schedule: one task of an onboarded repository with its inputs, and when the worker queues a run of it.
CREATE TABLE schedules (
    schedule_id INTEGER PRIMARY KEY AUTOINCREMENT, -- never reused: a run's source names it
    repo        TEXT NOT NULL,
    task        TEXT NOT NULL,
    inputs      TEXT NOT NULL,              -- JSON object
    dry_run     INTEGER NOT NULL DEFAULT 0,
    timing      TEXT NOT NULL,              -- JSON: every, and minute, at or days
    next_run_at TEXT,                       -- the next time a run is due; NULL while paused
    last_run_id TEXT,                       -- the last run it queued; housekeeping may have deleted that run
    last_run_at TEXT,                       -- when it was queued
    skipped_at  TEXT,                       -- the last due time that queued nothing
    skip_kind   TEXT,                       -- previous_run, missed, invalid
    skip_reason TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
