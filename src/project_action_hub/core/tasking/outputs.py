"""Deleting the output folders of runs that are no longer kept: `<output_dir>/<run_id>/`.

The user chooses output_dir, and it may hold other things, so remove_old_outputs() deletes a folder only when all of
this holds: it's directly in output_dir, its name is exactly a generated run ID, it's a real folder (not a symlink or a
junction), no run has that ID, and nothing in it changed since the given time.
"""

import os
import shutil
from collections.abc import Callable, Collection
from pathlib import Path

from project_action_hub.core.logging import is_run_id


def remove_old_outputs(output_dir: Path, before: float, stored_runs: Callable[[Collection[str]], set[str]]) -> int:
    """Delete the folders of gone runs last changed before `before` (a timestamp). `stored_runs` returns which of the
    given run IDs still have a record. A folder with a file in use is tried again next time. Returns how many went."""
    try:
        with os.scandir(output_dir) as entries:
            found = {entry.name for entry in entries if is_run_id(entry.name) and _is_real_folder(entry)}
    except OSError:
        return 0  # missing, or can't be read now
    if not found:
        return 0
    return sum(_remove(output_dir / name, before) for name in sorted(found - stored_runs(found)))


def _is_real_folder(entry: os.DirEntry[str]) -> bool:
    try:
        return entry.is_dir(follow_symlinks=False) and not entry.is_junction()
    except OSError:
        return False


def _remove(folder: Path, before: float) -> bool:
    try:
        changed = _changed(folder)
    except OSError:
        return False
    if max(changed.values()) >= before:
        return False
    try:
        shutil.rmtree(folder)  # removes a link in it as a link, never what it points to
    except OSError:
        _restore_times(changed)
        return False
    return True


def _changed(folder: Path) -> dict[Path, float]:
    """When the folder and everything in it last changed, without following links."""
    changed = {folder: folder.lstat().st_mtime}
    with os.scandir(folder) as entries:
        for entry in entries:
            if _is_real_folder(entry):
                changed |= _changed(Path(entry.path))
            else:
                changed[Path(entry.path)] = entry.stat(follow_symlinks=False).st_mtime
    return changed


def _restore_times(changed: dict[Path, float]) -> None:
    """Deleting some of a folder's files makes it look new: put the times back, so the next try isn't put off."""
    for path, when in changed.items():
        try:
            if path.is_dir() and not path.is_symlink() and not path.is_junction():
                os.utime(path, (when, when))
        except OSError:
            continue
