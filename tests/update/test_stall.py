"""`stalled` in update.json: since when and for how many runs in a row a repository has been left behind, and why."""
import subprocess

import pytest

from agent_platform.update import record, update
from tool_checkout import Made, made  # noqa: F401  (the fixture)

PAST = "2000-01-01T00:00:00+00:00"
# Actions are asked of a GitHub address only; nothing is fetched from it.
GITHUB = "https://github.com/example/tool.git"


def _age(made: Made) -> None:
    """Move the date the trouble began into the past, to see that a later run keeps it."""
    kept = record.load(made.platform)
    kept["repos"]["tool"]["stalled"]["since"] = PAST
    record.save(made.platform, kept)


def test_a_build_that_fails_twice_keeps_one_date_and_the_run_that_builds_takes_the_field_away(
        made: Made) -> None:  # noqa: F811
    made.push({"backend/app.py": "a = 2\n"})
    made.broken.write_text("")
    made.run()
    first = made.record()["stalled"]
    assert (first["why"], first["runs"]) == ("build-failed", 1)
    _age(made)
    made.run()
    assert made.record()["stalled"] == {"why": "build-failed", "since": PAST, "runs": 2}
    made.broken.unlink()
    _, failures = made.run()
    assert failures == 0 and "stalled" not in made.record()


def test_checks_that_turn_from_running_to_red_and_a_newer_head_do_not_start_the_date_over(
        made: Made) -> None:  # noqa: F811
    made.declare(require_ci=True, url=GITHUB)
    made.push({"backend/app.py": "a = 2\n"})
    made.ci(("test", "in_progress", None))
    made.run()
    assert made.record()["stalled"]["why"] == "ci-pending"
    _age(made)
    made.push({"backend/app.py": "a = 3\n"})
    made.ci(("test", "completed", "failure"))
    made.run()
    assert made.record()["stalled"] == {"why": "ci-red", "since": PAST, "runs": 2}
    made.ci(("test", "completed", "success"))
    made.run()
    assert "stalled" not in made.record()


def test_a_fetch_that_fails_is_counted_from_its_first_run(
        made: Made, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    real_run = subprocess.run

    def refused(command, **options):  # type: ignore[no-untyped-def]
        if command[:2] != ["git", "fetch"]:
            return real_run(command, **options)
        return subprocess.CompletedProcess(command, 128, "", "git@host: Permission denied (publickey).\n")

    monkeypatch.setattr(update.subprocess, "run", refused)
    made.run()
    _age(made)
    made.run()
    assert made.record()["stalled"] == {"why": "fetch-failed", "since": PAST, "runs": 2}
    monkeypatch.setattr(update.subprocess, "run", real_run)
    made.run()
    assert "stalled" not in made.record()


def test_a_restart_that_waits_while_the_tool_is_busy_is_recorded_until_it_runs(made: Made) -> None:  # noqa: F811
    made.push({"backend/app.py": "a = 2\n"})
    made.busy.write_text("")
    made.run()
    assert made.record()["stalled"]["why"] == "restart-waiting"
    made.busy.unlink()
    made.run()
    assert "stalled" not in made.record()


def test_a_repository_stood_still_on_purpose_is_not_stalled(made: Made) -> None:  # noqa: F811
    made.declare(freeze="kept for a fix")
    made.run()
    assert "stalled" not in made.record()
