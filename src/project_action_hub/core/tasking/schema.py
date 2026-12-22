"""Creating and upgrading the database's tables, before any store uses them."""

from collections.abc import Sequence
from pathlib import Path

from project_action_hub.core.db import CORE_MIGRATIONS, MigrationSource, SqliteStore, apply_migrations
from project_action_hub.core.tasking.locks import FileLock

MIGRATE_LOCK_TIMEOUT = 30.0


class Schema(SqliteStore):
    def upgrade(self, migrate_lock: Path, features: Sequence[MigrationSource] = ()) -> list[str]:
        """Apply the core's schema changes and those of `features` that are missing, under the migration lock. Returns
        what was applied."""
        with FileLock(migrate_lock).hold(MIGRATE_LOCK_TIMEOUT), self._connect() as conn:
            return apply_migrations(conn, (CORE_MIGRATIONS, *features), self.clock)
