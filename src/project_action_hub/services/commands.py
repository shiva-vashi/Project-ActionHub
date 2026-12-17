"""Running another program: never through a shell, with its output in files, watched while it runs.

    result = ProcessRunner(poll_seconds=0.2).run(command, watch)

`watch` is called while the program runs. When it returns a reason ("cancelled", "timeout"), the program and every
process it started are killed and the result carries that reason. A program still running when the caller is
interrupted (Ctrl+C, the worker stopping) is killed too, so nothing is left behind.
"""

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

KILL_WAIT_SECONDS = 10.0

type Watch = Callable[[], str | None]


class ProgramNotFoundError(FileNotFoundError):
    """The command's program can't be found on PATH."""


@dataclass(frozen=True)
class Command:
    argv: Sequence[str]
    cwd: Path
    env: Mapping[str, str]
    stdout: Path  # standard output is written here
    stderr: Path  # standard error is written here


@dataclass(frozen=True)
class CommandResult:
    exit_code: int
    stopped: str | None = None  # the reason `watch` gave when the program was killed


class CommandRunner(Protocol):
    def run(self, command: Command, watch: Watch) -> CommandResult:
        """Run `command` to its end, or until `watch` returns a reason to stop it."""


@dataclass(frozen=True)
class ProcessRunner:
    poll_seconds: float = 0.2

    def run(self, command: Command, watch: Watch) -> CommandResult:
        argv = [find_program(command.argv[0], command.env), *command.argv[1:]]
        with command.stdout.open("wb") as out, command.stderr.open("wb") as err:
            process = subprocess.Popen(  # noqa: S603 - an argument list, never a shell
                argv,
                cwd=command.cwd,
                env=dict(command.env),
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                start_new_session=sys.platform != "win32",  # its own process group, to kill it whole
            )
            try:
                while (code := process.poll()) is None:
                    reason = watch()
                    if reason:
                        kill_tree(process)
                        return CommandResult(exit_code=process.wait(KILL_WAIT_SECONDS), stopped=reason)
                    time.sleep(self.poll_seconds)
            finally:
                kill_tree(process)
        return CommandResult(exit_code=code)


def find_program(program: str, env: Mapping[str, str]) -> str:
    """The program's full path: a path as given, else the first match on the command's PATH."""
    if os.path.dirname(program):  # noqa: PTH120 - a str check, the path may not exist
        return program
    found = shutil.which(program, path=env.get("PATH"))
    if found is None:
        raise ProgramNotFoundError(f"The program {program!r} isn't on PATH")
    return found


def kill_tree(process: subprocess.Popen[bytes]) -> None:
    """Kill a process and every process it started, if it's still running."""
    if process.poll() is not None:
        return
    if sys.platform == "win32":  # pragma: no cover - platform branch
        taskkill = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "taskkill.exe"
        subprocess.run(  # noqa: S603 - a fixed system program and a process ID
            [str(taskkill), "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False
        )
    else:  # pragma: no cover - platform branch
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    if process.poll() is None:
        process.kill()
    process.wait(KILL_WAIT_SECONDS)
