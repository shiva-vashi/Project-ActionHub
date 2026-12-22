"""Tests for the queries a feature's store reads runs with."""

from contextlib import closing
from pathlib import Path

import pytest

from project_action_hub.core.db import connect
from project_action_hub.core.tasking.rows import last_run_each, latest_runs


@pytest.mark.parametrize("name", ["x' OR '1'='1", "a.b", ""])
def test_latest_runs_name_that_could_change_the_query_is_refused(tmp_path: Path, name: str) -> None:
    # Arrange
    with closing(connect(tmp_path / "app.db")) as conn:
        # Act, Assert
        with pytest.raises(ValueError, match="can't be used in a query"):
            latest_runs(conn, name, {}, limit=1)
        with pytest.raises(ValueError, match="can't be used in a query"):
            last_run_each(conn, "task", name, ["value"], {})
