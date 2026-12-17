"""Tests for scripts/init_project.py, on a small copy of the template's layout in a temporary folder."""

import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import init_project
import pytest

ARGS = ["--name", "order-sync", "--owner", "@shiva-vashi/orders", "--no-uv"]

TEMPLATE_FILES: dict[str, str] = {
    "src/app_template/__init__.py": '__version__ = version("app-template")\n',
    "src/app_template/core/x.py": 'from app_template.core import y\n_MARK = "_app_template_handler"\n',
    "src/app_template/core/y.py": "Y = 1\n",
    "tests/helpers/layers.py": 'PACKAGE = "app_template"\n',
    "pyproject.toml": 'name = "app-template"\n[project.scripts]\napp-template = "app_template.main:run"\n',
    "configs/config.json": '{"app": {"name": "app_template"}}\r\n',
    "README.md": "# app_template\n\nRun `python -m app_template`; not app_templates or my-app-template-x.\n",
    "LICENSE": "MIT License\n\nCopyright (c) 2025 Shiva-Vashi\n",
    ".github/CODEOWNERS": "* @OWNER\n",
    "CHANGELOG.md": "# Changelog\n\n## [Unreleased]\n\n- template history\n",
    "uv.lock": 'name = "app-template"\n',
    "docs/template/creating-a-project.md": "Template value `app_template`\n",
    "scripts/init_project.py": 'TEMPLATE_PACKAGE = "app_template"\n',
    ".venv/lib/app_template.py": "import app_template\n",
}


def make_template(root: Path) -> Path:
    for relative, text in TEMPLATE_FILES.items():
        write(root, relative, text)
    (root / "src/app_template/resources").mkdir()
    (root / "src/app_template/resources/blob.bin").write_bytes(b"\xff\xfeapp_template")
    return root


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def read(root: Path, relative: str) -> str:
    return (root / relative).read_bytes().decode("utf-8")


def snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def git(root: Path, *args: str) -> None:
    git_exe = shutil.which("git")
    assert git_exe is not None
    subprocess.run(  # noqa: S603
        [git_exe, "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def committed_template(root: Path) -> Path:
    make_template(root)
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "template")
    return root


def test_main_init_moves_package_folder_and_renames_imports(tmp_path: Path) -> None:
    # Arrange
    root = make_template(tmp_path)

    # Act
    code = init_project.main([*ARGS, "--force"], root=root)

    # Assert
    assert code == 0
    assert not (root / "src/app_template").exists()
    assert read(root, "src/order_sync/core/x.py") == 'from order_sync.core import y\n_MARK = "_order_sync_handler"\n'
    assert read(root, "src/order_sync/core/y.py") == "Y = 1\n"
    assert read(root, "tests/helpers/layers.py") == 'PACKAGE = "order_sync"\n'


def test_main_init_renames_project_command_and_app_names(tmp_path: Path) -> None:
    # Arrange
    root = make_template(tmp_path)

    # Act
    init_project.main([*ARGS, "--force"], root=root)

    # Assert
    assert (
        read(root, "pyproject.toml") == 'name = "order-sync"\n[project.scripts]\norder-sync = "order_sync.main:run"\n'
    )
    assert read(root, "src/order_sync/__init__.py") == '__version__ = version("order-sync")\n'
    assert read(root, "configs/config.json") == '{"app": {"name": "order_sync"}}\r\n'


def test_main_init_sets_readme_title_license_and_owner(tmp_path: Path) -> None:
    # Arrange
    root = make_template(tmp_path)

    # Act
    init_project.main([*ARGS, "--holder", "Orders Team", "--force"], root=root)

    # Assert
    readme = read(root, "README.md")
    assert readme.startswith("# order-sync\n")
    assert "`python -m order_sync`; not app_templates or my-app-template-x." in readme
    assert f"Copyright (c) {datetime.now(UTC).year} Orders Team\n" in read(root, "LICENSE")
    assert read(root, ".github/CODEOWNERS") == "* @shiva-vashi/orders\n"


def test_main_init_without_holder_keeps_license_holder(tmp_path: Path) -> None:
    # Arrange
    root = make_template(tmp_path)

    # Act
    init_project.main([*ARGS, "--force"], root=root)

    # Assert
    assert f"Copyright (c) {datetime.now(UTC).year} Shiva-Vashi\n" in read(root, "LICENSE")


def test_main_init_leaves_kept_skipped_and_binary_files_alone(tmp_path: Path) -> None:
    # Arrange
    root = make_template(tmp_path)

    # Act
    init_project.main([*ARGS, "--force"], root=root)

    # Assert
    for relative in (
        "uv.lock",
        "docs/template/creating-a-project.md",
        "scripts/init_project.py",
        ".venv/lib/app_template.py",
    ):
        assert read(root, relative) == TEMPLATE_FILES[relative]
    assert (root / "src/order_sync/resources/blob.bin").read_bytes() == b"\xff\xfeapp_template"


def test_main_init_writes_marker_and_fresh_changelog(tmp_path: Path) -> None:
    # Arrange
    root = make_template(tmp_path)

    # Act
    init_project.main([*ARGS, "--force"], root=root)

    # Assert
    marker = json.loads(read(root, ".github/template.json"))
    assert marker == {"template": "shiva-vashi/python-repo-template", "name": "order-sync", "package": "order_sync"}
    changelog = read(root, "CHANGELOG.md")
    assert "template history" not in changelog
    assert "Project created from the `shiva-vashi/python-repo-template` template." in changelog


def test_main_init_package_defaults_to_name_with_underscores(tmp_path: Path) -> None:
    # Arrange
    root = make_template(tmp_path)

    # Act
    init_project.main(["--name", "billing-api-v2", "--owner", "@me", "--no-uv", "--force"], root=root)

    # Assert
    assert (root / "src/billing_api_v2/core/x.py").is_file()


def test_main_init_explicit_package_is_used(tmp_path: Path) -> None:
    # Arrange
    root = make_template(tmp_path)

    # Act
    init_project.main([*ARGS, "--package", "orders", "--force"], root=root)

    # Assert
    assert read(root, "tests/helpers/layers.py") == 'PACKAGE = "orders"\n'
    assert 'name = "order-sync"' in read(root, "pyproject.toml")


def test_main_dry_run_lists_changes_and_writes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    root = committed_template(tmp_path)
    write(root, "README.md", "# app_template\n\nuncommitted\n")
    before = snapshot(root)

    # Act
    code = init_project.main(["--name", "order-sync", "--owner", "@me", "--dry-run"], root=root)

    # Assert
    assert code == 0
    assert snapshot(root) == before
    out = capsys.readouterr().out.splitlines()
    assert "edit   pyproject.toml" in out
    assert "move   src/app_template -> src/order_sync" in out
    assert "write  .github/template.json" in out
    assert "run    uv lock" in out
    assert "run    uv run --no-sync ruff format ." in out
    assert out[-1] == "Dry run: nothing written."


def test_main_init_twice_refuses(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    root = make_template(tmp_path)
    init_project.main([*ARGS, "--force"], root=root)

    # Act
    code = init_project.main([*ARGS, "--force"], root=root)

    # Assert
    assert code == 1
    assert "already initialised" in capsys.readouterr().err


def test_main_init_clean_git_tree_runs(tmp_path: Path) -> None:
    # Arrange
    root = committed_template(tmp_path)

    # Act
    code = init_project.main(ARGS, root=root)

    # Assert
    assert code == 0
    assert (root / "src/order_sync").is_dir()


def test_main_init_dirty_git_tree_refuses(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    root = committed_template(tmp_path)
    write(root, "notes.txt", "work in progress\n")
    before = snapshot(root)

    # Act
    code = init_project.main(ARGS, root=root)

    # Assert
    assert code == 1
    assert "uncommitted changes" in capsys.readouterr().err
    assert snapshot(root) == before


def test_main_init_dirty_git_tree_with_force_runs(tmp_path: Path) -> None:
    # Arrange
    root = committed_template(tmp_path)
    write(root, "notes.txt", "work in progress\n")

    # Act
    code = init_project.main([*ARGS, "--force"], root=root)

    # Assert
    assert code == 0


def test_main_init_outside_git_refuses_without_force(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    root = make_template(tmp_path)

    # Act
    code = init_project.main(ARGS, root=root)

    # Assert
    assert code == 1
    assert "not a git repository" in capsys.readouterr().err


def test_main_init_git_missing_refuses_without_force(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    root = committed_template(tmp_path)
    monkeypatch.setattr(shutil, "which", lambda _name: None)

    # Act
    code = init_project.main(ARGS, root=root)

    # Assert
    assert code == 1
    assert "git is missing" in capsys.readouterr().err


def test_main_init_without_template_package_refuses(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    write(tmp_path, "README.md", "# x\n")

    # Act
    code = init_project.main([*ARGS, "--force"], root=tmp_path)

    # Assert
    assert code == 1
    assert "no src/app_template/" in capsys.readouterr().err


def test_main_init_existing_target_package_refuses(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    root = make_template(tmp_path)
    (root / "src/order_sync").mkdir()

    # Act
    code = init_project.main([*ARGS, "--force"], root=root)

    # Assert
    assert code == 1
    assert "src/order_sync/ already exists" in capsys.readouterr().err


@pytest.mark.parametrize(
    "args",
    [
        ["--name", "Order-Sync", "--owner", "@me"],
        ["--name", "order_sync", "--owner", "@me"],
        ["--name", "order--sync", "--owner", "@me"],
        ["--name", "order-sync", "--owner", "me"],
        ["--name", "order-sync", "--owner", "@me", "--package", "class"],
        ["--name", "order-sync", "--owner", "@me", "--package", "json"],
        ["--name", "order-sync", "--owner", "@me", "--package", "Orders"],
        ["--name", "order-sync"],
        ["--owner", "@me"],
    ],
)
def test_main_bad_arguments_exit_2(tmp_path: Path, args: list[str]) -> None:
    # Arrange
    root = make_template(tmp_path)

    # Act
    with pytest.raises(SystemExit) as raised:
        init_project.main(args, root=root)

    # Assert
    assert raised.value.code == 2


def test_main_init_runs_uv_commands_in_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    root = make_template(tmp_path)
    calls: list[tuple[list[str], Path]] = []

    def fake_run(command: list[str], cwd: Path, check: bool) -> subprocess.CompletedProcess[str]:
        calls.append((command, cwd))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(subprocess, "run", fake_run)

    # Act
    code = init_project.main(["--name", "order-sync", "--owner", "@me", "--force"], root=root)

    # Assert
    assert code == 0
    assert calls == [
        (["/bin/uv", "lock"], root),
        (["/bin/uv", "sync"], root),
        (["/bin/uv", "run", "--no-sync", "ruff", "format", "."], root),
    ]


def test_main_init_uv_lock_failure_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    root = make_template(tmp_path)
    monkeypatch.setattr(shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(subprocess, "run", lambda command, **_: subprocess.CompletedProcess(command, 1))

    # Act
    code = init_project.main(["--name", "order-sync", "--owner", "@me", "--force"], root=root)

    # Assert
    assert code == 1
    assert "`uv lock` failed" in capsys.readouterr().err


def test_main_init_uv_missing_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    root = make_template(tmp_path)
    monkeypatch.setattr(shutil, "which", lambda _name: None)

    # Act
    code = init_project.main(["--name", "order-sync", "--owner", "@me", "--force"], root=root)

    # Assert
    assert code == 1
    assert "uv not found" in capsys.readouterr().err


def test_main_remap_moves_pulled_template_files_onto_project_package(tmp_path: Path) -> None:
    # Arrange: a project, then a template pull that brings src/app_template/ back with a change and a new file
    root = make_template(tmp_path)
    init_project.main([*ARGS, "--force"], root=root)
    write(root, "src/order_sync/ops.py", "PROJECT = True\n")
    make_template(root)
    write(root, "src/app_template/core/y.py", "from app_template import core\nY = 2\n")
    write(root, "src/app_template/core/new/z.py", "import app_template\n")
    write(root, "docs/new.md", "Run `app-template tasks`.\n")

    # Act
    code = init_project.main(["--remap"], root=root)

    # Assert
    assert code == 0
    assert not (root / "src/app_template").exists()
    assert read(root, "src/order_sync/core/y.py") == "from order_sync import core\nY = 2\n"
    assert read(root, "src/order_sync/core/new/z.py") == "import order_sync\n"
    assert read(root, "src/order_sync/ops.py") == "PROJECT = True\n"
    assert (root / "src/order_sync/resources/blob.bin").read_bytes() == b"\xff\xfeapp_template"
    assert read(root, "docs/new.md") == "Run `order-sync tasks`.\n"
    assert read(root, "scripts/init_project.py") == TEMPLATE_FILES["scripts/init_project.py"]


def test_main_remap_with_unrenamed_package_renames_names_only(tmp_path: Path) -> None:
    # Arrange
    root = make_template(tmp_path)
    init_project.main([*ARGS, "--package", "app_template", "--force"], root=root)
    write(root, "docs/new.md", "Run `app-template tasks`.\n")

    # Act
    code = init_project.main(["--remap"], root=root)

    # Assert
    assert code == 0
    assert (root / "src/app_template/core/x.py").is_file()
    assert read(root, "docs/new.md") == "Run `order-sync tasks`.\n"


def test_main_remap_dry_run_writes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    root = make_template(tmp_path)
    init_project.main([*ARGS, "--force"], root=root)
    make_template(root)
    before = snapshot(root)
    capsys.readouterr()

    # Act
    code = init_project.main(["--remap", "--dry-run"], root=root)

    # Assert
    assert code == 0
    assert snapshot(root) == before
    assert "move   src/app_template/core/y.py -> src/order_sync/core/y.py" in capsys.readouterr().out


def test_main_remap_without_marker_refuses(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    root = make_template(tmp_path)

    # Act
    code = init_project.main(["--remap"], root=root)

    # Assert
    assert code == 1
    assert "no .github/template.json" in capsys.readouterr().err
