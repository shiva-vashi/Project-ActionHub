-- Find a repository's or a repository task's latest runs without reading the whole history. They're indexed on the
-- request in task_runs.params, not on repo_runs: a run has no repo_runs row until its command starts. Queries must
-- repeat these expressions and the condition as they are, or SQLite won't use the indexes.
CREATE INDEX ix_task_runs_repo ON task_runs (json_extract(params, '$.repo'), created_at) WHERE task = 'repo-task';
CREATE INDEX ix_task_runs_repo_task
    ON task_runs (json_extract(params, '$.repo'), json_extract(params, '$.task'), created_at)
    WHERE task = 'repo-task';
