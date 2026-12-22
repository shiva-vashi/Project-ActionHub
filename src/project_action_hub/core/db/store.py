"""SqliteStore: what every class that keeps rows in the app's database shares.

Each call opens its own connection: SQLite connections are cheap, and this keeps a store safe to share between threads.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from project_action_hub.core.clock import Clock, to_iso
from project_action_hub.core.db.connection import connect


class SqliteStore:
    def __init__(self, path: Path, clock: Clock) -> None:
        self.path = path
        self.clock = clock

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """A connection for the block, closed after it. It's in autocommit mode: see transaction()."""
        with closing(connect(self.path)) as conn:
            yield conn

    def _now(self) -> str:
        """The current time as it's stored."""
        return to_iso(self.clock.now())
