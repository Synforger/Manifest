"""Check a new head with the update's lock let go, so that the other repositories are taken in meanwhile.

Called by update.py. Only the tool whose head is checked stays held, by a lock of its own. While the check runs, each
new rerun mark (rerun_mark.py) gets a pass over the others, under the update's lock taken again. The launchd service
starts no second `platform update` while one runs, so the run makes that pass itself.
"""
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Callable, TypeVar

from agent_platform.core.platform import Platform
from agent_platform.update import lock as update_lock
from agent_platform.update._internal import rerun_mark

# How often the rerun mark is looked at while a check runs.
MARK_LOOK_S = 1.0
# How long the update's lock is waited for once a check has ended. The longest of 2764 runs without a check took 393 s
# and one build alone has taken 675 s: 900 s is past both.
RETAKE_WAIT_S = 900.0

Answer = TypeVar("Answer")


class VerifyApart:
    """The checks of one run that are made with the update's lock let go."""

    def __init__(self, platform: Platform, lock: update_lock.Lock, *, started_s: float,
                 pass_over_others: Callable[[str, float], None]) -> None:
        """`lock` is the update's lock the run holds; `pass_over_others` is called with the name of the tool being
        checked and the mark's time, and makes one pass of the update."""
        self.lock = lock
        # The time of the newest rerun mark a pass of this run was made for: at first the run's own start.
        self.picked_up_s = started_s
        # Set by the caller when a repository a pass had to leave still has a newer head, for one more pass at the end.
        self.is_pass_owed = False
        self._platform = platform
        self._pass_over_others = pass_over_others

    def run(self, name: str, check: Callable[[], Answer]) -> Answer:
        """Run `check` on a thread of its own with only the lock of the tool `name` held, and return its answer with the
        update's lock taken again.

        When that lock is not had within RETAKE_WAIT_S it stays let go: the caller sees `lock.is_held` False and must
        write nothing.
        """
        with update_lock.hold_tool(self._platform, name):
            self.lock.let_go()
            with ThreadPoolExecutor(max_workers=1) as pool:
                checked = pool.submit(check)
                while not wait([checked], timeout=MARK_LOOK_S).done:
                    self._pass_if_asked(name)
            self.lock.take_within(RETAKE_WAIT_S)
        return checked.result()

    def _pass_if_asked(self, name: str) -> None:
        """One pass over the other repositories when a mark newer than the last one picked up is there."""
        asked_s = rerun_mark.requested_since(self._platform, self.picked_up_s)
        # While someone else holds the lock the mark is left, and looked at again.
        if asked_s is None or not self.lock.try_take():
            return
        self.picked_up_s = asked_s
        try:
            self._pass_over_others(name, asked_s)
        finally:
            self.lock.let_go()
