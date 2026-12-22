"""Stage 1: fetch a source into data/raw/<name> and report its commit.

Git sources use a shallow, blobless, non-cone sparse checkout so only the configured unit folders
are downloaded and package archives / images are never fetched.
"""

import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path

from atlas.config import SourceConfig

logger = logging.getLogger(__name__)


class AcquireError(Exception):
    pass


@dataclass(frozen=True)
class AcquiredSource:
    root: Path
    commit_sha: str | None


# Sentinel paths are deep; without longpaths, Windows checkouts fail past 260 characters.
_GIT_OPTIONS = ["-c", "core.longpaths=true"]


def _git(*args: str, cwd: Path | None = None) -> str:
    result = subprocess.run(["git", *_GIT_OPTIONS, *args], cwd=cwd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise AcquireError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def sparse_patterns(source: SourceConfig) -> list[str]:
    root = source.units_root.strip("/")
    prefix = f"/{root}/" if root and root != "." else "/"
    includes = source.include or ["*"]
    patterns = [f"{prefix}{name}/" for name in includes]
    for glob in source.exclude_globs:
        if glob.endswith("/**"):
            patterns.append(f"!{prefix}*/{glob.removesuffix('/**')}/")
        elif glob.startswith("**/"):
            patterns.append(f"!{glob.removeprefix('**/')}")
        else:
            patterns.append(f"!{glob}")
    return patterns


def acquire(source: SourceConfig, raw_dir: Path) -> AcquiredSource:
    if source.type == "local":
        root = Path(source.repo).resolve()
        if not root.is_dir():
            raise AcquireError(f"Local source directory not found: {root}")
        return AcquiredSource(root=root, commit_sha=None)

    target = raw_dir / source.name
    patterns = sparse_patterns(source)
    if not (target / ".git").exists():
        logger.info("Cloning %s into %s", source.repo, target)
        target.parent.mkdir(parents=True, exist_ok=True)
        _git(
            "clone",
            "--depth",
            "1",
            "--filter=blob:none",
            "--no-checkout",
            "--branch",
            source.branch,
            source.repo,
            str(target),
        )
        _git("sparse-checkout", "set", "--no-cone", *patterns, cwd=target)
        _git("checkout", source.branch, cwd=target)
    else:
        logger.info("Updating %s", target)
        _git("sparse-checkout", "set", "--no-cone", *patterns, cwd=target)
        _git("fetch", "--depth", "1", "origin", source.branch, cwd=target)
        _git("reset", "--hard", "FETCH_HEAD", cwd=target)

    return AcquiredSource(root=target, commit_sha=_git("rev-parse", "HEAD", cwd=target))
