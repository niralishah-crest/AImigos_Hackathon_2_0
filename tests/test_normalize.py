import pytest

from atlas.config import AtlasConfig
from atlas.normalize.endpoints import normalise_auth_type, split_endpoint
from atlas.normalize.products import ProductResolver
from atlas.normalize.use_cases import UseCaseClassifier


@pytest.mark.parametrize(
    ("raw", "host", "path"),
    [
        ("https://{{domainname}}/api/v1/logs?limit=1000", None, "/api/v1/logs"),
        (
            "[[concat(parameters('managementUrl'), '/web/api/','v2.1', '/', 'activities')]",
            None,
            "/web/api/v2.1/activities",
        ),
        (
            "@{variables('base')}/devices/entities/devices-actions/v2?action_name=contain",
            None,
            "/devices/entities/devices-actions/v2",
        ),
        ("https://API.Acme.example/users/12345/sessions", "api.acme.example", "/users/{id}/sessions"),
        ("/api/v1/users/{userId}/lifecycle/suspend", None, "/api/v1/users/{id}/lifecycle/suspend"),
    ],
)
def test_split_endpoint(raw: str, host: str | None, path: str) -> None:
    assert split_endpoint(raw) == (host, path)


@pytest.mark.parametrize(
    ("raw_name", "canonical", "method"),
    [
        ("Okta", "Okta", "exact"),
        ("Falcon", "CrowdStrike Falcon", "exact"),
        ("CrowdStrike Falcon Endpoint Protection", "CrowdStrike Falcon", "exact"),
        ("CrowdStrike Falcon Data Replicator", "CrowdStrike Falcon", "contains"),
        ("CrowdStrike", "CrowdStrike Falcon", "exact"),
        ("CrowdStrikeFalcon Intel", "CrowdStrike Falcon", "contains"),
        # FalconForce's detection pack, not a CrowdStrike product.
        ("FalconFriday", "FalconFriday", "unresolved"),
        ("SentinelOne Singularity", "SentinelOne", "exact"),
        ("Sentinal One", "SentinelOne", "fuzzy"),
        ("CofenseTriage", "Cofense Triage", "exact"),
        ("CofenseIntelligence", "Cofense Intelligence", "exact"),
        ("Tenable App", "Tenable Vulnerability Management", "exact"),
        ("ExtraHop Reveal(x)", "ExtraHop RevealX", "exact"),
        ("Infoblox NIOS", "Infoblox NIOS", "exact"),
        ("Infoblox Cloud Data Connector", "Infoblox Threat Defense", "contains"),
        ("VMware Carbon Black Cloud", "VMware Carbon Black Cloud", "exact"),
        ("Google Threat Intelligence", "Google Threat Intelligence", "exact"),
        ("Totally Unknown Vendor", "Totally Unknown Vendor", "unresolved"),
    ],
)
def test_product_resolution(atlas_config: AtlasConfig, raw_name: str, canonical: str, method: str) -> None:
    match = ProductResolver(atlas_config.products).resolve(raw_name)
    assert (match.canonical_name, match.method) == (canonical, method)


def test_resolve_first_prefers_a_known_product(atlas_config: AtlasConfig) -> None:
    match = ProductResolver(atlas_config.products).resolve_first(["Acme Suite", "CrowdStrike"])
    assert match.canonical_name == "CrowdStrike Falcon"


@pytest.mark.parametrize(
    ("kind", "text", "expected"),
    [
        ("playbook", "Isolate endpoint - Crowdstrike", "isolate_host"),
        ("playbook", "CrowdStrike_ContainHost", "isolate_host"),
        ("connector_action", "Suspend User", "disable_user"),
        ("connector_action", "Unsuspend User", "soar_action"),
        ("connector_action", "Expire Password", "reset_credentials"),
        ("data_connector", "SentinelOneThreats_CL", "ingest_alerts"),
        ("data_connector", "CrowdStrike Falcon Data Replicator Auth Events", "ingest_endpoint_telemetry"),
        ("analytic_rule", "Anything at all", "detection_rule"),
    ],
)
def test_use_case_classification(atlas_config: AtlasConfig, kind: str, text: str, expected: str) -> None:
    assert UseCaseClassifier(atlas_config.use_cases).classify(kind, text) == expected


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        ("apiKey", "APIKey"),
        ("APIKey", "APIKey"),
        ("api_key", "APIKey"),
        ("oauth2", "OAuth2"),
        ("OAuth2", "OAuth2"),
        ("basic", "Basic"),
        ("ManagedServiceIdentity", "ManagedServiceIdentity"),
        ("Bearer token", "Bearer"),
        ("JwtToken", "JwtToken"),
        (None, None),
    ],
)
def test_auth_type_normalisation(raw: str | None, canonical: str | None) -> None:
    assert normalise_auth_type(raw) == canonical


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Contain host - Acme", "isolate_host"),
        ("Network containment of a device", "isolate_host"),
        ("sentinelone-disconnect-agent Disconnects agents from the network.", "isolate_host"),
        ("quarantine device", "isolate_host"),
        ("Isolate/Remediate Hosts", "isolate_host"),
        ("Contain and isolate a workload", "isolate_host"),
        ("Automates response actions - machine isolation and tagging", "isolate_host"),
        ("report-ignore: report and all contained IOCs will not match future events", "soar_action"),
        ("Retrieves attachments; for reported mails that contain attachments", "soar_action"),
        ("list files: List all quarantined files", "soar_action"),
        ("Mitigate threats such as kill, quarantine or remediate", "soar_action"),
        ("Walks through the stages containment, investigation and prevention", "soar_action"),
        ("Fields that contain host details", "soar_action"),
        ("disconnect: Disconnect a private session", "soar_action"),
        ("ban hash", "block_hash"),
        ("Banned file hashes are added to the policy", "block_hash"),
        ("Bank file export", "soar_action"),
        # Undoing the isolation is a different action.
        ("unquarantine device", "soar_action"),
        ("lift-host-containment Lifts containment on the host", "soar_action"),
        ("Release a machine from isolation", "soar_action"),
        ("FileScan Blob Enrichment reads files from a storage container", "enrich_indicator"),
        ("List permissions: the response contains the permission list", "soar_action"),
    ],
)
def test_isolate_host_ignores_container_and_contains(
    atlas_config: AtlasConfig, text: str, expected: str
) -> None:
    assert UseCaseClassifier(atlas_config.use_cases).classify("playbook", text, None) == expected


@pytest.mark.parametrize(
    ("raw_name", "expected", "method"),
    [
        ("CrowdStrikeFalcon", "CrowdStrike Falcon", "contains"),
        ("CorelightZeek", "Corelight", "contains"),
        ("CarbonBlackDefense", "VMware Carbon Black Cloud", "contains"),
        ("sentinel_one", "SentinelOne", "exact"),
        ("Oktapus", "Oktapus", "unresolved"),
    ],
)
def test_names_written_without_spaces_resolve(atlas_config: AtlasConfig, raw_name, expected, method) -> None:
    match = ProductResolver(atlas_config.products).resolve(raw_name)
    assert (match.canonical_name, match.method) == (expected, method)
