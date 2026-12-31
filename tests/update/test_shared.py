"""`platform update` on a checkout many sessions write in: what it merges, what it leaves, and what it records.

Every test that leaves uncommitted work behind compares that work, the index and the stash list before and after.
"""
import subprocess
from pathlib import Path

import pytest

from agent_platform.core import manifest
from agent_platform.core.platform import Platform
from conftest import git
from tool_checkout import Made, made  # noqa: F401  (the fixture)

# A file the branch changes, one it does not, and one more name outside ASCII to hold half-written work.
INCOMING = "backend/app.py"
OTHER = "docs/use.md"
FIVE_NAMED = 5


def _out(checkout: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=checkout, capture_output=True, text=True, check=True).stdout


def _identify(checkout: Path) -> None:
    """A committer for the merge commits (the tests are cut off the machine's git config)."""
    git("config", "user.name", "t", cwd=checkout)
    git("config", "user.email", "noreply@github.com", cwd=checkout)


@pytest.fixture()
def shared(made: Made) -> Made:
    made.declare(shared=True)
    _identify(made.checkout)
    return made


def _commit_here(made: Made, files: dict[str, str]) -> str:
    """Commit `files` in the running checkout, as a session would, without pushing."""
    for relative, text in files.items():
        (made.checkout / relative).parent.mkdir(parents=True, exist_ok=True)
        (made.checkout / relative).write_text(text)
        git("add", "--", relative, cwd=made.checkout)
    git("commit", "-q", "-m", "here", cwd=made.checkout)
    return made.head(made.checkout)


def _half_written(made: Made) -> tuple:
    """What a merge must not move: the changed and untracked files with their text, what is staged, and the stashes."""
    status = _out(made.checkout, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all")
    files = {entry: (made.checkout / entry[3:]).read_text() if (made.checkout / entry[3:]).is_file() else None
             for entry in status.split("\0") if entry}
    return files, _out(made.checkout, "diff", "--cached"), _out(made.checkout, "stash", "list")


def test_a_repository_is_shared_only_when_it_says_so(made_up: tuple[Path, Platform]) -> None:
    manifest_dir, platform = made_up
    with (platform.root / "config/platform/repos.toml").open("a") as personal:
        personal.write("shared = true\n")
    loaded = manifest.load(manifest_dir, platform.root / "config/platform")
    assert {repo.name: repo.shared for repo in loaded.repos} == {"tool": False, "plain": False, "body": True}
    assert loaded.unknown_keys == ()


def test_work_that_does_not_lie_on_what_comes_in_stays_and_the_head_is_taken(shared: Made) -> None:
    (shared.checkout / OTHER).write_text("half written\n")
    (shared.checkout / "メモ.md").write_text("untracked\n")
    before = _half_written(shared)
    shared.push({INCOMING: "a = 2\n"})
    lines, failures = shared.run()
    assert failures == 0 and lines[0].startswith("pulled  tools/tool")
    assert shared.head(shared.checkout) == shared.head(shared.upstream) and _half_written(shared) == before
    assert len(shared.restarts()) == 1 and shared.held_back() is None


def test_work_on_a_file_that_comes_in_stops_the_merge_and_names_the_file(shared: Made) -> None:
    (shared.checkout / INCOMING).write_text("half written\n")
    before, head = _half_written(shared), shared.head(shared.checkout)
    shared.push({INCOMING: "a = 2\n"})
    lines, failures = shared.run()
    assert failures == 0 and lines == [f"held    tools/tool: {shared.head(shared.upstream)[:7]} not taken "
                                       f"(merge-refused): {INCOMING}"]
    assert shared.head(shared.checkout) == head and _half_written(shared) == before
    held = shared.held_back()
    assert held["why"] == "merge-refused" and held["detail"] == INCOMING and held["since"]
    assert shared.run() == ([], 0) and shared.held_back()["since"] == held["since"]
    git("checkout", "-q", "--", INCOMING, cwd=shared.checkout)
    assert shared.run()[0][0].startswith("pulled") and shared.held_back() is None


def test_two_lines_of_history_that_do_not_conflict_are_merged(shared: Made) -> None:
    here = _commit_here(shared, {OTHER: "written here\n"})
    shared.push({INCOMING: "a = 2\n"})
    lines, failures = shared.run()
    merged = shared.head(shared.checkout)
    assert failures == 0 and lines[0].startswith(f"merged  tools/tool {shared.head(shared.upstream)[:7]} into {here[:7]}")
    assert _out(shared.checkout, "rev-parse", "HEAD^1", "HEAD^2").split() == [here, shared.head(shared.upstream)]
    assert shared.record()["applied"] == merged and shared.built.exists() and len(shared.restarts()) == 1
    assert _out(shared.checkout, "stash", "list") == ""
    # `applied` is the merge commit, so the next run does not read the merge as a move made outside the update.
    assert shared.run() == ([], 0)


def test_two_lines_of_history_that_conflict_are_put_back_and_the_files_are_named(shared: Made) -> None:
    here = _commit_here(shared, {INCOMING: "a = 'here'\n"})
    (shared.checkout / OTHER).write_text("half written\n")
    before = _half_written(shared)
    shared.push({INCOMING: "a = 'there'\n"})
    lines, failures = shared.run()
    assert failures == 0 and lines[0].endswith(f"not taken (merge-conflict): {INCOMING}")
    assert shared.head(shared.checkout) == here and _half_written(shared) == before
    assert (shared.checkout / INCOMING).read_text() == "a = 'here'\n"
    assert not (shared.checkout / ".git/MERGE_HEAD").exists()
    assert shared.held_back()["why"] == "merge-conflict" and shared.restarts() == []
    # The same two commits are not merged again, which would write the files over and back every run.
    written_at = (shared.checkout / INCOMING).stat().st_mtime_ns
    assert shared.run() == ([], 0) and (shared.checkout / INCOMING).stat().st_mtime_ns == written_at


def test_uncommitted_work_beside_a_diverged_history_stays_through_the_merge(shared: Made) -> None:
    _commit_here(shared, {"notes/here.md": "committed here\n"})
    (shared.checkout / OTHER).write_text("half written\n")
    (shared.checkout / "untracked.md").write_text("untracked\n")
    before = _half_written(shared)
    shared.push({INCOMING: "a = 2\n"})
    lines, failures = shared.run()
    assert failures == 0 and lines[0].startswith("merged")
    assert (shared.checkout / INCOMING).read_text() == "a = 2\n" and _half_written(shared) == before


def test_a_file_just_added_by_another_session_stays_staged_through_a_fast_forward(shared: Made) -> None:
    (shared.checkout / OTHER).write_text("staged\n")
    git("add", "--", OTHER, cwd=shared.checkout)
    before = _half_written(shared)
    shared.push({INCOMING: "a = 2\n"})
    lines, failures = shared.run()
    assert failures == 0 and lines[0].startswith("pulled") and _half_written(shared) == before


def test_a_file_just_added_by_another_session_stops_a_merge_of_two_histories(shared: Made) -> None:
    here = _commit_here(shared, {"notes/here.md": "committed here\n"})
    (shared.checkout / OTHER).write_text("staged\n")
    git("add", "--", OTHER, cwd=shared.checkout)
    before = _half_written(shared)
    shared.push({INCOMING: "a = 2\n"})
    lines, failures = shared.run()
    assert failures == 0 and shared.head(shared.checkout) == here and _half_written(shared) == before
    assert shared.held_back()["why"] == "merge-refused" and shared.held_back()["detail"] == OTHER
    git("commit", "-q", "-m", "added", cwd=shared.checkout)
    # The commit is said first, as a move made outside the update, then the merge.
    assert [line.split()[0] for line in shared.run()[0]][:2] == ["caught", "merged"] and shared.held_back() is None


def test_a_file_deleted_but_not_committed_is_not_written_again(shared: Made) -> None:
    # git's own merge would bring the file back.
    (shared.checkout / INCOMING).unlink()
    before, head = _half_written(shared), shared.head(shared.checkout)
    shared.push({INCOMING: "a = 2\n"})
    shared.run()
    assert shared.head(shared.checkout) == head and _half_written(shared) == before
    assert not (shared.checkout / INCOMING).exists() and shared.held_back()["why"] == "merge-refused"


def test_an_untracked_file_where_one_comes_in_stops_the_merge(shared: Made) -> None:
    (shared.checkout / "backend/new.py").write_text("mine\n")
    before = _half_written(shared)
    shared.push({"backend/new.py": "theirs\n"})
    shared.run()
    assert _half_written(shared) == before
    assert shared.held_back()["why"] == "merge-refused" and shared.held_back()["detail"] == "backend/new.py"


def test_a_merge_somebody_is_resolving_is_left_to_them(shared: Made) -> None:
    git("checkout", "-q", "-b", "side", cwd=shared.checkout)
    _commit_here(shared, {OTHER: "side\n"})
    git("checkout", "-q", "develop", cwd=shared.checkout)
    _commit_here(shared, {OTHER: "trunk\n"})
    subprocess.run(["git", "merge", "side"], cwd=shared.checkout, capture_output=True)
    (shared.checkout / OTHER).write_text("half resolved\n")
    before = _half_written(shared)
    shared.push({INCOMING: "a = 2\n"})
    shared.run()
    assert _half_written(shared) == before and (shared.checkout / ".git/MERGE_HEAD").exists()
    assert shared.held_back()["why"] == "merge-refused" and shared.held_back()["detail"] == OTHER


def test_a_merge_commit_that_a_hook_refuses_is_put_back(shared: Made) -> None:
    here = _commit_here(shared, {OTHER: "written here\n"})
    hook = shared.checkout / ".git/hooks/pre-merge-commit"
    hook.write_text("#!/bin/sh\necho no merges here >&2\nexit 1\n")
    hook.chmod(0o755)
    before = _half_written(shared)
    shared.push({INCOMING: "a = 2\n"})
    shared.run()
    assert shared.head(shared.checkout) == here and _half_written(shared) == before
    assert not (shared.checkout / ".git/MERGE_HEAD").exists()
    assert shared.held_back()["why"] == "merge-refused" and "no merges here" in shared.held_back()["detail"]


def test_commits_not_pushed_yet_are_neither_diverged_nor_held(shared: Made) -> None:
    _commit_here(shared, {OTHER: "written here\n"})
    lines, failures = shared.run()
    assert failures == 0 and not any(line.startswith(("skip", "held")) for line in lines)
    assert shared.held_back() is None


def test_a_diverged_checkout_that_is_not_shared_is_left_alone_and_its_files_are_recorded(made: Made) -> None:
    _identify(made.checkout)
    here = _commit_here(made, {OTHER: "only here\n"})
    made.push({INCOMING: "a = 2\n"})
    made.run()
    held = made.held_back()
    assert made.head(made.checkout) == here
    assert held["why"] == "diverged" and held["detail"] == OTHER and held["since"]


def test_local_changes_are_recorded_with_the_first_files_and_how_many_more(made: Made) -> None:
    names = [f"notes/{number}.md" for number in range(FIVE_NAMED + 2)]
    made.push({name: "as merged\n" for name in names})
    made.run()
    for name in names:
        (made.checkout / name).write_text("edited here\n")
    assert made.run() == (["skip    tools/tool: local changes"], 0)
    held = made.held_back()
    assert held["why"] == "local-changes" and held["commit"] is None
    assert held["detail"] == ", ".join(names[:FIVE_NAMED]) + " and 2 more"
    made.age_last_held(hours=3)
    since = made.held_back()["since"]
    made.run()
    assert made.held_back()["since"] == since
    git("checkout", "-q", "--", ".", cwd=made.checkout)
    made.run()
    assert made.held_back() is None


def test_a_fetch_that_fails_does_not_restart_the_time_a_checkout_has_been_behind(shared: Made) -> None:
    (shared.checkout / INCOMING).write_text("half written\n")
    shared.push({INCOMING: "a = 2\n"})
    shared.run()
    shared.age_last_held(hours=3)
    since = shared.held_back()["since"]
    git("remote", "set-url", "origin", str(shared.checkout.parent / "nowhere.git"), cwd=shared.checkout)
    shared.run()
    assert shared.held_back()["since"] == since
    git("remote", "set-url", "origin", shared.url, cwd=shared.checkout)
    shared.push({INCOMING: "a = 3\n"})
    shared.run()
    assert shared.held_back()["since"] == since


def test_a_repository_no_longer_updated_is_not_held_back_by_an_old_record(made: Made) -> None:
    (made.checkout / INCOMING).write_text("edited here\n")
    made.run()
    assert made.held_back()["why"] == "local-changes"
    made.declare(auto_update=False)
    made.run()
    assert made.held_back() is None
