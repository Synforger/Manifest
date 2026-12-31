"""The update's lock, and the lock of one tool whose new head is being checked.

The update's lock is held by whatever updates the platform, restarts its services or writes the update's record: it is
taken by update.py (`platform update` and `platform reload`), by records/sharing.py and by cutover.py (the end of
`platform rollback`). `platform update` lets it go while a repository's `verify` commands run
(_internal/verify_apart.py) and holds that repository's own lock instead, which only a holder of the update's lock takes
or asks about. Both are flocks, so a process that dies lets them go.
"""
import fcntl
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Self

from agent_platform.core.platform import Platform

LOCK_FILE = "state/platform/update.lock"
TOOL_LOCK_FILE = "state/platform/update-tool-{name}.lock"
# How often a lock that is waited for is tried.
RETRY_LOOK_S = 0.2


class UpdateRunningError(RuntimeError):
    """Someone else holds the lock."""


class Lock:
    """One lock file of the platform: the process that opened it takes it, lets it go and takes it again.

    The file stays open while the lock is let go, so the memory guard, which looks for who has it open, goes on leaving
    that process alone.
    """

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = path.open("w")
        self.is_held = False

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def try_take(self) -> bool:
        """Take the lock if nobody else has it; whether it is held now."""
        try:
            fcntl.flock(self._handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        self.is_held = True
        return True

    def take_within(self, wait_s: float) -> bool:
        """Take the lock, waiting at most `wait_s` for whoever has it; whether it is held now."""
        ends_at = time.monotonic() + wait_s
        while not self.try_take():
            if time.monotonic() >= ends_at:
                return False
            time.sleep(RETRY_LOOK_S)
        return True

    def let_go(self) -> None:
        """Let others take the lock; nothing when it is not held."""
        fcntl.flock(self._handle, fcntl.LOCK_UN)
        self.is_held = False

    def close(self) -> None:
        """Let go and close the file."""
        self._handle.close()
        self.is_held = False


@contextmanager
def hold(platform: Platform) -> Iterator[Lock]:
    """Hold the update's lock for the body; raise UpdateRunningError at once when someone else holds it."""
    with Lock(platform.root / LOCK_FILE) as lock:
        if not lock.try_take():
            raise UpdateRunningError("another update is running")
        yield lock


@contextmanager
def hold_tool(platform: Platform, name: str) -> Iterator[None]:
    """Hold the lock of the tool `name` for the body; raise UpdateRunningError at once when someone else holds it."""
    with Lock(platform.root / TOOL_LOCK_FILE.format(name=name)) as lock:
        if not lock.try_take():
            raise UpdateRunningError(f"{name} is being checked")
        yield


def is_tool_held(platform: Platform, name: str) -> bool:
    """Whether someone holds the lock of the tool `name`."""
    path = platform.root / TOOL_LOCK_FILE.format(name=name)
    if not path.is_file():
        return False
    with Lock(path) as lock:
        return not lock.try_take()
