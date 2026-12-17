"""Layer rules for the application package, checked by reading its imports with ast (standard library only).

Imports only point down LAYERS: a module may import from its own layer or any layer below it, never above.
The packages in INDEPENDENT never import each other. Every top-level module of the package must belong to a
layer, so a new one can't slip past the rules. Relative imports are refused, as ruff refuses them.
"""

import ast
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

PACKAGE = "project_action_hub"

# Highest first.
LAYERS: tuple[str, ...] = (
    "__main__",
    "main",
    "interfaces",
    "tasks",
    "bootstrap",
    "ops",
    "services",
    "utilities",
    "core",
)

# Sibling packages, relative to PACKAGE, that must not import each other.
INDEPENDENT: tuple[str, ...] = (
    "interfaces.console",
    "interfaces.api",
    "interfaces.web",
)

# The package root (project_action_hub/__init__.py) belongs to no layer: anything may import it, and it may import
# nothing from the project.
ROOT = ""


@dataclass(frozen=True)
class Violation:
    importer: str
    imported: str
    line: int
    reason: str

    def __str__(self) -> str:
        return f"{self.importer}:{self.line} imports {self.imported}: {self.reason}"


def check(src_root: Path, package: str = PACKAGE) -> list[Violation]:
    """Every layer-rule violation in `src_root/<package>`, in file order; [] when the rules hold."""
    files = sorted((src_root / package).rglob("*.py"))
    known = {module_name(path, src_root) for path in files}
    violations: list[Violation] = []
    for path in files:
        importer = module_name(path, src_root)
        importer_layer = layer_of(importer, package)
        if importer_layer is None:
            violations.append(Violation(importer, importer, 1, "is in no layer: add it to LAYERS"))
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for imported, line in project_imports(tree, known, package):
            reason = rule_broken(importer, importer_layer, imported, package)
            if reason:
                violations.append(Violation(importer, imported, line, reason))
    return violations


def rule_broken(importer: str, importer_layer: str, imported: str, package: str) -> str | None:
    """Why `importer` may not import `imported`, or None when it may."""
    if imported.startswith("."):
        return "relative import: import it absolutely"
    if importer_layer == ROOT:
        return "the package root may not import project modules"
    imported_layer = layer_of(imported, package)
    if imported_layer == ROOT:
        return None
    if imported_layer is None:
        return "imports a module that is in no layer"
    if LAYERS.index(imported_layer) < LAYERS.index(importer_layer):
        return f"{importer_layer} may not import {imported_layer}, a higher layer"
    return independence_broken(importer, imported, package)


def independence_broken(importer: str, imported: str, package: str) -> str | None:
    """Why `importer` may not import `imported` because they're independent siblings, or None."""
    importer_group, imported_group = independent_group(importer, package), independent_group(imported, package)
    if importer_group and imported_group and importer_group != imported_group:
        return f"{importer_group} and {imported_group} must stay independent"
    return None


def project_imports(tree: ast.AST, known: set[str], package: str) -> Iterator[tuple[str, int]]:
    """(module, line) for every import of the project's own modules. A relative import is given as its dots
    and module name (".x"), so it can be refused."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if is_project(alias.name, package):
                    yield alias.name, node.lineno
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                yield "." * node.level + (node.module or ""), node.lineno
            elif node.module and is_project(node.module, package):
                for alias in node.names:
                    # `from project_action_hub import ops` imports the submodule project_action_hub.ops.
                    candidate = f"{node.module}.{alias.name}"
                    yield (candidate if candidate in known else node.module), node.lineno


def module_name(path: Path, src_root: Path) -> str:
    parts = path.relative_to(src_root).with_suffix("").parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def layer_of(module: str, package: str = PACKAGE) -> str | None:
    """The layer `module` belongs to: ROOT for the package itself, None when it's in no layer."""
    parts = module.split(".")
    if parts == [package]:
        return ROOT
    return parts[1] if len(parts) > 1 and parts[0] == package and parts[1] in LAYERS else None


def independent_group(module: str, package: str = PACKAGE) -> str | None:
    for group in INDEPENDENT:
        full = f"{package}.{group}"
        if module == full or module.startswith(full + "."):
            return group
    return None


def is_project(module: str, package: str) -> bool:
    return module == package or module.startswith(package + ".")
