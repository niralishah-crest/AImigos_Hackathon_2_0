import json
from pathlib import Path

import pytest

from atlas.models import ParsedIntegration
from atlas.normalize.endpoints import split_endpoint
from atlas.parsers.base import UnitContext
from atlas.parsers.sentinel import SentinelSolutionParser, _licence_tier, is_microsoft_endpoint


def _parse(repo: Path) -> ParsedIntegration:
    unit = repo / "Solutions" / "Acme Falcon"
    return SentinelSolutionParser().parse(UnitContext(repo_root=repo, unit_dir=unit))


def test_solution_metadata(sentinel_repo: Path) -> None:
    parsed = _parse(sentinel_repo)
    assert parsed.name == "Acme Falcon"
    assert parsed.version == "2.0.0"
    assert parsed.first_release_date == "2022-06-01"
    assert parsed.raw_product_names == ["Acme Falcon", "CrowdStrike"]


def test_use_cases_exclude_xdr_duplicates(sentinel_repo: Path) -> None:
    kinds = sorted(use_case.content_kind for use_case in _parse(sentinel_repo).use_cases)
    assert kinds == [
        "analytic_rule",
        "connector_action",
        "connector_action",
        "data_connector",
        "data_connector",
        "playbook",
    ]


def test_poller_endpoints_carry_auth_paging_and_retry(sentinel_repo: Path) -> None:
    parsed = _parse(sentinel_repo)
    by_path = {endpoint.path_normalized: endpoint for endpoint in parsed.endpoints}

    alerts = by_path["/alerts/queries/alerts/v2"]
    assert (alerts.method, alerts.auth_type, alerts.pagination) == ("GET", "OAuth2", "Offset")
    assert (alerts.has_retry, alerts.retry_count) == (True, 5)
    assert alerts.rate_limit_handling == "rateLimitQPS=10"

    hosts = by_path["/devices/combined/devices/v1"]
    assert hosts.has_retry is False


def test_playbook_endpoints_skip_microsoft_connections(sentinel_repo: Path) -> None:
    parsed = _parse(sentinel_repo)
    paths = {endpoint.path_normalized for endpoint in parsed.endpoints}
    assert "/devices/entities/devices-actions/v2" in paths
    assert "/incidents/comment" not in paths

    lookup = next(e for e in parsed.endpoints if e.path_normalized == "/devices/entities/devices/v1")
    assert (lookup.host, lookup.has_retry) == ("api.acme.example", False)


def test_custom_connector_operations_become_actions(sentinel_repo: Path) -> None:
    actions = [u for u in _parse(sentinel_repo).use_cases if u.content_kind == "connector_action"]
    assert [action.native_name for action in actions] == [
        "AcmeConnector: Suspend User",
        "AcmeConnector: Unsuspend User",
    ]


def test_field_mappings_from_dcr(sentinel_repo: Path) -> None:
    mappings = {(m.src_field, m.dst_field) for m in _parse(sentinel_repo).field_mappings}
    assert ("actor.id", "OriginalUserId") in mappings
    assert ("device.hostname", "HostName") in mappings
    assert not any(dst == "Severity" for _, dst in mappings)


def test_chronology_and_licences(sentinel_repo: Path) -> None:
    parsed = _parse(sentinel_repo)
    by_name = {use_case.native_name: use_case for use_case in parsed.use_cases}

    playbook = by_name["Isolate endpoint - Acme"]
    assert (playbook.version_added, playbook.date_added, playbook.date_source) == (
        "2.0.0",
        "2024-03-15",
        "release_notes",
    )
    alerts = by_name["AcmeAlerts"]
    assert (alerts.version_added, alerts.date_source) == ("1.0.0", "release_notes")

    tiers = {licence.requirement.split(": ", 1)[1][:20]: licence.tier for licence in parsed.licences}
    assert tiers["Acme API Client"] == "licensed"


def test_every_fact_has_evidence_with_lines(sentinel_repo: Path) -> None:
    parsed = _parse(sentinel_repo)
    facts = [*parsed.use_cases, *parsed.endpoints, *parsed.field_mappings, *parsed.licences, *parsed.releases]
    assert all(fact.evidence for fact in facts)
    endpoint_evidence = [item for endpoint in parsed.endpoints for item in endpoint.evidence]
    assert all(item.line_start for item in endpoint_evidence)


def test_playbook_prerequisites_given_as_a_string(sentinel_repo: Path) -> None:
    playbook = (
        sentinel_repo / "Solutions" / "Acme Falcon" / "Playbooks" / "Acme-ContainHost" / "azuredeploy.json"
    )
    document = json.loads(playbook.read_text(encoding="utf-8"))
    document["metadata"]["prerequisites"] = "User must have a valid Acme API key"
    playbook.write_text(json.dumps(document, indent=2), encoding="utf-8")

    requirements = [licence.requirement for licence in _parse(sentinel_repo).licences]
    assert "Isolate endpoint - Acme: User must have a valid Acme API key" in requirements
    assert not any(requirement.endswith(": U") for requirement in requirements)


@pytest.mark.parametrize(
    ("text", "tier"),
    [
        ("Azure Subscription", "unknown"),
        ("Infoblox-Data-Connector-Trigger-Sync: 5.Subscription ID", "unknown"),
        ("Subscription permissions", "unknown"),
        ("deployed under the same subscription and resource group", "unknown"),
        ("Read and write permissions on your subscription", "unknown"),
        ("Event Grid topic and subscription (to send notifications)", "unknown"),
        ("requires a subscription that includes vulnerability collections", "licensed"),
        ("An Azure subscription with Owner role", "unknown"),
        ("A valid Acme subscription is required", "licensed"),
        ("Acme Falcon Insight licence", "licensed"),
    ],
)
def test_licence_tier_ignores_azure_subscription(text: str, tier: str) -> None:
    assert _licence_tier(text) == tier


@pytest.mark.parametrize(
    ("raw", "auth", "expected"),
    [
        (
            "@{concat(parameters('DataCollectionEndpointUri'), '/dataCollectionRules/', 'x', '/streams/y')}",
            None,
            True,
        ),
        ("/Incidents/Comment", None, True),
        ("/entities/host", None, True),
        (
            "https://@{variables('Manage')}.azure.com/subscriptions/@{variables('Sub')}/resourceGroups/rg",
            None,
            True,
        ),
        ("https://@{parameters('StorageAccountName')}.blob.core.windows.net/@{x}", None, True),
        ("@{concat('https://', variables('KeyVaultName'), '.vault.azure.net/secrets/token')}", None, True),
        ("https://api.example.com/v1/items", "ManagedServiceIdentity", True),
        ("/api/v3/ip_addresses/@{x}", None, False),
        ("https://api.crowdstrike.com/devices/entities/devices-actions/v2", "Raw", False),
    ],
)
def test_microsoft_endpoints_are_not_vendor_apis(raw: str, auth: str | None, expected: bool) -> None:
    host, path = split_endpoint(raw)
    assert is_microsoft_endpoint(raw, host, path, auth) is expected


def _rewrite_manifest(repo: Path, change) -> None:
    path = next((repo / "Solutions" / "Acme Falcon" / "Data").glob("Solution_*.json"))
    manifest = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(change(manifest)), encoding="utf-8")


def _prefix_paths(prefix: str):
    def change(manifest: dict) -> dict:
        for key in ("Data Connectors", "Analytic Rules", "Playbooks"):
            manifest[key] = [prefix + relative for relative in manifest.get(key) or []]
        return manifest

    return change


@pytest.mark.parametrize(
    "prefix", ["Solutions/Acme Falcon/", "Acme Falcon/", "/Acme Falcon/", "/", "solutions\\acme falcon\\"]
)
def test_manifest_paths_may_include_the_solution_folder(sentinel_repo: Path, prefix: str) -> None:
    expected = [use_case.native_name for use_case in _parse(sentinel_repo).use_cases]
    _rewrite_manifest(sentinel_repo, _prefix_paths(prefix))
    assert [use_case.native_name for use_case in _parse(sentinel_repo).use_cases] == expected


def test_manifest_section_names_may_be_spelled_differently(sentinel_repo: Path) -> None:
    expected = [use_case.native_name for use_case in _parse(sentinel_repo).use_cases]

    def change(manifest: dict) -> dict:
        manifest["AnalyticsRules"] = manifest.pop("Analytic Rules")
        manifest["DataConnectors"] = manifest.pop("Data Connectors")
        manifest["playbooks"] = manifest.pop("Playbooks")
        return manifest

    _rewrite_manifest(sentinel_repo, change)
    assert [use_case.native_name for use_case in _parse(sentinel_repo).use_cases] == expected


def test_missing_manifest_items_are_logged(sentinel_repo: Path, caplog: pytest.LogCaptureFixture) -> None:
    def change(manifest: dict) -> dict:
        manifest["Analytic Rules"].append("Analytic Rules/NotThere.yaml")
        return manifest

    _rewrite_manifest(sentinel_repo, change)
    _parse(sentinel_repo)
    assert "NotThere.yaml" in caplog.text
