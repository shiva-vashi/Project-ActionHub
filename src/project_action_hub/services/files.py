"""Reading files on this machine: LocalFiles for the input files of one folder, and read_tail() and stream_text() for
text files of any size, which may still be growing.

Swap LocalFiles for another source (a share, a bucket) by writing a class with the same methods; the ops feature only
depends on its own FileSource protocol.
"""

import codecs
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

CHUNK_BYTES = 64 * 1024  # how much of a file stream_text() reads at a time
LINE_BREAK = re.compile(rb"\r\n|\r|\n")
CONTINUATION_BYTES = bytes(range(0x80, 0xC0))  # UTF-8: every byte of a character after its first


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


@dataclass(frozen=True)
class TextTail:
    """The end of a text file: whole lines when possible, without the last line break."""

    text: str
    size: int  # the whole file's bytes
    truncated: bool  # whether the file has more before `text`

    @property
    def line_count(self) -> int:
        return self.text.count("\n") + 1 if self.text else 0


def read_tail(path: Path, *, max_lines: int, max_bytes: int) -> TextTail:
    """The file's last `max_lines` lines, reading at most its last `max_bytes` bytes. Undecodable UTF-8 is replaced,
    and every line break becomes \\n. A line the byte limit cuts is left out, unless nothing else is there. A
    character still being written at the end is left out too."""
    with path.open("rb") as file:
        size = file.seek(0, os.SEEK_END)
        start = max(0, size - max_bytes)
        # The byte before the limit says whether a line starts there.
        file.seek(max(0, start - 1))
        data = file.read(size - file.tell())
    if start:
        line_break = LINE_BREAK.search(data)
        if line_break is not None and line_break.end() < len(data):
            data = data[line_break.end() :]
        else:  # one line longer than the limit: start at its first whole character
            data = data[1:4].lstrip(CONTINUATION_BYTES) + data[4:]
    text = codecs.getincrementaldecoder("utf-8")(errors="replace").decode(data)
    lines = text.replace("\r\n", "\n").replace("\r", "\n").removesuffix("\n").split("\n")
    return TextTail(text="\n".join(lines[-max_lines:]), size=size, truncated=start > 0 or len(lines) > max_lines)


def stream_text(path: Path) -> Iterator[str]:
    """The whole file's text in chunks, undecodable UTF-8 replaced and line breaks kept. It's opened now, so a missing
    file raises here, and read up to its size now, so a file that keeps growing ends too."""
    file = path.open("rb")
    return _chunks(file, os.fstat(file.fileno()).st_size)


def _chunks(file: BinaryIO, size: int) -> Iterator[str]:
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    with file:
        while size > 0 and (data := file.read(min(CHUNK_BYTES, size))):
            size -= len(data)
            if text := decoder.decode(data):
                yield text
    if rest := decoder.decode(b"", final=True):
        yield rest
