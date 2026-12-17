"""Tests for the example feature: utilities.text, services.files, ops.reports and the word-count task."""

import json
from pathlib import Path

import pytest

from helpers.app import make_app
from project_action_hub import tasks
from project_action_hub.core.logging import LogContext
from project_action_hub.core.tasking import RunStatus, StepStatus, execute_run
from project_action_hub.services.files import LocalFiles
from project_action_hub.utilities.text import count_words


@pytest.mark.parametrize(("text", "words"), [("", 0), ("one", 1), (" one\ttwo\nthree  ", 3)])
def test_count_words_splits_on_whitespace(text: str, words: int) -> None:
    assert count_words(text) == words


def test_local_files_find_returns_sorted_relative_files(tmp_path: Path) -> None:
    # Arrange
    (tmp_path / "sub").mkdir()
    for name in ("b.txt", "a.txt", "sub/c.txt", "d.md"):
        (tmp_path / name).write_text("x", encoding="utf-8")

    # Act
    found = LocalFiles(tmp_path).find("**/*.txt")

    # Assert
    assert found == ["a.txt", "b.txt", "sub/c.txt"]


def test_local_files_read_text_outside_root_is_refused(tmp_path: Path) -> None:
    # Arrange
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.txt").write_text("inside", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside", encoding="utf-8")
    files = LocalFiles(root)

    # Act / Assert
    assert files.read_text("a.txt") == "inside"
    with pytest.raises(ValueError, match="outside"):
        files.read_text("../secret.txt")


def run_word_count(tmp_path: Path, params: dict[str, object], *, dry_run: bool = False) -> tuple[tasks.App, Path]:
    app = make_app(tmp_path)
    run = app.queue.submit("word-count", params, ctx=LogContext.start("trk-wc"), dry_run=dry_run)
    app.engine.store.claim(run.run_id, worker_id="w", host="h")
    execute_run(app.engine, run.run_id)
    return app, app.config.paths.output_dir / run.run_id


def test_word_count_task_counts_each_file_and_writes_the_report(tmp_path: Path) -> None:
    # Act
    app, output = run_word_count(tmp_path, {})

    # Assert
    record = app.queue.history()[0]
    assert (record.status, record.result) == (RunStatus.SUCCEEDED, {"files": 2, "words": 5})
    assert json.loads((output / "word_counts.json").read_text(encoding="utf-8")) == {"a.txt": 3, "b.txt": 2}
    steps = app.queue.steps(record.run_id)
    assert [(s.name, s.status) for s in steps] == [(n, StepStatus.SUCCEEDED) for n in ("find", "count", "write")]


def test_word_count_task_dry_run_writes_nothing(tmp_path: Path) -> None:
    # Act
    app, output = run_word_count(tmp_path, {"pattern": "a.txt"}, dry_run=True)

    # Assert
    assert app.queue.history()[0].result == {"files": 1, "words": 3}
    assert not (output / "word_counts.json").exists()
