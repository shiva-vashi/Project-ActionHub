"""Tests for RepoCatalog: reading repos.json and each onboarded repository's task manifest."""

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from helpers.clock import FakeClock
from helpers.repos import manifest, repo_entry, write_contract_dir, write_repo, write_repos
from project_action_hub.core.exceptions import RepoCatalogError, RepoNotFoundError, UnknownTaskError
from project_action_hub.core.tasking import InvalidRequestError
from project_action_hub.services.repos import (
    RepoCatalog,
    RetryRule,
    is_routable_name,
    load_validator,
    read_snapshot,
    safe_file_name,
    snapshot_file,
)


@pytest.fixture
def contract_dir(tmp_path: Path) -> Path:
    return write_contract_dir(tmp_path / "contract")


def catalog_with(contract_dir: Path, *entries: dict[str, object], clock: FakeClock | None = None) -> RepoCatalog:
    write_repos(contract_dir, list(entries))
    return RepoCatalog(contract_dir, clock=clock)


def test_repos_valid_manifest_loads_tasks(contract_dir: Path, tmp_path: Path) -> None:
    # Arrange
    root = write_repo(tmp_path / "video-maker", manifest())
    catalog = catalog_with(contract_dir, repo_entry(root))

    # Act
    repos = catalog.repos()

    # Assert
    assert len(repos) == 1
    repo = repos[0]
    assert repo.ok
    assert repo.name == "Video-Maker"
    assert repo.path == root
    assert repo.description == "Makes and uploads videos."
    assert repo.onboarded == "2026-12-17"
    assert repo.manifest is not None
    assert [task.name for task in repo.tasks] == ["create-playlist", "status"]


def test_repos_task_fields_come_from_the_manifest(contract_dir: Path, tmp_path: Path) -> None:
    # Arrange
    catalog = catalog_with(contract_dir, repo_entry(write_repo(tmp_path / "video-maker", manifest())))

    # Act
    playlist = catalog.get("Video-Maker").task("create-playlist")
    status = catalog.get("Video-Maker").task("status")

    # Assert
    assert playlist.category == "publishing"
    assert playlist.required == ("name",)
    assert playlist.rules == ("tone needs name",)
    assert set(playlist.inputs["properties"]) == {"name", "tone"}
    assert (playlist.exclusive, playlist.supports_dry_run, playlist.prints_only) == (True, True, False)
    assert (status.category, status.required, status.rules) == (None, (), ())
    assert (status.exclusive, status.supports_dry_run, status.prints_only) == (False, False, True)


def test_repos_missing_manifest_is_a_problem_and_others_still_load(contract_dir: Path, tmp_path: Path) -> None:
    # Arrange
    missing = tmp_path / "missing"
    missing.mkdir()
    good = write_repo(tmp_path / "good", manifest("Good"))
    catalog = catalog_with(contract_dir, repo_entry(missing, name="Missing"), repo_entry(good, name="Good"))

    # Act
    broken, loaded = catalog.repos()

    # Assert
    assert not broken.ok
    assert broken.tasks == ()
    assert broken.manifest is None
    assert "doesn't exist" in broken.problems[0]
    assert loaded.ok


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        pytest.param("{not json", "can't be read", id="not-json"),
        pytest.param({"schema_version": "1"}, "'app' is a required property", id="breaks-schema"),
        pytest.param(manifest("Someone-Else"), "app.name is 'Someone-Else'", id="name-mismatch"),
    ],
)
def test_repos_unusable_manifest_lists_the_problem(
    contract_dir: Path, tmp_path: Path, document: object, expected: str
) -> None:
    # Arrange
    catalog = catalog_with(contract_dir, repo_entry(write_repo(tmp_path / "video-maker", document)))

    # Act
    repo = catalog.get("Video-Maker")

    # Assert
    assert not repo.ok
    assert any(expected in problem for problem in repo.problems), repo.problems


def test_repos_manifest_rule_beyond_the_schema_is_a_problem(contract_dir: Path, tmp_path: Path) -> None:
    # Arrange: a dry run with no invoke.dry_run_args passes the schema but breaks validate.py's own rules
    document = manifest()
    del document["invoke"]["dry_run_args"]
    catalog = catalog_with(contract_dir, repo_entry(write_repo(tmp_path / "video-maker", document)))

    # Act
    repo = catalog.get("Video-Maker")

    # Assert
    assert repo.problems == ("tasks/create-playlist: supports_dry_run is true, but invoke.dry_run_args is empty",)


def test_repos_manifest_outside_the_repository_is_refused(contract_dir: Path, tmp_path: Path) -> None:
    # Arrange: the manifest file exists, but only by leaving the repository folder
    write_repo(tmp_path, manifest(), manifest_file="outside.json")
    root = tmp_path / "video-maker"
    root.mkdir()
    catalog = catalog_with(contract_dir, repo_entry(root, manifest_file="../outside.json"))

    # Act
    repo = catalog.get("Video-Maker")

    # Assert
    assert repo.problems == ("manifest '../outside.json' is outside the repository",)


def test_repos_relative_path_is_refused(contract_dir: Path) -> None:
    # Arrange
    entry = repo_entry(Path("video-maker"))
    catalog = catalog_with(contract_dir, entry)

    # Act
    repo = catalog.get("Video-Maker")

    # Assert
    assert repo.problems == ("path 'video-maker' isn't absolute",)


def test_repos_empty_list_loads_no_repos(contract_dir: Path) -> None:
    # Act
    repos = RepoCatalog(contract_dir).repos()

    # Assert
    assert repos == ()


def test_get_unknown_repo_raises(contract_dir: Path) -> None:
    # Arrange
    catalog = RepoCatalog(contract_dir)

    # Act / Assert
    with pytest.raises(RepoNotFoundError, match="No onboarded repository 'Nope'"):
        catalog.get("Nope")


def test_task_unknown_name_raises(contract_dir: Path, tmp_path: Path) -> None:
    # Arrange
    repo = catalog_with(contract_dir, repo_entry(write_repo(tmp_path / "video-maker", manifest()))).get("Video-Maker")

    # Act / Assert
    with pytest.raises(UnknownTaskError, match="Video-Maker has no task 'nope'"):
        repo.task("nope")


def test_repos_loads_once_until_reloaded(contract_dir: Path, tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    root = write_repo(tmp_path / "video-maker", manifest())
    catalog = catalog_with(contract_dir, repo_entry(root), clock=clock)
    first = catalog.snapshot()
    document = manifest()
    document["app"]["description"] = "Changed."
    write_repo(root, document)
    clock.advance(60)

    # Act
    cached = catalog.get("Video-Maker").description
    reloaded = catalog.reload()

    # Assert
    assert cached == "Makes and uploads videos."
    assert reloaded.repos[0].description == "Changed."
    assert first.loaded_at == datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
    assert reloaded.loaded_at == datetime(2026, 12, 12, 10, 1, tzinfo=UTC)


def test_reload_broken_repos_file_raises_and_keeps_the_last_catalog(contract_dir: Path, tmp_path: Path) -> None:
    # Arrange
    catalog = catalog_with(contract_dir, repo_entry(write_repo(tmp_path / "video-maker", manifest())))
    catalog.reload()
    (contract_dir / "repos.json").write_text('{"schema_version": "2", "repos": []}', encoding="utf-8")

    # Act
    with pytest.raises(RepoCatalogError, match="breaks the contract"):
        catalog.reload()

    # Assert
    assert [repo.name for repo in catalog.repos()] == ["Video-Maker"]


def test_reload_repo_listed_twice_raises(contract_dir: Path, tmp_path: Path) -> None:
    # Arrange
    root = write_repo(tmp_path / "video-maker", manifest())
    catalog = catalog_with(contract_dir, repo_entry(root), repo_entry(root))

    # Act / Assert
    with pytest.raises(RepoCatalogError, match="'Video-Maker' is listed twice"):
        catalog.reload()


@pytest.mark.parametrize("name", ["a/b", ".", ".."])
def test_reload_name_a_url_path_cant_hold_raises(contract_dir: Path, tmp_path: Path, name: str) -> None:
    # Arrange
    root = write_repo(tmp_path / "repo", manifest(name))
    catalog = catalog_with(contract_dir, repo_entry(root, name))

    # Act / Assert
    with pytest.raises(RepoCatalogError, match=f"can't address: {re.escape(repr(name))} "):
        catalog.reload()


@pytest.mark.parametrize(
    ("name", "expected"), [("a/b", False), (".", False), ("..", False), ("a\\b", True), ("...", True)]
)
def test_is_routable_name(name: str, *, expected: bool) -> None:
    assert is_routable_name(name) is expected


@pytest.mark.parametrize(
    ("remove", "expected"),
    [
        pytest.param("repos.json", "can't be read", id="no-repos-file"),
        pytest.param("validate.py", "validator .* is missing", id="no-validator"),
    ],
)
def test_reload_missing_contract_file_raises(contract_dir: Path, remove: str, expected: str) -> None:
    # Arrange
    (contract_dir / remove).unlink()

    # Act / Assert
    with pytest.raises(RepoCatalogError, match=expected):
        RepoCatalog(contract_dir).reload()


def test_reload_validator_that_fails_to_import_raises(contract_dir: Path) -> None:
    # Arrange
    (contract_dir / "validate.py").write_text("raise RuntimeError('broken')\n", encoding="utf-8")

    # Act / Assert
    with pytest.raises(RepoCatalogError, match="can't be loaded: broken"):
        RepoCatalog(contract_dir).reload()


# Manifest copies


def test_reload_saves_each_usable_manifest_and_removes_stale_copies(contract_dir: Path, tmp_path: Path) -> None:
    # Arrange
    snapshots = tmp_path / "manifests"
    good = write_repo(tmp_path / "video-maker", manifest())
    broken = write_repo(tmp_path / "broken", "not json")
    write_repos(contract_dir, [repo_entry(good), repo_entry(broken, name="Broken")])
    stale = write_repo(snapshots, "{}", manifest_file="Gone.json") / "Gone.json"
    catalog = RepoCatalog(contract_dir, clock=FakeClock(), snapshot_dir=snapshots)

    # Act
    catalog.reload()
    saved = read_snapshot(snapshots, "Video-Maker")

    # Assert
    assert saved.manifest == manifest()
    assert saved.path == good
    assert saved.taken_at == "2026-12-12T10:00:00.000+00:00"
    assert not stale.exists()
    with pytest.raises(RepoNotFoundError, match="No usable manifest of 'Broken'"):
        read_snapshot(snapshots, "Broken")


def test_reload_keeps_the_copy_fixed_until_the_next_reload(contract_dir: Path, tmp_path: Path) -> None:
    # Arrange
    snapshots = tmp_path / "manifests"
    root = write_repo(tmp_path / "video-maker", manifest())
    write_repos(contract_dir, [repo_entry(root)])
    catalog = RepoCatalog(contract_dir, snapshot_dir=snapshots)
    catalog.reload()
    changed = manifest()
    changed["app"]["description"] = "Changed."
    write_repo(root, changed)

    # Act
    before = read_snapshot(snapshots, "Video-Maker").manifest["app"]["description"]
    catalog.reload()
    after = read_snapshot(snapshots, "Video-Maker").manifest["app"]["description"]

    # Assert
    assert (before, after) == ("Makes and uploads videos.", "Changed.")


def test_reload_copies_that_cant_be_written_raise(contract_dir: Path, tmp_path: Path) -> None:
    # Arrange: a file where the folder should be
    blocker = tmp_path / "manifests"
    blocker.write_text("", encoding="utf-8")
    catalog = RepoCatalog(contract_dir, snapshot_dir=blocker)

    # Act / Assert
    with pytest.raises(RepoCatalogError, match="manifest copies"):
        catalog.reload()


def test_read_snapshot_unreadable_copy_raises(tmp_path: Path) -> None:
    # Arrange
    snapshot_file(tmp_path, "Video-Maker").write_text("not json", encoding="utf-8")

    # Act / Assert
    with pytest.raises(RepoCatalogError, match="can't be read"):
        read_snapshot(tmp_path, "Video-Maker")


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("Video-Maker", "Video-Maker", id="safe"),
        pytest.param("my repo/x", "my_repo_x-", id="unsafe"),
    ],
)
def test_safe_file_name_keeps_safe_names_and_hashes_others(name: str, expected: str) -> None:
    # Act
    safe = safe_file_name(name)

    # Assert
    assert safe.startswith(expected)
    assert (safe == name) == (expected == name)


# The contract's checks


def test_validator_input_problems_names_each_bad_input(contract_dir: Path) -> None:
    # Arrange
    validator = load_validator(contract_dir)
    schema = {
        "type": "object",
        "required": ["name"],
        "properties": {"name": {"type": "string"}, "count": {"type": "integer", "minimum": 1}},
    }

    # Act
    problems = validator.input_problems(schema, {"count": 0})

    # Assert
    assert problems == ["'name' is a required property", "count: 0 is less than the minimum of 1"]


def test_validator_build_argv_places_inputs_and_refuses_bad_ones(contract_dir: Path) -> None:
    # Arrange
    validator = load_validator(contract_dir)

    # Act
    argv = validator.build_argv(manifest(), "create-playlist", {"name": "Temples", "tone": "calm"}, dry_run=True)

    # Assert
    assert argv == [
        *("uv", "run", "python", "main.py"),
        *("--create-playlist", "Temples", "--tone", "calm", "--dry-run"),
    ]
    with pytest.raises(InvalidRequestError, match="create-playlist needs name"):
        validator.build_argv(manifest(), "create-playlist", {}, dry_run=False)


@pytest.mark.parametrize(
    ("fields", "timeout", "rule"),
    [
        pytest.param({}, None, RetryRule(), id="undeclared"),
        pytest.param({"timeout_seconds": 0, "retry": {"safe": False}}, 0, RetryRule(), id="no-limit"),
        pytest.param(
            {"timeout_seconds": 90.5, "retry": {"safe": True, "max_attempts": 2}}, 90.5, RetryRule(True, 2), id="both"
        ),
    ],
)
def test_repos_task_timeout_and_retry_come_from_the_manifest(
    contract_dir: Path, tmp_path: Path, fields: dict[str, Any], timeout: float | None, rule: RetryRule
) -> None:
    # Arrange
    document = manifest()
    document["tasks"][0].update(fields)
    catalog = catalog_with(contract_dir, repo_entry(write_repo(tmp_path / "video-maker", document)))

    # Act
    task = catalog.get("Video-Maker").task("create-playlist")

    # Assert
    assert (task.timeout_seconds, task.retry) == (timeout, rule)


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        pytest.param({"timeout_seconds": -1}, "less than the minimum of 0", id="negative-timeout"),
        pytest.param({"timeout_seconds": "60"}, "is not of type 'number'", id="text-timeout"),
        pytest.param({"retry": True}, "is not of type 'object'", id="retry-not-an-object"),
        pytest.param({"retry": {}}, "'safe' is a required property", id="retry-without-safe"),
        pytest.param({"retry": {"safe": True, "max_attempts": 1}}, "less than the minimum of 2", id="one-attempt"),
        pytest.param(
            {"retry": {"safe": False, "max_attempts": 2}},
            "retry.max_attempts is given, but retry.safe is false",
            id="attempts-of-an-unsafe-task",
        ),
    ],
)
def test_validator_refuses_a_bad_timeout_or_retry(contract_dir: Path, fields: dict[str, Any], expected: str) -> None:
    # Arrange
    document = manifest()
    document["tasks"][0].update(fields)

    # Act
    problems = load_validator(contract_dir).manifest_problems(document)

    # Assert
    assert len(problems) == 1
    assert expected in problems[0]


@pytest.mark.parametrize(
    ("rule", "allowed"),
    [
        pytest.param(RetryRule(), [False, False, False], id="unsafe"),
        pytest.param(RetryRule(safe=True), [True, True, True], id="no-limit-of-its-own"),
        pytest.param(RetryRule(safe=True, max_attempts=3), [True, True, False], id="three"),
    ],
)
def test_retry_rule_allows_attempts_two_to_its_maximum(rule: RetryRule, allowed: list[bool]) -> None:
    assert [rule.allows(attempt) for attempt in (2, 3, 4)] == allowed
