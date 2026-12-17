"""app_template: the application package. Renamed by scripts/init_project.py when a project is created."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("app-template")
except PackageNotFoundError:  # pragma: no cover - only when run from source without `uv sync`
    __version__ = "0.0.0"

__all__ = ["__version__"]
