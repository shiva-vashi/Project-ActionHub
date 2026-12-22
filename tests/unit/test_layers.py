"""Tests for the layer rules: the real package follows them, and the checker catches each kind of violation."""

from pathlib import Path

import pytest

from helpers.layers import check

SRC = Path(__file__).resolve().parents[2] / "src"


def write(root: Path, files: dict[str, str]) -> Path:
    """Create `files` (path under root → source) and return root, to use as a src folder."""
    for relative, source in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    return root


def package(root: Path, **sources: str) -> Path:
    """A minimal project_action_hub package under root,
    with one module per layer plus `sources` (dotted name → code)."""
    files = {
        "project_action_hub/__init__.py": "",
        "project_action_hub/core/__init__.py": "",
        "project_action_hub/ops/__init__.py": "",
        "project_action_hub/interfaces/__init__.py": "",
        "project_action_hub/interfaces/api/__init__.py": "",
        "project_action_hub/interfaces/console/__init__.py": "",
    }
    for dotted, code in sources.items():
        files["project_action_hub/" + dotted.replace(".", "/") + ".py"] = code
    return write(root, files)


def test_check_template_package_follows_every_rule() -> None:
    # Act
    violations = check(SRC)

    # Assert
    assert violations == [], "\n".join(str(v) for v in violations)


def test_check_lower_layer_imports_higher_reports_upward_import(tmp_path: Path) -> None:
    # Arrange
    src = package(tmp_path, **{"core.config": "import project_action_hub.ops\n"})

    # Act
    violations = check(src)

    # Assert
    assert [(v.importer, v.imported, v.line) for v in violations] == [
        ("project_action_hub.core.config", "project_action_hub.ops", 1)
    ]
    assert "core may not import ops" in violations[0].reason


def test_check_higher_layer_imports_lower_allows_it(tmp_path: Path) -> None:
    # Arrange
    src = package(tmp_path, **{"ops.feature": "from project_action_hub.core import config\n"})

    # Act
    violations = check(src)

    # Assert
    assert violations == []


def test_check_same_layer_import_allows_it(tmp_path: Path) -> None:
    # Arrange
    src = package(tmp_path, **{"ops.a": "", "ops.b": "from project_action_hub.ops import a\n"})

    # Act
    violations = check(src)

    # Assert
    assert violations == []


def test_check_modules_of_the_tasks_package_follow_the_tasks_layer(tmp_path: Path) -> None:
    # Arrange: tasks/ may import its own modules and what's below, and nothing below may import it
    src = package(
        tmp_path,
        **{
            "bootstrap": "from project_action_hub.tasks.app import App\n",
            "tasks.__init__": "from project_action_hub.tasks.app import App\n",
            "tasks.app": "from project_action_hub.interfaces import api\n",
            "tasks.runs": "from project_action_hub import bootstrap\nfrom project_action_hub.tasks import app\n",
        },
    )

    # Act
    violations = check(src)

    # Assert
    assert [(v.importer, v.imported, v.reason) for v in violations] == [
        (
            "project_action_hub.bootstrap",
            "project_action_hub.tasks.app",
            "bootstrap may not import tasks, a higher layer",
        ),
        (
            "project_action_hub.tasks.app",
            "project_action_hub.interfaces.api",
            "tasks may not import interfaces, a higher layer",
        ),
    ]


def test_check_from_package_import_submodule_resolves_to_its_layer(tmp_path: Path) -> None:
    # Arrange
    src = package(tmp_path, **{"core.x": "from project_action_hub import ops\n"})

    # Act
    violations = check(src)

    # Assert
    assert [v.imported for v in violations] == ["project_action_hub.ops"]


def test_check_import_package_root_allows_it(tmp_path: Path) -> None:
    # Arrange
    src = package(tmp_path, **{"core.x": "from project_action_hub import __version__\n"})

    # Act
    violations = check(src)

    # Assert
    assert violations == []


def test_check_sibling_interfaces_import_each_other_reports_independence(tmp_path: Path) -> None:
    # Arrange
    src = package(tmp_path, **{"interfaces.console.app": "import project_action_hub.interfaces.api\n"})

    # Act
    violations = check(src)

    # Assert
    assert len(violations) == 1
    assert "interfaces.console and interfaces.api must stay independent" in violations[0].reason


def test_check_module_outside_every_layer_reports_missing_layer(tmp_path: Path) -> None:
    # Arrange
    src = package(tmp_path, **{"helpers": ""})

    # Act
    violations = check(src)

    # Assert
    assert [(v.importer, v.reason) for v in violations] == [
        ("project_action_hub.helpers", "is in no layer: add it to LAYERS")
    ]


def test_check_import_of_module_outside_every_layer_reports_it(tmp_path: Path) -> None:
    # Arrange
    src = package(tmp_path, **{"core.x": "import project_action_hub.resources.data\n"})

    # Act
    violations = check(src)

    # Assert
    assert [v.reason for v in violations] == ["imports a module that is in no layer"]


def test_check_relative_import_reports_it(tmp_path: Path) -> None:
    # Arrange
    src = package(tmp_path, **{"ops.b": "from .a import thing\n"})

    # Act
    violations = check(src)

    # Assert
    assert [(v.imported, v.reason) for v in violations] == [(".a", "relative import: import it absolutely")]


def test_check_package_root_imports_project_module_reports_it(tmp_path: Path) -> None:
    # Arrange
    src = write(
        tmp_path,
        {
            "project_action_hub/__init__.py": "import project_action_hub.core\n",
            "project_action_hub/core/__init__.py": "",
        },
    )

    # Act
    violations = check(src)

    # Assert
    assert [v.reason for v in violations] == ["the package root may not import project modules"]


def test_check_third_party_and_stdlib_imports_are_ignored(tmp_path: Path) -> None:
    # Arrange
    src = package(tmp_path, **{"core.x": "import json\nfrom pathlib import Path\nimport pydantic\n"})

    # Act
    violations = check(src)

    # Assert
    assert violations == []


@pytest.mark.parametrize(
    ("code", "used"),
    [
        ("def show(app, run_id):\n    return app.engine.store.get(run_id)\n", "app.engine"),
        ("class Pages:\n    def now(self):\n        return self.app.engine.clock.now()\n", "self.app.engine"),
        ("def show(app):\n    return app._internals\n", "app._internals"),
        ("import json\nfrom project_action_hub.core.tasking import Engine\n", "project_action_hub.core.tasking.Engine"),
        ("\nfrom project_action_hub.core.tasking.store import RunStore\n", "project_action_hub.core.tasking.store"),
        ("\nfrom project_action_hub.core import tasking\n", "project_action_hub.core.tasking"),
        ("\nimport project_action_hub.core.tasking\n", "project_action_hub.core.tasking"),
    ],
)
def test_check_interface_uses_the_engine_reports_it(tmp_path: Path, code: str, used: str) -> None:
    # Arrange
    tasking = {"core.tasking.__init__": "", "core.tasking.store": ""}
    src = package(tmp_path, **tasking, **{"interfaces.web.app": code})

    # Act
    violations = check(src)

    # Assert
    line = 3 if "class" in code else 2
    assert [(v.importer, v.imported, v.line) for v in violations] == [
        ("project_action_hub.interfaces.web.app", used, line)
    ]
    assert "interfaces may not use the task engine" in violations[0].reason


def test_check_interface_reads_run_types_or_tasks_uses_the_engine_allows_it(tmp_path: Path) -> None:
    # Arrange
    src = package(
        tmp_path,
        **{
            "core.tasking.__init__": "",
            "interfaces.web.app": "from project_action_hub.core.tasking import EXIT_OK, RunRecord, StepRecord\n",
            "tasks": "from project_action_hub.core.tasking import Engine\ndef get(app):\n    return app.engine.store\n",
        },
    )

    # Act
    violations = check(src)

    # Assert
    assert violations == []


@pytest.mark.parametrize(
    ("imported", "reason"),
    [
        ("bootstrap", "interfaces may not import bootstrap: call tasks"),
        ("ops.alerts", "interfaces may not import ops: call tasks"),
        ("services.files", "interfaces may not import services: call tasks"),
        ("tasks.app", "the modules of tasks are private to it: import the name from tasks"),
    ],
)
def test_check_interface_imports_past_tasks_reports_it(tmp_path: Path, imported: str, reason: str) -> None:
    # Arrange
    src = package(tmp_path, **{imported: "", "interfaces.web.app": f"import project_action_hub.{imported}\n"})

    # Act
    violations = check(src)

    # Assert
    assert [(v.imported, v.reason) for v in violations] == [(f"project_action_hub.{imported}", reason)]


def test_check_interface_imports_tasks_core_and_shared_interface_code_allows_it(tmp_path: Path) -> None:
    # Arrange
    code = "from project_action_hub import tasks\nfrom project_action_hub.core import config\n"
    code += "from project_action_hub.interfaces import http\n"
    src = package(
        tmp_path, **{"tasks.__init__": "", "core.config": "", "interfaces.http": "", "interfaces.web.app": code}
    )

    # Act
    violations = check(src)

    # Assert
    assert violations == []
