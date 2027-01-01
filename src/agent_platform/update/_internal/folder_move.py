"""Look at, move and reconnect a checkout and the worktrees folder beside it.

Called by relocation.py. It renames folders, makes and removes the links at old paths, runs `git worktree` and reads
where an environment's packages were installed from.
"""
import json
import os
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlparse

from agent_platform.update._internal import move_plan
from agent_platform.update._internal.move_plan import WORKTREES_SUFFIX, Spot, Spots

# The two folders that move together, as what is added to the repository's path.
PARTS = ("", WORKTREES_SUFFIX)


class MoveError(RuntimeError):
    """The folders could not be moved or reconnected; the message says what."""


def spot(root: Path, path: str) -> Spot:
    """What lies at `path` under the platform root."""
    at = root / path
    if at.is_symlink():
        end = Path(os.path.realpath(at))
        real_root = Path(os.path.realpath(root))
        return Spot(path, move_plan.LINK,
                    str(end.relative_to(real_root)) if end.is_relative_to(real_root) else str(end))
    if at.is_dir():
        return Spot(path, move_plan.CHECKOUT if (at / ".git").exists() else move_plan.FOLDER)
    return Spot(path, move_plan.OTHER if at.exists() else move_plan.NOTHING)


def spots(root: Path, path: str) -> Spots:
    """What lies at `path` and at its worktrees folder."""
    return Spots(spot(root, path), spot(root, path + WORKTREES_SUFFIX))


def is_folder(path: Path) -> bool:
    """Whether a real folder is at `path`, not a link to one."""
    return path.is_dir() and not path.is_symlink()


def shift(root: Path, source: str, target: str, parts: list[str]) -> None:
    """Move each of `parts` from `source` to `target` and leave a link at the source that leads to it. Whatever an
    earlier, stopped call already did is left as it is."""
    for part in parts:
        old, new = root / (source + part), root / (target + part)
        if is_folder(old):
            if is_folder(new):
                raise MoveError(f"both {source + part} and {target + part} are folders")
            if new.is_symlink():
                new.unlink()
            new.parent.mkdir(parents=True, exist_ok=True)
            os.rename(old, new)
        if is_folder(new) and not os.path.lexists(old):
            old.parent.mkdir(parents=True, exist_ok=True)
            link(old, new)


def link(at: Path, to: Path) -> None:
    """Make `at` a link to `to`, written relative so that it holds when the platform root is moved; a link already at
    `at` is replaced."""
    fresh = at.with_name(at.name + ".new")
    fresh.unlink(missing_ok=True)
    os.symlink(os.path.relpath(to, at.parent), fresh)
    fresh.replace(at)


def is_link_as_made(at: Path, target: str) -> bool:
    """Whether `at` is still a link that reads `target`."""
    return at.is_symlink() and os.readlink(at) == target


def open_worktrees(checkout: Path) -> list[Path]:
    """The linked worktrees of `checkout` that open now; one already broken or gone is left out."""
    common = _common_dir(checkout)
    return [path for path in _listed(checkout)[1:] if _opens(path, common)]


def relocated(path: Path, root: Path, source: str, target: str) -> Path:
    """Where a path under the old folders is after they moved; any other path stays."""
    for part in PARTS:
        old = Path(os.path.realpath(root)) / (source + part)
        if path == old or path.is_relative_to(old):
            return Path(os.path.realpath(root)) / (target + part) / path.relative_to(old)
    return path


def reconnect(checkout: Path, worktrees: list[Path]) -> None:
    """Make `checkout` and its `worktrees` point at each other where they are now, and see that every one opens."""
    if not worktrees:
        return
    _git(checkout, "worktree", "repair", *map(str, worktrees))
    common = _common_dir(checkout)
    listed = set(_listed(checkout))
    closed = [str(path) for path in worktrees if path not in listed or not _opens(path, common)]
    if closed:
        raise MoveError(f"worktrees do not open after `git worktree repair`: {', '.join(closed)}")


def installed_from(environment: Path, folders: list[Path]) -> tuple[str, ...]:
    """The packages of `environment` that were installed from a folder at or under one of `folders`, such as an
    editable install of a project. `uv sync` holds them for installed after the folder moved, and their files go on
    naming the old path."""
    names = []
    for record in sorted(environment.glob("lib/python*/site-packages/*.dist-info/direct_url.json")):
        url = urlparse(json.loads(record.read_text(encoding="utf-8")).get("url", ""))
        source = Path(unquote(url.path))
        if url.scheme == "file" and any(source == folder or source.is_relative_to(folder) for folder in folders):
            # The folder is named <package>-<version>.dist-info, with no `-` inside either part.
            names.append(record.parent.name.split("-")[0])
    return tuple(names)


def _listed(checkout: Path) -> list[Path]:
    """The paths `git worktree list` names, the main one first."""
    fields = _git(checkout, "worktree", "list", "--porcelain", "-z").split("\0")
    return [Path(field.removeprefix("worktree ")) for field in fields if field.startswith("worktree ")]


def _common_dir(checkout: Path) -> Path:
    """The git folder a checkout and its worktrees share."""
    return Path(os.path.realpath(_git(checkout, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()))


def _opens(worktree: Path, common: Path) -> bool:
    """Whether git run in `worktree` finds the repository whose git folder is `common`."""
    if not worktree.is_dir():
        return False
    try:
        return _common_dir(worktree) == common
    except MoveError:
        return False


def _git(checkout: Path, *args: str) -> str:
    """Run one git command in a checkout and return its output; a failure becomes a MoveError."""
    done = subprocess.run(["git", *args], cwd=checkout, capture_output=True, text=True)
    if done.returncode != 0:
        raise MoveError(f"git {' '.join(args[:2])}: exited {done.returncode}: {done.stderr.strip()[-300:]}")
    return done.stdout
