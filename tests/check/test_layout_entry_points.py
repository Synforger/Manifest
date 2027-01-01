"""The entry points layout.toml links into the home: the admission command leads to the template's runner, and the
manifest files write no path of a repository out."""
import tomllib
from pathlib import Path

from agent_platform.core.manifest import load

ROOT = Path(__file__).resolve().parents[2]
RUNNER = "_core/.tooling/runners/heavy_run.py"


def _links() -> dict[str, str]:
    """The `to` of each link of layout.toml as the platform reads it, by its `at`."""
    return {link.at: link.to for link in load(ROOT).links}


def _repo_path(name: str) -> str:
    """Where repos.toml puts the named repository."""
    entries = tomllib.loads((ROOT / "repos.toml").read_text(encoding="utf-8"))["repo"]
    return next(entry["path"] for entry in entries if entry["name"] == name)


def test_heavy_run_is_linked_to_the_template_runner() -> None:
    assert _links()[".local/bin/heavy-run"] == f"{_repo_path('personal-template')}/{RUNNER}"


def test_every_link_in_the_home_has_a_distinct_name() -> None:
    entries = tomllib.loads((ROOT / "layout.toml").read_text(encoding="utf-8"))["link"]
    names = [entry["at"] for entry in entries]
    assert len(names) == len(set(names))


def test_the_manifest_files_name_a_repository_instead_of_writing_its_path() -> None:
    paths = [entry["path"] for entry in tomllib.loads((ROOT / "repos.toml").read_text(encoding="utf-8"))["repo"]
             if entry["path"].startswith("tools/")]
    for name in ("layout.toml", "services.toml"):
        values = repr(tomllib.loads((ROOT / name).read_text(encoding="utf-8")))
        assert [path for path in paths if path in values] == [], name
