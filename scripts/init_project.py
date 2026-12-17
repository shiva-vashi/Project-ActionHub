"""Turn a fresh copy of the template into a project: rename the package, the command and the app, and record the
names for the template sync. Standard library only, so it runs before `uv sync`.

Run it once, from a clean git tree:

    python scripts/init_project.py --name order-sync --owner @shiva-vashi/orders [--package order_sync] [--dry-run]

The template-sync workflow runs it again with --remap: the template's files arrive under src/app_template/, and
--remap moves them onto the project's package and renames the names in them (see
docs/template/updating-from-the-template.md).

Exit codes: 0 done, 1 refused or failed, 2 bad arguments.
"""

import argparse
import json
import keyword
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

TEMPLATE_REPO = "shiva-vashi/python-repo-template"
TEMPLATE_PACKAGE = "app_template"
TEMPLATE_NAME = "app-template"
ROOT = Path(__file__).resolve().parents[1]
MARKER = ".github/template.json"

# Folders never read or written.
SKIP_DIRS = frozenset(
    {".git", ".venv", "var", "__pycache__", ".mypy_cache", ".ruff_cache", ".pytest_cache", "htmlcov", "test-results"}
)
# Files that keep the template's names: they describe the template, or this script rewrites them another way.
KEEP = frozenset(
    {
        ".github/workflows/template-sync.yml",
        "scripts/init_project.py",
        "tests/unit/scripts/test_init_project.py",
        "tests/integration/test_init_project.py",
        "docs/template/creating-a-project.md",
        "docs/template/updating-from-the-template.md",
        "CHANGELOG.md",
        "uv.lock",
    }
)

PACKAGE_PATTERN = re.compile(rf"(?<![A-Za-z0-9]){TEMPLATE_PACKAGE}(?![A-Za-z0-9])")
NAME_PATTERN = re.compile(rf"(?<![\w-]){TEMPLATE_NAME}(?![\w-])")
TITLE_PATTERN = re.compile(r"\A# .*$", re.MULTILINE)
COPYRIGHT_PATTERN = re.compile(r"^Copyright \(c\) \d{4} (?P<holder>.+)$", re.MULTILINE)
OWNER_PLACEHOLDER = "@OWNER"

CHANGELOG = f"""# Changelog

All notable changes to this project are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Project created from the `{TEMPLATE_REPO}` template.
"""


class InitError(Exception):
    """The script refuses to go on; the message says why and what to do."""


@dataclass(frozen=True)
class Names:
    name: str  # project and command, e.g. order-sync
    package: str  # import package, e.g. order_sync


@dataclass
class Plan:
    """Every change, worked out before anything is written. Paths are relative to the root, in today's layout."""

    edits: dict[str, str] = field(default_factory=dict)  # path → new content
    moves: list[tuple[str, str]] = field(default_factory=list)  # (from, to); a folder moves, a file overwrites
    writes: dict[str, str] = field(default_factory=dict)  # new or replaced files, written after the moves
    uv: bool = False  # run UV_COMMANDS afterwards

    def describe(self) -> list[str]:
        lines = [f"edit   {path}" for path in sorted(self.edits)]
        lines += [f"move   {source} -> {target}" for source, target in self.moves]
        lines += [f"write  {path}" for path in sorted(self.writes)]
        if self.uv:
            lines += [f"run    uv {' '.join(command)}" for command in UV_COMMANDS]
        return lines


# --- Arguments ------------------------------------------------------------------------------------------------


def project_name(value: str) -> str:
    if not re.fullmatch(r"[a-z][a-z0-9]*(-[a-z0-9]+)*", value):
        raise argparse.ArgumentTypeError(f"{value!r}: use lowercase letters, digits and single dashes, e.g. order-sync")
    return value


def package_name(value: str) -> str:
    if not re.fullmatch(r"[a-z][a-z0-9_]*", value) or keyword.iskeyword(value):
        raise argparse.ArgumentTypeError(f"{value!r}: use a lowercase Python identifier, e.g. order_sync")
    if value in sys.stdlib_module_names:
        raise argparse.ArgumentTypeError(f"{value!r} is a standard library module: pick another name")
    return value


def owner_name(value: str) -> str:
    if not re.fullmatch(r"@[A-Za-z0-9-]+(/[A-Za-z0-9._-]+)?", value):
        raise argparse.ArgumentTypeError(f"{value!r}: use a GitHub user or team, e.g. @shiva-vashi/orders")
    return value


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="init_project.py", description="Rename the template's package, command and app for a new project."
    )
    parser.add_argument("--name", type=project_name, help="project and command name, e.g. order-sync")
    parser.add_argument("--package", type=package_name, help="import package (default: the name with _ for -)")
    parser.add_argument("--owner", type=owner_name, help="CODEOWNERS owner, e.g. @shiva-vashi/orders")
    parser.add_argument("--holder", help="LICENSE copyright holder (default: keep the template's)")
    parser.add_argument("--dry-run", action="store_true", help="list the changes without writing anything")
    parser.add_argument("--force", action="store_true", help="run on a dirty git tree, or outside git")
    parser.add_argument(
        "--no-uv", action="store_true", help="skip `uv lock`, `uv sync` and `ruff format .` (run them yourself)"
    )
    parser.add_argument(
        "--remap", action="store_true", help="template sync: move pulled template files onto the project's names"
    )
    args = parser.parse_args(argv)
    if not args.remap and (args.name is None or args.owner is None):
        parser.error("--name and --owner are required")
    if args.name and args.package is None:
        args.package = package_name(args.name.replace("-", "_"))
    return args


# --- Plans ----------------------------------------------------------------------------------------------------


def rename(text: str, names: Names) -> str:
    return NAME_PATTERN.sub(names.name, PACKAGE_PATTERN.sub(names.package, text))


def text_files(root: Path, below: str = "") -> Iterator[tuple[str, str]]:
    """(relative path, content) for every UTF-8 file under root/below, outside SKIP_DIRS and KEEP."""
    start = root / below
    for path in sorted(start.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if not path.is_file() or relative in KEEP or SKIP_DIRS.intersection(path.relative_to(root).parts):
            continue
        try:
            yield relative, path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            continue


def renamed_edits(root: Path, names: Names, skip: str | None = None) -> dict[str, str]:
    """New content for every file that names the template, outside `skip` (a folder, relative to root)."""
    edits: dict[str, str] = {}
    for relative, text in text_files(root):
        if skip and (relative + "/").startswith(skip + "/"):
            continue
        new = rename(text, names)
        if new != text:
            edits[relative] = new
    return edits


def init_plan(root: Path, names: Names, owner: str, holder: str | None, uv: bool) -> Plan:
    plan = Plan(edits=renamed_edits(root, names), uv=uv)
    for relative, change in (
        ("README.md", lambda text: TITLE_PATTERN.sub(f"# {names.name}", text, count=1)),
        ("LICENSE", lambda text: license_text(text, holder)),
        (".github/CODEOWNERS", lambda text: text.replace(OWNER_PLACEHOLDER, owner)),
    ):
        path = root / relative
        if path.is_file():
            text = plan.edits.get(relative, path.read_text(encoding="utf-8"))
            if (new := change(text)) != path.read_text(encoding="utf-8"):
                plan.edits[relative] = new
    if names.package != TEMPLATE_PACKAGE:
        plan.moves.append((f"src/{TEMPLATE_PACKAGE}", f"src/{names.package}"))
    marker = {"template": TEMPLATE_REPO, "name": names.name, "package": names.package}
    plan.writes[MARKER] = json.dumps(marker, indent=2) + "\n"
    plan.writes["CHANGELOG.md"] = CHANGELOG
    return plan


def license_text(text: str, holder: str | None) -> str:
    year = datetime.now(UTC).year
    return COPYRIGHT_PATTERN.sub(lambda m: f"Copyright (c) {year} {holder or m['holder']}", text, count=1)


def remap_plan(root: Path, names: Names) -> Plan:
    """After a template pull: the template's package files onto the project's package, names renamed everywhere."""
    source = f"src/{TEMPLATE_PACKAGE}"
    if names.package == TEMPLATE_PACKAGE or not (root / source).is_dir():
        return Plan(edits=renamed_edits(root, names))
    plan = Plan(edits=renamed_edits(root, names, skip=source))
    for relative, text in text_files(root, source):
        plan.edits[relative] = rename(text, names)
    for path in sorted((root / source).rglob("*")):
        if path.is_file() and not SKIP_DIRS.intersection(path.relative_to(root).parts):
            relative = path.relative_to(root).as_posix()
            plan.moves.append((relative, f"src/{names.package}/{relative.removeprefix(source + '/')}"))
    return plan


# --- Checks and apply -----------------------------------------------------------------------------------------


def check_can_init(root: Path, names: Names, force: bool, dry_run: bool) -> None:
    if (root / MARKER).exists():
        raise InitError(f"already initialised ({MARKER} exists); see docs/template/updating-from-the-template.md")
    if not (root / "src" / TEMPLATE_PACKAGE).is_dir():
        raise InitError(f"no src/{TEMPLATE_PACKAGE}/: run this in a fresh copy of the template")
    if names.package != TEMPLATE_PACKAGE and (root / "src" / names.package).exists():
        raise InitError(f"src/{names.package}/ already exists")
    if force or dry_run:
        return
    git = shutil.which("git")
    status = None
    if git:
        status = subprocess.run([git, "status", "--porcelain"], cwd=root, capture_output=True, text=True, check=False)  # noqa: S603
    if status is None or status.returncode != 0:
        raise InitError("not a git repository (or git is missing), so uncommitted work can't be checked: pass --force")
    if status.stdout.strip():
        raise InitError("the git tree has uncommitted changes: commit them first, or pass --force")


def read_marker(root: Path) -> Names:
    path = root / MARKER
    if not path.is_file():
        raise InitError(f"no {MARKER}: run init_project.py (without --remap) to create the project first")
    data = json.loads(path.read_text(encoding="utf-8"))
    return Names(name=data["name"], package=data["package"])


def apply(root: Path, plan: Plan) -> None:
    for relative, text in plan.edits.items():
        (root / relative).write_bytes(text.encode("utf-8"))
    for source, target in plan.moves:
        destination = root / target
        destination.parent.mkdir(parents=True, exist_ok=True)
        (root / source).replace(destination)
    for source, _ in plan.moves:
        remove_empty_folders(root / source, stop=root / "src")
    for relative, text in plan.writes.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_bytes(text.encode("utf-8"))
    if plan.uv:
        run_uv(root)


def remove_empty_folders(start: Path, stop: Path) -> None:
    """Remove `start`'s folder (or `start` itself) and its parents up to `stop` while they hold no files."""
    folder = start if start.is_dir() else start.parent
    while folder != stop and folder.is_dir() and not any(p.is_file() for p in folder.rglob("*")):
        shutil.rmtree(folder)
        folder = folder.parent


# After the rename: lock for the new project name, install, and reformat (new names change line lengths).
UV_COMMANDS: tuple[tuple[str, ...], ...] = (("lock",), ("sync",), ("run", "--no-sync", "ruff", "format", "."))


def run_uv(root: Path) -> None:
    uv = shutil.which("uv")
    if uv is None:
        raise InitError("uv not found: install it (https://docs.astral.sh/uv/), then run `uv lock` and `uv sync`")
    for command in UV_COMMANDS:
        if subprocess.run([uv, *command], cwd=root, check=False).returncode != 0:  # noqa: S603 - fixed arguments
            raise InitError(f"`uv {' '.join(command)}` failed: fix the cause and run it again")


def main(argv: Sequence[str] | None = None, root: Path = ROOT) -> int:
    args = parse_args(argv)
    try:
        if args.remap:
            plan = remap_plan(root, read_marker(root))
        else:
            names = Names(name=args.name, package=args.package)
            check_can_init(root, names, force=args.force, dry_run=args.dry_run)
            plan = init_plan(root, names, args.owner, args.holder, uv=not args.no_uv)
        for line in plan.describe():
            print(line)
        if args.dry_run:
            print("Dry run: nothing written.")
            return 0
        apply(root, plan)
    except InitError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    if not args.remap:
        print("Done. Next: the checks in docs/template/creating-a-project.md, then commit.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
