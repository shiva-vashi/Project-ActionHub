"""Tasks: every task any interface can queue, and the calls the interfaces make to run the app.

This package's names are what the interfaces use; its modules are private to it, one per job: declarations (the registry
and the tasks), app, repo_tasks, scheduling, runs and maintenance.

The interfaces never touch the engine: the App doesn't offer it. They call open_app() and then the App's queue,
run_here(), wait_for(), run_worker() or backup_database(). The App's repos lists the onboarded repositories and their
tasks; queue_repo_task() queues a run of one of them (the repo-task task), repo_progress() reads how far it got, and
repo_output_tail() and repo_output_text() read what its command printed. repo_runs(), last_repo_runs() and
last_task_runs() find a repository's latest runs, queued ones included. worker_count() says whether queued runs will
start, and an interface calls record_dead_runs() before it reads runs, so none that died shows as running.
create_schedule(), schedules(), get_schedule(), change_schedule() and delete_schedule() manage the schedules, whose runs
the worker queues; check_timing() reads when one runs, and schedule_of() finds the one that queued a run.
send_test_alerts() needs only the config, from read_config().
"""

from project_action_hub.ops.alerts import AlertTestResult
from project_action_hub.ops.repo_tasks import (
    REPO_TASK,
    OutputStream,
    RepoRunProgress,
    is_repo_task,
    repo_inputs_of,
    repo_task_of,
)
from project_action_hub.ops.schedules import Day, Every, Schedule, SkipKind, Timing, timing_fields, timing_label
from project_action_hub.services.files import TextTail
from project_action_hub.services.repos import Repo, RepoTask
from project_action_hub.tasks.app import App, open_app, read_config
from project_action_hub.tasks.declarations import MIGRATIONS, REGISTRY
from project_action_hub.tasks.maintenance import backup_database, send_test_alerts
from project_action_hub.tasks.repo_tasks import (
    last_repo_runs,
    last_task_runs,
    queue_repo_task,
    repo_output_tail,
    repo_output_text,
    repo_progress,
    repo_runs,
)
from project_action_hub.tasks.runs import (
    RUN_CLAIMED_COMMAND,
    child_command,
    child_environment,
    record_dead_runs,
    run_claimed,
    run_here,
    run_worker,
    wait_for,
    worker_command,
    worker_count,
)
from project_action_hub.tasks.scheduling import (
    ScheduleState,
    change_schedule,
    check_timing,
    create_schedule,
    current_time,
    delete_schedule,
    get_schedule,
    local_time,
    schedule_of,
    schedules,
)

# What the interfaces use: the calls below, and the types they read, so they import nothing under tasks/.
__all__ = [
    "MIGRATIONS",
    "REGISTRY",
    "REPO_TASK",
    "RUN_CLAIMED_COMMAND",
    "AlertTestResult",
    "App",
    "Day",
    "Every",
    "OutputStream",
    "Repo",
    "RepoRunProgress",
    "RepoTask",
    "Schedule",
    "ScheduleState",
    "SkipKind",
    "TextTail",
    "Timing",
    "backup_database",
    "change_schedule",
    "check_timing",
    "child_command",
    "child_environment",
    "create_schedule",
    "current_time",
    "delete_schedule",
    "get_schedule",
    "is_repo_task",
    "last_repo_runs",
    "last_task_runs",
    "local_time",
    "open_app",
    "queue_repo_task",
    "read_config",
    "record_dead_runs",
    "repo_inputs_of",
    "repo_output_tail",
    "repo_output_text",
    "repo_progress",
    "repo_runs",
    "repo_task_of",
    "run_claimed",
    "run_here",
    "run_worker",
    "schedule_of",
    "schedules",
    "send_test_alerts",
    "timing_fields",
    "timing_label",
    "wait_for",
    "worker_command",
    "worker_count",
]
