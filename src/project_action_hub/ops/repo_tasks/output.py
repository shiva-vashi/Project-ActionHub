"""Reading what a repository task's command wrote: its standard output and standard error, kept in the run's folder.

The files can be large, still be growing, or be gone, so a reader gets a bounded tail or the text in chunks. The file
comes from the fixed OutputStream names, never from a name a caller made up.
"""

from collections.abc import Callable, Iterator
from enum import StrEnum
from pathlib import Path

from project_action_hub.core.exceptions import OutputNotFoundError
from project_action_hub.ops.repo_tasks.runner import STDERR_FILE, STDOUT_FILE
from project_action_hub.services.files import TextTail, read_tail, stream_text


class OutputStream(StrEnum):
    STDOUT = "stdout"
    STDERR = "stderr"


FILES = {OutputStream.STDOUT: STDOUT_FILE, OutputStream.STDERR: STDERR_FILE}


def output_tail(run_dir: Path, stream: OutputStream, *, max_lines: int, max_bytes: int) -> TextTail:
    """The end of the stream's file. Raises OutputNotFoundError when it can't be read."""
    return _read(run_dir, stream, lambda path: read_tail(path, max_lines=max_lines, max_bytes=max_bytes))


def output_text(run_dir: Path, stream: OutputStream) -> Iterator[str]:
    """The stream's whole text, in chunks. Raises OutputNotFoundError, before the first chunk, when it can't be
    read."""
    return _read(run_dir, stream, stream_text)


def _read[T](run_dir: Path, stream: OutputStream, read: Callable[[Path], T]) -> T:
    try:
        return read(run_dir / FILES[stream])
    except FileNotFoundError as exc:
        raise OutputNotFoundError(f"Run {run_dir.name} has no {stream} file") from exc
    except OSError as exc:  # e.g. Windows refuses to open a file that's being deleted
        raise OutputNotFoundError(f"Run {run_dir.name}'s {stream} file can't be read: {exc.strerror}") from exc
