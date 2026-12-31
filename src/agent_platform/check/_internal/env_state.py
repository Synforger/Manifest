"""Ask uv what a tool's environment lacks of what its declaration installs, without changing the environment.

Called by check.py. `--check` only reports, `--frozen` leaves uv.lock as it is, `--inexact` does not count a package
the declaration does not name, and `--offline` keeps a check that runs at every startup off the network.
"""
import os
import re
import subprocess
from pathlib import Path

# uv answered in 0.05 s for an environment of 96 packages on a machine at load 100; past this it is not going to.
CHECK_TIMEOUT_S = 10
# How much of uv's output is shown when it did not answer the question.
OUTPUT_TAIL = 300
# A line of uv's plan for a package it would install: " + name==version".
INSTALL_LINE = re.compile(r"^ \+ ([^\s=]+)", re.MULTILINE)


class EnvStateError(RuntimeError):
    """uv could not say whether the environment holds what is declared."""


def lacking(uv: str, project: Path, environment: Path, flags: list[str]) -> list[str]:
    """The packages a sync of `project` with `flags` would install into `environment` (empty when it lacks none)."""
    command = [uv, "sync", "--check", "--frozen", "--inexact", "--offline", "--project", str(project), *flags]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=CHECK_TIMEOUT_S,
                              env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(environment)})
    except OSError as error:
        raise EnvStateError(str(error)) from error
    except subprocess.TimeoutExpired as error:
        raise EnvStateError(f"uv still running after {CHECK_TIMEOUT_S} s, stopped") from error
    if done.returncode == 0:
        return []
    packages = INSTALL_LINE.findall(done.stderr)
    # uv exits 1 for an environment out of step, and 1 or 2 (by its version) for a question it cannot answer.
    if done.returncode != 1 or not packages:
        raise EnvStateError(f"uv exited {done.returncode}: {done.stderr.strip()[-OUTPUT_TAIL:]}")
    return packages
