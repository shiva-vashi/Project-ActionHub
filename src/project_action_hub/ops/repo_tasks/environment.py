"""The environment a repository's command runs in: ActionHub's own, without what belongs to ActionHub alone."""

import os
import sys
from collections.abc import Mapping
from pathlib import Path

from project_action_hub.core.config.loader import (
    CONFIG_DIR_VARIABLE,
    ENVIRONMENT_VARIABLE,
    OVERRIDE_PREFIX,
    SECRETS_FILE_VARIABLE,
)
from project_action_hub.services.commands import is_path_variable

RUN_ID_VARIABLE = "ACTIONHUB_RUN_ID"
EVENTS_FILE_VARIABLE = "ACTIONHUB_EVENTS_FILE"
# ActionHub's own settings: a repository made from the same template would read them as its own.
HUB_VARIABLES = frozenset({CONFIG_DIR_VARIABLE, ENVIRONMENT_VARIABLE, SECRETS_FILE_VARIABLE})
# Set by `uv run` and by a virtual environment's activate script. uv uses UV_PROJECT_ENVIRONMENT as the project's
# environment, so it's dropped only when it names ActionHub's.
VENV_VARIABLE = "VIRTUAL_ENV"
VENV_VARIABLES = frozenset({VENV_VARIABLE, "VIRTUAL_ENV_PROMPT"})
UV_VENV_VARIABLE = "UV_PROJECT_ENVIRONMENT"
VENV_SCRIPTS = "Scripts" if os.name == "nt" else "bin"
OWN_VENV = sys.prefix if sys.prefix != sys.base_prefix else None  # the virtual environment ActionHub runs in
OUTPUT_ENCODING_VARIABLE = "PYTHONIOENCODING"


def repo_environment(
    environ: Mapping[str, str], *, run_id: str, events_file: Path, own_venv: str | None = OWN_VENV
) -> dict[str, str]:
    """The command's environment: ActionHub's own, without its settings and its virtual environment, plus the run's
    ID and events file. Python commands write their output in UTF-8, unless the environment already chooses."""
    active_venv = next((value for name, value in environ.items() if name.upper() == VENV_VARIABLE), None)
    venvs = [venv for venv in (own_venv, active_venv) if venv]
    env = {}
    for name, value in environ.items():
        key = name.upper()
        if key in HUB_VARIABLES or key.startswith(OVERRIDE_PREFIX) or key in VENV_VARIABLES:
            continue
        if key == UV_VENV_VARIABLE and _folder_key(value) in {_folder_key(venv) for venv in venvs}:
            continue
        env[name] = _without_scripts(value, venvs) if is_path_variable(name) else value
    if OUTPUT_ENCODING_VARIABLE not in {name.upper() for name in env}:
        env[OUTPUT_ENCODING_VARIABLE] = "utf-8"  # stdout.txt and stderr.txt are read as UTF-8
    env[RUN_ID_VARIABLE] = run_id
    env[EVENTS_FILE_VARIABLE] = str(events_file)
    return env


def _without_scripts(path: str, venvs: list[str]) -> str:
    """The PATH value `path` without the virtual environments' scripts folders; the other entries stay as they are."""
    scripts = {_folder_key(os.path.join(venv.strip('"'), VENV_SCRIPTS)) for venv in venvs}  # noqa: PTH118 - str paths
    return os.pathsep.join(entry for entry in path.split(os.pathsep) if _folder_key(entry) not in scripts)


def _folder_key(folder: str) -> str:
    """`folder` in the form paths are compared in: no quotes or trailing separator, and any case on Windows."""
    return os.path.normcase(os.path.normpath(folder.strip('"')))
