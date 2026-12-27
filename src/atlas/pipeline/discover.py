"""Stages 2-3: list integration units and fingerprint them so unchanged units are skipped."""

import fnmatch
import hashlib
from dataclasses import dataclass
from pathlib import Path

from atlas.config import SourceConfig


@dataclass(frozen=True)
class DiscoveredUnit:
    path: str
    directory: Path
    content_hash: str


def _is_excluded(relative: str, exclude_globs: list[str]) -> bool:
    for glob in exclude_globs:
        if fnmatch.fnmatch(relative, glob):
            return True
        if glob.endswith("/**") and relative.startswith(glob.removesuffix("**")):
            return True
        if glob.startswith("**/") and fnmatch.fnmatch(Path(relative).name, glob.removeprefix("**/")):
            return True
    return False


def unit_hash(directory: Path, exclude_globs: list[str], pipeline_fingerprint: str) -> str:
    """Fingerprint of the pipeline (parser version + normalisation config) plus every relevant file.

    A parser or taxonomy/product-alias change therefore re-processes affected units.
    """
    digest = hashlib.sha256(pipeline_fingerprint.encode())
    files = sorted(file for file in directory.rglob("*") if file.is_file())
    for file in files:
        relative = file.relative_to(directory).as_posix()
        if _is_excluded(relative, exclude_globs):
            continue
        digest.update(relative.encode())
        digest.update(b"\0")
        digest.update(file.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def discover_units(source: SourceConfig, repo_root: Path, pipeline_fingerprint: str) -> list[DiscoveredUnit]:
    units_root = repo_root / source.units_root
    if not units_root.is_dir():
        return []
    includes = source.include or ["*"]
    units = []
    for directory in sorted(child for child in units_root.iterdir() if child.is_dir()):
        if directory.name.startswith("."):  # .git, .github
            continue
        if not any(fnmatch.fnmatch(directory.name, pattern) for pattern in includes):
            continue
        units.append(
            DiscoveredUnit(
                path=directory.relative_to(repo_root).as_posix(),
                directory=directory,
                content_hash=unit_hash(directory, source.exclude_globs, pipeline_fingerprint),
            )
        )
    return units
