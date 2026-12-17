-- A repository task's run: what ran and how far it got, from its progress events. One row per run, for its latest
-- attempt; deleted with the run.
CREATE TABLE repo_runs (
    run_id           TEXT PRIMARY KEY REFERENCES task_runs (run_id) ON DELETE CASCADE,
    repo             TEXT NOT NULL,
    task             TEXT NOT NULL,
    attempt          INTEGER NOT NULL,
    argv             TEXT NOT NULL,              -- JSON array: the command line that ran
    done             INTEGER,                    -- items finished, from the latest progress
    total            INTEGER,                    -- items in the run, when known
    reported_outcome TEXT,                       -- the run.finished event's outcome
    exit_code        INTEGER,
    outcome          TEXT,                       -- from the exit code, through the manifest's exit_codes
    started_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);

-- The items a run worked on, in the order they first appeared.
CREATE TABLE repo_run_items (
    run_id        TEXT NOT NULL REFERENCES task_runs (run_id) ON DELETE CASCADE,
    item_id       TEXT NOT NULL,
    seq           INTEGER NOT NULL,
    name          TEXT NOT NULL,
    status        TEXT NOT NULL,                 -- running, succeeded, failed, skipped
    started_at    TEXT,
    finished_at   TEXT,
    error_message TEXT,
    PRIMARY KEY (run_id, item_id)
);

-- Lines for the run's page: the events' messages and errors, and what ActionHub noticed (bad event lines, waits).
CREATE TABLE repo_run_logs (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id  TEXT NOT NULL REFERENCES task_runs (run_id) ON DELETE CASCADE,
    time    TEXT NOT NULL,
    level   TEXT NOT NULL,                       -- debug, info, warning, error
    source  TEXT NOT NULL,                       -- app: from the events file; hub: from ActionHub
    message TEXT NOT NULL
);

CREATE INDEX ix_repo_run_logs_run ON repo_run_logs (run_id, id);
