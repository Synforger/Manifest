"""While a tool's `verify` commands run, the update's lock is free and the tool's own lock is held: other repositories are
taken in meanwhile, and the checked head is taken only when nothing it rests on changed."""
import json
import multiprocessing
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Iterator

import pytest

from agent_platform.core.manifest import RepoEntry
from agent_platform.update import lock as update_lock, record, resident_checks, timing_log, update
from agent_platform.update._internal import gate, rerun_mark
from conftest import git, remote
from tool_checkout import Made, made  # noqa: F401  (the fixture)

# The bound of every wait in this file: a loaded machine is slow, and a promise broken must end the test.
WAIT_S = 60.0
# Says it is checking, then waits for the test to let it answer; it gives up by itself when nobody does.
WAITING_CHECK = ('touch "{started}"; i=0; while [ ! -e "{go}" ]; do i=$((i+1)); [ $i -gt 1200 ] && exit 9; '
                 'sleep 0.05; done')


@dataclass(frozen=True)
class Check:
    """The files a waiting `verify` command of the tool is watched and let go by."""

    started: Path
    go: Path


@dataclass(frozen=True)
class Other:
    """A second auto-updated tool, which declares no `verify`."""

    checkout: Path
    upstream: Path

    def push(self, text: str) -> None:
        """Commit a new head upstream."""
        (self.upstream / "app.py").write_text(text)
        git("add", ".", cwd=self.upstream)
        git("-c", "user.name=t", "-c", "user.email=noreply@github.com", "commit", "-q", "-m", "change",
            cwd=self.upstream)
        git("push", "-q", "origin", "develop", cwd=self.upstream)


@pytest.fixture()
def check(made: Made, tmp_path: Path) -> Check:
    """Make the tool's `verify` a command that waits for the test, and push a new head for it to check."""
    waiting = Check(started=tmp_path / "check-started", go=tmp_path / "check-go")
    made.declare(verify=(("sh", "-c", WAITING_CHECK.format(started=waiting.started, go=waiting.go)),))
    made.push({"backend/app.py": "a = 2\n"})
    return waiting


@pytest.fixture()
def other(made: Made, tmp_path: Path) -> Other:
    """Add a second tool to the made-up platform."""
    url = remote(tmp_path, "other", "develop", {"app.py": "b = 1\n"})
    added = Other(checkout=made.platform.root / "tools/other", upstream=tmp_path / "other-upstream")
    git("clone", "-q", "-b", "develop", url, str(added.checkout))
    git("clone", "-q", "-b", "develop", url, str(added.upstream))
    repo = RepoEntry(name="other", url=url, path="tools/other", branch="develop", auto_update=True)
    made.manifest = replace(made.manifest, repos=(*made.manifest.repos, repo))
    return added


def wait_for(holds: Callable[[], bool], what: str) -> None:
    """Return once `holds` says so; fail the test after WAIT_S."""
    ends_at = time.monotonic() + WAIT_S
    while not holds():
        if time.monotonic() > ends_at:
            pytest.fail(f"not within {WAIT_S:g} s: {what}")
        time.sleep(0.05)


def ask_for_rerun(made: Made) -> None:
    """Set the rerun mark, as whoever lands a merge does."""
    mark = made.platform.root / rerun_mark.MARK_FILE
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.touch()


@contextmanager
def checking(made: Made, waiting: Check) -> Iterator[Future]:
    """One `platform update` on a thread of its own, entered once its check runs; the check is let go at the end."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        run = pool.submit(made.run)
        try:
            wait_for(waiting.started.exists, "the check starts")
            yield run
        finally:
            waiting.go.touch()


def recorded(made: Made, name: str) -> dict:
    """What the record holds of one repository."""
    return record.load(made.platform)["repos"].get(name, {})


def timing_lines(made: Made) -> list[dict]:
    path = made.platform.root / timing_log.TIMING_FILE
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_each_mark_set_during_a_check_takes_the_others_in_before_the_check_ends(
        made: Made, check: Check, other: Other) -> None:
    before = made.head(made.checkout)
    with checking(made, check) as run:
        for text in ("b = 2\n", "b = 3\n"):
            other.push(text)
            ask_for_rerun(made)
            wait_for(lambda: made.head(other.checkout) == made.head(other.upstream), f"the other tool takes {text!r}")
            assert made.head(made.checkout) == before and not run.done()
    lines, failures = run.result()
    assert failures == 0
    assert made.head(made.checkout) == made.head(made.upstream)
    assert recorded(made, "other")["applied"] == made.head(other.upstream)
    assert recorded(made, "tool")["applied"] == made.head(made.upstream)
    reruns = [line for line in lines if line.startswith("rerun")]
    assert len(reruns) == 2 and all(line.endswith("while a new head of tool was checked") for line in reruns)
    assert sum(line.startswith("skip    tools/tool:") for line in lines) == 2
    assert [line.get("during_verify") for line in timing_lines(made)] == ["tool", "tool", None]


def test_a_run_started_during_a_check_skips_that_tool_only_and_its_record_of_the_others_stays(
        made: Made, check: Check, other: Other) -> None:
    before = made.head(made.checkout)
    with checking(made, check) as run:
        other.push("b = 2\n")
        lines, failures = update.update(made.manifest, made.platform, launchctl=str(made.launchctl), gh=str(made.gh))
        assert failures == 0 and made.head(made.checkout) == before
        assert any(line.startswith("skip    tools/tool:") for line in lines)
        assert made.head(other.checkout) == made.head(other.upstream)
    run.result()
    assert made.head(made.checkout) == made.head(made.upstream)
    assert recorded(made, "other")["applied"] == made.head(other.upstream)


def test_a_locked_tool_is_skipped_without_a_failure_and_its_record_is_left_as_it_is(made: Made, other: Other) -> None:
    made.run()
    kept = recorded(made, "tool")
    made.push({"backend/app.py": "a = 2\n"})
    other.push("b = 2\n")
    before = made.head(made.checkout)
    with update_lock.hold(made.platform), update_lock.hold_tool(made.platform, "tool"):
        pass
    with update_lock.hold_tool(made.platform, "tool"):
        lines, failures = made.run()
    assert failures == 0 and made.head(made.checkout) == before and recorded(made, "tool") == kept
    assert any(line.startswith("skip    tools/tool:") for line in lines)
    assert made.head(other.checkout) == made.head(other.upstream)


def change_the_record(made: Made) -> None:
    kept = record.load(made.platform)
    kept["repos"]["tool"] = {"owed": ["prepare"], "applied": made.head(made.checkout)}
    record.save(made.platform, kept)


def commit_in_the_checkout(made: Made) -> None:
    git("-c", "user.name=t", "-c", "user.email=noreply@github.com", "commit", "-q", "--allow-empty", "-m", "by hand",
        cwd=made.checkout)


def edit_in_the_checkout(made: Made) -> None:
    (made.checkout / "docs/use.md").write_text("edited by hand\n")


@pytest.mark.parametrize("change", [change_the_record, commit_in_the_checkout, edit_in_the_checkout])
def test_a_head_is_not_taken_when_the_record_or_the_checkout_changed_during_its_check(
        made: Made, check: Check, change: Callable[[Made], None]) -> None:
    with checking(made, check) as run:
        change(made)
        head_left, record_left = made.head(made.checkout), recorded(made, "tool")
    lines, failures = run.result()
    assert failures == 0
    assert made.head(made.checkout) == head_left != made.head(made.upstream)
    assert recorded(made, "tool") == record_left
    assert any(line.startswith("left    tools/tool:") for line in lines)


def test_a_run_that_cannot_have_the_lock_back_ends_without_taking_the_head_or_writing_the_record(
        made: Made, check: Check, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_platform.update._internal import verify_apart
    monkeypatch.setattr(verify_apart, "RETAKE_WAIT_S", 0.3)
    before = made.head(made.checkout)
    with checking(made, check) as run:
        with update_lock.hold(made.platform):
            record_left = record.load(made.platform)
            check.go.touch()
            lines, failures = run.result(timeout=WAIT_S)
    assert failures == 0 and made.head(made.checkout) == before
    assert record.load(made.platform) == record_left
    assert any(line.startswith("skip    tools/tool:") and "lock" in line for line in lines)
    made.run()
    assert made.head(made.checkout) == made.head(made.upstream)


def test_a_pass_that_fails_during_a_check_is_counted_and_the_check_goes_on(
        made: Made, check: Check, other: Other) -> None:
    tool, second = made.manifest.repos
    made.manifest = replace(made.manifest, repos=(tool, replace(second, prepare=("false",))))
    with checking(made, check) as run:
        other.push("b = 2\n")
        ask_for_rerun(made)
        wait_for(lambda: made.head(other.checkout) == made.head(other.upstream), "the other tool is pulled")
    lines, failures = run.result()
    assert failures == 1 and any(line.startswith("failed  tools/other") for line in lines)
    assert made.head(made.checkout) == made.head(made.upstream)


def test_a_pass_that_breaks_during_a_check_is_a_failure_and_the_check_goes_on(
        made: Made, check: Check, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def break_the_first(*args: object, **kwargs: object) -> int:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("broken on purpose")
        return 0

    monkeypatch.setattr(resident_checks, "run_due", break_the_first)
    with checking(made, check) as run:
        ask_for_rerun(made)
        wait_for(lambda: bool(calls), "the pass reaches its end")
    lines, failures = run.result()
    assert failures == 1 and any("broken on purpose" in line for line in lines)
    assert made.head(made.checkout) == made.head(made.upstream)


def test_a_check_that_breaks_leaves_what_a_pass_wrote_meanwhile_in_the_record(
        made: Made, check: Check, other: Other, monkeypatch: pytest.MonkeyPatch) -> None:
    real_run = gate.run

    def run_then_break(*args: object, **kwargs: object) -> str | None:
        real_run(*args, **kwargs)
        raise OSError("broken on purpose")

    monkeypatch.setattr(gate, "run", run_then_break)
    before = made.head(made.checkout)
    with checking(made, check) as run:
        other.push("b = 2\n")
        ask_for_rerun(made)
        wait_for(lambda: made.head(other.checkout) == made.head(other.upstream), "the other tool is pulled")
    with pytest.raises(OSError, match="broken on purpose"):
        run.result()
    assert made.head(made.checkout) == before
    assert recorded(made, "other")["applied"] == made.head(other.upstream)


def test_a_newer_head_of_the_checked_tool_is_taken_in_the_same_run(made: Made, check: Check) -> None:
    with checking(made, check) as run:
        made.push({"backend/app.py": "a = 3\n"})
        ask_for_rerun(made)
        wait_for(lambda: len(timing_lines_so_far(made)) == 1, "the pass during the check ends")
    lines, failures = run.result()
    assert failures == 0 and made.head(made.checkout) == made.head(made.upstream)
    assert sum(line.startswith("pulled  tools/tool") for line in lines) == 2


def timing_lines_so_far(made: Made) -> list[dict]:
    """The timing lines written until now; none before the first."""
    return timing_lines(made) if (made.platform.root / timing_log.TIMING_FILE).exists() else []


def test_a_run_killed_during_a_check_leaves_both_locks_free(made: Made, check: Check, other: Other) -> None:
    running = multiprocessing.get_context("fork").Process(target=made.run)
    running.start()
    try:
        wait_for(check.started.exists, "the check starts")
        other.push("b = 2\n")
        lines, failures = made.run()
        assert failures == 0 and made.head(other.checkout) == made.head(other.upstream)
        assert any(line.startswith("skip    tools/tool:") for line in lines)
        running.kill()
        running.join(WAIT_S)
        assert not running.is_alive()
        with update_lock.hold(made.platform), update_lock.hold_tool(made.platform, "tool"):
            pass
    finally:
        # The check the killed run started is on its own; this lets it end.
        check.go.touch()
        if running.is_alive():
            running.kill()
    made.run()
    assert made.head(made.checkout) == made.head(made.upstream)
