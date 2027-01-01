"""Move the folder of a repository whose declared path changed, and rebuild what is made from that path.

Called by update.py before the repositories are taken and again once the manifest files are read anew. `as_found` is
also called by the command entry, so that every command works on a checkout where it is, and `problems` and `notes` by
`platform check`.

A checkout moves when nothing real is at its `path` and a real checkout is at one of its `moved_from`: the checkout and
its `.worktrees` folder are renamed, a link is left at each old path, and `git worktree repair` reconnects them. Then
the environment, `prepare`, `activate` and the resident services are made again; the plists and the links in the home
follow in the same run (service_reload.py, entry_points.py). Each stage is written into the record's `moves` part
before it begins, so a run that stopped midway is finished by the next. A move that fails is taken back, and tried again
later; a rebuild step that fails leaves the folder moved (the old path still leads to it) and is tried again next run.
While an old path holds a real checkout, the manifest is read as though the repository's path were still that one.
"""
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from agent_platform._common import launchd
from agent_platform.build import build
from agent_platform.build._internal import render
from agent_platform.core.manifest import Manifest, RepoEntry, ServiceEntry, with_paths
from agent_platform.core.platform import Platform
from agent_platform.update import lock as update_lock, record as update_record, service_reload
from agent_platform.update._internal import busy, folder_move, gate, move_plan, steps
from agent_platform.update._internal.move_plan import CHECKOUT, LINK, WORKTREES_SUFFIX

# The stages of a move in the record: the folders are being moved, then what is made from the path is made again.
MOVING = "moving"
REBUILDING = "rebuilding"
# The start of the rebuild steps that name one service; its label follows.
PREPARE_SERVICE = "prepare:"
RESTART_SERVICE = "restart:"
# A move that was taken back is tried again after this long, doubled for each further failure up to the longest.
RETRY_FIRST_S = 3600
RETRY_LONGEST_S = 24 * 3600


def as_found(manifest: Manifest, platform: Platform) -> Manifest:
    """The manifest with each repository whose checkout is still at an old path placed there."""
    written = manifest.written or manifest
    paths = {repo.name: move_plan.sits_at(*_looked_at(repo, platform)) for repo in written.repos if repo.moved_from}
    return with_paths(written, paths)


def is_redeclared(before: Manifest, after: Manifest) -> bool:
    """Whether two readings of the manifest files declare other paths or old paths for some repository."""
    def declared(manifest: Manifest) -> set[tuple[str, str, tuple[str, ...]]]:
        return {(repo.name, repo.path, repo.moved_from) for repo in (manifest.written or manifest).repos}
    return declared(before) != declared(after)


def follow(manifest: Manifest, platform: Platform, record: dict, *, launchctl: str, uv: str,
           restart: Callable[[str], None]) -> tuple[Manifest, list[str], int]:
    """Move every repository whose path changed and take out the links of old paths no longer listed. Return the
    manifest as the checkouts are now found, the lines and the failures.

    `record` is the whole record of the update; its `moves` part is updated and saved as the moves go. `restart` restarts
    the service of a label, raising RuntimeError when it does not come back.
    """
    written = manifest.written or manifest
    known = record["moves"]
    lines: list[str] = []
    failures = 0
    for repo in written.repos:
        if not (repo.moved_from or repo.name in known) or update_lock.is_tool_held(platform, repo.name):
            continue
        mover = _Mover(repo, written, platform, record, launchctl=launchctl, uv=uv, restart=restart)
        done, failed = mover.follow()
        lines += done + mover.drop_unlisted_links()
        failures += failed
        if not mover.entry:
            del known[repo.name]
    return as_found(written, platform), lines, failures


def problems(manifest: Manifest, platform: Platform) -> list[str]:
    """The moves that need someone: a checkout that cannot be moved, a move that failed or is not finished, and a folder
    left at an old path."""
    written = manifest.written or manifest
    known = update_record.load(platform)["moves"]
    found = []
    for repo in written.repos:
        if not repo.moved_from:
            continue
        target, olds = _looked_at(repo, platform)
        verdict = move_plan.judge(target, olds)
        if verdict.blocked:
            found.append(f"repo not moved: {repo.path}: {verdict.blocked}")
        elif not verdict.source:
            found += [f"folder left at an old path: {old.worktrees.path} (the checkout is at {repo.path})"
                      for old in olds if old.worktrees.is_folder()]
        entry = known.get(repo.name, {})
        failed, move = entry.get("failed"), entry.get("move")
        if failed and failed["to"] == repo.path:
            found.append(f"repo move failed: {failed['from']} -> {repo.path} ({failed['tries']} times, tried again "
                         f"after {failed['retry_at']}): {failed['error']}")
        if move and move.get("error"):
            found.append(f"repo move not finished: {repo.path}: {move['error']}")
    return found


def notes(manifest: Manifest, platform: Platform) -> list[str]:
    """The links still at old paths, one a line, and the checkouts still to be moved."""
    written = manifest.written or manifest
    found = []
    listed = set()
    for repo in written.repos:
        if not repo.moved_from:
            continue
        target, olds = _looked_at(repo, platform)
        source = move_plan.judge(target, olds).source
        if source:
            found.append(f"repo not moved yet: {source} -> {repo.path} (`platform update` moves it)")
        for spot in (spot for old in olds for spot in (old.checkout, old.worktrees)):
            listed.add(spot.path)
            if spot.kind == LINK:
                found.append(f"link at an old path: {spot.path} -> {spot.leads_to} (take it off moved_from of "
                             f"{repo.name} once nothing uses it)")
    for name, entry in update_record.load(platform)["moves"].items():
        found += [f"link at an old path: {path} -> {target} (of {name}, which no longer lists it)"
                  for path, target in entry.get("links", {}).items()
                  if path not in listed and folder_move.is_link_as_made(platform.root / path, target)]
    return found


def _looked_at(repo: RepoEntry, platform: Platform) -> tuple[move_plan.Spots, tuple[move_plan.Spots, ...]]:
    """What lies at a repository's path and at each of its old ones."""
    return (folder_move.spots(platform.root, repo.path),
            tuple(folder_move.spots(platform.root, old) for old in repo.moved_from))


class _Mover:
    """One repository's turn: its declaration as written and its entry of the record's `moves` part.

    The entry holds `move` (the move under way), `links` (the links left at old paths: path -> what the link reads),
    `failed` (the move last taken back) and `said` (the line already told about a wait).
    """

    def __init__(self, repo: RepoEntry, written: Manifest, platform: Platform, record: dict, *, launchctl: str,
                 uv: str, restart: Callable[[str], None]) -> None:
        self.repo = repo
        self.written = written
        self.platform = platform
        self.record = record
        self.launchctl = launchctl
        self.uv = uv
        self.restart = restart
        self.entry: dict = record["moves"].setdefault(repo.name, {})

    def follow(self) -> tuple[list[str], int]:
        """Start, finish or leave the repository's move; return the lines and the failures."""
        move = self.entry.get("move")
        if move and self._is_outdated(move):
            del self.entry["move"]
            move = None
        if move is None:
            lines = self._start()
            move = self.entry.get("move")
            if move is None:
                return lines, 0
        lines = []
        if move["stage"] == MOVING:
            try:
                lines = self._move(move)
            except (OSError, folder_move.MoveError) as error:
                return self._take_back(move, str(error)), 1
        rebuilt, failures = self._rebuild(move)
        return lines + rebuilt, failures

    def drop_unlisted_links(self) -> list[str]:
        """Take out the links this platform made at paths `moved_from` no longer lists, and forget those that are gone.
        A link someone else made or changed is left, and all stay while a move is not finished: what is not yet made
        again still names the old path."""
        if "move" in self.entry:
            return []
        links = self.entry.get("links", {})
        lines = []
        for path, target in list(links.items()):
            at = self.platform.root / path
            old = path.removesuffix(WORKTREES_SUFFIX)
            if not folder_move.is_link_as_made(at, target):
                del links[path]
            elif old != self.repo.path and old not in self.repo.moved_from:
                at.unlink()
                del links[path]
                lines.append(f"unlink  {path}: moved_from no longer lists it")
        if not links:
            self.entry.pop("links", None)
        return lines

    def _is_outdated(self, move: dict) -> bool:
        """Whether a recorded move is to be judged anew: it leads somewhere else than the declared path, or, before its
        folders are moved, the declaration no longer lists where it comes from or nothing has moved yet."""
        if move["to"] != self.repo.path:
            return True
        if move["stage"] != MOVING:
            return False
        return (move["from"] not in self.repo.moved_from
                or folder_move.spot(self.platform.root, move["from"]).kind == CHECKOUT)

    def _start(self) -> list[str]:
        """Record a move when one is due and nothing keeps it waiting; else the line saying why it waits."""
        repo = self.repo
        target, olds = _looked_at(repo, self.platform)
        verdict = move_plan.judge(target, olds)
        if verdict.blocked:
            return self._say(f"skip    {repo.path}: not moved: {verdict.blocked}")
        source = verdict.source
        if source is None:
            self.entry.pop("said", None)
            self.entry.pop("failed", None)
            return []
        if repo.freeze:
            return self._say(f"frozen  {source}: not moved to {repo.path}: {repo.freeze}")
        failed = self.entry.get("failed")
        if (failed and (failed["from"], failed["to"]) == (source, repo.path)
                and datetime.now().astimezone() < datetime.fromisoformat(failed["retry_at"])):
            return []
        checkout = self.platform.root / source
        manifest = as_found(self.written, self.platform)
        hold = self._busy(manifest, checkout)
        if hold:
            return self._say(f"held    {source}: the move to {repo.path} waits while `{' '.join(hold)}` says busy")
        try:
            worktrees = folder_move.open_worktrees(checkout)
        except folder_move.MoveError as error:
            return self._say(f"skip    {repo.path}: not moved from {source}: {error}")
        self.entry.pop("said", None)
        self.entry["move"] = {
            "from": source, "to": repo.path, "stage": MOVING, "worktrees": [str(path) for path in worktrees],
            "parts": [part for part in folder_move.PARTS if folder_move.is_folder(self.platform.root / (source + part))],
            "links_at_target": [repo.path + part for part in folder_move.PARTS
                                if (self.platform.root / (repo.path + part)).is_symlink()]}
        self._save()
        return []

    def _move(self, move: dict) -> list[str]:
        """Rename the folders, leave the links and reconnect the worktrees; then owe the rebuild."""
        root, source, target = self.platform.root, move["from"], move["to"]
        folder_move.shift(root, source, target, move["parts"])
        worktrees = [folder_move.relocated(Path(path), root, source, target) for path in move["worktrees"]]
        folder_move.reconnect(root / target, worktrees)
        links = self.entry.setdefault("links", {})
        for part in folder_move.PARTS:
            links.pop(target + part, None)
        # Links of still older paths lead through `source`; point them at the new path so that no chain is left.
        for path in list(links):
            part = WORKTREES_SUFFIX if path.endswith(WORKTREES_SUFFIX) else ""
            if folder_move.is_link_as_made(root / path, links[path]) and folder_move.is_folder(root / (target + part)):
                folder_move.link(root / path, root / (target + part))
                links[path] = str((root / path).readlink())
        for part in move["parts"]:
            if (root / (source + part)).is_symlink():
                links[source + part] = str((root / (source + part)).readlink())
        self.entry.pop("failed", None)
        move |= {"stage": REBUILDING, "owed": self._rebuild_steps()}
        self._save()
        return [f"move    {source} -> {target} ({len(worktrees)} worktrees; a link is left at {source})"]

    def _take_back(self, move: dict, error: str) -> list[str]:
        """Put the folders back where they were after a move failed, and say so; keep the move when that fails too."""
        root, source, target = self.platform.root, move["from"], move["to"]
        try:
            moved = [part for part in move["parts"] if not folder_move.is_folder(root / (source + part))]
            folder_move.shift(root, target, source, moved)
            for path in (target + part for part in folder_move.PARTS):
                if path not in move["links_at_target"] and (root / path).is_symlink():
                    (root / path).unlink()
                elif path in move["links_at_target"] and not (root / path).exists():
                    folder_move.link(root / path, root / path.replace(target, source, 1))
            folder_move.reconnect(root / source, [Path(path) for path in move["worktrees"]])
        except (OSError, folder_move.MoveError) as again:
            move["error"] = f"{error}; and it could not be put back: {again}"
            self._save()
            return [f"failed  {target}: not moved from {source}: {move['error']}"]
        earlier = self.entry.get("failed", {})
        same = (earlier.get("from"), earlier.get("to")) == (source, target)
        tries = earlier["tries"] + 1 if same else 1
        retry_at = datetime.now().astimezone() + timedelta(seconds=min(RETRY_FIRST_S * 2 ** (tries - 1), RETRY_LONGEST_S))
        self.entry["failed"] = {"from": source, "to": target, "error": error, "tries": tries,
                                "retry_at": retry_at.isoformat(timespec="seconds")}
        del self.entry["move"]
        self._save()
        return [f"failed  {target}: not moved from {source}, which is back as it was: {error}"]

    def _rebuild_steps(self) -> list[str]:
        """What is made from the repository's path, in the order it is made again."""
        manifest = as_found(self.written, self.platform)
        repo = self._entry_of(manifest)
        services = [service for service in manifest.services if service.tool == repo.name and not service.stopped]
        return ([steps.SYNC_ENV] * repo.env + [steps.PREPARE] * bool(repo.prepare)
                + [PREPARE_SERVICE + service.label for service in services if service.prepare]
                + [steps.ACTIVATE] * bool(repo.activate)
                + [RESTART_SERVICE + service.label for service in services if service.keep_alive])

    def _rebuild(self, move: dict) -> tuple[list[str], int]:
        """Run the steps the move still owes; forget the move once none is left."""
        manifest = as_found(self.written, self.platform)
        lines: list[str] = []
        while move["owed"]:
            step = move["owed"][0]
            try:
                done = self._run_step(manifest, step, move["from"])
            except (RuntimeError, OSError, ValueError) as error:
                move["error"] = f"{step}: {error}"
                self._save()
                return [*lines, f"failed  {self.repo.path}: {error} (left for the next run: "
                                f"{', '.join(move['owed'])})"], 1
            if done is None:
                return lines + self._say(f"held    {self.repo.path}: restart waits while the tool says busy"), 0
            lines += done
            move["owed"].pop(0)
            move.pop("error", None)
            self._save()
        del self.entry["move"]
        self.entry.pop("said", None)
        self._save()
        return lines, 0

    def _run_step(self, manifest: Manifest, step: str, source: str) -> list[str] | None:
        """One rebuild step's lines for the move from `source`; None when it has to wait because the tool is busy."""
        repo = self._entry_of(manifest)
        if step == steps.SYNC_ENV:
            root = Path(os.path.realpath(self.platform.root))
            moved = folder_move.installed_from(self.platform.env_dir(manifest, repo.name),
                                               [root / old for old in {source, *repo.moved_from}])
            return [build.sync_env(manifest, self.platform, repo, self.uv, reinstall=moved)]
        if step == steps.PREPARE:
            return [build.prepare_repo(manifest, self.platform, repo)]
        checkout = self.platform.repo_dir(repo)
        if step == steps.ACTIVATE:
            failure = gate.run(repo.activate, checkout, self.platform, timeout_s=gate.ACTIVATE_TIMEOUT_S)
            if failure:
                raise RuntimeError(f"activate failed: {failure}")
            return [f"activate {repo.path} ({' '.join(repo.activate)})"]
        label = step.removeprefix(PREPARE_SERVICE).removeprefix(RESTART_SERVICE)
        service = next((service for service in manifest.services if service.label == label), None)
        if service is None:
            return []
        if step.startswith(PREPARE_SERVICE):
            return [build.prepare_service(manifest, self.platform, service)]
        return self._restart_unchanged(manifest, service, checkout)

    def _restart_unchanged(self, manifest: Manifest, service: ServiceEntry, checkout: Path) -> list[str] | None:
        """Restart a running service whose plist the move does not change (its declaration writes no path of the moved
        folder), so that it runs from the new one; a changed plist is reloaded later in the run."""
        try:
            unchanged = service_reload.is_current(service, manifest, self.platform, self.uv)
        except render.RenderError as error:
            raise RuntimeError(f"plist not made: {error}") from error
        if not unchanged or not launchd.is_loaded(self.launchctl, service.label):
            return []
        hold = steps.hold_for(service, manifest)
        if hold and busy.is_busy(hold, checkout):
            return None
        self.restart(service.label)
        return [f"restart {service.label}"]

    def _busy(self, manifest: Manifest, checkout: Path) -> tuple[str, ...]:
        """The command that says the tool or one of its resident services is busy, or an empty tuple when none does."""
        holds = [self._entry_of(manifest).hold_restart]
        holds += [steps.hold_for(service, manifest) for service in manifest.services
                  if service.tool == self.repo.name and service.keep_alive and not service.stopped]
        return next((hold for hold in dict.fromkeys(holds) if hold and busy.is_busy(hold, checkout)), ())

    def _entry_of(self, manifest: Manifest) -> RepoEntry:
        """This repository's entry in `manifest`."""
        return next(repo for repo in manifest.repos if repo.name == self.repo.name)

    def _say(self, line: str) -> list[str]:
        """The line, unless it was the last one told about this repository."""
        if self.entry.get("said") == line:
            return []
        self.entry["said"] = line
        return [line]

    def _save(self) -> None:
        """Write the record now, so that a run stopped after this finds what was under way."""
        update_record.save(self.platform, self.record)
