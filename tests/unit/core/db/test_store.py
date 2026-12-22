"""Tests for SqliteStore, the base of the classes that keep rows in the app's database."""

import sqlite3
from pathlib import Path

import pytest

from helpers.clock import FakeClock
from project_action_hub.core.clock import to_iso
from project_action_hub.core.db import SqliteStore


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
