"""The contract's own validate.py, imported from the contract folder and given types, so ActionHub accepts exactly what
the repositories' contract tests accept."""

import importlib.util
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from project_action_hub.core.exceptions import InvalidRequestError, RepoCatalogError

VALIDATOR_FILE = "validate.py"
VALIDATOR_MODULE = "actionhub_contract_validate"


class ContractValidator:
    """The contract's validate.py, with types: its checks, and how it builds a task's command line."""

    def __init__(self, module: ModuleType) -> None:
        self._module = module

    def repos_problems(self, document: object) -> list[str]:
        problems: list[str] = self._module.repos_problems(document)
        return problems

    def manifest_problems(self, manifest: object) -> list[str]:
        problems: list[str] = self._module.manifest_problems(manifest)
        return problems

    def event_problems(self, lines: Sequence[str]) -> list[str]:
        problems: list[str] = self._module.event_problems(lines)
        return problems

    def input_problems(self, schema: Mapping[str, Any], inputs: Mapping[str, Any]) -> list[str]:
        """Every way `inputs` break a task's inputs schema (types, enums, ranges), one line each. The
        contract defines that schema as JSON Schema draft 2020-12, which validate.py checks with this package too."""
        validator = Draft202012Validator(dict(schema), format_checker=FormatChecker())
        problems = []
        for error in sorted(validator.iter_errors(dict(inputs)), key=lambda e: list(e.absolute_path)):
            location = "/".join(str(p) for p in error.absolute_path)
            problems.append(f"{location}: {error.message}" if location else str(error.message))
        return problems

    def build_argv(
        self, manifest: Mapping[str, Any], task: str, inputs: Mapping[str, Any], *, dry_run: bool
    ) -> list[str]:
        """The command line for `task` with `inputs`. Raises InvalidRequestError when they don't fit the task."""
        try:
            argv: list[str] = self._module.build_argv(manifest, task, inputs, dry_run=dry_run)
        except self._module.ContractError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return argv


def load_validator(contract_dir: Path) -> ContractValidator:
    """Import the contract's validate.py from `contract_dir`. Raises RepoCatalogError when it's missing or broken."""
    path = contract_dir / VALIDATOR_FILE
    spec = importlib.util.spec_from_file_location(VALIDATOR_MODULE, path)
    if spec is None or spec.loader is None or not path.is_file():
        raise RepoCatalogError(f"The contract validator {path} is missing (hub.contract_dir)")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise RepoCatalogError(f"The contract validator {path} can't be loaded: {exc}") from exc
    return ContractValidator(module)
