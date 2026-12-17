"""End to end: copy the template to a temporary folder, run scripts/init_project.py there, then run the checks
(ruff, mypy, pytest with coverage) in the copy. Needs git and uv, and the network or uv's cache for `uv lock` and
`uv sync`. Skipped in a project, where the template has already been initialised."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import init_project
import pytest

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
GIT = shutil.which("git")
UV = shutil.which("uv")
TIMEOUT = 600


def run(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in {"VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT"}}
    return subprocess.run(  # noqa: S603 - fixed commands
        command, cwd=cwd, env=env, capture_output=True, text=True, timeout=TIMEOUT, check=False
    )


def copy_repo(target: Path) -> Path:
    """What a new repository made from the template starts with: the tracked and unignored files, one commit."""
    assert GIT is not None
    listed = run([GIT, "ls-files", "--cached", "--others", "--exclude-standard", "-z"], REPO).stdout
    for relative in filter(None, listed.split("\0")):
        if (REPO / relative).is_file():
            (target / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO / relative, target / relative)
    identity = ["-c", "user.name=e2e", "-c", "user.email=e2e@example.com"]
    for command in (["init", "-q"], ["add", "-A"], [*identity, "commit", "-q", "-m", "template"]):
        assert run([GIT, *command], target).returncode == 0
    return target


@pytest.mark.skipif(GIT is None or UV is None, reason="needs git and uv")
@pytest.mark.skipif((REPO / init_project.MARKER).exists(), reason="this repository is a project, not the template")
def test_init_project_new_copy_passes_every_check(tmp_path: Path) -> None:
    # Arrange
    assert UV is not None
    project = copy_repo(tmp_path / "project")

    # Act
    init = run([sys.executable, "scripts/init_project.py", "--name", "e2e-demo", "--owner", "@e2e-org/team"], project)

    # Assert
    assert init.returncode == 0, init.stdout + init.stderr
    assert (project / "src/e2e_demo/main.py").is_file()
    leftovers = [
        relative
        for relative, text in init_project.text_files(project)
        if init_project.PACKAGE_PATTERN.search(text) or init_project.NAME_PATTERN.search(text)
    ]
    assert leftovers == []
    for command in (
        [UV, "sync", "--locked"],
        [UV, "run", "--no-sync", "ruff", "check", "."],
        [UV, "run", "--no-sync", "ruff", "format", "--check", "."],
        [UV, "run", "--no-sync", "python", "-m", "mypy"],
        [UV, "run", "--no-sync", "python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--cov"],
        [UV, "run", "--no-sync", "python", "-m", "e2e_demo", "tasks"],
    ):
        result = run(command, project)
        assert result.returncode == 0, f"{' '.join(command[1:])} failed:\n{result.stdout}\n{result.stderr}"
