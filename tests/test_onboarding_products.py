import sqlite3

import pytest
import yaml
from pydantic import ValidationError

from atlas.config import AtlasConfig, OnboardedConfig, load_onboarded
from atlas.onboarding import OnboardingError, writer
from atlas.onboarding.products import ProductDraft, Selection, preview_product, product_addition
from atlas.onboarding.writer import merge_onboarded, save_onboarded
from atlas.pipeline.runner import IngestPipeline
from tests.onboarding_helpers import FakeCatalog

ZPA = ProductDraft(name="Zscaler Private Access", vendor="Zscaler", aliases=["zpa"])


def _rows(preview: dict) -> dict[tuple[str, str], dict]:
    return {
        (platform["source"], match["name"]): match
        for platform in preview["platforms"]
        for match in platform["matches"]
    }


def _product_of(connection: sqlite3.Connection, integration: str) -> str:
    return connection.execute(
        "SELECT p.canonical_name FROM products p JOIN integration_products ip ON ip.product_id = p.id "
        "JOIN integrations i ON i.id = ip.integration_id WHERE i.name = ?",
        (integration,),
    ).fetchone()[0]


def test_preview_lists_every_platform_with_status_and_ticks(
    onboarding_config: AtlasConfig, onboarding_store: sqlite3.Connection
) -> None:
    preview = preview_product(onboarding_config, onboarding_store, FakeCatalog(onboarding_config), ZPA)
    rows = _rows(preview)
    assert {platform["source"] for platform in preview["platforms"]} == {
        "sentinel",
        "xsoar",
        "splunk_soar",
        "splunkbase",
    }
    new = rows["xsoar", "ZscalerZPA"]
    assert new["status"] == "new" and new["selected"]
    vendor_only = rows["xsoar", "Zscaler"]
    assert not vendor_only["selected"] and vendor_only["reason"] == "vendor match only"
    elsewhere = rows["sentinel", "Zscaler Private Access (ZPA)"]
    assert elsewhere["status"] == "other_product" and not elsewhere["selected"]
    assert elsewhere["current_product"] == "Zscaler Internet Access"
    term = rows["splunkbase", "zpa"]
    assert term["selected"] and [app["title"] for app in term["apps"]] == ["ZPA Add-on", "ZPA Tools"]
    vendor_term = rows["splunkbase", "Zscaler"]
    assert not vendor_term["selected"] and "vendor match only" in vendor_term["reason"]
    assert preview["conflicts"] == [] and not preview["exists"]


def test_failed_lookup_is_not_reported_as_no_match(
    onboarding_config: AtlasConfig, onboarding_store: sqlite3.Connection
) -> None:
    catalog = FakeCatalog(onboarding_config)
    catalog.repositories = None
    platforms = {
        p["source"]: p
        for p in preview_product(onboarding_config, onboarding_store, catalog, ZPA)["platforms"]
    }
    assert "limit" in platforms["splunk_soar"]["error"] and platforms["xsoar"]["error"] is None


def test_generic_alias_shows_what_it_would_move_and_moves_only_ticks(
    onboarding_config: AtlasConfig, onboarding_store: sqlite3.Connection
) -> None:
    draft = ProductDraft(name="Vault", aliases=["private"])
    rows = _rows(preview_product(onboarding_config, onboarding_store, FakeCatalog(onboarding_config), draft))
    assert rows["sentinel", "Contoso Vault"]["status"] == "unassigned"
    assert rows["sentinel", "Contoso Vault"]["selected"]

    addition, to_index = product_addition(
        onboarding_config, onboarding_store, FakeCatalog(onboarding_config), draft, []
    )
    save_onboarded(onboarding_config, addition)
    IngestPipeline(onboarding_config, onboarding_store).run(to_index)
    assert to_index == [] and _product_of(onboarding_store, "Contoso Vault") == "Contoso Vault"
    assert _product_of(onboarding_store, "Zscaler Private Access (ZPA)") == "Zscaler Internet Access"


def test_ticked_integrations_end_up_under_the_product(
    onboarding_config: AtlasConfig, onboarding_store: sqlite3.Connection
) -> None:
    selections = [
        Selection(source="xsoar", name="ZscalerZPA"),
        Selection(source="sentinel", name="Zscaler Private Access (ZPA)"),
        Selection(source="splunkbase", name="zpa"),
        Selection(source="splunk_soar", name="okta"),
    ]
    with pytest.raises(OnboardingError, match="no longer offers: okta"):
        product_addition(onboarding_config, onboarding_store, FakeCatalog(onboarding_config), ZPA, selections)
    addition, to_index = product_addition(
        onboarding_config, onboarding_store, FakeCatalog(onboarding_config), ZPA, selections[:3]
    )
    assert to_index == ["xsoar", "splunkbase"]  # the Sentinel solution is indexed already
    assert addition.extend_sources == {"xsoar": ["ZscalerZPA"], "splunkbase": ["zpa"]}
    assert addition.links["splunkbase"] == {"7": ZPA.name, "8": ZPA.name}

    save_onboarded(onboarding_config, merge_onboarded(OnboardedConfig(), addition))
    IngestPipeline(onboarding_config, onboarding_store).run(["xsoar"])
    assert _product_of(onboarding_store, "Zscaler ZPA") == ZPA.name
    assert _product_of(onboarding_store, "Zscaler Private Access (ZPA)") == ZPA.name
    assert onboarding_config.source("sentinel").include == []
    rows = _rows(preview_product(onboarding_config, onboarding_store, FakeCatalog(onboarding_config), ZPA))
    assert rows["xsoar", "ZscalerZPA"]["status"] == "indexed"


def test_alias_of_another_product_is_refused(
    onboarding_config: AtlasConfig, onboarding_store: sqlite3.Connection
) -> None:
    draft = ProductDraft(name="Zscaler Private Access", aliases=["ZIA"])
    preview = preview_product(onboarding_config, onboarding_store, FakeCatalog(onboarding_config), draft)
    assert preview["conflicts"] == [{"name": "ZIA", "product": "Zscaler Internet Access"}]
    with pytest.raises(OnboardingError, match="belongs to Zscaler Internet Access"):
        product_addition(onboarding_config, onboarding_store, FakeCatalog(onboarding_config), draft, [])


def test_existing_product_is_extended(
    onboarding_config: AtlasConfig, onboarding_store: sqlite3.Connection
) -> None:
    draft = ProductDraft(name="Okta", aliases=["okta verify"])
    assert preview_product(onboarding_config, onboarding_store, FakeCatalog(onboarding_config), draft)[
        "exists"
    ]
    addition, _ = product_addition(
        onboarding_config, onboarding_store, FakeCatalog(onboarding_config), draft, []
    )
    save_onboarded(onboarding_config, addition)
    (okta,) = [product for product in onboarding_config.products if product.name == "Okta"]
    assert okta.vendor == "Okta" and okta.aliases == ["okta", "okta verify"]


@pytest.mark.parametrize("name", ["", "!!!", "a", "x" * 101])
def test_unusable_names(name: str) -> None:
    with pytest.raises(ValidationError):
        ProductDraft(name=name)


def test_save_is_atomic_and_can_be_undone(
    onboarding_config: AtlasConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = onboarding_config.config_dir / "onboarded.yaml"
    first = OnboardedConfig(products=[{"name": "Café", "aliases": ["cafe"]}])
    undo = save_onboarded(onboarding_config, first)
    assert load_onboarded(onboarding_config.config_dir) == first and "Café" in path.read_text(
        encoding="utf-8"
    )
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == {
        "products": [{"name": "Café", "aliases": ["cafe"]}]
    }
    before = path.read_bytes()

    def fail(*_args: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(writer.os, "replace", fail)
        with pytest.raises(OnboardingError, match="disk full"):
            save_onboarded(onboarding_config, OnboardedConfig(products=[{"name": "Other"}]))
    assert path.read_bytes() == before and not list(onboarding_config.config_dir.glob("*.tmp"))
    assert "Other" not in [product.name for product in onboarding_config.products]

    undo()
    assert not path.exists() and "Café" not in [product.name for product in onboarding_config.products]
