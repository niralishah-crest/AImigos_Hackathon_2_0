"""Stage 1: fetch a source into data/raw/<name> and report its commit.

Git sources use a shallow, blobless, non-cone sparse checkout so only the configured unit folders
are downloaded and package archives / images are never fetched. `git_multi` sources shallow-clone one
repository per unit. `splunkbase` sources save each matching app record from the public Splunkbase API
as <uid>/app.json (app packages need a Splunk login, so only catalogue data is available).
"""

import http.client
import json
import logging
import shutil
import subprocess
import time
import urllib.parse
import urllib.request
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


# Network failures worth retrying (a dropped connection, DNS loss, a truncated transfer).
_TRANSIENT_GIT_ERRORS = (
    "could not resolve host",
    "connection was reset",
    "recv failure",
    "timed out",
    "early eof",
    "rpc failed",
    "unexpected disconnect",
    "the remote end hung up",
)
NETWORK_ATTEMPTS = 3


def _git(*args: str, cwd: Path | None = None) -> str:
    for attempt in range(1, NETWORK_ATTEMPTS + 1):
        result = subprocess.run(
            ["git", *_GIT_OPTIONS, *args], cwd=cwd, capture_output=True, text=True, check=False
        )
        if result.returncode == 0:
            return result.stdout.strip()
        error = result.stderr.strip()
        if attempt < NETWORK_ATTEMPTS and any(marker in error.lower() for marker in _TRANSIENT_GIT_ERRORS):
            logger.warning(
                "git %s failed (attempt %d), retrying: %s", args[0], attempt, error.splitlines()[-1]
            )
            if args[0] == "clone":
                shutil.rmtree(Path(args[-1]), ignore_errors=True)
            time.sleep(5 * attempt)
            continue
        raise AcquireError(f"git {' '.join(args)} failed: {error}")
    raise AssertionError("unreachable")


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
    if source.type == "git_multi":
        return _acquire_multi(source, raw_dir / source.name)
    if source.type == "splunkbase":
        return _acquire_splunkbase(source, raw_dir / source.name)

    target = raw_dir / source.name
    if source.sparse_cone:
        return _acquire_cone(source, target)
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
        _update(target, source.branch, ["--no-cone", *patterns])

    return AcquiredSource(root=target, commit_sha=_git("rev-parse", "HEAD", cwd=target))


def _update(target: Path, branch: str, sparse_args: list[str]) -> None:
    """Fetch the branch tip; rewrite the sparse patterns and the working tree only when they changed.

    Re-writing the index of a large checkout (Sentinel has ~40k entries) is slow and is where interrupted
    runs leave stale locks, so an unchanged checkout is left alone.
    """
    logger.info("Updating %s", target)
    wanted = [arg for arg in sparse_args if not arg.startswith("--")]
    current = _git("sparse-checkout", "list", cwd=target).splitlines()
    if sorted(current) != sorted(wanted):  # cone mode lists folders sorted
        _git("sparse-checkout", "set", *sparse_args, cwd=target)
    _git("fetch", "--depth", "1", "origin", branch, cwd=target)
    if _git("rev-parse", "HEAD", cwd=target) != _git("rev-parse", "FETCH_HEAD", cwd=target):
        _git("reset", "--hard", "FETCH_HEAD", cwd=target)


def _acquire_multi(source: SourceConfig, target: Path) -> AcquiredSource:
    """Shallow-clone or update each repository; a repository that fails is logged and skipped."""
    owner = source.repo.rstrip("/")
    target.mkdir(parents=True, exist_ok=True)
    for name in source.repos:
        checkout = target / name
        try:
            if (checkout / ".git").exists():
                _git("fetch", "--depth", "1", "origin", "HEAD", cwd=checkout)
                _git("reset", "--hard", "FETCH_HEAD", cwd=checkout)
            else:
                logger.info("Cloning %s/%s", owner, name)
                _git("clone", "--depth", "1", f"{owner}/{name}.git", str(checkout))
        except AcquireError as error:
            logger.warning("Skipping repository %s: %s", name, error)
    return AcquiredSource(root=target, commit_sha=None)


# Change on every visit to Splunkbase; left out so an unchanged app keeps its content hash.
_SPLUNKBASE_VOLATILE = {"download_count", "install_count", "updated_time"}


def _splunkbase_get(url: str) -> dict:
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": "integration-atlas"}
    )
    for attempt in range(1, NETWORK_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310 (fixed https URL)
                return json.loads(response.read())
        except (OSError, http.client.HTTPException, ValueError) as error:
            if attempt == NETWORK_ATTEMPTS:
                raise OSError(str(error)) from error
            logger.warning("Splunkbase request failed (attempt %d), retrying: %s", attempt, error)
            time.sleep(5 * attempt)
    raise AssertionError("unreachable")


def _normalised(text: str) -> str:
    return " ".join("".join(ch if ch.isalnum() else " " for ch in text.lower()).split())


def splunkbase_matches(app: dict, query: str, app_types: list[str]) -> bool:
    """Keep live apps of the wanted types whose title or app id names the product searched for."""
    if app.get("is_archived") or app.get("type") not in app_types:
        return False
    wanted = f" {_normalised(query)} "
    return (
        wanted in f" {_normalised(app.get('title', ''))} "
        or wanted in f" {_normalised(app.get('appid', ''))} "
    )


def _acquire_splunkbase(source: SourceConfig, target: Path) -> AcquiredSource:
    base = source.repo.rstrip("/")
    apps: dict[str, dict] = {}
    for query in source.queries:
        offset = 0
        while True:
            params = urllib.parse.urlencode(
                {"query": query, "limit": 50, "offset": offset, "include": "releases,categories,created_by"}
            )
            try:
                page = _splunkbase_get(f"{base}/app/?{params}")
            except OSError as error:
                raise AcquireError(f"Splunkbase search for '{query}' failed: {error}") from error
            for app in page.get("results", []):
                if splunkbase_matches(app, query, source.app_types):
                    record = {key: value for key, value in app.items() if key not in _SPLUNKBASE_VOLATILE}
                    record["matched_query"] = query
                    apps.setdefault(str(app["uid"]), record)
            offset += len(page.get("results", []))
            if not page.get("results") or offset >= page.get("total", 0):
                break

    target.mkdir(parents=True, exist_ok=True)
    for stale in [child for child in target.iterdir() if child.is_dir() and child.name not in apps]:
        shutil.rmtree(stale)
    for uid, record in apps.items():
        folder = target / uid
        folder.mkdir(exist_ok=True)
        (folder / "app.json").write_text(
            json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    logger.info("Splunkbase: %d matching apps saved", len(apps))
    return AcquiredSource(root=target, commit_sha=None)


def cone_folders(source: SourceConfig) -> list[str]:
    root = source.units_root.strip("/")
    if not source.include or any(any(ch in name for ch in "*?[") for name in source.include):
        raise AcquireError(
            f"Source '{source.name}': sparse_cone needs an explicit include list of folder names"
        )
    return [f"{root}/{name}" if root and root != "." else name for name in source.include]


def _acquire_cone(source: SourceConfig, target: Path) -> AcquiredSource:
    folders = cone_folders(source)
    if not (target / ".git").exists():
        logger.info("Cloning %s into %s (cone mode)", source.repo, target)
        target.parent.mkdir(parents=True, exist_ok=True)
        _git(
            "clone",
            "--depth",
            "1",
            "--filter=blob:none",
            "--no-checkout",
            "--sparse",
            "--branch",
            source.branch,
            source.repo,
            str(target),
        )
        _git("sparse-checkout", "set", "--cone", "--sparse-index", *folders, cwd=target)
        _git("checkout", source.branch, cwd=target)
    else:
        _update(target, source.branch, ["--cone", "--sparse-index", *folders])
    return AcquiredSource(root=target, commit_sha=_git("rev-parse", "HEAD", cwd=target))
