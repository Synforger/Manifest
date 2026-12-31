"""Decide what a run records about a repository it did not bring up to date: why, since when and for how many runs.

Called by update.py at the end of each repository's turn; it reads no file and runs nothing, so a test calls it
directly. `held_back` and the fetch fields start over with a new head or another kind of trouble, and a failed step has
no date at all; `stalled` keeps the date of the first run in a row that left the repository behind.
"""
from agent_platform.update.record import HELD_ACTIVATE, HELD_CI_PENDING, HELD_FROZEN, STALL_STEP


def next_stall(entry: dict, before: dict | None, *, failure: str | None, waiting: str | None, moved: bool,
               now: str) -> dict | None:
    """The `stalled` part of a repository's record after a run, or None when nothing is wrong any more.

    `entry` is the repository's record as this run made it and `before` the `stalled` part of the run before. `failure`
    says what failed this run, `waiting` what the run left for later without failing, and `moved` whether the checkout
    took a commit. A repository stood still on purpose (frozen) is not stalled.
    """
    held = entry.get("held_back")
    held_why = held["why"] if held and held["why"] != HELD_FROZEN else None
    # A failed activation is raised like any failed step; what was held back names it better.
    if failure == STALL_STEP and held_why == HELD_ACTIVATE:
        failure = None
    why = failure or held_why or waiting
    if why is None:
        return None
    # While checks run on the newest head, a run that took an earlier one did get somewhere: count from here.
    if moved and why == HELD_CI_PENDING:
        return {"why": why, "since": now, "runs": 1}
    if before:
        return {"why": why, "since": before["since"], "runs": before["runs"] + 1}
    # A record written before this field may already know how long the trouble has lasted.
    since = entry.get("fetch_failing_since") or (held["since"] if held_why else None) or now
    return {"why": why, "since": since, "runs": 1}
