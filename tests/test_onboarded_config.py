"""config/onboarded.yaml (written by the UI) merged over the hand-written configuration."""

import logging
from pathlib import Path

import pytest

from atlas.config import OnboardedConfig, SourceConfig, apply_onboarded, load_config
from tests.onboarding_helpers import write_config


def _load(tmp_path: Path, onboarded: str | None = None):
    config_dir = write_config(tmp_path / "config")
    if onboarded is not None:
        (config_dir / "onboarded.yaml").write_text(onboarded, encoding="utf-8")
    return load_config(config_dir, tmp_path / "data")


def test_missing_file_changes_nothing(tmp_path: Path) -> None:
    config = _load(tmp_path)
    assert config.links == {} and config.config_dir == tmp_path / "config"
    assert config.source("xsoar").include == ["Okta"]


def test_products_are_added_or_extended(tmp_path: Path) -> None:
    config = _load(
        tmp_path,
        """
products:
  - {name: Okta, aliases: [okta verify, OKTA]}
  - {name: Zscaler Private Access, vendor: Zscaler, aliases: [zpa]}
""",
    )
    okta = next(product for product in config.products if product.name == "Okta")
    assert okta.vendor == "Okta" and okta.aliases == ["okta", "okta verify"]
    assert config.products[-1].name == "Zscaler Private Access"


def test_sources_are_extended_added_and_linked(tmp_path: Path) -> None:
    config = _load(
        tmp_path,
        """
extend_sources: {xsoar: [ZscalerZPA, Okta], splunk_soar: [zscaler], splunkbase: [zscaler]}
links: {xsoar: {ZscalerZPA: Zscaler Private Access}}
sources:
  - {name: extras, platform: Datadog, platform_category: Observability, repo: https://github.com/a/b,
     parser: datadog_integration}
""",
    )
    assert config.source("xsoar").include == ["Okta", "ZscalerZPA"]
    assert config.source("splunk_soar").repos == ["okta", "zscaler"]
    assert config.source("splunkbase").queries == ["okta", "zscaler"]
    assert config.source("extras").platform == "Datadog"
    assert config.links == {"xsoar": {"ZscalerZPA": "Zscaler Private Access"}}


def test_source_that_indexes_everything_is_never_narrowed(tmp_path: Path) -> None:
    config = _load(tmp_path, "extend_sources: {sentinel: [Okta]}")
    assert config.source("sentinel").include == []


def test_unknown_source_is_skipped_with_a_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        config = _load(tmp_path, "extend_sources: {gone: [Okta]}")
    assert len(config.sources) == 4 and "gone" in caplog.text


def test_duplicate_source_name_is_an_error() -> None:
    source = SourceConfig(name="a", platform="P", platform_category="SIEM", repo="r", parser="xsoar_pack")
    with pytest.raises(ValueError, match="'a'"):
        apply_onboarded([source], [], OnboardedConfig(sources=[source]))


def test_sections_left_empty_by_hand_are_ignored(tmp_path: Path) -> None:
    config = _load(tmp_path, "products:\nextend_sources: {xsoar: }\nlinks: {xsoar: }\nsources:\n")
    assert config.links == {} and config.source("xsoar").include == ["Okta"]


def test_base_products_are_the_hand_written_ones(tmp_path: Path) -> None:
    config = _load(tmp_path, "products: [{name: Acme}]")
    assert "Acme" in [p.name for p in config.products]
    assert "Acme" not in [p.name for p in config.base_products]
