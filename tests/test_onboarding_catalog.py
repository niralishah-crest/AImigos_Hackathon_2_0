import http.client
import io
import json
import urllib.error
from pathlib import Path

import pytest

from atlas.config import AtlasConfig, load_config
from atlas.onboarding import LookupFailed
from atlas.onboarding import catalog as catalog_module
from atlas.onboarding.catalog import Catalog, is_safe_name
from atlas.onboarding.matching import match_strength
from atlas.pipeline import acquire
from tests.onboarding_helpers import git, make_repo, write_config


@pytest.mark.parametrize(
    ("candidate", "names", "vendor", "expected"),
    [
        ("ZscalerZPA", ["Zscaler Private Access", "zpa"], "Zscaler", "strong"),
        ("zscaler_private_access", ["Zscaler Private Access"], None, "strong"),
        ("CarbonBlackDefense", ["Carbon Black"], None, "strong"),
        ("Zscaler", ["Zscaler Private Access", "zpa"], "Zscaler", "weak"),
        ("Zscaler", ["Zscaler Private Access"], None, "weak"),
        ("FalconFriday", ["con"], None, None),
        ("Okta", ["Zscaler Private Access"], "Zscaler", None),
    ],
)
def test_match_strength(candidate: str, names: list[str], vendor: str | None, expected: str | None) -> None:
    assert match_strength(candidate, names, vendor) == expected


@pytest.mark.parametrize("name", ["-rf", "!x", "#x", ".git", "a*", "a[b]", "a\\b", ""])
def test_unsafe_names_are_not_offered(name: str) -> None:
    assert not is_safe_name(name)


def _config(tmp_path: Path, **repos: str) -> AtlasConfig:
    return load_config(write_config(tmp_path / "config", repos), tmp_path / "data")


def test_every_folder_of_a_large_repository_is_listed(tmp_path: Path) -> None:
    url = make_repo(tmp_path / "content", {f"Packs/Pack{n:04}/a.txt": "x" for n in range(1100)})
    config = _config(tmp_path, xsoar=url)
    names = Catalog(config).units(config.source("xsoar"))
    assert len(names) == 1100 and names[-1] == "Pack1099"


def test_missing_repository_is_a_failed_lookup(tmp_path: Path) -> None:
    config = _config(tmp_path, xsoar=(tmp_path / "nothing").as_uri())
    with pytest.raises(LookupFailed):
        Catalog(config).units(config.source("xsoar"))


def test_owner_repositories_are_paged_and_cached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def fake_get(path: str) -> list[dict]:
        calls.append(path)
        start, count = (0, 100) if path.endswith("page=1") else (100, 3)
        return [{"name": f"app{n:03}"} for n in range(start, start + count)]

    monkeypatch.setattr(catalog_module, "github_get", fake_get)
    config = _config(tmp_path)
    assert len(Catalog(config).units(config.source("splunk_soar"))) == 103
    Catalog(config).units(config.source("splunk_soar"))
    assert len(calls) == 2 and "/users/splunk-soar-connectors/repos" in calls[0]


def test_github_rate_limit_is_a_failed_lookup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def limited(*_args: object, **_kwargs: object) -> None:
        raise urllib.error.HTTPError("url", 403, "rate limit", None, None)

    monkeypatch.setattr(catalog_module.urllib.request, "urlopen", limited)
    config = _config(tmp_path)
    with pytest.raises(LookupFailed, match="request limit"):
        Catalog(config).units(config.source("splunk_soar"))


def test_splunkbase_apps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    page = {
        "total": 2,
        "results": [
            {"uid": 1, "title": "Zscaler Add-on", "type": "addon"},
            {"uid": 2, "title": "Unrelated", "type": "addon"},
        ],
    }
    monkeypatch.setattr(
        acquire.urllib.request, "urlopen", lambda *_a, **_k: io.BytesIO(json.dumps(page).encode())
    )
    config = _config(tmp_path)
    assert Catalog(config).apps(config.source("splunkbase"), "zscaler") == [
        {"uid": "1", "title": "Zscaler Add-on"}
    ]

    def down(*_args: object, **_kwargs: object) -> None:
        raise OSError("offline")

    monkeypatch.setattr(acquire.urllib.request, "urlopen", down)
    with pytest.raises(LookupFailed):
        Catalog(config).apps(config.source("splunkbase"), "zscaler")


def test_dropped_connection_is_a_failed_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    def dropped(*_args: object, **_kwargs: object) -> None:
        raise http.client.IncompleteRead(b"")

    monkeypatch.setattr(catalog_module.urllib.request, "urlopen", dropped)
    with pytest.raises(LookupFailed):
        catalog_module.github_get("/x")


def test_old_folder_listing_is_refreshed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "content"
    config = _config(tmp_path, xsoar=make_repo(repo, {"Packs/One/a.txt": "x"}))
    catalog, source = Catalog(config), config.source("xsoar")
    assert catalog.units(source) == ["One"]
    (repo / "Packs" / "Two").mkdir()
    (repo / "Packs" / "Two" / "a.txt").write_text("x")
    git("add", "-A", cwd=repo)
    git("commit", "-q", "-m", "more", cwd=repo)
    assert catalog.units(source) == ["One"]
    monkeypatch.setattr(catalog_module, "CACHE_SECONDS", -1)
    assert catalog.units(source) == ["One", "Two"]
    source.repo = (tmp_path / "offline").as_uri()
    assert catalog.units(source) == ["One", "Two"]  # an old listing beats none
