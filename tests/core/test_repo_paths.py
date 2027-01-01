"""`{repo:<name>}` in the manifest files is the path of that repository, and `moved_from` takes only old paths."""
from pathlib import Path

import pytest

from agent_platform.core.manifest import load

LAYOUT = """
folders = []
roles = []
envs = "envs"

[[link]]
at = ".local/bin/tool"
to = "{repo:tool}/bin/tool"
"""
SERVICES = """
[[service]]
label = "com.example.tool"
tool = "tool"
working_directory = "{root}/{repo:tool}"
program = ["/bin/sh", "{root}/{repo:tool}/run.sh"]
logs = "{root}/state/tool"
keep_alive = true
hold_restart = ["{repo:other}/busy"]
"""
REPOS = """
[[repo]]
name = "tool"
url = "x"
path = "tools/Tool"
branch = "develop"
moved_from = ["tools/tool"]

[[repo]]
name = "other"
url = "y"
path = "tools/other"
branch = "develop"
"""


def _write(folder: Path, repos: str = REPOS, services: str = SERVICES) -> Path:
    (folder / "layout.toml").write_text(LAYOUT)
    (folder / "services.toml").write_text(services)
    (folder / "repos.toml").write_text(repos)
    return folder


def test_a_repository_named_in_a_value_is_its_path(tmp_path: Path) -> None:
    manifest = load(_write(tmp_path))
    service = manifest.services[0]
    assert manifest.links[0].to == "tools/Tool/bin/tool"
    assert service.working_directory == "{root}/tools/Tool"
    assert service.program == ("/bin/sh", "{root}/tools/Tool/run.sh")
    assert service.hold_restart == ("tools/other/busy",)
    assert manifest.repos[0].moved_from == ("tools/tool",)


def test_the_values_follow_a_repository_put_somewhere_else_and_back(tmp_path: Path) -> None:
    from agent_platform.core.manifest import with_paths

    elsewhere = with_paths(load(_write(tmp_path)), {"tool": "tools/tool"})
    assert elsewhere.links[0].to == "tools/tool/bin/tool"
    assert elsewhere.services[0].working_directory == "{root}/tools/tool"
    assert with_paths(elsewhere, {}).links[0].to == "tools/Tool/bin/tool"


def test_a_value_that_writes_a_path_as_it_is_reads_as_before(tmp_path: Path) -> None:
    manifest = load(_write(tmp_path, services=SERVICES.replace("{repo:tool}", "tools/tool")))
    assert manifest.services[0].working_directory == "{root}/tools/tool"


def test_a_name_no_repository_has_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no repository is named 'gone'"):
        load(_write(tmp_path, services=SERVICES.replace("{repo:other}", "{repo:gone}")))


@pytest.mark.parametrize("old", ["tools/Tool", "/abs/tool", "../tool", ""])
def test_an_old_path_that_is_no_other_path_under_the_root_is_refused(tmp_path: Path, old: str) -> None:
    with pytest.raises(ValueError, match="moved_from"):
        load(_write(tmp_path, repos=REPOS.replace('["tools/tool"]', f'["{old}"]')))
