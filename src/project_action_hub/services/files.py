"""LocalFiles: reads input files from one folder on this machine.

Swap it for another source (a share, a bucket) by writing a class with the same methods; the ops feature only
depends on its own FileSource protocol.
"""

from pathlib import Path


class LocalFiles:
    def __init__(self, root: Path) -> None:
        self.root = root

    def find(self, pattern: str) -> list[str]:
        """Files under the root matching the glob `pattern`, as sorted paths relative to the root (with /)."""
        root = self.root.resolve()
        found = (path for path in root.glob(pattern) if path.is_file() and path.resolve().is_relative_to(root))
        return sorted(path.relative_to(root).as_posix() for path in found)

    def read_text(self, relative: str) -> str:
        """The file's text. Refuses a path outside the root."""
        root = self.root.resolve()
        path = (root / relative).resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"{relative!r} is outside {root}")
        return path.read_text(encoding="utf-8")
