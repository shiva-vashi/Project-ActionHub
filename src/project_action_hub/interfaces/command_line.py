"""What every command line of the app shares: running a command, and turning its errors into a message and an exit
code."""

from collections.abc import Callable

import typer

from project_action_hub.core.exceptions import AppError
from project_action_hub.core.tasking import EXIT_FAILED, EXIT_OK


def exit_code(command: Callable[[], object]) -> int:
    """Run `command`, a typer app called with standalone_mode=False, and return its exit code: what it returned when
    that's a number. An error the app knows, or a mistake in the options, prints one message on stderr."""
    try:
        result = command()
    except typer.TyperException as exc:  # usage errors: bad options, missing arguments
        show = getattr(exc, "show", None)
        if callable(show):
            show()
        else:  # pragma: no cover - every typer usage error can show itself
            typer.echo(f"Error: {exc.format_message()}", err=True)
        return exc.exit_code
    except typer.Exit as exc:
        return exc.exit_code
    except typer.Abort:
        typer.echo("Aborted", err=True)
        return EXIT_FAILED
    except AppError as exc:
        typer.echo(f"Error: {exc}", err=True)
        return EXIT_FAILED
    return result if isinstance(result, int) else EXIT_OK
