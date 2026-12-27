"""Product changes update links without re-parsing; ticked integrations keep their product."""

import json
import sqlite3
import subprocess
from pathlib import Path

import pytest

from atlas.config import AtlasConfig, ProductConfig, SourceConfig
from atlas.pipeline import acquire as acquire_module
from atlas.pipeline.acquire import AcquireError
from atlas.pipeline.relink import plan_relinks
from atlas.pipeline.runner import IngestPipeline
from atlas.store import repository
from tests.onboarding_helpers import xsoar_pack

ZPA = ProductConfig(name="Zscaler Private Access", vendor="Zscaler", aliases=["zpa"])


@pytest.fixture
def packs(tmp_path: Path) -> Path:
    root = tmp_path / "content"
    for folder, name in {
        "Zscaler": "Zscaler Internet Access",
        "ZscalerZPA": "Zscaler ZPA",
        "Acme": "Acme Vault",
    }.items():
        (root / "Packs" / folder).mkdir(parents=True)
        (root / "Packs" / folder / "pack_metadata.json").write_text(xsoar_pack(name))
    return root


@pytest.fixture
def config(atlas_config: AtlasConfig, packs: Path) -> AtlasConfig:
    atlas_config.sources = [
        SourceConfig(
            name="xsoar",
            platform="Cortex XSOAR",
            platform_category="SOAR",
            type="local",
            repo=str(packs),
            units_root="Packs",
            parser="xsoar_pack",
        )
    ]
    return atlas_config


@pytest.fixture
def connection(tmp_path: Path) -> sqlite3.Connection:
    connection = repository.connect(tmp_path / "atlas.db")
    yield connection
    connection.close()


def _products(connection: sqlite3.Connection) -> dict[str, str]:
    return dict(
        connection.execute(
            "SELECT i.name, p.canonical_name FROM integrations i "
            "JOIN integration_products ip ON ip.integration_id = i.id JOIN products p ON p.id = ip.product_id"
        ).fetchall()
    )


@pytest.mark.parametrize("stored_names", [True, False])
def test_product_change_relinks_without_parsing(
    config: AtlasConfig, connection: sqlite3.Connection, stored_names: bool
) -> None:
    IngestPipeline(config, connection).run()
    assert _products(connection)["Acme Vault"] == "Acme Vault"
    if not stored_names:  # indexed before the names were stored
        connection.execute("UPDATE integration_units SET raw_names = NULL")
        connection.commit()

    config.products = [*config.products, ProductConfig(name="Acme", vendor="Acme", aliases=["acme"])]
    config.base_products = config.products  # as after editing products.yaml by hand
    report = IngestPipeline(config, connection).run()

    assert report.counters["units_changed"] == 0 and report.counters["units_relinked"] == 1
    assert _products(connection)["Acme Vault"] == "Acme"
    assert (
        connection.execute("SELECT COUNT(*) FROM products WHERE canonical_name = 'Acme Vault'").fetchone()[0]
        == 0
    )


def test_link_wins_over_name_matching(config: AtlasConfig, connection: sqlite3.Connection) -> None:
    config.products = [*config.products, ZPA]
    IngestPipeline(config, connection).run()
    assert _products(connection)["Zscaler ZPA"] == "Zscaler Internet Access"  # the longest alias wins

    config.links = {"xsoar": {"ZscalerZPA": ZPA.name}}
    IngestPipeline(config, connection).run([])
    assert _products(connection)["Zscaler ZPA"] == ZPA.name
    IngestPipeline(config, connection).run(force=True)
    assert _products(connection)["Zscaler ZPA"] == ZPA.name
    assert plan_relinks(connection, config) == []


def test_empty_source_list_indexes_nothing(config: AtlasConfig, connection: sqlite3.Connection) -> None:
    assert IngestPipeline(config, connection).run([]).counters["units_seen"] == 0


def test_unresolvable_old_unit_is_left_alone(config: AtlasConfig, connection: sqlite3.Connection) -> None:
    IngestPipeline(config, connection).run()
    connection.execute("UPDATE integration_units SET raw_names = NULL")
    config.products = [p for p in config.products if p.name != "Zscaler Internet Access"]
    assert plan_relinks(connection, config) == []


def test_app_that_fails_to_download_is_a_recorded_failure(
    config: AtlasConfig, connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: str, **_kwargs: object) -> str:
        raise AcquireError("repository not found")

    monkeypatch.setattr(acquire_module, "_git", fail)
    config.sources = [
        SourceConfig(
            name="soar",
            platform="Splunk SOAR",
            platform_category="SOAR",
            type="git_multi",
            repo="https://github.com/acme",
            parser="splunk_soar_app",
            repos=["missing"],
        )
    ]
    report = IngestPipeline(config, connection).run()
    assert "missing" in report.failures[0]
    run = connection.execute("SELECT status, failures, units_failed FROM runs").fetchone()
    assert (
        run["status"] == "partial"
        and run["units_failed"] == 1
        and "missing" in json.loads(run["failures"])[0]
    )


def test_unreachable_source_does_not_stop_the_rest(
    config: AtlasConfig, connection: sqlite3.Connection
) -> None:
    IngestPipeline(config, connection).run()
    gone = config.sources[0].model_copy(update={"name": "gone", "repo": "does-not-exist"})
    config.sources = [gone, *config.sources]
    config.links = {"xsoar": {"ZscalerZPA": "Okta"}}
    report = IngestPipeline(config, connection).run()
    assert report.failed_sources == ["gone"] and "not found" in report.failures[0]
    assert report.counters["units_skipped"] == 3 and _products(connection)["Zscaler ZPA"] == "Okta"
    run = connection.execute("SELECT status, failures FROM runs ORDER BY id DESC").fetchone()
    assert run["status"] == "partial" and "gone" in json.loads(run["failures"])[0]


@pytest.mark.parametrize("known_names", [True, False])
def test_products_added_in_the_ui_take_indexed_integrations_only_by_a_link(
    config: AtlasConfig, connection: sqlite3.Connection, packs: Path, known_names: bool
) -> None:
    IngestPipeline(config, connection).run()
    if not known_names:
        connection.execute("UPDATE integration_units SET raw_names = NULL")
        connection.commit()
    config.base_products = list(config.products)
    config.products = [*config.products, ProductConfig(name="Vaults", aliases=["vault"])]
    IngestPipeline(config, connection).run(force=True)
    assert _products(connection)["Acme Vault"] == "Acme Vault"

    (packs / "Packs" / "New").mkdir()
    (packs / "Packs" / "New" / "pack_metadata.json").write_text(xsoar_pack("New Vault"))
    IngestPipeline(config, connection).run()
    assert _products(connection)["New Vault"] == "Vaults"  # new integrations still match by name


def test_link_to_an_unconfigured_product_stays_in_review(
    config: AtlasConfig, connection: sqlite3.Connection
) -> None:
    config.links = {"xsoar": {"Acme": "Acme Vault"}}
    IngestPipeline(config, connection).run()
    row = connection.execute(
        "SELECT needs_review FROM products WHERE canonical_name = 'Acme Vault'"
    ).fetchone()
    assert row["needs_review"] == 1


def test_git_never_waits_for_input(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}

    def fake_run(*_args: object, **kwargs: object) -> None:
        seen.update(kwargs)
        raise subprocess.TimeoutExpired("git", 1)

    monkeypatch.setattr(acquire_module.subprocess, "run", fake_run)
    with pytest.raises(AcquireError, match="took longer"):
        acquire_module._git("fetch")
    assert seen["env"]["GIT_TERMINAL_PROMPT"] == "0" and seen["env"]["GCM_INTERACTIVE"] == "never"
    assert seen["stdin"] == subprocess.DEVNULL and seen["timeout"]
