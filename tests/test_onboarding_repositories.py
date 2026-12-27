import json
import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from atlas.config import AtlasConfig, SourceConfig
from atlas.onboarding import OnboardingError
from atlas.onboarding.repositories import (
    SourceChoice,
    parse_github_url,
    preview_repository,
    source_addition,
)
from atlas.onboarding.writer import save_onboarded
from atlas.pipeline.acquire import acquire
from tests.onboarding_helpers import FakeCatalog, commit_all, make_repo

FIXTURES = Path(__file__).parent / "fixtures"
URL = "https://github.com/acme/integrations"
DATADOG = {
    "acme_cloud/manifest.json": json.dumps({"app_id": "acme", "tile": {"title": "Acme Cloud"}}),
    "acme_cloud/README.md": "# Acme",
    "acme_edge/manifest.json": json.dumps({"app_id": "edge", "tile": {"title": "Acme Edge"}}),
    "docs/index.md": "docs",
}


def _preview(config: AtlasConfig, clone_url: str | None = None, url: str = URL) -> dict:
    return preview_repository(config, FakeCatalog(config), url, clone_url)


@pytest.mark.parametrize(
    ("fixture", "parser"),
    [
        ("sentinel_repo", "sentinel_solution"),
        ("xsoar_repo", "xsoar_pack"),
        ("elastic_repo", "elastic_package"),
        ("netskope_ce_repo", "netskope_ce_plugin"),
    ],
)
def test_formats_are_detected(
    onboarding_config: AtlasConfig, tmp_path: Path, fixture: str, parser: str
) -> None:
    shutil.copytree(FIXTURES / fixture, tmp_path / "repo")
    preview = _preview(onboarding_config, commit_all(tmp_path / "repo", "trunk"))
    assert [entry["parser"] for entry in preview["formats"]] == [parser]
    assert preview["branch"] == "trunk" and preview["formats"][0]["sample"]["name"]
    assert not list((tmp_path / "data" / "onboarding").glob("preview-*"))


def test_datadog_repository_is_added_as_a_source(onboarding_config: AtlasConfig, tmp_path: Path) -> None:
    preview = _preview(onboarding_config, make_repo(tmp_path / "repo", DATADOG))
    (entry,) = preview["formats"]
    assert entry["parser"] == "datadog_integration" and entry["units_root"] == "."
    assert [unit["name"] for unit in entry["units"]] == ["acme_cloud", "acme_edge"]

    addition, to_index = source_addition(
        onboarding_config, preview, SourceChoice(url=URL, units=["acme_cloud"])
    )
    save_onboarded(onboarding_config, addition)
    source = onboarding_config.source("acme_integrations")
    assert to_index == [source.name] and source.include == ["acme_cloud"]
    assert source.platform == "Datadog" and source.platform_category == "Observability"
    assert source.repo == f"{URL}.git" and source.branch == "main"


@pytest.mark.parametrize(
    "files", [{"README.md": "hello"}, {"a/manifest.json": "[1]", "b/manifest.json": "{"}]
)
def test_unknown_layout_is_unsupported(
    onboarding_config: AtlasConfig, tmp_path: Path, files: dict[str, str]
) -> None:
    preview = _preview(onboarding_config, make_repo(tmp_path / "repo", files))
    assert preview["formats"] == [] and len(preview["supported"]) == 6
    with pytest.raises(OnboardingError, match="isn't supported yet"):
        source_addition(onboarding_config, preview, SourceChoice(url=URL))


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/a/b",
        "https://github.com.evil.test/a/b",
        "https://user@github.com/a/b",
        "https://github.com/a",
        "https://github.com/a/b/tree/main",
        "https://github.com/-a/b",
        "https://github.com/a/--upload-pack=x",
        "https://github.com/a/..",
        "file:///etc/passwd",
        "ext::sh -c id",
    ],
)
def test_hostile_or_unusable_addresses_are_refused(url: str) -> None:
    with pytest.raises(OnboardingError, match="repository address"):
        parse_github_url(url)


def test_address_forms() -> None:
    for url in (URL, f"{URL}/", f" {URL}.git "):
        assert parse_github_url(url) == ("acme", "integrations")


def test_unreachable_repository_is_a_clear_error(onboarding_config: AtlasConfig, tmp_path: Path) -> None:
    with pytest.raises(OnboardingError, match="public"):
        _preview(onboarding_config, (tmp_path / "nothing").as_uri())
    assert not list((tmp_path / "data" / "onboarding").glob("preview-*"))


def test_configured_repository_is_extended(onboarding_config: AtlasConfig) -> None:
    source = onboarding_config.source("xsoar")
    source.repo = "https://github.com/Demisto/content.git"
    url = "https://github.com/demisto/content"
    preview = _preview(onboarding_config, url=url)
    assert preview["existing"] == {"source": "xsoar", "indexes_everything": False}
    units = {unit["name"]: unit["indexed"] for unit in preview["formats"][0]["units"]}
    assert units == {"Okta": True, "Zscaler": False, "ZscalerZPA": False}

    addition, to_index = source_addition(
        onboarding_config, preview, SourceChoice(url=url, units=["Okta", "Zscaler"])
    )
    assert addition.extend_sources == {"xsoar": ["Zscaler"]} and to_index == ["xsoar"]
    with pytest.raises(OnboardingError, match="already part"):
        source_addition(onboarding_config, preview, SourceChoice(url=url, units=["Okta"]))


def test_splunk_soar_apps(onboarding_config: AtlasConfig, tmp_path: Path) -> None:
    app = next(
        path for path in (FIXTURES / "splunk_soar_repos").iterdir() if list(path.glob("*_connector.py"))
    )
    shutil.copytree(app, tmp_path / "app")
    clone_url = commit_all(tmp_path / "app")

    official = "https://github.com/splunk-soar-connectors/newapp"
    preview = _preview(onboarding_config, clone_url, official)
    assert preview["existing"]["source"] == "splunk_soar" and preview["formats"][0]["sample"]
    addition, _ = source_addition(onboarding_config, preview, SourceChoice(url=official))
    assert addition.extend_sources == {"splunk_soar": ["newapp"]}

    preview = _preview(onboarding_config, clone_url, "https://github.com/acme/newapp")
    addition, _ = source_addition(
        onboarding_config, preview, SourceChoice(url="https://github.com/acme/newapp")
    )
    (source,) = addition.sources
    assert (source.type, source.repo, source.repos) == ("git_multi", "https://github.com/acme", ["newapp"])


def test_choice_is_validated(onboarding_config: AtlasConfig, tmp_path: Path) -> None:
    preview = _preview(onboarding_config, make_repo(tmp_path / "repo", DATADOG))
    with pytest.raises(OnboardingError, match="Not in this repository: nope"):
        source_addition(onboarding_config, preview, SourceChoice(url=URL, units=["nope"]))
    with pytest.raises(OnboardingError, match="at least one"):
        source_addition(onboarding_config, preview, SourceChoice(url=URL, units=[]))
    with pytest.raises(ValidationError):
        SourceChoice(url=URL, category="Other")
    addition, _ = source_addition(
        onboarding_config, preview, SourceChoice(url=URL, platform="cortex xsoar", category="SIEM")
    )
    assert (addition.sources[0].platform, addition.sources[0].platform_category) == ("Cortex XSOAR", "SOAR")


def test_all_is_an_explicit_list_when_other_folders_sit_beside_the_integrations(
    onboarding_config: AtlasConfig, tmp_path: Path
) -> None:
    preview = _preview(onboarding_config, make_repo(tmp_path / "repo", DATADOG))  # has docs/
    addition, _ = source_addition(onboarding_config, preview, SourceChoice(url=URL))
    assert addition.sources[0].include == ["acme_cloud", "acme_edge"]


def test_very_long_selections_can_be_checked_out(tmp_path: Path) -> None:
    names = [f"integration_with_quite_a_long_folder_name_{number:04}" for number in range(900)]
    url = make_repo(tmp_path / "repo", {f"packs/{name}/a.txt": "x" for name in names})
    source = SourceConfig(
        name="big", platform="P", platform_category="SOAR", repo=url, units_root="packs", parser="xsoar_pack"
    )
    source.include = names[:-1]
    for _ in range(2):  # a fresh clone, then an update with a changed selection
        root = acquire(source, tmp_path / "raw").root
        assert len(list((root / "packs").iterdir())) == len(source.include)
        source.include = names


def test_owner_of_a_soar_app_can_have_other_repositories(
    onboarding_config: AtlasConfig, tmp_path: Path
) -> None:
    apps = onboarding_config.source("splunk_soar").model_copy(
        update={"name": "acme_app", "repo": "https://github.com/acme"}
    )
    onboarding_config.sources = [*onboarding_config.sources, apps]
    preview = _preview(onboarding_config, make_repo(tmp_path / "repo", DATADOG))
    addition, _ = source_addition(onboarding_config, preview, SourceChoice(url=URL))
    assert addition.sources[0].repo == f"{URL}.git"
