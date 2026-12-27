"""Git calls made while a user waits: time-limited, never prompting for credentials."""

import os
import shutil
import stat
import subprocess
from pathlib import Path

from atlas.onboarding import LookupFailed
from atlas.pipeline.acquire import GIT_ENV, GIT_OPTIONS

TIMEOUT_SECONDS = 120
_OPTIONS = [*GIT_OPTIONS, "-c", "credential.helper="]


def run_git(*args: str, cwd: Path | None = None, timeout: int = TIMEOUT_SECONDS) -> str:
    try:
        result = subprocess.run(
            ["git", *_OPTIONS, *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            env={**os.environ, **GIT_ENV},
        )
    except subprocess.TimeoutExpired as error:
        raise LookupFailed(f"git took longer than {timeout} seconds") from error
    if result.returncode != 0:
        lines = result.stderr.strip().splitlines()
        raise LookupFailed(lines[-1] if lines else f"git {args[0]} failed")
    return result.stdout


def list_tree(repo: Path, folder: str = ".", folders_only: bool = False) -> list[str]:
    """Paths in HEAD below `folder`: its direct sub-folders, or every file when `folders_only` is off."""
    root = folder.strip("/")
    tree = f"HEAD:{root}" if root and root != "." else "HEAD"
    mode = "-d" if folders_only else "-r"
    return [
        name for name in run_git("ls-tree", "-z", mode, "--name-only", tree, cwd=repo).split("\0") if name
    ]


def remove_tree(path: Path) -> None:
    """Git marks its object files read-only, which stops rmtree on Windows."""

    def make_writable(function, name, _error) -> None:
        os.chmod(name, stat.S_IWRITE)
        function(name)

    if path.exists():
        shutil.rmtree(path, onexc=make_writable)
