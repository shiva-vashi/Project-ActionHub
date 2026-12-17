"""SQLite connections: WAL mode so readers never wait for the writer, foreign keys on, autocommit by default."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

DATABASE_FILE = "app.db"
BUSY_TIMEOUT_SECONDS = 10.0


def database_path(metadata_dir: Path) -> Path:
    return metadata_dir / DATABASE_FILE


def connect(path: Path) -> sqlite3.Connection:
    """A connection in autocommit mode: use transaction() for changes that must happen together."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT_SECONDS, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
    """BEGIN ... COMMIT, or ROLLBACK on an exception. `immediate` takes the write lock at once, so a
    read-then-write (claiming the next queued run) can't race another process."""
    conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
