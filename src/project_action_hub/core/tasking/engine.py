"""Engine: the registry, run store, locks, config and clock that the queue, executor and dispatcher share.

open_engine() is the one call an entry point needs: it creates the runtime folders and the database schema.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from project_action_hub.core.clock import Clock, SystemClock
from project_action_hub.core.config import LoadedConfig, ensure_folders, load_config
from project_action_hub.core.db import MigrationSource, database_path
from project_action_hub.core.tasking.alerts import AlertRules
from project_action_hub.core.tasking.locks import LockFolder
from project_action_hub.core.tasking.registry import TaskRegistry
from project_action_hub.core.tasking.schema import Schema
from project_action_hub.core.tasking.store import RunStore

LOCKS_DIR = "locks"

type ScopeLoader = Callable[[str], LoadedConfig]  # a scope's name → the config with its file applied


@dataclass(frozen=True)
class Engine:
    registry: TaskRegistry
    store: RunStore
    locks: LockFolder
    config: LoadedConfig
    clock: Clock
    load_scope: ScopeLoader = field(repr=False)  # it may hold environment variables, which can be secrets


def scope_loader(
    config: LoadedConfig,
    *,
    environ: Mapping[str, str] | None = None,
    overrides: Mapping[str, object] | None = None,
) -> ScopeLoader:
    """Loads a scope's config from `config`'s folder and environment. Give it the `environ` (default: this process's)
    and `overrides` that `config` was loaded with, so they win over the scope's file too."""

    # A closure, not functools.partial: a partial's repr shows its arguments, and environ can hold secrets.
    def load(scope: str) -> LoadedConfig:
        return load_config(
            config_dir=config.config_dir,
            environment=config.environment.value,
            scope=scope,
            overrides=overrides,
            environ=environ,
        )

    return load


def open_engine(
    config: LoadedConfig,
    registry: TaskRegistry,
    *,
    clock: Clock | None = None,
    migrations: Sequence[MigrationSource] = (),
    load_scope: ScopeLoader | None = None,
) -> Engine:
    """Create the runtime folders, apply the core's and `migrations`' schema changes, and return the engine.
    `load_scope` loads the config of a run with a scope; by default scope_loader(config)."""
    ensure_folders(config.paths)
    clock = clock or SystemClock()
    locks = LockFolder(config.paths.metadata_dir / LOCKS_DIR, config.settings.tasks.max_concurrent)
    database = database_path(config.paths.metadata_dir)
    Schema(database, clock).upgrade(locks.migrate_lock_path, migrations)
    store = RunStore(database, clock, on_finish=(AlertRules.of(config.settings.alerts).queue,))
    return Engine(
        registry=registry,
        store=store,
        locks=locks,
        config=config,
        clock=clock,
        load_scope=load_scope or scope_loader(config),
    )
