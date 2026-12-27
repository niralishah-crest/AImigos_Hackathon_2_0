"""A small configuration directory and git repositories for the onboarding tests (all offline)."""

import shutil
import subprocess
from pathlib import Path

import yaml

from atlas.config import AtlasConfig, load_config
from atlas.onboarding import LookupFailed
from atlas.onboarding.catalog import Catalog

PROJECT_ROOT = Path(__file__).resolve().parents[1]

PRODUCTS = [
    {"name": "Okta", "vendor": "Okta", "aliases": ["okta"]},
    {"name": "Zscaler Internet Access", "vendor": "Zscaler", "aliases": ["zscaler", "zia"]},
]


def write_config(config_dir: Path, repos: dict[str, str] | None = None) -> Path:
    """`repos` replaces the repository of a source, e.g. with a local git repository."""
    repos = repos or {}
    config_dir.mkdir(parents=True)
    sources = [
        {
            "name": "sentinel",
            "platform": "Microsoft Sentinel",
            "platform_category": "SIEM",
            "repo": "https://github.com/Azure/Azure-Sentinel.git",
            "units_root": "Solutions",
            "parser": "sentinel_solution",
        },
        {
            "name": "xsoar",
            "platform": "Cortex XSOAR",
            "platform_category": "SOAR",
            "repo": "https://github.com/demisto/content.git",
            "units_root": "Packs",
            "parser": "xsoar_pack",
            "include": ["Okta"],
            "exclude_globs": ["**/*.png"],
        },
        {
            "name": "splunk_soar",
            "platform": "Splunk SOAR",
            "platform_category": "SOAR",
            "type": "git_multi",
            "repo": "https://github.com/splunk-soar-connectors",
            "parser": "splunk_soar_app",
            "repos": ["okta"],
        },
        {
            "name": "splunkbase",
            "platform": "Splunk",
            "platform_category": "SIEM",
            "type": "splunkbase",
            "repo": "https://splunkbase.splunk.com/api/v1",
            "parser": "splunkbase_app",
            "queries": ["okta"],
        },
    ]
    for source in sources:
        source["repo"] = repos.get(source["name"], source["repo"])
    (config_dir / "sources.yaml").write_text(yaml.safe_dump({"sources": sources}), encoding="utf-8")
    (config_dir / "products.yaml").write_text(yaml.safe_dump({"products": PRODUCTS}), encoding="utf-8")
    shutil.copy(PROJECT_ROOT / "config" / "use_cases.yaml", config_dir)
    return config_dir


def git(*args: str, cwd: Path) -> str:
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "core.autocrlf=false"]
    return subprocess.run(
        ["git", *identity, *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def make_repo(path: Path, files: dict[str, str], branch: str = "main") -> str:
    """Commit `files` to a new repository and return a URL git can clone from."""
    for name, text in files.items():
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return commit_all(path, branch)


def commit_all(path: Path, branch: str = "main") -> str:
    git("init", "-q", "-b", branch, cwd=path)
    git("add", "-A", "-f", cwd=path)
    git("commit", "-q", "-m", "init", cwd=path)
    git("config", "uploadpack.allowFilter", "true", cwd=path)
    git("config", "uploadpack.allowAnySHA1InWant", "true", cwd=path)
    return path.as_uri()


def xsoar_pack(name: str) -> str:
    return f'{{"name": "{name}", "description": "{name} pack", "currentVersion": "1.0.0", "author": "Acme"}}'


class FakeCatalog(Catalog):
    """Git folders are read for real; the network lookups are scripted."""

    repositories: list[str] | None = ["okta", "zscaler"]
    found = {
        "zpa": [{"uid": "7", "title": "ZPA Add-on"}, {"uid": "8", "title": "ZPA Tools"}],
        "Zscaler": [{"uid": "9", "title": "Zscaler Add-on"}],
    }

    def units(self, source):
        if source.type != "git_multi":
            return super().units(source)
        if self.repositories is None:
            raise LookupFailed("GitHub's hourly request limit is used up.")
        return self.repositories

    def apps(self, _source, term: str) -> list[dict]:
        return [dict(app) for app in self.found.get(term, [])]


def onboarding_config(root: Path) -> AtlasConfig:
    config = load_config(root / "config", root / "data")
    for source in config.sources:
        source.branch = "main"
    return config


def build_store(root: Path) -> None:
    """Repositories, configuration and an indexed store that tests copy instead of rebuilding."""
    from atlas.pipeline.runner import IngestPipeline
    from atlas.store import repository

    packs = {
        f"Packs/{folder}/pack_metadata.json": xsoar_pack(name)
        for folder, name in {"Okta": "Okta", "Zscaler": "Zscaler", "ZscalerZPA": "Zscaler ZPA"}.items()
    } | {"Packs/shared/README.md": "not a pack"}
    solutions = {
        f"Solutions/{name}/Data/Solution_a.json": f'{{"Name": "{name}", "Version": "1.0.0"}}'
        for name in ("Okta", "Zscaler Private Access (ZPA)", "Contoso Vault")
    }
    repos = {
        "xsoar": make_repo(root / "content", packs),
        "sentinel": make_repo(root / "solutions", solutions),
    }
    write_config(root / "config", repos)
    connection = repository.connect(root / "atlas.db")
    IngestPipeline(onboarding_config(root), connection).run(["sentinel", "xsoar"])
    connection.close()
