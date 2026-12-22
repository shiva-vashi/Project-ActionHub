"""Starting the process that executes a claimed run: what the dispatcher needs from a launcher, and the real one."""

import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from project_action_hub.core.tasking.models import RunRecord


class RunProcess(Protocol):
    @property
    def pid(self) -> int:
        """The operating system's process ID."""

    def poll(self) -> int | None:
        """The exit code once the process has ended, otherwise None."""

    def kill(self) -> None:
        """End the process at once: it can't refuse, clean up or record anything more. No effect when it has ended.
        The dispatcher relies on that: right after, it kills the programs the process recorded."""


class Launcher(Protocol):
    def launch(self, run: RunRecord) -> RunProcess:
        """Start the process that executes a claimed run.

        Raises OSError when the process couldn't start: the run fails with ErrorCode.DEPENDENCY. Any other Exception is
        a bug in the launcher: the run fails with ErrorCode.UNKNOWN. Either way the run's slots are released, so no
        process may be left running."""


@dataclass(frozen=True)
class SubprocessLauncher:
    """Starts `command + [run_id]`, e.g. [sys.executable, "-m", "project_action_hub", "run-claimed"]."""

    command: Sequence[str]
    env: dict[str, str] | None = None

    def launch(self, run: RunRecord) -> RunProcess:
        return subprocess.Popen([*self.command, run.run_id], env=self.env)  # noqa: S603 - our own command
