"""What becomes of a run whose attempt failed, whoever noticed: the run's own process, or the worker that stopped it."""

from project_action_hub.core.config.models import TasksSettings
from project_action_hub.core.tasking.models import RunRecord, RunStatus
from project_action_hub.core.tasking.store import RunStore


def end_failed_attempt(  # noqa: PLR0913 - what's recorded
    store: RunStore,
    settings: TasksSettings,
    run: RunRecord,
    *,
    code: str,
    message: str,
    retryable: bool,
    exit_code: int,
) -> float | None:
    """Queue a retryable failure again while attempts are left; otherwise record the run as failed. Returns the seconds
    until the retry, or None when there is none."""
    if retryable and run.attempt < run.max_attempts:
        delay = settings.retry_delay_seconds(run.attempt)
        store.requeue(run.run_id, delay_seconds=delay, error_code=code, error_message=message)
        return delay
    store.finish(run.run_id, RunStatus.FAILED, exit_code=exit_code, error_code=code, error_message=message)
    return None
