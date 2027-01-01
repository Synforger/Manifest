"""`platform update` moving the folder of a repository whose path changed: what moves, what is made again, what waits,
what is taken back and which links go."""
import dataclasses
import json
import os
import plistlib
import subprocess
from pathlib import Path

import pytest

from agent_platform.check import check
from agent_platform.core.manifest import LinkEntry, ServiceEntry
from agent_platform.cutover import cutover
from agent_platform.update import record, update
from conftest import git
from tool_checkout import Made, made  # noqa: F401  (the fixture)

# A uv that notes which project it was asked to sync, into which environment.
UV = """#!/bin/sh
echo "$@ -> $UV_PROJECT_ENVIRONMENT" >> "{log}"
"""
OLD = "tools/tool"
NEW = "tools/renamed"


class Moving:
    """A switched-over machine that runs the tool at its old path, with two worktrees beside it, one of them holding
    uncommitted work, and a link and a plist that lead into it."""

    def __init__(self, made: Made, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.made = made
        self.root = made.platform.root
        self.old, self.new = self.root / OLD, self.root / NEW
        self.uv_log = tmp_path / "uv.log"
        uv = tmp_path / "fake-bin/uv"
        uv.parent.mkdir()
        uv.write_text(UV.format(log=self.uv_log))
        uv.chmod(0o755)
        monkeypatch.setenv("PATH", f"{uv.parent}{os.pathsep}{os.environ['PATH']}")
        self.activated = tmp_path / "activated.txt"
        self.prepared_in = tmp_path / "prepared-in.txt"
        steps = self.root / cutover.RECORD_FILE
        steps.parent.mkdir(parents=True)
        steps.write_text(json.dumps([{"id": "start:com.example.tool", "kind": "start",
                                      "undo": {"label": "com.example.tool"}}]))
        service = ServiceEntry(label="com.example.tool", tool="tool", working_directory="{root}/{repo:tool}",
                               program=("{env}/bin/tool",), logs="{root}/state/tool/serve", keep_alive=True)
        made.declare(env=True, prepare=("sh", "-c", f'pwd -P >> "{self.prepared_in}"'),
                     activate=("sh", "-c", f'pwd -P >> "{self.activated}"'))
        made.manifest = dataclasses.replace(made.manifest, services=(service,),
                                            links=(LinkEntry(at=".local/bin/tool", to="{repo:tool}/bin/tool"),))
        (self.old / "pyproject.toml").write_text("")
        # What uv writes for the packages of the environment: the project, installed from its checkout, and one from
        # a folder that does not move.
        for name, folder in (("tool", self.old), ("other", tmp_path / "other")):
            info = self.root / f"envs/tool/lib/python3.13/site-packages/{name}-0.dist-info"
            info.mkdir(parents=True)
            (info / "direct_url.json").write_text(json.dumps({"url": folder.as_uri(), "dir_info": {"editable": True}}))
        assert made.run()[1] == 0
        for name in ("clean", "dirty"):
            git("worktree", "add", "-q", "-b", f"feature/{name}", str(self.root / f"{OLD}.worktrees/{name}"),
                cwd=self.old)
        (self.root / f"{OLD}.worktrees/dirty/backend/app.py").write_text("half done\n")
        self.calls_before = len(made.calls())

    def declare(self, path: str = NEW, moved_from: tuple[str, ...] = (OLD,), **fields: object) -> None:
        """Declare the tool at `path`, having moved from `moved_from`."""
        self.made.declare(path=path, moved_from=moved_from, **fields)

    def run(self) -> tuple[list[str], int]:
        """One `platform update`."""
        return self.made.run()

    def plist(self) -> dict:
        """The installed plist of the tool's service."""
        return plistlib.loads((self.made.platform.home / "Library/LaunchAgents/com.example.tool.plist").read_bytes())

    def home_link(self) -> str:
        """Where the link in the home leads."""
        return os.readlink(self.made.platform.home / ".local/bin/tool")

    def moves(self) -> dict:
        """What the record holds of the tool's move."""
        return record.load(self.made.platform)["moves"].get("tool", {})

    def restarts(self) -> list[str]:
        """The `bootstrap` calls since the machine was set up."""
        return [call for call in self.made.calls()[self.calls_before:] if call.startswith("bootstrap")]

    def git_says(self, checkout: Path, *args: str) -> str:
        """The output of one git command."""
        return subprocess.run(["git", *args], cwd=checkout, check=True, capture_output=True, text=True).stdout

    def is_moved(self) -> None:
        """The folders are at the new path, the old paths lead to them and every worktree opens from both."""
        for part in ("", ".worktrees"):
            new, old = self.root / (NEW + part), self.root / (OLD + part)
            assert new.is_dir() and not new.is_symlink()
            assert os.readlink(old) == f"renamed{part}"
        listed = self.git_says(self.new, "worktree", "list", "--porcelain")
        for name in ("clean", "dirty"):
            assert f"worktree {self.root / f'{NEW}.worktrees/{name}'}\n" in listed
            for path in (NEW, OLD):
                assert self.git_says(self.root / f"{path}.worktrees/{name}", "rev-parse", "--abbrev-ref", "HEAD") \
                    == f"feature/{name}\n"
        assert "prunable" not in listed
        assert (self.root / f"{NEW}.worktrees/dirty/backend/app.py").read_text() == "half done\n"
        assert self.git_says(self.root / f"{NEW}.worktrees/dirty", "status", "--porcelain") == " M backend/app.py\n"


@pytest.fixture()
def moving(made: Made, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Moving:
    return Moving(made, tmp_path, monkeypatch)


def test_a_changed_path_moves_the_checkout_and_worktrees_and_remakes_what_is_built_from_it(moving: Moving) -> None:
    assert moving.plist()["WorkingDirectory"] == str(moving.old)
    moving.declare()
    lines, failures = moving.run()
    assert failures == 0, lines
    moving.is_moved()
    assert lines[0] == f"move    {OLD} -> {NEW} (2 worktrees; a link is left at {OLD})"
    # uv holds an editable install for installed wherever its folder went, so the one from the old path is named.
    assert moving.uv_log.read_text().splitlines()[-1] == \
        f"sync -q --project {moving.new} --reinstall-package tool -> {moving.root}/envs/tool"
    assert moving.prepared_in.read_text().splitlines()[-1] == str(moving.new)
    assert moving.activated.read_text().splitlines() == [str(moving.new)]
    assert moving.plist()["WorkingDirectory"] == str(moving.new)
    assert moving.home_link() == f"{moving.new}/bin/tool"
    # The plist changed, so its reload is the one restart.
    assert len(moving.restarts()) == 1 and "reload  com.example.tool" in lines
    assert "move" not in moving.moves()
    assert moving.run() == ([], 0)


def test_a_service_whose_plist_the_move_does_not_change_is_restarted(moving: Moving) -> None:
    written = dataclasses.replace(moving.made.manifest.services[0], working_directory=f"{{root}}/{OLD}")
    moving.made.manifest = dataclasses.replace(moving.made.manifest, services=(written,))
    moving.run()
    before = len(moving.restarts())
    moving.declare()
    lines, failures = moving.run()
    assert failures == 0, lines
    assert "restart com.example.tool" in lines and len(moving.restarts()) == before + 1


@pytest.mark.parametrize("stopped_in", ["link", "reconnect", "rebuild"])
def test_a_run_stopped_midway_is_finished_by_the_next(moving: Moving, monkeypatch: pytest.MonkeyPatch,
                                                      stopped_in: str) -> None:
    from agent_platform.build import build
    from agent_platform.update._internal import folder_move

    def stop(*_: object, **__: object) -> None:
        raise KeyboardInterrupt

    moving.declare()
    with monkeypatch.context() as patched:
        target, name = {"link": (folder_move, "link"), "reconnect": (folder_move, "reconnect"),
                        "rebuild": (build, "prepare_repo")}[stopped_in]
        patched.setattr(target, name, stop)
        with pytest.raises(KeyboardInterrupt):
            moving.run()
    assert moving.moves()["move"]["stage"] == ("rebuilding" if stopped_in == "rebuild" else "moving")
    lines, failures = moving.run()
    assert failures == 0, lines
    moving.is_moved()
    assert moving.prepared_in.read_text().splitlines()[-1] == str(moving.new)
    assert moving.plist()["WorkingDirectory"] == str(moving.new)
    assert "move" not in moving.moves()


def test_a_move_that_fails_is_taken_back_said_and_tried_again_later(moving: Moving,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_platform.update._internal import folder_move

    real = folder_move.reconnect
    calls: list[Path] = []

    def fail_once(checkout: Path, worktrees: list[Path]) -> None:
        calls.append(checkout)
        if len(calls) == 1:
            raise folder_move.MoveError("worktrees do not open")
        real(checkout, worktrees)

    monkeypatch.setattr(folder_move, "reconnect", fail_once)
    moving.declare()
    lines, failures = moving.run()
    assert failures == 1
    assert lines[0] == f"failed  {NEW}: not moved from {OLD}, which is back as it was: worktrees do not open"
    assert moving.old.is_dir() and not moving.old.is_symlink()
    assert not os.path.lexists(moving.new) and not os.path.lexists(moving.root / f"{NEW}.worktrees")
    assert moving.git_says(moving.root / f"{OLD}.worktrees/dirty", "status", "--porcelain") == " M backend/app.py\n"
    assert moving.plist()["WorkingDirectory"] == str(moving.old) and moving.restarts() == []
    assert moving.run() == ([], 0)
    assert any(line.startswith("repo move failed: ") for line in
               check.check_build(moving.made.manifest, moving.made.platform, launchctl=str(moving.made.launchctl)))
    kept = record.load(moving.made.platform)
    kept["moves"]["tool"]["failed"]["retry_at"] = "2000-01-01T00:00:00+00:00"
    record.save(moving.made.platform, kept)
    assert moving.run()[1] == 0
    moving.is_moved()


def test_a_rebuild_step_that_fails_leaves_the_folder_moved_and_is_run_again(moving: Moving, tmp_path: Path) -> None:
    gone = tmp_path / "activate-fails"
    gone.touch()
    moving.declare(activate=("sh", "-c", f'test ! -e "{gone}"'))
    lines, failures = moving.run()
    assert failures == 1 and any(line.startswith(f"failed  {NEW}: activate failed") for line in lines), lines
    moving.is_moved()
    gone.unlink()
    assert moving.run()[1] == 0
    assert "move" not in moving.moves()


def test_the_links_and_the_rest_of_a_move_stay_until_it_is_finished_though_its_path_is_unlisted(
        moving: Moving, tmp_path: Path) -> None:
    gone = tmp_path / "activate-fails"
    gone.touch()
    moving.declare(activate=("sh", "-c", f'test ! -e "{gone}"'))
    assert moving.run()[1] == 1
    moving.declare(moved_from=())
    assert moving.run()[1] == 1 and moving.old.is_symlink()
    gone.unlink()
    lines, failures = moving.run()
    assert failures == 0 and f"unlink  {OLD}: moved_from no longer lists it" in lines, lines
    assert not os.path.lexists(moving.old) and moving.moves() == {}


def test_swapping_path_and_moved_from_moves_back_over_the_link(moving: Moving) -> None:
    moving.declare()
    assert moving.run()[1] == 0
    moving.declare(path=OLD, moved_from=(NEW,))
    lines, failures = moving.run()
    assert failures == 0, lines
    assert moving.old.is_dir() and not moving.old.is_symlink()
    assert os.readlink(moving.new) == "tool" and os.readlink(moving.root / f"{NEW}.worktrees") == "tool.worktrees"
    assert moving.git_says(moving.root / f"{OLD}.worktrees/dirty", "status", "--porcelain") == " M backend/app.py\n"
    assert moving.plist()["WorkingDirectory"] == str(moving.old)
    assert moving.home_link() == f"{moving.old}/bin/tool"
    assert sorted(moving.moves()["links"]) == [NEW, f"{NEW}.worktrees"]


def test_two_real_checkouts_are_not_moved_and_are_named_by_update_and_check(moving: Moving) -> None:
    git("clone", "-q", "-b", "develop", moving.made.url, str(moving.new))
    moving.declare()
    lines, failures = moving.run()
    named = f"not moved: both {OLD} and {NEW} are real checkouts"
    assert failures == 0 and f"skip    {NEW}: {named}" in lines
    assert moving.old.is_dir() and not moving.old.is_symlink()
    assert moving.plist()["WorkingDirectory"] == str(moving.old) and moving.home_link() == f"{moving.old}/bin/tool"
    assert not any("not moved" in line for line in moving.run()[0])
    problems = check.check_build(moving.made.manifest, moving.made.platform, launchctl=str(moving.made.launchctl))
    assert f"repo not moved: {NEW}: both {OLD} and {NEW} are real checkouts" in problems


def test_a_busy_tool_stays_where_it_is_until_it_is_free(moving: Moving) -> None:
    moving.made.busy.touch()
    moving.declare()
    lines, failures = moving.run()
    assert failures == 0 and lines[0].startswith(f"held    {OLD}: the move to {NEW} waits")
    assert moving.old.is_dir() and not moving.old.is_symlink() and not os.path.lexists(moving.new)
    assert moving.plist()["WorkingDirectory"] == str(moving.old) and moving.restarts() == []
    assert moving.run() == ([], 0)
    assert f"repo not moved yet: {OLD} -> {NEW} (`platform update` moves it)" in \
        check.update_notes(moving.made.manifest, moving.made.platform)
    moving.made.busy.unlink()
    assert moving.run()[1] == 0
    moving.is_moved()


def test_a_checkout_not_moved_yet_goes_on_being_updated_where_it_is(moving: Moving) -> None:
    moving.made.busy.touch()
    moving.declare()
    moving.made.push({"docs/use.md": "use more\n"})
    lines, failures = moving.run()
    assert failures == 0, lines
    assert moving.made.head(moving.old) == moving.made.head(moving.made.upstream)


def test_a_frozen_repository_is_not_moved(moving: Moving) -> None:
    moving.declare(freeze="a demo")
    lines, failures = moving.run()
    assert failures == 0 and f"frozen  {OLD}: not moved to {NEW}: a demo" in lines
    assert moving.old.is_dir() and not moving.old.is_symlink() and not os.path.lexists(moving.new)


def test_check_names_each_link_left_at_an_old_path(moving: Moving) -> None:
    moving.declare()
    moving.run()
    notes = check.update_notes(moving.made.manifest, moving.made.platform)
    assert [note.split(" (")[0] for note in notes if note.startswith("link at an old path")] == [
        f"link at an old path: {OLD} -> {NEW}", f"link at an old path: {OLD}.worktrees -> {NEW}.worktrees"]


def test_taking_a_path_off_moved_from_removes_only_the_links_update_made(moving: Moving) -> None:
    moving.declare(moved_from=(OLD, "tools/older"))
    os.symlink("renamed", moving.root / "tools/older")
    os.symlink("renamed", moving.root / "tools/by-hand")
    assert moving.run()[1] == 0
    # The worktrees link is pointed somewhere else by hand: it is no longer the one update made.
    (moving.root / f"{OLD}.worktrees").unlink()
    os.symlink("elsewhere", moving.root / f"{OLD}.worktrees")
    moving.declare(moved_from=())
    lines, failures = moving.run()
    assert failures == 0 and f"unlink  {OLD}: moved_from no longer lists it" in lines
    assert not os.path.lexists(moving.old)
    assert os.readlink(moving.root / f"{OLD}.worktrees") == "elsewhere"
    assert (moving.root / "tools/older").is_symlink() and (moving.root / "tools/by-hand").is_symlink()
    assert moving.moves() == {}


def test_a_link_of_a_still_older_path_is_pointed_at_the_newest(moving: Moving) -> None:
    moving.declare()
    moving.run()
    moving.declare(path="tools/newest", moved_from=(OLD, NEW))
    assert moving.run()[1] == 0
    assert os.readlink(moving.old) == "newest" and os.readlink(moving.new) == "newest"
    assert moving.git_says(moving.root / f"{OLD}.worktrees/clean", "rev-parse", "--abbrev-ref", "HEAD") \
        == "feature/clean\n"
