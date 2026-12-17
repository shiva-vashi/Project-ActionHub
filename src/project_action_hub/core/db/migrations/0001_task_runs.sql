-- Task runs: the queue, the running runs and their history, one row per run.
CREATE TABLE task_runs (
    run_id           TEXT PRIMARY KEY,
    task             TEXT NOT NULL,
    params           TEXT NOT NULL,              -- JSON object
    scope            TEXT NOT NULL DEFAULT '',
    tracking_id      TEXT NOT NULL,
    source           TEXT NOT NULL DEFAULT '',   -- the interface that queued it: console, api, web, schedule
    priority         INTEGER NOT NULL DEFAULT 0, -- higher runs first
    status           TEXT NOT NULL,              -- queued, running, succeeded, failed, cancelled
    exclusive        INTEGER NOT NULL DEFAULT 0, -- 1: needs every lock slot
    dry_run          INTEGER NOT NULL DEFAULT 0,
    attempt          INTEGER NOT NULL DEFAULT 0, -- attempts started so far
    max_attempts     INTEGER NOT NULL,
    not_before       TEXT,                       -- a retry isn't started before this time
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL,
    started_at       TEXT,
    finished_at      TEXT,
    worker_id        TEXT,                       -- the worker that started the current attempt
    host             TEXT,
    pid              INTEGER,
    exit_code        INTEGER,
    error_code       TEXT,
    error_message    TEXT,
    result           TEXT                        -- JSON
);

CREATE INDEX ix_task_runs_queue ON task_runs (status, priority DESC, created_at, run_id);
CREATE INDEX ix_task_runs_created ON task_runs (created_at DESC);

-- One row per step of a run's attempt.
CREATE TABLE task_steps (
    run_id        TEXT NOT NULL REFERENCES task_runs (run_id) ON DELETE CASCADE,
    seq           INTEGER NOT NULL,
    attempt       INTEGER NOT NULL,
    name          TEXT NOT NULL,
    status        TEXT NOT NULL,                 -- running, succeeded, failed, cancelled
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    duration_ms   REAL,
    error_code    TEXT,
    error_message TEXT,
    PRIMARY KEY (run_id, seq)
);
