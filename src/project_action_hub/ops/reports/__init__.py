"""Reports feature (an example): counts the words in input files and writes a summary."""

from project_action_hub.ops.reports.word_count import FileSource, WordCountParams, run_word_count

__all__ = ["FileSource", "WordCountParams", "run_word_count"]
