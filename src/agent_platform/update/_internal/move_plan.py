"""Judge whether a repository's folder has to move, from what lies at its declared path and at the paths it moved from.

Called by relocation.py; it reads no file and runs nothing, so the tests call it directly.
"""
from dataclasses import dataclass

# What lies at a path: nothing, a git checkout, another real folder, a symbolic link, or anything else.
NOTHING = "nothing"
CHECKOUT = "checkout"
FOLDER = "folder"
LINK = "link"
OTHER = "other"
# The folder of a checkout's worktrees sits beside it under this name.
WORKTREES_SUFFIX = ".worktrees"


@dataclass(frozen=True)
class Spot:
    """One path of the platform and what lies there."""

    path: str
    kind: str
    # For a link, where it ends up: relative to the platform root when that is under it.
    leads_to: str = ""

    def is_folder(self) -> bool:
        """Whether a real folder is here, not a link to one."""
        return self.kind in (CHECKOUT, FOLDER)


@dataclass(frozen=True)
class Spots:
    """Where a checkout sits and where its worktrees folder sits beside it."""

    checkout: Spot
    worktrees: Spot


@dataclass(frozen=True)
class Verdict:
    """The old path to move from, or why a checkout at an old path cannot be moved; neither when nothing has to move."""

    source: str | None = None
    blocked: str = ""


def judge(target: Spots, olds: tuple[Spots, ...]) -> Verdict:
    """Whether the checkout has to move to `target` from one of `olds`. Only a real checkout at an old path is moved,
    and only onto a path that holds nothing or a link back to it."""
    holding = [old for old in olds if old.checkout.kind == CHECKOUT]
    if not holding:
        return Verdict()
    names = " and ".join(old.checkout.path for old in holding)
    if target.checkout.kind == CHECKOUT:
        return Verdict(blocked=f"both {names} and {target.checkout.path} are real checkouts")
    if len(holding) > 1:
        return Verdict(blocked=f"{names} are all real checkouts")
    old = holding[0]
    reason = (_in_the_way(target.checkout, old.checkout)
              or (old.worktrees.is_folder() and _in_the_way(target.worktrees, old.worktrees)))
    return Verdict(blocked=reason) if reason else Verdict(source=old.checkout.path)


def sits_at(target: Spots, olds: tuple[Spots, ...]) -> str:
    """The path the repository is used at: an old one for as long as it holds a real checkout (not moved yet, or two
    checkouts that someone has to choose between), else the declared one."""
    return next((old.checkout.path for old in olds if old.checkout.kind == CHECKOUT), target.checkout.path)


def _in_the_way(target: Spot, source: Spot) -> str:
    """Why what lies at `target` keeps `source` from moving there; empty when nothing does."""
    if target.kind == NOTHING or (target.kind == LINK and target.leads_to == source.path):
        return ""
    if target.kind == LINK:
        return f"{target.path} is a link to {target.leads_to}"
    if target.is_folder():
        return f"both {source.path} and {target.path} are real folders"
    return f"{target.path} is not a folder"
