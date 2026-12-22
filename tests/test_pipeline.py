import sqlite3
from pathlib import Path

import pytest

from atlas.config import AtlasConfig
from atlas.pipeline.runner import IngestPipeline
from atlas.store import repository


@pytest.fixture
def connection(tmp_path: Path) -> sqlite3.Connection:
    connection = repository.connect(tmp_path / "atlas.db")
    yield connection
    connection.close()


def _scalar(connection: sqlite3.Connection, query: str) -> object:
    return connection.execute(query).fetchone()[0]


def test_ingest_populates_store(atlas_config: AtlasConfig, connection: sqlite3.Connection) -> None:
    report = IngestPipeline(atlas_config, connection).run()

    assert report.counters["units_changed"] == 1
    assert _scalar(connection, "SELECT COUNT(*) FROM integrations") == 1
    assert (
        _scalar(
            connection,
            "SELECT p.canonical_name FROM products p JOIN integration_products ip ON ip.product_id = p.id",
        )
        == "CrowdStrike Falcon"
    )
    assert (
        _scalar(
            connection,
            "SELECT COUNT(*) FROM v_use_case_endpoints WHERE taxonomy_id = 'isolate_host' "
            "AND path_normalized = '/devices/entities/devices-actions/v2'",
        )
        == 1
    )
    assert _scalar(connection, "SELECT COUNT(*) FROM api_endpoints WHERE has_retry = 0") == 2
    orphan_facts = _scalar(
        connection,
        "SELECT COUNT(*) FROM use_cases uc WHERE NOT EXISTS "
        "(SELECT 1 FROM evidence e WHERE e.fact_table = 'use_cases' AND e.fact_id = uc.id)",
    )
    assert orphan_facts == 0
    assert _scalar(connection, "SELECT COUNT(*) FROM doc_chunks_fts WHERE doc_chunks_fts MATCH 'alerts'") >= 1


def test_second_run_skips_unchanged_units(atlas_config: AtlasConfig, connection: sqlite3.Connection) -> None:
    IngestPipeline(atlas_config, connection).run()
    report = IngestPipeline(atlas_config, connection).run()
    assert report.counters["units_skipped"] == 1
    assert report.counters["units_changed"] == 0


def test_excluded_files_do_not_trigger_reprocessing(
    atlas_config: AtlasConfig, connection: sqlite3.Connection, sentinel_repo: Path
) -> None:
    IngestPipeline(atlas_config, connection).run()
    (sentinel_repo / "Solutions" / "Acme Falcon" / "Package" / "2.0.0.zip").write_text("new package")
    assert IngestPipeline(atlas_config, connection).run().counters["units_skipped"] == 1


def test_changed_unit_is_replaced_atomically(
    atlas_config: AtlasConfig, connection: sqlite3.Connection, sentinel_repo: Path
) -> None:
    IngestPipeline(atlas_config, connection).run()
    new_solution = sentinel_repo / "Solutions" / "Second Okta"
    (new_solution / "Data").mkdir(parents=True)
    (new_solution / "Data" / "Solution_Okta.json").write_text(
        '{"Name": "Okta Single Sign-On", "Version": "1.0.0"}'
    )
    rule = sentinel_repo / "Solutions" / "Acme Falcon" / "Analytic Rules" / "CriticalAlert.yaml"
    rule.write_text(rule.read_text().replace("Critical Acme alert", "Renamed Acme alert"))

    report = IngestPipeline(atlas_config, connection).run()

    assert report.counters["units_changed"] == 2
    assert _scalar(connection, "SELECT COUNT(*) FROM integrations") == 2
    assert (
        _scalar(connection, "SELECT COUNT(*) FROM use_cases WHERE native_name = 'Critical Acme alert'") == 0
    )
    assert _scalar(connection, "SELECT COUNT(*) FROM use_cases WHERE native_name = 'Renamed Acme alert'") == 1
    assert (
        _scalar(
            connection,
            "SELECT COUNT(*) FROM evidence e WHERE NOT EXISTS "
            "(SELECT 1 FROM integrations i WHERE i.id = e.integration_id)",
        )
        == 0
    )


def test_taxonomy_change_reprocesses_units(atlas_config: AtlasConfig, connection: sqlite3.Connection) -> None:
    IngestPipeline(atlas_config, connection).run()
    atlas_config.use_cases.fallback["analytic_rule"] = "hunting_query"
    assert IngestPipeline(atlas_config, connection).run().counters["units_changed"] == 1


def test_unresolved_product_placeholder_is_pruned_once_resolved(
    atlas_config: AtlasConfig, connection: sqlite3.Connection
) -> None:
    known_products = list(atlas_config.products)
    atlas_config.products = [p for p in known_products if p.name != "CrowdStrike Falcon"]
    IngestPipeline(atlas_config, connection).run()
    assert _scalar(connection, "SELECT COUNT(*) FROM products WHERE needs_review = 1") == 1

    atlas_config.products = known_products
    IngestPipeline(atlas_config, connection).run(force=True)
    assert _scalar(connection, "SELECT COUNT(*) FROM products WHERE needs_review = 1") == 0
