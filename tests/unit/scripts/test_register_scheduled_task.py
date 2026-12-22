"""Tests for scripts/register-scheduled-task.ps1. Every call passes -WhatIf, so no job is ever registered."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[3] / "scripts" / "register-scheduled-task.ps1"
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
TASK_PATH = "\\project-action-hub-tests\\"  # not the real folder, so jobs registered on this machine don't matter
APP = ["-m", "project_action_hub", "--env", "prod"]
PRINT_ARGUMENTS = "import json,sys;print(json.dumps(sys.argv[1:]))"


def powershell(command: str) -> subprocess.CompletedProcess[str]:
    assert POWERSHELL is not None
    return subprocess.run(  # noqa: S603
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


@pytest.fixture(scope="module", autouse=True)
def _needs_task_scheduler() -> None:
    if POWERSHELL is None or shutil.which("uv") is None:
        pytest.skip("needs PowerShell and uv")
    if powershell("Get-Command New-ScheduledTaskAction -ErrorAction Stop").returncode != 0:
        pytest.skip("needs the ScheduledTasks module")


def literal(value: str) -> str:
    """`value` as a PowerShell string that expands nothing."""
    return "'" + value.replace("'", "''") + "'"


def what_if(options: str) -> subprocess.CompletedProcess[str]:
    return powershell(f"& {literal(str(SCRIPT))} {options} -TaskPath {literal(TASK_PATH)} -WhatIf")


def shown(options: str) -> dict[str, str]:
    """The job the script shows: its `Job`, `Runs` and `When` lines."""
    result = what_if(options)
    assert result.returncode == 0, result.stderr
    assert "What if:" in result.stdout
    lines = (line.partition(":") for line in result.stdout.splitlines())
    return {label: value.strip() for label, _, value in lines}


def arguments(job: dict[str, str]) -> list[str]:
    """The arguments a real Python process gets from the job's command line, after `uv run --no-sync python`."""
    _, found, tail = job["Runs"].partition(" run --no-sync python ")
    assert found
    printed = subprocess.run(  # noqa: S603
        f'"{sys.executable}" -c "{PRINT_ARGUMENTS}" {tail}', capture_output=True, text=True, check=True, timeout=60
    )
    parsed = json.loads(printed.stdout)
    assert isinstance(parsed, list)
    return parsed


def test_repo_task_runs_run_repo_with_its_inputs() -> None:
    job = shown("-Repo 'Pdf Extractor' -Task extract -Params 'limit=5' -Schedule Weekly -DaysOfWeek Friday -At 07:00")

    assert job["Job"] == f"{TASK_PATH}Pdf Extractor.extract"
    assert job["When"].startswith("weekly on Friday at 07:00")
    assert arguments(job) == [*APP, "run-repo", "Pdf Extractor", "extract", "--now", "-p", "limit=5"]


def test_app_task_runs_run() -> None:
    job = shown("-Task my-task")

    assert job["Job"] == f"{TASK_PATH}my-task"
    assert arguments(job) == [*APP, "run", "my-task", "--now"]


def test_worker_runs_worker() -> None:
    job = shown("-Worker")

    assert job["Job"] == f"{TASK_PATH}worker"
    assert arguments(job) == [*APP, "worker"]


def test_awkward_input_values_reach_the_program_unchanged() -> None:
    values = [
        "text=two words",
        "folder=D:\\My Files\\",
        "folder=D:\\Files\\",
        "share=\\\\server\\a b\\\\",
        'json={"a b": ["x", "C:\\\\dir\\\\"]}',
        'compact={"a":1}',
        'quote=say "hi"',
        'both=ends with \\"',
        "empty=",
        "percent=100% & more | <x> ^ 'y'",
        "tab=a\tb",
    ]

    job = shown(f"-Repo Some-Repo -Task my-task -Params {', '.join(map(literal, values))}")

    given = [argument for value in values for argument in ("-p", value)]
    assert arguments(job) == [*APP, "run-repo", "Some-Repo", "my-task", "--now", *given]


def test_default_name_replaces_characters_task_scheduler_refuses() -> None:
    job = shown("""-Repo 'a\\b:c*d?e"f<g>h|i' -Task my-task""")

    assert job["Job"] == f"{TASK_PATH}a_b_c_d_e_f_g_h_i.my-task"
    assert arguments(job)[5] == 'a\\b:c*d?e"f<g>h|i'


@pytest.mark.parametrize(
    ("options", "error"),
    [
        ("-Repo Some-Repo", "-Repo needs -Task"),
        ("-Repo Some-Repo -Worker", "-Repo goes with -Task, not with -Worker"),
        ("-Repo '' -Task my-task", "'Repo'"),
        ("", "Pass -Task"),
    ],
)
def test_wrong_options_are_refused(options: str, error: str) -> None:
    result = what_if(options)

    assert result.returncode != 0
    assert error in result.stderr
    assert "What if:" not in result.stdout
