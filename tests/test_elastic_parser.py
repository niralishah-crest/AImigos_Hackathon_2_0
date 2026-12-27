from pathlib import Path

import pytest

from atlas.models import ParsedIntegration
from atlas.parsers.base import ParseError, UnitContext
from atlas.parsers.elastic import ElasticPackageParser

REPO = Path(__file__).parent / "fixtures" / "elastic_repo"
PACKAGE = "packages/acme_edr"


@pytest.fixture(scope="module")
def parsed() -> ParsedIntegration:
    return ElasticPackageParser().parse(UnitContext(repo_root=REPO, unit_dir=REPO / PACKAGE))


def _use_case(parsed: ParsedIntegration, name: str):
    return next(use_case for use_case in parsed.use_cases if use_case.native_name == name)


def test_manifest_metadata(parsed: ParsedIntegration) -> None:
    assert (parsed.name, parsed.version, parsed.support_tier) == ("Acme EDR", "1.2.0", "Partner")
    assert parsed.vendor_hint == "Acme"
    assert parsed.raw_product_names[:2] == ["Acme EDR", "acme edr"]
    assert parsed.description.startswith("Collect alerts and events")
    assert parsed.evidence[0].quote == "title: Acme EDR"


def test_subscription_and_readme_licences(parsed: ParsedIntegration) -> None:
    by_requirement = {licence.requirement: licence for licence in parsed.licences}
    subscription = by_requirement["Elastic enterprise subscription"]
    assert subscription.tier == "licensed"
    assert subscription.evidence[0].quote == "subscription: enterprise"
    readme = [licence for licence in parsed.licences if "Premium licence" in licence.requirement]
    assert len(readme) == 1 and readme[0].tier == "licensed"
    assert readme[0].evidence[0].file_path == f"{PACKAGE}/docs/README.md"
    assert len(parsed.licences) == 2  # the field table row mentioning a licence key is ignored


def test_data_streams_dashboards_and_rules_become_use_cases(parsed: ParsedIntegration) -> None:
    kinds = sorted((use_case.content_kind, use_case.native_name) for use_case in parsed.use_cases)
    assert kinds == [
        ("analytic_rule", "Acme EDR Critical Alert"),
        ("data_connector", "Acme EDR events"),
        ("data_connector", "Alerts"),
        ("data_connector", "Hosts"),
        ("data_connector", "Syslog"),
        ("workbook", "[Logs Acme EDR] Alerts Overview"),
    ]
    alerts = _use_case(parsed, "Alerts")
    assert "Collect detection alerts" in alerts.classification_text
    assert alerts.evidence[0].file_path == f"{PACKAGE}/data_stream/alert/manifest.yml"
    rule = _use_case(parsed, "Acme EDR Critical Alert")
    assert rule.description.startswith("Raises a detection")


def test_httpjson_endpoint(parsed: ParsedIntegration) -> None:
    alerts = _use_case(parsed, "Alerts")
    assert len(alerts.endpoint_indexes) == 1
    endpoint = parsed.endpoints[alerts.endpoint_indexes[0]]
    assert (endpoint.method, endpoint.host, endpoint.path_normalized) == (
        "POST",
        "api.acme-edr.com",
        "/api/v2/alerts/_search",
    )
    assert endpoint.auth_type == "Basic"
    assert endpoint.pagination == "httpjson response.pagination sets body.next_token"
    assert (endpoint.has_retry, endpoint.retry_count) == (True, 3)
    assert endpoint.backoff == "exponential (wait_min 2s, wait_max 30s)"
    assert endpoint.rate_limit_handling == "header-based (X-RateLimit-Limit, X-RateLimit-Remaining)"
    evidence = endpoint.evidence[0]
    assert evidence.file_path == f"{PACKAGE}/data_stream/alert/agent/stream/httpjson.yml.hbs"
    assert (evidence.line_start, evidence.quote) == (4, "request.url: {{url}}/api/v2/alerts/_search")


def test_cel_endpoints_skip_token_calls_and_resolve_state_paths(parsed: ParsedIntegration) -> None:
    events = _use_case(parsed, "Acme EDR events")
    endpoints = [parsed.endpoints[index] for index in events.endpoint_indexes]
    assert sorted((e.method, e.path_normalized) for e in endpoints) == [
        ("GET", "/api/v1/events"),
        ("GET", "/api/v1/events/{id}/details"),
    ]
    listing = next(e for e in endpoints if e.path_normalized == "/api/v1/events")
    assert listing.host == "events.acme.io"
    assert listing.auth_type == "OAuth2"
    assert listing.pagination == "CEL want_more loop (page token, cursor)"
    assert (listing.has_retry, listing.retry_count) == (None, None)  # not stated by the package
    assert listing.logs_errors is True
    assert listing.evidence[0].line_start == 14
    assert listing.evidence[0].quote.startswith('state.url.trim_right("/") + state.path')


def test_api_stream_without_path_reports_gap(parsed: ParsedIntegration) -> None:
    hosts_index = parsed.use_cases.index(_use_case(parsed, "Hosts"))
    assert len(parsed.gaps) == 1
    gap = parsed.gaps[0]
    assert (gap.kind, gap.use_case_index) == ("api_endpoints_from_code", hosts_index)
    assert gap.files == [f"{PACKAGE}/data_stream/host/agent/stream/cel.yml.hbs"]
    assert _use_case(parsed, "Syslog").endpoint_indexes == []


def test_pipeline_field_mappings(parsed: ParsedIntegration) -> None:
    mappings = {(m.src_field, m.dst_field): m for m in parsed.field_mappings}
    assert set(mappings) == {
        ("json.created_at", "@timestamp"),
        ("json.severity", "acme_edr.alert.severity"),
        ("json.score", "acme_edr.alert.score"),
        ("json.device.name", "host.hostname"),
        ("json.rule_name", "rule.name"),
        ("json.process_name", "process.name"),
    }
    copy = mappings[("json.device.name", "host.hostname")]
    assert (copy.transform, copy.target_schema, copy.context) == ("set", "ECS", "data_stream alert")
    assert (copy.evidence[0].line_start, copy.evidence[0].quote) == (32, "field: host.hostname")
    rename = mappings[("json.severity", "acme_edr.alert.severity")]
    assert (rename.transform, rename.target_schema) == ("rename", None)
    assert rename.evidence[0].quote == "field: json.severity"
    assert mappings[("json.created_at", "@timestamp")].transform == "date"


def test_changelog_releases_and_version_added(parsed: ParsedIntegration) -> None:
    assert [release.version for release in parsed.releases] == ["1.0.0", "1.1.0", "1.2.0"]
    assert all(release.release_date is None for release in parsed.releases)
    newest = parsed.releases[-1]
    assert newest.notes == "Add the host data stream."
    assert (newest.evidence[0].line_start, newest.evidence[0].quote) == (2, '- version: "1.2.0"')
    assert _use_case(parsed, "Hosts").version_added == "1.2.0"
    assert _use_case(parsed, "Acme EDR events").version_added == "1.1.0"
    assert _use_case(parsed, "Syslog").version_added == "1.0.0"  # never mentioned: first version


def test_readme_chunks_and_dev_folder_ignored(parsed: ParsedIntegration) -> None:
    assert parsed.doc_chunks and parsed.doc_chunks[0].file_path == f"{PACKAGE}/docs/README.md"
    files = {e.file_path for m in parsed.field_mappings for e in m.evidence}
    assert not any("_dev" in file for file in files)


def test_missing_manifest_raises(tmp_path: Path) -> None:
    unit = tmp_path / "packages" / "empty"
    unit.mkdir(parents=True)
    with pytest.raises(ParseError):
        ElasticPackageParser().parse(UnitContext(repo_root=tmp_path, unit_dir=unit))
