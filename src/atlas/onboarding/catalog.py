"""What each configured source offers, whether or not it is indexed yet.

GitHub's folder-contents API is not used: it stops at 1,000 names, and XSOAR has more packs than that.
"""

import http.client
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from atlas.config import AtlasConfig, SourceConfig
from atlas.onboarding import LookupFailed
from atlas.onboarding.git import list_tree, remove_tree, run_git
from atlas.pipeline.acquire import splunkbase_search

logger = logging.getLogger(__name__)

GITHUB_API = "https://api.github.com"
CACHE_SECONDS = 24 * 3600
HTTP_TIMEOUT_SECONDS = 20
# Names go into git sparse patterns and `include` globs, where these characters have a meaning.
_UNSAFE_NAME = re.compile(r"^[-!#.]|[*?\[\]\\\x00-\x1f]|\s$")


def is_safe_name(name: str) -> bool:
    return bool(name) and not _UNSAFE_NAME.search(name)


def github_get(path: str) -> list | dict:
    request = urllib.request.Request(
        f"{GITHUB_API}{path}",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "integration-atlas"},
    )
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:  # noqa: S310
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        if error.code in (403, 429):
            raise LookupFailed("GitHub's hourly request limit is used up. Try again later.") from error
        raise LookupFailed(f"GitHub answered {error.code}") from error
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise LookupFailed(f"GitHub could not be reached: {error}") from error


class Catalog:
    def __init__(self, config: AtlasConfig):
        self.config = config
        self.cache_dir = config.data_dir / "onboarding"
        self._clone_lock = threading.Lock()

    def units(self, source: SourceConfig) -> list[str]:
        """Folder or repository names a user could add to this source."""
        if source.type == "local":
            root = Path(source.repo) / source.units_root
            names = [child.name for child in root.iterdir() if child.is_dir()] if root.is_dir() else []
        elif source.type == "git":
            names = list_tree(self._repository(source), source.units_root, folders_only=True)
        elif source.type == "git_multi":
            names = self._owner_repositories(source)
        else:
            raise ValueError(f"Source '{source.name}' is searched by term")
        return sorted((name for name in names if is_safe_name(name)), key=str.casefold)

    def files(self, source: SourceConfig) -> list[str]:
        """Every file path of a git source, whether or not it is checked out."""
        return list_tree(self._repository(source))

    def apps(self, source: SourceConfig, term: str) -> list[dict]:
        """Splunkbase add-ons a search term would index, as {uid, title}."""
        try:
            found = splunkbase_search(source, term, attempts=1, timeout=HTTP_TIMEOUT_SECONDS)
        except OSError as error:
            raise LookupFailed(f"Splunkbase could not be searched: {error}") from error
        return [{"uid": str(app["uid"]), "title": app.get("title") or str(app["uid"])} for app in found]

    def _repository(self, source: SourceConfig) -> Path:
        checkout = self.config.data_dir / "raw" / source.name
        if (checkout / ".git").exists():
            return checkout
        listing = self.cache_dir / f"{source.name}.git"
        with self._clone_lock:
            fresh = listing.exists() and time.time() - listing.stat().st_mtime < CACHE_SECONDS
            if not fresh:
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                partial = self.cache_dir / f"{source.name}.partial"
                remove_tree(partial)
                try:
                    run_git(
                        "clone", "--bare", "--depth", "1", "--filter=blob:none", "--branch", source.branch,
                        "--", source.repo, str(partial),
                    )  # fmt: skip
                except LookupFailed:
                    if not listing.exists():
                        raise
                    logger.warning("Could not refresh the listing of %s; using the old one", source.name)
                    return listing
                remove_tree(listing)
                partial.rename(listing)
                os.utime(listing)
        return listing

    def _owner_repositories(self, source: SourceConfig) -> list[str]:
        cached = self.cache_dir / f"{source.name}.repositories.json"
        if cached.exists() and time.time() - cached.stat().st_mtime < CACHE_SECONDS:
            return json.loads(cached.read_text(encoding="utf-8"))
        owner = source.repo.rstrip("/").rsplit("/", 1)[-1]
        names: list[str] = []
        page = 1
        while True:
            batch = github_get(f"/users/{owner}/repos?per_page=100&page={page}")
            names += [repository["name"] for repository in batch]
            if len(batch) < 100:
                break
            page += 1
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        cached.write_text(json.dumps(names), encoding="utf-8")
        return names
