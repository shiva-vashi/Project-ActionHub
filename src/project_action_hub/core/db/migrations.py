"""Schema migrations: numbered SQL files applied once each, in order, per source.

Each source is a folder of `NNNN_name.sql` files. The core's tables come from `project_action_hub/core/db/migrations/`;
a feature adds its own source (its own folder and name), so core and project migrations never share numbers.
Applied migrations are recorded in `schema_migrations`. The caller holds the migration lock, so two processes
starting together don't apply the same file twice.
"""

import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from importlib.resources import files
from importlib.resources.abc import Traversable

from project_action_hub.core.clock import Clock, to_iso
from project_action_hub.core.exceptions import AppError

MIGRATION_FILE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")


@dataclass(frozen=True)
class MigrationSource:
    name: str
    folder: Traversable


CORE_MIGRATIONS = MigrationSource("core", files("project_action_hub.core.db").joinpath("migrations"))


class MigrationError(AppError):
    """A migration file is misnamed, numbered twice, or failed to apply."""


def apply_migrations(conn: sqlite3.Connection, sources: Sequence[MigrationSource], clock: Clock) -> list[str]:
    """Apply every migration not applied yet; returns "<source>/<file>" for each one applied now."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " source TEXT NOT NULL, version INTEGER NOT NULL, name TEXT NOT NULL, applied_at TEXT NOT NULL,"
        " PRIMARY KEY (source, version))"
    )
    applied: list[str] = []
    for source in sources:
        done = {
            row[0] for row in conn.execute("SELECT version FROM schema_migrations WHERE source = ?", (source.name,))
        }
        for version, name, script in pending(source):
            if version in done:
                continue
            try:
                conn.executescript(f"BEGIN IMMEDIATE;\n{script}\n;")
                conn.execute(
                    "INSERT INTO schema_migrations (source, version, name, applied_at) VALUES (?, ?, ?, ?)",
                    (source.name, version, name, to_iso(clock.now())),
                )
                conn.execute("COMMIT")
            except sqlite3.Error as exc:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise MigrationError(f"{source.name}/{name} failed: {exc}") from exc
            applied.append(f"{source.name}/{name}")
    return applied


def pending(source: MigrationSource) -> list[tuple[int, str, str]]:
    """(version, file name, SQL) for every migration file of `source`, in version order."""
    found: dict[int, tuple[str, str]] = {}
    for item in source.folder.iterdir():
        if not item.name.endswith(".sql"):
            continue
        match = MIGRATION_FILE.match(item.name)
        if not match:
            raise MigrationError(f"{source.name}/{item.name}: name migrations NNNN_lowercase_name.sql")
        version = int(match.group(1))
        if version in found:
            raise MigrationError(f"{source.name}: {found[version][0]} and {item.name} share version {version}")
        found[version] = (item.name, item.read_text(encoding="utf-8"))
    return [(version, *found[version]) for version in sorted(found)]
