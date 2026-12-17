"""Word count: find the input files, count each one's words, write word_counts.json. Each stage is a tracked step,
so a run's history shows where it got to and how long each stage took."""

import json
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from project_action_hub.core.tasking import TaskContext
from project_action_hub.utilities.text import count_words

REPORT_FILE = "word_counts.json"


class FileSource(Protocol):
    def find(self, pattern: str) -> list[str]:
        """Relative paths of the input files matching a glob pattern."""

    def read_text(self, relative: str) -> str:
        """The text of one input file."""


class WordCountParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pattern: str = Field(default="*.txt", min_length=1, description="Glob under the input folder")


def run_word_count(ctx: TaskContext, files: FileSource, params: WordCountParams) -> dict[str, Any]:
    with ctx.step("find") as log:
        paths = files.find(params.pattern)
        log.add(files=len(paths))
    with ctx.step("count") as log:
        counts: dict[str, int] = {}
        for path in paths:
            ctx.check_cancelled()
            counts[path] = count_words(files.read_text(path))
        log.add(words=sum(counts.values()))
    with ctx.step("write") as log:
        if ctx.dry_run:
            log.info(f"Dry run: not writing {REPORT_FILE}", "reports.skip_write")
        else:
            report = ctx.output_dir / REPORT_FILE
            report.write_text(json.dumps(counts, indent=2), encoding="utf-8")
            log.add(report=str(report))
    return {"files": len(counts), "words": sum(counts.values())}
