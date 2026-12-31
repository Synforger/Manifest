"""Merge a commit into a checkout that many sessions write in, leaving their half-written work as it is.

Called by update.py for a repository declared `shared`. Nothing is stashed and nothing is rebased: git's own merge
refuses when what is coming in lies on uncommitted work, and a merge that stops on a conflict is aborted.
"""
import subprocess
from dataclasses import dataclass
from pathlib import Path

from agent_platform.update.record import HELD_CONFLICT, HELD_REFUSED

# How much of what git said is kept when no file can be named.
ERROR_TAIL = 300


class MergeError(RuntimeError):
    """git did not answer, or a merge that was started could not be aborted."""


@dataclass(frozen=True)
class Stopped:
    """A merge that moved nothing: why, the files in the way, and what git said when no file is in the way."""

    why: str
    files: tuple[str, ...] = ()
    said: str = ""


def merge(checkout: Path, commit: str) -> Stopped | None:
    """Merge `commit` into the branch of `checkout`. None when it was taken in; else the checkout is as it was."""
    if _merging(checkout):
        # Somebody's own merge: it is theirs to finish, and an abort here would throw their resolving away.
        return Stopped(HELD_REFUSED, tuple(_names(checkout, "diff", "--name-only", "--diff-filter=U")),
                       "another merge is in progress")
    # git does not refuse this one: a file deleted but not yet committed is written again by a merge that changes it.
    deleted = set(_names(checkout, "ls-files", "--deleted"))
    written = _names(checkout, "diff", "--name-only", "--no-renames", "--diff-filter=d", f"HEAD...{commit}")
    if in_the_way := [name for name in written if name in deleted]:
        return Stopped(HELD_REFUSED, tuple(in_the_way))
    done = subprocess.run(["git", "merge", "-q", "--no-autostash", "--ff", "--no-edit", "--no-overwrite-ignore", commit],
                          cwd=checkout, capture_output=True, text=True)
    if done.returncode == 0:
        return None
    said = done.stderr.strip() or done.stdout.strip()
    if _merging(checkout) != commit:
        return Stopped(HELD_REFUSED, tuple(_in_the_way(checkout, commit)), said[-ERROR_TAIL:])
    conflicted = tuple(_names(checkout, "diff", "--name-only", "--diff-filter=U"))
    aborted = subprocess.run(["git", "merge", "--abort"], cwd=checkout, capture_output=True, text=True)
    if aborted.returncode != 0:
        raise MergeError(f"git merge --abort: exited {aborted.returncode}, so the merge of {commit[:7]} is left half "
                         f"done: {aborted.stderr.strip()[-ERROR_TAIL:]}")
    # No conflicted file: the files merged, and the commit itself was refused (a hook, no committer name).
    return Stopped(HELD_CONFLICT if conflicted else HELD_REFUSED, conflicted, said[-ERROR_TAIL:])


def _in_the_way(checkout: Path, commit: str) -> list[str]:
    """The files a refused merge of `commit` was refused for: those coming in that hold uncommitted or untracked work,
    else those staged (git merges two lines of history only with an empty index)."""
    coming = _names(checkout, "diff", "--name-only", "--no-renames", f"HEAD...{commit}")
    staged = _names(checkout, "diff", "--name-only", "--no-renames", "--cached", "HEAD")
    held = {*staged, *_names(checkout, "diff", "--name-only", "--no-renames"),
            *_names(checkout, "ls-files", "--others")}
    return [name for name in coming if name in held] or staged


def _merging(checkout: Path) -> str | None:
    """The commit a merge in progress is bringing in, or None when no merge is in progress."""
    done = subprocess.run(["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=checkout, capture_output=True,
                          text=True)
    return done.stdout.strip() if done.returncode == 0 else None


def _names(checkout: Path, command: str, *args: str) -> list[str]:
    """The paths a git command lists, as they are (`-z`: a name outside ASCII is not quoted)."""
    done = subprocess.run(["git", command, "-z", *args], cwd=checkout, capture_output=True, text=True)
    if done.returncode != 0:
        raise MergeError(f"git {command}: exited {done.returncode}: {done.stderr.strip()[-ERROR_TAIL:]}")
    return [name for name in done.stdout.split("\0") if name]
