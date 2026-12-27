"""Tell which Claude Code processes may write into the linked account's records.

Called by sharing. A Claude Code keeps the config folder it was started with in its environment, which the process
table shows for the user's own processes. One is left out only when that proves it runs on the holder's account: a
process whose environment cannot be read, or names any other folder, counts as one that may write.
"""
import re
import subprocess
from pathlib import Path

CONFIG_DIR_ENV = "CLAUDE_CONFIG_DIR"
# Where Claude Code keeps its records when its environment names no folder.
DEFAULT_CONFIG_DIR = ".claude"


def not_on(holder_config: Path, home: Path, pids: list[int]) -> list[int]:
    """The processes among `pids` that still run and are not proven to run on the holder's account."""
    shown = ((pid, _command_with_environment(pid)) for pid in pids)
    return [pid for pid, text in shown if text and not is_on(holder_config, home, text)]


def is_on(holder_config: Path, home: Path, text: str) -> bool:
    """Whether a process, given as its arguments and environment on one line, runs on the holder's account."""
    named = [text[match.end():] for match in re.finditer(rf"(?:^|\s){CONFIG_DIR_ENV}=", text)]
    if named:
        return all(_begins_with_path(value, holder_config) for value in named)
    homes = [text[match.end():] for match in re.finditer(r"(?:^|\s)HOME=", text)]
    return (holder_config == home / DEFAULT_CONFIG_DIR and bool(homes)
            and all(_begins_with_path(value, home) for value in homes))


def _command_with_environment(pid: int) -> str:
    """The arguments and the environment of one process on one line; empty once it has ended."""
    done = subprocess.run(["ps", "-Eww", "-o", "command=", "-p", str(pid)],
                          capture_output=True, text=True, errors="replace")
    return done.stdout.strip()


def _begins_with_path(text: str, path: Path) -> bool:
    """Whether the text begins with exactly this path (`.claude-work` does not begin with `.claude`)."""
    return re.match(rf"{re.escape(str(path))}/?(?:\s|$)", text) is not None
