"""Tests for SqliteStore, the base of the classes that keep rows in the app's database."""

import sqlite3
from pathlib import Path

import pytest

from helpers.clock import FakeClock
from project_action_hub.core.clock import to_iso
from project_action_hub.core.db import SqliteStore
from project_action_hub.core.exceptions import StorageError, StorageUnavailableError


class Notes(SqliteStore):
    """A small store, as a feature would write one."""

    def add(self) -> sqlite3.Connection:
        with self._connect() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS notes (at TEXT NOT NULL)")
            conn.execute("INSERT INTO notes VALUES (?)", (self._now(),))
        return conn

    def add_then_fail(self, seen: list[sqlite3.Connection]) -> None:
        with self._connect() as conn:
            seen.append(conn)
            raise RuntimeError("stop")

    def add_nothing(self) -> None:
        with self._connect() as conn:
            conn.execute("INSERT INTO notes VALUES (NULL)")

    def times(self) -> list[str]:
        with self._connect() as conn:
            return [row["at"] for row in conn.execute("SELECT at FROM notes")]


def assert_closed(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        conn.execute("SELECT 1")


def test_store_keeps_rows_in_its_file_with_the_time_of_its_clock(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    path = tmp_path / "sub" / "app.db"

    # Act
    Notes(path, clock).add()

    # Assert: another store on the same file reads them
    assert Notes(path, clock).times() == [to_iso(clock.now())]


def test_connect_closes_the_connection_after_the_block(tmp_path: Path) -> None:
    # Act
    conn = Notes(tmp_path / "app.db", FakeClock()).add()

    # Assert
    assert_closed(conn)


def test_connect_exception_closes_the_connection_and_is_raised(tmp_path: Path) -> None:
    # Arrange
    seen: list[sqlite3.Connection] = []

    # Act
    with pytest.raises(RuntimeError, match="stop"):
        Notes(tmp_path / "app.db", FakeClock()).add_then_fail(seen)

    # Assert
    assert_closed(seen[0])


def test_connect_missing_table_raises_storage_unavailable(tmp_path: Path) -> None:
    # Act
    with pytest.raises(StorageUnavailableError, match="no such table") as caught:
        Notes(tmp_path / "app.db", FakeClock()).times()

    # Assert: the driver's error is kept as the cause
    assert isinstance(caught.value.__cause__, sqlite3.OperationalError)


def test_connect_broken_constraint_raises_storage_error_that_no_retry_helps(tmp_path: Path) -> None:
    # Arrange
    store = Notes(tmp_path / "app.db", FakeClock())
    store.add()

    # Act
    with pytest.raises(StorageError) as caught:
        store.add_nothing()

    # Assert
    assert not isinstance(caught.value, StorageUnavailableError)
