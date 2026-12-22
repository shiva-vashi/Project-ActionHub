---
title: Adding a task
last_updated: 2026-12-22
---

# Adding a task

[Docs](../INDEX.md) › Template › Adding a task

A task is a feature in `ops/`, the services it uses, and a few lines in `tasks/declarations.py` that wire the two
together. The template's `word-count` example is built this way; each step below shows its piece. ActionHub has removed that
example, so its files no longer exist here: the code below is for reference.

| Piece | Folder | `word-count` |
|---|---|---|
| The work, as tracked steps | `ops/<feature>/` | `ops/reports/word_count.py` |
| What the work needs, as a protocol | `ops/<feature>/` | `FileSource` |
| The thing that provides it | `services/` | `services/files.py` (`LocalFiles`) |
| Pure helpers | `utilities/` | `utilities/text.py` (`count_words`) |
| Building services from config | `bootstrap.py` | `build_file_source` |
| The task: name, inputs, options | `tasks/declarations.py` | `@REGISTRY.task("word-count", ...)` |

## 1. Write the feature

Put the work in `ops/<feature>/`, one module per job, and export it from the feature's `__init__.py`. Declare what
it needs from outside as a `Protocol`, so the feature doesn't depend on one service class and tests can pass a fake:

```python
class FileSource(Protocol):
    def find(self, pattern: str) -> list[str]: ...
    def read_text(self, relative: str) -> str: ...


class WordCountParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pattern: str = Field(default="*.txt", min_length=1, description="Glob under the input folder")


def run_word_count(ctx: TaskContext, files: FileSource, params: WordCountParams) -> dict[str, Any]:
    with ctx.step("find") as log:
        paths = files.find(params.pattern)
        log.add(files=len(paths))
    ...
```

- The inputs are a pydantic model with `extra="forbid"`; the field descriptions show up in `tasks` and `GET /tasks`.
- Wrap each stage in `ctx.step("<name>")`: it checks for a cancel, records the step and times it. In long loops call
  `ctx.check_cancelled()`. Pass the step's `log` to whatever the step calls. A feature that needs the time takes
  `ctx.clock`.
- Write files under `ctx.output_dir` (`<output_dir>/<run_id>`); skip side effects when `ctx.dry_run`.
- Return a small JSON-able dict: it becomes the run's `result`.
- Raise errors that map to the right [error code](../operations/logging.md#error-codes): retryable ones
  (`TimeoutError`, `ConnectionError`, HTTP 429/5xx) are retried.

## 2. Add the service

A class in `services/` that talks to the outside world (files, HTTP, a database) and matches the protocol's methods.
It takes its settings in its constructor, not the whole config. New settings go in the config first
([Adding a setting](../reference/configuration.md#adding-a-setting)); secrets come from environment variables.

```python
@dataclass(frozen=True)
class LocalFiles:
    root: Path

    def find(self, pattern: str) -> list[str]:
        return sorted(path.relative_to(self.root).as_posix() for path in self.root.glob(pattern) if path.is_file())

    def read_text(self, relative: str) -> str:
        return (self.root / relative).read_text(encoding="utf-8")
```

## 3. Wire it in `bootstrap.py`

```python
def build_file_source(config: LoadedConfig) -> LocalFiles:
    return LocalFiles(config.paths.input_dir)
```

`bootstrap.py` is the only place that builds services from config.

## 4. Register the task in `tasks/declarations.py`

```python
@REGISTRY.task(
    "word-count",
    params=WordCountParams,
    help="Count the words in the input files matching a pattern and write word_counts.json",
    supports_dry_run=True,
)
def word_count(ctx: TaskContext, params: WordCountParams) -> dict[str, Any]:
    return run_word_count(ctx, build_file_source(ctx.config), params)
```

The function holds no logic: it builds the services and calls the feature. The console, the API and the web UI
pick the task up from the registry with no changes. Options:

| Option | Default | Meaning |
|---|---|---|
| `params` | no inputs | the pydantic model of the task's inputs |
| `help` | (required) | one line, shown by `tasks` and the API |
| `needs_scope` | `False` | every run must name a scope (`configs/scopes/<scope>.json`) |
| `exclusive` | `False` | takes every lock slot, so nothing runs beside it |
| `supports_dry_run` | `False` | accept `--dry-run`; the task checks `ctx.dry_run` |
| `priority` | `0` | the run's priority when the caller gives none (higher runs first) |
| `max_attempts` | `tasks.max_attempts` | attempts for a retryable failure |
| `timeout_seconds` | `tasks.timeout_seconds` | terminate a run that takes longer |
| `internal` | `False` | queued only through its own call in `tasks/`, which checks what the inputs model can't: not listed by `tasks`, the API or the web UI, and refused when queued by name (`repo-task` is one) |

See [Tasks](../operations/tasks.md) for how runs are queued, retried and cancelled.

## 5. Add tables (only if the feature keeps its own)

Put numbered SQL files in `ops/<feature>/migrations/`, named `NNNN_name.sql` (`0001_orders.sql`, lowercase), and add
the folder to `MIGRATIONS` in `tasks/declarations.py`:

```python
from importlib.resources import files

MIGRATIONS: tuple[MigrationSource, ...] = (
    MigrationSource("orders", files("project_action_hub.ops.orders") / "migrations"),
)
```

Each source numbers its files on its own and applies after the core's, once, when the engine opens. Never edit a
file that has been applied anywhere: add the next number.

Read and write the tables in a class of the feature that extends `SqliteStore`, and build it in `bootstrap.py`:

```python
class OrderStore(SqliteStore):
    def add(self, name: str) -> None:
        with self._connect() as conn:
            conn.execute("INSERT INTO orders (name, created_at) VALUES (?, ?)", (name, self._now()))
```

Each `_connect()` is a connection of its own, closed after the block. Wrap changes that must happen together in
`transaction(conn)`, also from `core.db`. A failed call is raised as `StorageError` (`core.exceptions`).

## 6. Test it

Follow `tests/unit/ops/test_reports.py`, in `tests/unit/` under the same path as the code:

- test `utilities` and `services` directly (`LocalFiles` on `tmp_path`);
- test the task end to end: `helpers.app.make_app(tmp_path)` gives an app on a temporary config folder;
  `app.queue.submit(...)`, `internals(app).engine.store.claim(...)` (`internals` is in `tasks/app.py`) and
  `execute_run(...)` run it in the test; then assert the run's `status` and `result`, the steps in
  `app.queue.steps(run_id)`, and the files under the output folder;
- cover the dry run and the failure paths.

Name tests `test_<unit>_<scenario>_<expected>`, body Arrange / Act / Assert. Coverage must stay at 80% or more.

## Layer rules

Imports only point down `tasks → bootstrap → ops → services → utilities → core`. A feature in `ops` may import
`services`, `utilities` and `core`, but never `bootstrap`, `tasks` or an interface; services never import `ops`.
`tests/unit/test_layers.py` fails on a wrong import. See [Layers](layers.md).
