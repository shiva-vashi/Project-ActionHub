"""Reports feature (an example): counts the words in input files and writes a summary."""

from app_template.ops.reports.word_count import FileSource, WordCountParams, run_word_count

__all__ = ["FileSource", "WordCountParams", "run_word_count"]
