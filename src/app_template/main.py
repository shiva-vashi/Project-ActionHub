"""Entry point: picks the interface (console, api, web) from the first argument and starts it. Holds no logic.

app-template api [options]     the HTTP API
app-template web [options]     the web UI
app-template <command> ...     the console (worker, run, runs, ...); see app-template --help
"""

import sys
from collections.abc import Callable, Sequence

from app_template.interfaces import api, console, web

SERVERS: dict[str, Callable[[Sequence[str]], int]] = {"api": api.main, "web": web.main}


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in SERVERS:
        return SERVERS[args[0]](args[1:])
    return console.main(args)


def run() -> None:
    """The `app-template` script."""
    sys.exit(main())
