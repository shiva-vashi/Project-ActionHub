"""Runtime folders from the `paths` config section, resolved to absolute paths and checked at startup."""

import os
from dataclasses import dataclass
from pathlib import Path

from project_action_hub.core.config.models import PathsSettings
from project_action_hub.core.exceptions import ConfigError


@dataclass(frozen=True)
class AppPaths:
    root: Path
    metadata_dir: Path
    input_dir: Path
    output_dir: Path
    logs_dir: Path

    def folders(self) -> tuple[tuple[str, Path], ...]:
        """(setting name, folder) for every runtime folder except root."""
        return (
            ("metadata_dir", self.metadata_dir),
            ("input_dir", self.input_dir),
            ("output_dir", self.output_dir),
            ("logs_dir", self.logs_dir),
        )


def resolve_paths(settings: PathsSettings, project_dir: Path) -> AppPaths:
    """Absolute paths: `root` from `project_dir`, the other folders from `root`."""
    root = resolve(settings.root, project_dir)
    return AppPaths(
        root=root,
        metadata_dir=resolve(settings.metadata_dir, root),
        input_dir=resolve(settings.input_dir, root),
        output_dir=resolve(settings.output_dir, root),
        logs_dir=resolve(settings.logs_dir, root),
    )


def resolve(value: str, base: Path) -> Path:
    path = Path(value).expanduser()
    return (path if path.is_absolute() else base / path).resolve()


def ensure_folders(paths: AppPaths) -> None:
    """Create every runtime folder and check it can be written, so a bad path fails now, not mid-task.

    Raises ConfigError naming the setting and the folder."""
    for name, folder in paths.folders():
        probe = folder / f".write-test-{os.getpid()}"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            probe.write_bytes(b"")
            probe.unlink()
        except OSError as exc:
            raise ConfigError(f"paths.{name} ({folder}) can't be created or written: {exc}") from exc
