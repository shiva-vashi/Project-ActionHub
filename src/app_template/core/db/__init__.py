"""Database: SQLite connections and numbered schema migrations."""

from app_template.core.db.connection import connect, database_path, transaction
from app_template.core.db.migrations import CORE_MIGRATIONS, MigrationError, MigrationSource, apply_migrations

__all__ = [
    "CORE_MIGRATIONS",
    "MigrationError",
    "MigrationSource",
    "apply_migrations",
    "connect",
    "database_path",
    "transaction",
]
