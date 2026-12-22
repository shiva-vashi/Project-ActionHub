"""Engine: the registry, run store, locks, config and clock that the queue, executor and dispatcher share.

open_engine() is the one call an entry point needs: it creates the runtime folders and the database schema.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from project_action_hub.core.clock import Clock, SystemClock
from project_action_hub.core.config import LoadedConfig, ensure_folders
from project_action_hub.core.db import CORE_MIGRATIONS, MigrationSource, database_path
from project_action_hub.core.tasking.alerts import AlertRules
from project_action_hub.core.tasking.locks import LockFolder
from project_action_hub.core.tasking.registry import TaskRegistry
from project_action_hub.core.tasking.store import RunStore

LOCKS_DIR = "locks"


@dataclass(frozen=True)
class Engine:
    registry: TaskRegistry
    store: RunStore
    locks: LockFolder
    config: LoadedConfig
    clock: Clock


def open_engine(
    config: LoadedConfig,
    registry: TaskRegistry,
    *,
    clock: Clock | None = None,
    migrations: Sequence[MigrationSource] = (),
) -> Engine:
    """Create the runtime folders, apply the core's and `migrations`' schema changes, and return the engine."""
    ensure_folders(config.paths)
    clock = clock or SystemClock()
    locks = LockFolder(config.paths.metadata_dir / LOCKS_DIR, config.settings.tasks.max_concurrent)
    store = RunStore(database_path(config.paths.metadata_dir), clock, AlertRules.of(config.settings.alerts))
    store.initialize(locks.migrate_lock_path, (CORE_MIGRATIONS, *migrations))
    return Engine(registry=registry, store=store, locks=locks, config=config, clock=clock)
