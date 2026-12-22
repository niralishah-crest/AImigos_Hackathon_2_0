from datetime import date

import pytest

from atlas.analytics.priority import _months_before, compute_priorities, refresh_priorities
from atlas.config import VendorDocsConfig
from atlas.licensing.collector import LicenceCollector, bucket_tier, chunk_text, html_to_text
from atlas.llm.client import LLMClient
from atlas.store import repository
from tests.fakes import FakeSDK, json_response

PAGE = """<html><head><title>x</title><style>.a{}</style></head><body>
<h1>Acme Falcon pricing</h1>
<p>Falcon Go includes next-gen antivirus.</p>
<p>Falcon Insight adds network containment of hosts.</p>
<script>var tracking = 1;</script>
</body></html>"""


def test_priorities_are_weighted_and_banded(ingested) -> None:
    config, db_path = ingested
    connection = repository.connect(db_path)
    rows = compute_priorities(connection, config.priority, today=date(2024, 6, 1))
    assert rows, "every implemented taxonomy id is ranked for the product"
    weights = config.priority.weights
    for row in rows:
        expected = (
            weights["prevalence"] * row.prevalence
            + weights["momentum"] * row.momentum
            + weights["licence_accessibility"] * row.licence_accessibility
            + weights["foundation"] * row.foundation
            + weights["gap"] * row.gap
        )
        assert row.score == pytest.approx(expected, abs=1e-3)
        assert row.band == config.priority.band(row.score)
        assert row.implemented and row.prevalence == 1.0 and row.gap == 0.0  # single product: no peers
    isolate = next(row for row in rows if row.taxonomy_id == "isolate_host")
    assert isolate.foundation == 0.5
    assert "prevalence 1.00 (1/1 products)" in isolate.explanation
    assert refresh_priorities(connection, config.priority) == len(rows)
    assert connection.execute(
        "SELECT COUNT(*) FROM v_priority_scores WHERE product = 'CrowdStrike Falcon'"
    ).fetchone()[0] == len(rows)


def test_months_before() -> None:
    assert _months_before(date(2026, 3, 31), 24) == "2024-03-28"
    assert _months_before(date(2026, 1, 15), 1) == "2025-12-15"


def test_html_to_text_and_chunks() -> None:
    text = html_to_text(PAGE)
    assert "Falcon Insight adds network containment of hosts." in text
    assert "tracking" not in text and ".a{}" not in text
    assert all(len(chunk) <= 50 for chunk in chunk_text("word " * 100, size=50))


def test_tier_buckets() -> None:
    buckets = {"trial": ["free trial", "trial"], "nfr": ["nfr"], "licensed": ["enterprise", "insight"]}
    assert bucket_tier("Falcon Insight", buckets) == "licensed"
    assert bucket_tier("15-day Free Trial", buckets) == "trial"
    assert bucket_tier("Partner NFR", buckets) == "nfr"
    assert bucket_tier("Falcon Go", buckets) == "unknown"


def test_licence_collector_verifies_quotes_and_skips_unchanged(ingested) -> None:
    config, db_path = ingested
    config.vendor_docs = VendorDocsConfig(
        tier_buckets={"licensed": ["insight"], "trial": ["trial"]},
        vendor_docs=[{"product": "CrowdStrike Falcon", "urls": ["https://vendor.example/pricing"]}],
    )
    connection = repository.connect(db_path)
    run_id = repository.start_run(connection, "collect_licences", [])
    features = {
        "features": [
            {
                "vendor_tier": "Falcon Insight",
                "feature": "Network containment",
                "taxonomy_id": "isolate_host",
                "quote": "Falcon Insight adds network containment of hosts.",
            },
            {
                "vendor_tier": "Falcon Go",
                "feature": "Made up",
                "taxonomy_id": None,
                "quote": "Not on the page.",
            },
        ]
    }
    sdk = FakeSDK([json_response(features)])
    llm = LLMClient(config.llm, connection, run_id, sdk)
    counters = LicenceCollector(config, connection, llm, fetch=lambda url: PAGE).run()
    assert counters["pages_stored"] == 1 and counters["features_added"] == 1
    assert counters["features_dropped_unverified"] == 1
    row = connection.execute("SELECT tier, vendor_tier, taxonomy_id FROM product_licence_features").fetchone()
    assert tuple(row) == ("licensed", "Falcon Insight", "isolate_host")
    assert (
        connection.execute(
            "SELECT COUNT(*) FROM v_licence_matrix WHERE source_kind = 'vendor documentation'"
        ).fetchone()[0]
        == 1
    )

    again = LicenceCollector(config, connection, llm, fetch=lambda url: PAGE).run()
    assert again["pages_unchanged"] == 1 and len(sdk.calls) == 1

    refresh_priorities(connection, config.priority)
    accessibility = connection.execute(
        "SELECT licence_accessibility FROM priority_scores WHERE taxonomy_id = 'isolate_host'"
    ).fetchone()[0]
    assert accessibility == config.priority.licence_scores["licensed"]
