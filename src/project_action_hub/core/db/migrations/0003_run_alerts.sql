-- Alerts waiting to be sent: one row per finished run and webhook service, written in the same transaction as the
-- run's end and deleted once the alert is sent or given up.
CREATE TABLE run_alerts (
    run_id      TEXT NOT NULL REFERENCES task_runs (run_id) ON DELETE CASCADE,
    service     TEXT NOT NULL,              -- discord, slack
    created_at  TEXT NOT NULL,              -- when the run ended
    tries       INTEGER NOT NULL DEFAULT 0, -- tries started so far
    next_try_at TEXT NOT NULL,              -- not tried before; a claim moves it on, so a dead sender's alert is freed
    PRIMARY KEY (run_id, service)
);

CREATE INDEX ix_run_alerts_next_try ON run_alerts (next_try_at);
