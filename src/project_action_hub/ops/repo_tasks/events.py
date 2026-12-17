"""Reading a run's events file while the run writes it.

The repository's command appends one JSON object per line to ACTIONHUB_EVENTS_FILE. EventReader reads only what was
added since its last read, and only whole lines: a line still being written is read next time. Each line is checked
with the contract's event_problems(); a line that breaks the contract, or carries another run's ID, is skipped and
reported as a problem. Events are best effort: the exit code still decides how the run ended.
"""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

type Event = dict[str, Any]
type EventProblems = Callable[[Sequence[str]], list[str]]


@dataclass(frozen=True)
class EventBatch:
    events: list[Event] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


@dataclass
class EventReader:
    path: Path
    run_id: str
    problems_of: EventProblems  # the contract's event_problems
    offset: int = 0  # bytes read so far: every whole line before it
    line_number: int = 0

    def read(self, *, final: bool = False) -> EventBatch:
        """The events added since the last read. With `final`, a last line without its newline is read too."""
        try:
            with self.path.open("rb") as file:
                file.seek(self.offset)
                data = file.read()
        except FileNotFoundError:
            return EventBatch()
        lines = data.split(b"\n")
        unfinished = b"" if final else lines.pop()
        self.offset += len(data) - len(unfinished)
        batch = EventBatch()
        for raw in lines:
            self.line_number += 1
            self._check(raw.decode("utf-8", errors="replace").strip(), batch)
        return batch

    def _check(self, text: str, batch: EventBatch) -> None:
        if not text:
            return
        where = f"events line {self.line_number}"
        problems = self.problems_of([text])
        if problems:
            batch.problems.extend(f"{where}: {problem.removeprefix('line 1: ')}" for problem in problems)
            return
        event: Event = json.loads(text)
        if event["run_id"] != self.run_id:
            batch.problems.append(f"{where}: run_id is {event['run_id']!r}, not this run's {self.run_id!r}")
            return
        batch.events.append(event)
