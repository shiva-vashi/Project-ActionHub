"""Tests for the SQLite connection and schema migrations."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from helpers.clock import FakeClock
from project_action_hub.core.db import (
    CORE_MIGRATIONS,
    MigrationError,
    MigrationSource,
    apply_migrations,
    connect,
    transaction,
)


def source(tmp_path: Path, files: dict[str, str], name: str = "feature") -> MigrationSource:
    folder = tmp_path / name
    folder.mkdir()
    for file, sql in files.items():
        (folder / file).write_text(sql, encoding="utf-8")
    return MigrationSource(name, folder)


def tables(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_connect_uses_wal_and_foreign_keys(tmp_path: Path) -> None:
    # Act
    with closing(connect(tmp_path / "sub" / "app.db")) as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        keys = conn.execute("PRAGMA foreign_keys").fetchone()[0]

    # Assert
    assert (mode, keys) == ("wal", 1)


def insert_then_fail(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO t VALUES (1)")
    raise RuntimeError("stop")


def test_transaction_exception_rolls_back(tmp_path: Path) -> None:
    # Arrange
    with closing(connect(tmp_path / "app.db")) as conn:
        conn.execute("CREATE TABLE t (x INTEGER)")

        # Act
        with pytest.raises(RuntimeError), transaction(conn):
            insert_then_fail(conn)

        # Assert
        assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0


def test_apply_migrations_core_creates_task_tables_once(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    with closing(connect(tmp_path / "app.db")) as conn:
        # Act
        first = apply_migrations(conn, [CORE_MIGRATIONS], clock)
        second = apply_migrations(conn, [CORE_MIGRATIONS], clock)

        # Assert
        assert first == ["core/0001_task_runs.sql", "core/0002_task_runs_lock_key.sql", "core/0003_run_alerts.sql"]
        assert second == []
        assert {"task_runs", "task_steps", "run_alerts", "schema_migrations"} <= tables(conn)


def test_apply_migrations_runs_files_in_version_order_per_source(tmp_path: Path) -> None:
    # Arrange
    feature = source(
        tmp_path,
        {
            "0002_add_column.sql": "ALTER TABLE items ADD COLUMN size INTEGER;",
            "0001_items.sql": "CREATE TABLE items (id INTEGER PRIMARY KEY);",
            "notes.txt": "ignored",
        },
    )

    # Act
    with closing(connect(tmp_path / "app.db")) as conn:
        applied = apply_migrations(conn, [CORE_MIGRATIONS, feature], FakeClock())
        columns = [row[1] for row in conn.execute("PRAGMA table_info(items)")]

    # Assert
    assert [name for name in applied if name.startswith("feature/")] == [
        "feature/0001_items.sql",
        "feature/0002_add_column.sql",
    ]
    assert columns == ["id", "size"]


def test_apply_migrations_failing_file_rolls_back_and_raises(tmp_path: Path) -> None:
    # Arrange
    feature = source(tmp_path, {"0001_bad.sql": "CREATE TABLE ok (id INTEGER); CREATE TABLE broken (;"})

    # Act / Assert
    with closing(connect(tmp_path / "app.db")) as conn:
        with pytest.raises(MigrationError, match=r"feature/0001_bad\.sql failed"):
            apply_migrations(conn, [feature], FakeClock())
        assert "ok" not in tables(conn)
        assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 0


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({"1_items.sql": ""}, "name migrations NNNN_lowercase_name.sql"),
        ({"0001_a.sql": "", "0001_b.sql": ""}, "share version 1"),
    ],
)
def test_apply_migrations_bad_file_names_raise(tmp_path: Path, files: dict[str, str], message: str) -> None:
    # Arrange
    feature = source(tmp_path, files)

    # Act / Assert
    with closing(connect(tmp_path / "app.db")) as conn, pytest.raises(MigrationError, match=message):
        apply_migrations(conn, [feature], FakeClock())
