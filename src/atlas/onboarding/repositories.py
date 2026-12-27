"""Recognise a pasted GitHub repository and build the configuration that adds it.

Marker files narrow down the format; a format counts only once its real parser reads a sample, because
Datadog and Netskope both use `manifest.json`.
"""

import logging
import re
import shutil
import tempfile
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import get_args

from pydantic import BaseModel, Field, field_validator

from atlas.config import AtlasConfig, Category, OnboardedConfig, SourceConfig
from atlas.models import ParsedIntegration
from atlas.onboarding import LookupFailed, OnboardingError
from atlas.onboarding.catalog import Catalog, is_safe_name
from atlas.onboarding.git import list_tree, remove_tree, run_git
from atlas.onboarding.products import clean_name
from atlas.parsers import get_parser
from atlas.parsers.base import UnitContext

logger = logging.getLogger(__name__)

GITHUB = "https://github.com"
SAMPLE_ATTEMPTS = 3
DEFAULT_EXCLUDES = ["**/*.png", "**/*.svg", "**/*.jpg", "**/*.gif", "**/*.zip"]
_OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
_REPOSITORY = re.compile(r"(?![-.])[A-Za-z0-9._-]{1,100}")
_BRANCH = re.compile(r"(?!-)[A-Za-z0-9._/-]{1,200}")


@dataclass(frozen=True)
class Format:
    parser: str
    label: str
    platform: str
    category: Category
    # The integration folder a file marks, or None. Arguments: the path and every path in the repository.
    unit_of: Callable[[PurePosixPath, set[str]], PurePosixPath | None]


def _sibling(path: PurePosixPath, name: str, files: set[str]) -> bool:
    return (path.parent / name).as_posix() in files


def _sentinel(path: PurePosixPath, _files: set[str]) -> PurePosixPath | None:
    if path.parent.name.lower() == "data" and re.fullmatch(r"(?i)solution_.*\.json", path.name):
        return path.parent.parent
    return None


def _xsoar(path: PurePosixPath, _files: set[str]) -> PurePosixPath | None:
    return path.parent if path.name == "pack_metadata.json" else None


def _elastic(path: PurePosixPath, files: set[str]) -> PurePosixPath | None:
    return path.parent if path.name == "manifest.yml" and _sibling(path, "changelog.yml", files) else None


def _netskope(path: PurePosixPath, files: set[str]) -> PurePosixPath | None:
    return path.parent if path.name == "manifest.json" and _sibling(path, "main.py", files) else None


def _datadog(path: PurePosixPath, files: set[str]) -> PurePosixPath | None:
    return path.parent if path.name == "manifest.json" and not _sibling(path, "main.py", files) else None


FOLDER_FORMATS = [
    Format("sentinel_solution", "Microsoft Sentinel solutions", "Microsoft Sentinel", "SIEM", _sentinel),
    Format("xsoar_pack", "Cortex XSOAR packs", "Cortex XSOAR", "SOAR", _xsoar),
    Format("elastic_package", "Elastic packages", "Elastic Security", "SIEM", _elastic),
    Format("netskope_ce_plugin", "Netskope Cloud Exchange plugins", "Netskope Cloud Exchange", "SOAR", _netskope),
    Format("datadog_integration", "Datadog integrations", "Datadog", "Observability", _datadog),
]  # fmt: skip
APP_FORMAT = Format("splunk_soar_app", "Splunk SOAR app", "Splunk SOAR", "SOAR", lambda _path, _files: None)
FORMATS = [*FOLDER_FORMATS, APP_FORMAT]


class SourceChoice(BaseModel):
    url: str
    parser: str | None = None
    platform: str | None = None
    category: str | None = None
    units: list[str] | None = Field(default=None, description="None: every integration")

    @field_validator("platform")
    @classmethod
    def usable_platform(cls, value: str | None) -> str | None:
        value = clean_name(value) if value else None
        if value is not None and len(value) < 2:
            raise ValueError("must have at least two characters")
        return value

    @field_validator("category")
    @classmethod
    def known_category(cls, value: str | None) -> str | None:
        if value is not None and value not in get_args(Category):
            raise ValueError(f"must be one of {', '.join(get_args(Category))}")
        return value


def parse_github_url(url: str) -> tuple[str, str]:
    prefix = f"{GITHUB}/"
    parts = url.strip().removeprefix(prefix).rstrip("/").split("/")
    if url.strip().startswith(prefix) and len(parts) == 2:
        owner, name = parts[0], parts[1].removesuffix(".git")
        if _OWNER.fullmatch(owner) and _REPOSITORY.fullmatch(name) and ".." not in name:
            return owner, name
    raise OnboardingError(f"Enter a repository address like {GITHUB}/owner/repository.")


def _repository_key(url: str) -> str:
    return url.rstrip("/").removesuffix(".git").casefold()


def configured_source(config: AtlasConfig, owner: str, name: str) -> SourceConfig | None:
    """The source this repository already belongs to (for Splunk SOAR apps: the owner's source)."""
    repository, owner_url = _repository_key(f"{GITHUB}/{owner}/{name}"), _repository_key(f"{GITHUB}/{owner}")
    for source in config.sources:
        key = _repository_key(source.repo)
        if (source.type == "git" and key == repository) or (source.type == "git_multi" and key == owner_url):
            return source
    return None


def _summary(parsed: ParsedIntegration) -> dict:
    return {
        "name": parsed.name,
        "use_cases": len(parsed.use_cases),
        "endpoints": len(parsed.endpoints),
        "field_mappings": len(parsed.field_mappings),
    }


def _parse(parser: str, root: Path, unit: Path) -> ParsedIntegration | None:
    try:
        return get_parser(parser).parse(UnitContext(repo_root=root, unit_dir=unit))
    except Exception as error:  # any layout may be pasted here; unreadable means unsupported
        logger.info("Sample %s is not readable by %s: %s", unit.name, parser, error)
        return None


def _candidates(paths: list[str]) -> list[tuple[Format, str, list[str]]]:
    """(format, units root, integration folders) for each format whose marker files are present."""
    files = set(paths)
    result = []
    for candidate in FOLDER_FORMATS:
        by_root: dict[str, set[str]] = defaultdict(set)
        for path in paths:
            unit = candidate.unit_of(PurePosixPath(path), files)
            if unit is not None and unit.name and is_safe_name(unit.name):
                by_root[unit.parent.as_posix()].add(unit.name)
        by_root = {root: names for root, names in by_root.items() if all(map(is_safe_name, _parts(root)))}
        if by_root:
            root = max(by_root, key=lambda key: (len(by_root[key]), -len(key)))
            result.append((candidate, root, sorted(by_root[root], key=str.casefold)))
    return result


def _only_integrations(paths: list[str], root: str, names: list[str]) -> bool:
    """Whether every folder under the root is an integration, so that the source can index them all."""
    prefix = "" if root == "." else f"{root}/"
    folders = {
        path.removeprefix(prefix).split("/", 1)[0]
        for path in paths
        if path.startswith(prefix) and "/" in path.removeprefix(prefix)
    }
    return {folder for folder in folders if not folder.startswith(".")} <= set(names)


def _parts(root: str) -> tuple[str, ...]:
    return () if root == "." else PurePosixPath(root).parts


def _checkout(clone: Path, folders: list[str]) -> None:
    run_git("sparse-checkout", "set", "--cone", "--sparse-index", *folders, cwd=clone)
    run_git("checkout", "--quiet", cwd=clone)


def _inspect(clone_url: str, workspace: Path) -> dict:
    clone = workspace / "repository"
    run_git("clone", "--depth", "1", "--filter=blob:none", "--no-checkout", "--", clone_url, str(clone))
    branch = run_git("symbolic-ref", "--short", "HEAD", cwd=clone).strip()
    if not _BRANCH.fullmatch(branch) or ".." in branch:
        raise OnboardingError("The repository's default branch has an unusual name that isn't supported.")
    paths = list_tree(clone)
    formats = []

    candidates = _candidates(paths)
    samples = [
        f"{root}/{name}" if root != "." else name
        for _, root, names in candidates
        for name in names[:SAMPLE_ATTEMPTS]
    ]
    if samples:
        _checkout(clone, sorted(set(samples)))
    for candidate, root, names in candidates:
        for name in names[:SAMPLE_ATTEMPTS]:
            parsed = _parse(candidate.parser, clone, clone / root / name)
            if parsed:
                entry = _format_entry(candidate, root, names, parsed)
                formats.append(entry | {"only_integrations": _only_integrations(paths, root, names)})
                break

    top_level = {path for path in paths if "/" not in path}
    looks_like_app = any(path.endswith("_connector.py") for path in top_level) or (
        "pyproject.toml" in top_level and any(path.startswith("src/") for path in paths)
    )
    if not formats and looks_like_app:
        run_git("sparse-checkout", "disable", cwd=clone)
        run_git("checkout", "--quiet", cwd=clone)
        parsed = _parse(APP_FORMAT.parser, workspace, clone)
        if parsed:
            formats.append(_format_entry(APP_FORMAT, ".", [], parsed))
    return {"branch": branch, "formats": formats}


def _format_entry(candidate: Format, root: str, names: list[str], parsed: ParsedIntegration) -> dict:
    return {
        "parser": candidate.parser,
        "label": candidate.label,
        "platform": candidate.platform,
        "category": candidate.category,
        "units_root": root,
        "units": [{"name": name, "indexed": False} for name in names],
        "sample": _summary(parsed),
    }


def _source_integrations(catalog: Catalog, source: SourceConfig) -> list[str]:
    """Folders of a configured source that hold an integration, not docs or shared code."""
    units = catalog.units(source)
    source_format = next((item for item in FOLDER_FORMATS if item.parser == source.parser), None)
    if source.indexes_everything or source_format is None:
        return units
    files = set(catalog.files(source))
    marked = {source_format.unit_of(PurePosixPath(path), files) for path in files}
    root = PurePosixPath(source.units_root)
    names = {unit.name for unit in marked if unit is not None and unit.parent == root}
    return [unit for unit in units if unit in names or unit in source.include]


def _existing_preview(catalog: Catalog, source: SourceConfig, name: str) -> dict:
    label = next((item.label for item in FORMATS if item.parser == source.parser), source.parser)
    if source.type == "git_multi":
        units = [{"name": name, "indexed": name.casefold() in {repo.casefold() for repo in source.repos}}]
    else:
        configured = {value.casefold() for value in source.include}
        units = [
            {"name": unit, "indexed": source.indexes_everything or unit.casefold() in configured}
            for unit in _source_integrations(catalog, source)
        ]
    return {
        "branch": source.branch if source.type == "git" else None,
        "existing": {"source": source.name, "indexes_everything": source.indexes_everything},
        "formats": [
            {
                "parser": source.parser,
                "label": label,
                "platform": source.platform,
                "category": source.platform_category,
                "units_root": source.units_root,
                "units": units,
                "sample": None,
            }
        ],
    }


def preview_repository(config: AtlasConfig, catalog: Catalog, url: str, clone_url: str | None = None) -> dict:
    """`clone_url` lets tests read a local repository; everything else uses the checked GitHub address."""
    owner, name = parse_github_url(url)
    address = f"{GITHUB}/{owner}/{name}"
    result = {"url": address, "existing": None, "supported": [item.label for item in FORMATS]}
    source = configured_source(config, owner, name)
    if source and source.type == "git":
        return result | _existing_preview(catalog, source, name)

    catalog.cache_dir.mkdir(parents=True, exist_ok=True)
    workspace = Path(tempfile.mkdtemp(prefix="preview-", dir=catalog.cache_dir))
    try:
        inspected = _inspect(clone_url or f"{address}.git", workspace)
    except LookupFailed as error:
        logger.info("Preview of %s failed: %s", address, error)
        # For an unknown or private repository, git only says that it may not ask for a password.
        missing = "terminal prompts disabled" in str(error) or "not found" in str(error).lower()
        detail = "" if missing else f" ({error})"
        raise OnboardingError(
            f"The repository could not be read. Check the address and that it is public.{detail}"
        ) from error
    finally:
        try:
            remove_tree(workspace)
        except OSError:
            logger.warning("Could not remove %s", workspace)
            shutil.rmtree(workspace, ignore_errors=True)
    is_app = [entry["parser"] for entry in inspected["formats"]] == [APP_FORMAT.parser]
    if source and is_app:
        existing = _existing_preview(catalog, source, name)
        existing["formats"][0]["sample"] = inspected["formats"][0]["sample"]
        return result | existing | {"branch": inspected["branch"]}
    if is_app:
        inspected["formats"][0]["units"] = [{"name": name, "indexed": False}]
    return result | inspected


def _source_name(config: AtlasConfig, owner: str, name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", f"{owner}_{name}".lower()).strip("_")
    taken = {source.name for source in config.sources}
    candidate, number = base, 2
    while candidate in taken:
        candidate, number = f"{base}_{number}", number + 1
    return candidate


def source_addition(
    config: AtlasConfig, preview: dict, choice: SourceChoice
) -> tuple[OnboardedConfig, list[str]]:
    """The configuration to add, and the source to index. `preview` must come from this server."""
    entries = {entry["parser"]: entry for entry in preview["formats"]}
    if not entries:
        raise OnboardingError("This repository's format isn't supported yet.")
    if choice.parser is None and len(entries) > 1:
        raise OnboardingError("Choose which format to read this repository as.")
    entry = entries.get(choice.parser) if choice.parser else next(iter(entries.values()))
    if entry is None:
        raise OnboardingError("This repository can't be read in the chosen format.")

    offered = {unit["name"]: unit for unit in entry["units"]}
    if choice.units is not None:
        unknown = sorted(set(choice.units) - offered.keys())
        if unknown:
            raise OnboardingError(f"Not in this repository: {', '.join(unknown[:5])}")
        if not choice.units:
            raise OnboardingError("Choose at least one integration.")
    names = list(dict.fromkeys(choice.units if choice.units is not None else offered))

    if preview["existing"]:
        name = preview["existing"]["source"]
        missing = [unit for unit in names if not offered[unit]["indexed"]]
        if not missing:
            raise OnboardingError("Everything you chose is already part of this source.")
        return OnboardedConfig(extend_sources={name: missing}), [name]

    owner, repository = parse_github_url(preview["url"])
    is_app = entry["parser"] == APP_FORMAT.parser
    configured = configured_source(config, owner, repository)
    if configured and (is_app or configured.type == "git"):
        raise OnboardingError("This repository was added in the meantime. Check it again.")
    platform = choice.platform or entry["platform"]
    peers = [source for source in config.sources if source.platform.casefold() == platform.casefold()]
    template = next((source for source in config.sources if source.parser == entry["parser"]), None)
    # Cone checkouts avoid file names Windows can't hold, but need every folder listed. So does a folder
    # that also holds other things (docs, tests): they would fail as integrations on every run.
    cone = bool(template and template.sparse_cone)
    index_everything = choice.units is None and not cone and entry.get("only_integrations", False)
    source = SourceConfig(
        name=_source_name(config, owner, repository),
        # A platform has one category; reuse both when it exists.
        platform=peers[0].platform if peers else platform,
        platform_category=peers[0].platform_category if peers else choice.category or entry["category"],
        type="git_multi" if is_app else "git",
        repo=f"{GITHUB}/{owner}" if is_app else f"{preview['url']}.git",
        branch=preview["branch"],
        units_root=entry["units_root"],
        parser=entry["parser"],
        include=[] if is_app or index_everything else names,
        repos=[repository] if is_app else [],
        exclude_globs=template.exclude_globs if template else DEFAULT_EXCLUDES,
        sparse_cone=cone and not is_app,
    )
    return OnboardedConfig(sources=[source]), [source.name]
