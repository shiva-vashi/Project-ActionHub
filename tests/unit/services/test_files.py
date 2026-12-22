"""Tests for services.files: the input folder's files, and reading large or growing text files."""

from collections.abc import Callable
from pathlib import Path

import pytest

from project_action_hub.services import files as files_module
from project_action_hub.services.files import LocalFiles, TextTail, read_tail, stream_text


def test_local_files_find_returns_sorted_relative_files(tmp_path: Path) -> None:
    # Arrange
    (tmp_path / "sub").mkdir()
    for name in ("b.txt", "a.txt", "sub/c.txt", "d.md"):
        (tmp_path / name).write_text("x", encoding="utf-8")

    # Act
    found = LocalFiles(tmp_path).find("**/*.txt")

    # Assert
    assert found == ["a.txt", "b.txt", "sub/c.txt"]


def test_local_files_read_text_outside_root_is_refused(tmp_path: Path) -> None:
    # Arrange
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.txt").write_text("inside", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside", encoding="utf-8")
    files = LocalFiles(root)

    # Act / Assert
    assert files.read_text("a.txt") == "inside"
    with pytest.raises(ValueError, match="outside"):
        files.read_text("../secret.txt")


def tail_of(tmp_path: Path, data: bytes, *, max_lines: int = 200, max_bytes: int = 1000) -> TextTail:
    path = tmp_path / "output.txt"
    path.write_bytes(data)
    return read_tail(path, max_lines=max_lines, max_bytes=max_bytes)


@pytest.mark.parametrize(
    ("data", "text", "line_count"),
    [
        pytest.param(b"", "", 0, id="empty"),
        pytest.param(b"a\nb\n", "a\nb", 2, id="ends-with-a-line-break"),
        pytest.param(b"a\nb", "a\nb", 2, id="last-line-unfinished"),
        pytest.param(b"a\r\n\r\nb\r\n", "a\n\nb", 3, id="windows-line-breaks"),
        pytest.param(b"10%\r20%\r30%", "10%\n20%\n30%", 3, id="progress-bar"),
        pytest.param("é✓\n".encode(), "é✓", 1, id="non-ascii"),
        pytest.param(b"a\xffb\n", "a\ufffdb", 1, id="not-utf-8"),
        pytest.param(b"ok \xe2\x9c", "ok ", 1, id="character-still-being-written"),
    ],
)
def test_read_tail_file_within_the_limits_is_whole(tmp_path: Path, data: bytes, text: str, line_count: int) -> None:
    # Act
    tail = tail_of(tmp_path, data)

    # Assert
    assert tail == TextTail(text=text, size=len(data), truncated=False)
    assert tail.line_count == line_count


@pytest.mark.parametrize(("lines", "truncated"), [(3, False), (4, True)])
def test_read_tail_keeps_the_last_max_lines(tmp_path: Path, *, lines: int, truncated: bool) -> None:
    # Arrange
    data = b"".join(b"line %d\n" % number for number in range(lines))

    # Act
    tail = tail_of(tmp_path, data, max_lines=3)

    # Assert
    assert tail.text.split("\n") == [f"line {number}" for number in range(lines - 3, lines)]
    assert tail.truncated is truncated


@pytest.mark.parametrize(
    ("data", "max_bytes", "text"),
    [
        pytest.param(b"first\nsecond\nthird\n", 10, "third", id="cut-line-is-left-out"),
        pytest.param(b"first\nsecond\nthird\n", 13, "second\nthird", id="limit-at-a-line-start"),
        pytest.param(b"first\r\nsecond\r\n", 9, "second", id="limit-inside-a-windows-line-break"),
        pytest.param(b"x" * 50, 10, "x" * 10, id="one-long-line"),
        pytest.param(b"x" * 50 + b"\n", 10, "x" * 9, id="one-long-line-ended"),
        pytest.param("✓".encode() * 5, 8, "✓✓", id="limit-inside-a-character"),
        pytest.param(("ab" + "✓" * 5 + "\nend\n").encode(), 9, "end", id="cut-line-of-long-characters"),
        pytest.param(b"a" * 9 + b"\x80" * 9, 6, "\ufffd" * 3, id="not-utf-8-keeps-its-rest"),
    ],
)
def test_read_tail_file_over_the_byte_limit_starts_at_a_whole_line_or_character(
    tmp_path: Path, data: bytes, max_bytes: int, text: str
) -> None:
    # Act
    tail = tail_of(tmp_path, data, max_bytes=max_bytes)

    # Assert
    assert tail == TextTail(text=text, size=len(data), truncated=True)


def test_read_tail_of_a_large_file_is_its_end(tmp_path: Path) -> None:
    # Arrange
    path = tmp_path / "huge.txt"
    with path.open("wb") as file:
        file.truncate(4 * 1024 * 1024)
        file.seek(0, 2)
        file.write(b"\nthe end\n")

    # Act
    tail = read_tail(path, max_lines=5, max_bytes=100)

    # Assert
    assert (tail.text, tail.size) == ("the end", 4 * 1024 * 1024 + 9)


def test_reading_a_file_its_writer_still_holds_open(tmp_path: Path) -> None:
    # Arrange
    path = tmp_path / "live.txt"
    with path.open("wb", buffering=0) as writer:
        writer.write(b"one\n")

        # Act
        tail = read_tail(path, max_lines=5, max_bytes=100)
        chunks = stream_text(path)
        writer.write(b"two\n")
        text = "".join(chunks)

    # Assert: the stream stops at the size the file had when it was opened
    assert (tail.text, text) == ("one", "one\n")


def test_stream_text_file_cut_short_while_read_ends(tmp_path: Path) -> None:
    # Arrange
    path = tmp_path / "retried.txt"
    path.write_bytes(b"old output\n")
    chunks = stream_text(path)
    path.write_bytes(b"")  # the run's next attempt starts the file afresh

    # Act / Assert
    assert list(chunks) == []


def test_stream_text_character_split_between_chunks_is_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setattr(files_module, "CHUNK_BYTES", 4)
    path = tmp_path / "output.txt"
    path.write_bytes("ab✓é\r\n".encode() + b"\xff\xe2\x9c")

    # Act
    chunks = list(stream_text(path))

    # Assert
    assert len(chunks) > 1
    assert "".join(chunks) == "ab✓é\r\n\ufffd\ufffd"


@pytest.mark.parametrize("read", [lambda path: read_tail(path, max_lines=1, max_bytes=1), stream_text])
def test_reading_a_missing_file_raises_at_once(tmp_path: Path, read: Callable[[Path], object]) -> None:
    with pytest.raises(FileNotFoundError):
        read(tmp_path / "missing.txt")
