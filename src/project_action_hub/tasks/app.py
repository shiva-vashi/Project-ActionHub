"""Opening the app: its config, engine, queue and repositories."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from project_action_hub.bootstrap import build_repo_catalog
from project_action_hub.core.clock import Clock
from project_action_hub.core.config import LoadedConfig, load_config
from project_action_hub.core.logging import configure_logging
from project_action_hub.core.tasking import Engine, TaskQueue, TaskRegistry, open_engine, scope_loader
from project_action_hub.services.repos import RepoCatalog
from project_action_hub.tasks import declarations


@dataclass(frozen=True)
class App:
    config: LoadedConfig
    engine: Engine
    queue: TaskQueue
    repos: RepoCatalog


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
    return App(config=config, engine=engine, queue=TaskQueue(engine), repos=build_repo_catalog(config, clock=clock))
