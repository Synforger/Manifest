"""What check says of an environment that lost, or never got, what a repository's declared extras install."""
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from agent_platform.build import build
from agent_platform.check import check
from agent_platform.core.manifest import Manifest, RepoEntry
from agent_platform.core.platform import Platform

PYPROJECT = """
[project]
name = "tool"
version = "0"
requires-python = ">=3.11"
dependencies = ["base"]
[project.optional-dependencies]
more = ["part"]
[tool.uv]
package = false
[tool.uv.sources]
base = { path = "base-1.0-py3-none-any.whl" }
part = { path = "part-1.0-py3-none-any.whl" }
"""


def _wheel(folder: Path, name: str) -> Path:
    """A wheel of one empty module, so that no test reaches the network."""
    path, info = folder / f"{name}-1.0-py3-none-any.whl", f"{name}-1.0.dist-info"
    with zipfile.ZipFile(path, "w") as wheel:
        wheel.writestr(f"{name}.py", "")
        wheel.writestr(f"{info}/METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n")
        wheel.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        wheel.writestr(f"{info}/RECORD", "")
    return path


@pytest.fixture()
def built(tmp_path: Path) -> tuple[Manifest, Platform]:
    """A tool declared with an extra, its environment built the way `platform build` builds it."""
    platform = Platform(root=tmp_path / "root", home=tmp_path / "home")
    project = platform.root / "tools/tool"
    project.mkdir(parents=True)
    for name in ("base", "part"):
        _wheel(project, name)
    (project / "pyproject.toml").write_text(PYPROJECT)
    subprocess.run(["uv", "lock", "-q", "--offline", "--project", str(project)], check=True, capture_output=True)
    repo = RepoEntry(name="tool", url="x", path="tools/tool", branch="develop", env=True, extras=("more",))
    manifest = Manifest(folders=(), roles=(), envs="envs", repos=(repo,))
    build.sync_env(manifest, platform, repo, shutil.which("uv") or "uv")
    return manifest, platform


def _sync_by_hand(manifest: Manifest, platform: Platform) -> None:
    """A `uv sync` that names no extra, pointed at the tool's environment."""
    subprocess.run(["uv", "sync", "-q", "--offline", "--project", str(platform.root / "tools/tool")], check=True,
                   capture_output=True,
                   env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(platform.env_dir(manifest, "tool"))})


def _written(folder: Path) -> dict[str, tuple[int, int]]:
    """When each file and folder under `folder` was last written, and its size."""
    return {str(path): (path.lstat().st_mtime_ns, path.lstat().st_size) for path in folder.rglob("*")}


def test_an_environment_with_every_declared_part_says_nothing(built: tuple[Manifest, Platform]) -> None:
    manifest, platform = built
    assert check._env_extras(manifest, platform) == []


def test_a_package_the_declaration_does_not_name_is_not_a_problem(built: tuple[Manifest, Platform]) -> None:
    manifest, platform = built
    stray = _wheel(platform.root, "stray")
    subprocess.run(["uv", "pip", "install", "-q", "--offline", "--python",
                    str(platform.env_dir(manifest, "tool") / "bin/python"), str(stray)], check=True, capture_output=True)
    assert check._env_extras(manifest, platform) == []


def test_an_extra_taken_out_is_named_with_the_command_that_puts_it_back(built: tuple[Manifest, Platform]) -> None:
    manifest, platform = built
    environment, project = platform.env_dir(manifest, "tool"), platform.root / "tools/tool"
    _sync_by_hand(manifest, platform)

    [line] = [line for line in check.check_build(manifest, platform) if line.startswith("env lacks")]

    restore = f"UV_PROJECT_ENVIRONMENT={environment} uv sync --frozen --inexact --project {project} --extra more"
    assert line == ("env lacks declared packages: envs/tool/ (repo tool, extras more): part; "
                    f"put them back with `{restore}`")
    subprocess.run(["sh", "-c", f"{restore} --offline -q"], check=True, capture_output=True)
    assert check._env_extras(manifest, platform) == []


def test_asking_writes_nothing_in_the_environment_or_the_checkout(built: tuple[Manifest, Platform]) -> None:
    manifest, platform = built
    _sync_by_hand(manifest, platform)
    before = _written(platform.root)
    assert check._env_extras(manifest, platform)
    assert _written(platform.root) == before


def test_a_question_uv_cannot_answer_is_a_problem_and_not_silence(built: tuple[Manifest, Platform]) -> None:
    manifest, platform = built
    (platform.root / "tools/tool/uv.lock").unlink()
    [line] = check._env_extras(manifest, platform)
    assert line.startswith("env cannot be checked: envs/tool/ (repo tool, extras more): uv exited ")
    assert "Unable to find lockfile" in line


def test_an_environment_that_is_not_there_is_left_to_the_check_of_environments(built: tuple[Manifest, Platform]) -> None:
    manifest, platform = built
    shutil.rmtree(platform.env_dir(manifest, "tool"))
    assert check._env_extras(manifest, platform) == []
    assert check._envs(manifest, platform) == ["env does not run: envs/tool/"]
