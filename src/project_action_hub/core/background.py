"""BackgroundWork: work a loop starts in a thread of its own, one at a time, so the loop never waits for it."""

import threading
from collections.abc import Callable


class BackgroundWork:
    def __init__(self, name: str) -> None:
        self._name = name
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def stopping(self) -> bool:
        """Whether stop() was called: work that does several things checks this between them."""
        return self._stopping.is_set()

    @property
    def ready(self) -> bool:
        """Whether start() may be called: nothing is going on, and stop() wasn't called."""
        return not self.stopping and (self._thread is None or not self._thread.is_alive())

    def start(self, work: Callable[[], None]) -> None:
        """Run `work`, which handles its own errors, in a new thread."""
        self._thread = threading.Thread(target=work, name=self._name, daemon=True)
        self._thread.start()

    def stop(self, wait_seconds: float) -> None:
        """Allow no more work, and give what's going on up to `wait_seconds`."""
        self._stopping.set()
        if self._thread is not None:
            self._thread.join(wait_seconds)
