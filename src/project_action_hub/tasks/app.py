"""Opening the app: what an interface gets (App), and what only this package uses (Internals)."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from project_action_hub.bootstrap import build_repo_catalog, build_repo_run_store, build_schedule_store
from project_action_hub.core.clock import Clock
from project_action_hub.core.config import LoadedConfig, load_config
from project_action_hub.core.logging import configure_logging
from project_action_hub.core.tasking import Engine, RunSubmitter, TaskQueue, TaskRegistry, open_engine, scope_loader
from project_action_hub.ops.repo_tasks import RepoRunStore
from project_action_hub.ops.schedules import ScheduleStore
from project_action_hub.services.repos import RepoCatalog
from project_action_hub.tasks import declarations


@dataclass(frozen=True)
class Internals:
    """What the calls in tasks/ work with. An interface never gets it: it calls them instead."""

    engine: Engine
    submitter: RunSubmitter
    repo_runs: RepoRunStore
    schedules: ScheduleStore


@dataclass(frozen=True)
class App:
    """The open app, as an interface sees it. It passes it to the calls in tasks/ for everything else."""

    config: LoadedConfig
    queue: TaskQueue
    repos: RepoCatalog
    _internals: Internals = field(repr=False)


def internals(app: App) -> Internals:
    """For the modules of tasks/ only."""
    return app._internals


def read_config(
    *,
    config_dir: Path | None = None,
    environment: str | None = None,
    scope: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> LoadedConfig:
    """The config alone: no folders, database or log files are created."""
    return load_config(config_dir=config_dir, environment=environment, scope=scope, environ=environ)


def open_app(  # noqa: PLR0913 - every option is a keyword with a default
    *,
    config_dir: Path | None = None,
    environment: str | None = None,
    environ: Mapping[str, str] | None = None,
    overrides: Mapping[str, object] | None = None,
    console_level: str | None = None,
    configure_logs: bool = True,
    registry: TaskRegistry | None = None,
    clock: Clock | None = None,
) -> App:
    """Load the config, open the engine (runtime folders and database) and, unless told not to, start logging."""
    config = load_config(config_dir=config_dir, environment=environment, environ=environ, overrides=overrides)
    engine = open_engine(
        config,
        registry or declarations.REGISTRY,
        clock=clock,
        migrations=declarations.MIGRATIONS,
        load_scope=scope_loader(config, environ=environ, overrides=overrides),
    )
    if configure_logs:
        configure_logging(
            config.settings.logging,
            config.paths.logs_dir,
            console_level=console_level,
        )
    return App(
        config=config,
        queue=TaskQueue(engine),
        repos=build_repo_catalog(config, clock=clock),
        _internals=Internals(
            engine=engine,
            submitter=RunSubmitter(engine),
            repo_runs=build_repo_run_store(config, clock=engine.clock),
            schedules=build_schedule_store(config, clock=engine.clock),
        ),
    )
