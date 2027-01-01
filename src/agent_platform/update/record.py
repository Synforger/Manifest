"""What `platform update` keeps in state/platform/update.json: per repository what it still owes and how long it has been
behind, per service what happened to its plist, per link or command in the home why update left it as it is, and per
repository whose path changed how far its folder has moved and the links left at its old paths.

Written by update.py and by `platform rollback`, which takes services out, and read by `platform check`, so all see
one shape. An older file that holds only the repositories is read as the `repos` part.
"""
import json

from agent_platform.core.platform import Platform

RECORD_FILE = "state/platform/update.json"
# Another job fetching the same checkout at the same moment (such as a build of the iPhone app from a worktree)
# can make one fetch fail on a ref lock. Count a fetch as failed only when it fails this many runs in a row.
FETCH_FAILURES_ALLOWED = 3
# Why the files of a checkout were not taken in (a repository's `held_back.why`): update.py writes them, and check counts
# them as a problem once a checkout has stayed so for a while.
HELD_LOCAL = "local-changes"
HELD_DIVERGED = "diverged"
HELD_REFUSED = "merge-refused"
HELD_CONFLICT = "merge-conflict"
HELD_LEFT = (HELD_LOCAL, HELD_DIVERGED, HELD_REFUSED, HELD_CONFLICT)
# Why a head was not taken, or taken and put back (also `held_back.why`), and why a machine stands a checkout still.
HELD_FROZEN = "frozen"
HELD_CI_RED = "ci-red"
HELD_CI_PENDING = "ci-pending"
HELD_CI_UNKNOWN = "ci-unknown"
HELD_VERIFY = "verify-failed"
HELD_ACTIVATE = "activate-failed"
# A repository's `stalled.why` is one of the reasons above (never `frozen`) or one of these, which `held_back` does not
# hold: what failed in the run, or what it left for later.
STALL_FETCH = "fetch-failed"
STALL_BUILD = "build-failed"
STALL_STEP = "step-failed"
STALL_OFF_BRANCH = "off-branch"
STALL_RESTART = "restart-waiting"
# A service's state after its first plist was put in and loaded. It is here since the cutover's rollback reads it too.
INSTALLED = "installed"


def load(platform: Platform) -> dict:
    """The record of earlier runs: `{"repos": {name: ...}, "services": {label: ...}, "entry_points": {path: reason},
    "moves": {name: ...}}` (each empty when there is none)."""
    path = platform.root / RECORD_FILE
    if not path.is_file():
        return {"repos": {}, "services": {}, "entry_points": {}, "moves": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if "repos" not in data and "services" not in data:
        return {"repos": data, "services": {}, "entry_points": {}, "moves": {}}
    return {"repos": data.get("repos", {}), "services": data.get("services", {}),
            "entry_points": data.get("entry_points", {}), "moves": data.get("moves", {})}


def refresh(platform: Platform, record: dict) -> None:
    """Read the record again into the parts `record` already holds, for who kept them while others could write it."""
    for part, kept in load(platform).items():
        record[part].clear()
        record[part].update(kept)


def save(platform: Platform, record: dict) -> None:
    """Write the record for the next run (and for anyone checking why a machine is behind)."""
    path = platform.root / RECORD_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
