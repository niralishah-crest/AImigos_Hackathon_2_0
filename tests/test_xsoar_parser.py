from pathlib import Path

import pytest

from atlas.models import ParsedIntegration
from atlas.parsers.base import ParseError, UnitContext
from atlas.parsers.xsoar import XsoarPackParser, _release_lines
from atlas.parsers.xsoar_code import analyse_python

FIXTURE_REPO = Path(__file__).parent / "fixtures" / "xsoar_repo"
INTEGRATION = "Packs/SentinelOne/Integrations/SentinelOne-V2"


@pytest.fixture(scope="module")
def parsed() -> ParsedIntegration:
    unit = FIXTURE_REPO / "Packs" / "SentinelOne"
    return XsoarPackParser().parse(UnitContext(repo_root=FIXTURE_REPO, unit_dir=unit))


def _use_case(parsed: ParsedIntegration, name: str):
    return next(use_case for use_case in parsed.use_cases if use_case.native_name == name)


def test_pack_metadata(parsed: ParsedIntegration) -> None:
    assert (parsed.name, parsed.version, parsed.support_tier) == ("SentinelOne", "3.3.19", "partner")
    assert (parsed.vendor_hint, parsed.first_release_date) == ("SentinelOne", "2020-04-14")
    # The deprecated JavaScript integration is not a product name of the pack.
    assert parsed.raw_product_names == ["SentinelOne", "SentinelOne v2", "SentinelOne Event Collector"]
    assert parsed.evidence[0].file_path == "Packs/SentinelOne/pack_metadata.json"


def test_use_cases_skip_deprecated_builtin_and_test_content(parsed: ParsedIntegration) -> None:
    names = {(use_case.content_kind, use_case.native_name) for use_case in parsed.use_cases}
    assert names == {
        ("data_connector", "SentinelOne v2: fetch incidents"),
        ("connector_action", "sentinelone-get-threats"),
        ("connector_action", "sentinelone-disconnect-agent"),
        ("connector_action", "sentinelone-add-hash-to-blocklist"),
        ("data_connector", "SentinelOne Event Collector: fetch events"),
        ("connector_action", "sentinelone-get-events"),
        ("playbook", "Sentinel One - Endpoint data collection"),
        ("parser", "SentinelOne Modeling Rule"),
    }


def test_command_use_case_text_and_evidence(parsed: ParsedIntegration) -> None:
    disconnect = _use_case(parsed, "sentinelone-disconnect-agent")
    assert disconnect.classification_text.startswith("sentinelone disconnect agent Disconnects an agent")
    evidence = disconnect.evidence[0]
    assert evidence.file_path == f"{INTEGRATION}/SentinelOne-V2.yml"
    assert evidence.quote == "name: sentinelone-disconnect-agent"


def test_endpoints_carry_method_auth_retry_and_evidence(parsed: ParsedIntegration) -> None:
    by_path = {endpoint.path_normalized: endpoint for endpoint in parsed.endpoints}
    assert set(by_path) == {"/threats", "/agents/actions/disconnect", "/restrictions"}

    threats = by_path["/threats"]
    assert (threats.method, threats.auth_type, threats.pagination) == ("GET", "APIKey", "Cursor")
    # A path taken from a constant dict cites both the call and the constant's definition.
    assert [item.line_start for item in threats.evidence] == [13, 5]
    assert threats.evidence[1].quote == '"THREATS": "threats",'

    # Calls through the integration's own http_request wrapper inherit its retry settings.
    blocklist = by_path["/restrictions"]
    assert (blocklist.method, blocklist.has_retry, blocklist.retry_count) == ("POST", True, 3)
    assert blocklist.backoff == "exponential (backoff_factor=2)"
    disconnect = by_path["/agents/actions/disconnect"]
    assert disconnect.evidence[0].quote == 'endpoint_url = "agents/actions/disconnect"'
    assert disconnect.evidence[0].file_path == f"{INTEGRATION}/SentinelOne-V2.py"


def test_commands_link_to_the_endpoints_their_handlers_call(parsed: ParsedIntegration) -> None:
    def paths(name: str) -> list[str]:
        return [parsed.endpoints[i].path_normalized for i in _use_case(parsed, name).endpoint_indexes]

    assert paths("sentinelone-get-threats") == ["/threats"]
    assert paths("sentinelone-disconnect-agent") == ["/agents/actions/disconnect"]
    assert paths("sentinelone-add-hash-to-blocklist") == ["/restrictions"]
    assert paths("SentinelOne v2: fetch incidents") == ["/threats"]


def test_code_without_visible_calls_becomes_a_gap(parsed: ParsedIntegration) -> None:
    assert len(parsed.gaps) == 1
    gap = parsed.gaps[0]
    assert gap.kind == "api_endpoints_from_code"
    assert "ContentClientApiModule" in gap.detail
    assert gap.files[0].endswith("SentinelOneEventCollector/SentinelOneEventCollector.py")
    assert parsed.use_cases[gap.use_case_index].native_name == "SentinelOne Event Collector: fetch events"


def test_xdm_mappings_use_current_rule_and_resolve_aliases(parsed: ParsedIntegration) -> None:
    xdm = {m.dst_field: m for m in parsed.field_mappings if m.target_schema == "XDM"}
    assert all("SentinelOneModelingRules_2_11" in m.context for m in xdm.values())
    assert xdm["xdm.event.type"].src_field == "eventType"
    assert xdm["xdm.event.type"].transform is None
    assert xdm["xdm.source.ipv4"].src_field == "data.ipAddress"
    assert xdm["xdm.source.user.username"].src_field == "data.byUser"
    assert xdm["xdm.source.host.os_family"].src_field == "data.osType"
    assert xdm["xdm.source.ipv4"].evidence[0].quote == "xdm.source.ipv4 = data_ipAddress,"


def test_classifier_mapper_fields(parsed: ParsedIntegration) -> None:
    incident = {
        (m.src_field, m.dst_field) for m in parsed.field_mappings if m.target_schema == "XSOAR incident"
    }
    assert incident == {("threatInfo.threatName", "Threat Name"), ("agentRealtimeInfo.agentId", "Agent ID")}


def test_releases_and_chronology(parsed: ParsedIntegration) -> None:
    assert [(r.version, r.release_date) for r in parsed.releases] == [
        ("1.0.0", "2020-04-14"),
        ("1.0.1", None),
        ("1.1.0", None),
        ("2.0.0", None),
    ]
    assert "Dropped support for API version 2.0." in parsed.releases[-1].notes

    disconnect = _use_case(parsed, "sentinelone-disconnect-agent")
    assert (disconnect.version_added, disconnect.date_added) == ("1.1.0", None)
    assert disconnect.evidence[-1].quote == "- ***sentinelone-disconnect-agent***"

    # Only mentioned as fixed/improved, never as added: weakly dated to the pack's creation.
    threats = _use_case(parsed, "sentinelone-get-threats")
    assert (threats.version_added, threats.date_added, threats.date_source) == (
        None,
        "2020-04-14",
        "pack_first_release",
    )
    collector = _use_case(parsed, "SentinelOne Event Collector: fetch events")
    assert collector.version_added == "2.0.0"
    assert _use_case(parsed, "SentinelOne Modeling Rule").version_added == "2.0.0"


def test_release_lines_only_flag_nested_items_under_added_intro() -> None:
    text = "- Added the following commands:\n  - ***a-cmd***\n- Improved the ***b-cmd*** command.\n"
    assert [line.added for line in _release_lines(text)] == [True, True, False]


def test_licence_and_docs(parsed: ParsedIntegration) -> None:
    assert [(licence.tier, licence.evidence[0].line_start) for licence in parsed.licences] == [
        ("licensed", 5)
    ]
    titles = {chunk.title for chunk in parsed.doc_chunks}
    assert {"SentinelOne pack", "SentinelOne README", "SentinelOne - SentinelOne-V2 README"} <= titles


def test_missing_metadata_raises(tmp_path: Path) -> None:
    unit = tmp_path / "Packs" / "Empty"
    unit.mkdir(parents=True)
    with pytest.raises(ParseError):
        XsoarPackParser().parse(UnitContext(repo_root=tmp_path, unit_dir=unit))


def test_code_analysis_resolves_wrappers_fstrings_and_if_dispatch() -> None:
    source = """
API = "/api/v2"

def http_request(method, url_suffix, params=None):
    return requests.request(method, BASE + url_suffix, params=params)

def get_device(device_id):
    return http_request("GET", f"{API}/devices/{device_id}")

def main():
    command = demisto.command()
    if command == f"{PREFIX}-get-device":
        get_device(1)

PREFIX = "acme"
"""
    analysis = analyse_python(source, ["acme-get-device"])
    assert analysis is not None
    assert "http_request" in analysis.wrappers
    calls = analysis.reachable_calls(analysis.dispatch["acme-get-device"])
    assert [(call.method, call.path) for call in calls] == [("GET", "/api/v2/devices/{param}")]
    assert analyse_python("def broken(:", []) is None


def _calls(source: str) -> dict:
    return {call.path: call for call in analyse_python(source, []).calls}


RETRY_POLICY_CLIENT = """
class Config:
    ATTEMPTS = {attempts}

class Client(ContentClient):
    def __init__(self, url):
        policy = RetryPolicy(max_attempts=Config.ATTEMPTS, max_delay=30.0)
        super().__init__(base_url=url, retry_policy=policy)

    def logs(self):
        return self._http_request(method="GET", url_suffix="/api/v1/logs")

class Other(BaseClient):
    def users(self):
        return self._http_request(method="GET", url_suffix="/api/v1/users")
"""


def test_retry_policy_of_the_client_applies_to_its_calls() -> None:
    calls = _calls(RETRY_POLICY_CLIENT.format(attempts=4))
    logs = calls["/api/v1/logs"]
    # max_attempts counts the first call too, so 4 attempts are 3 retries.
    assert (logs.retry.has_retry, logs.retry.retry_count) == (True, 3)
    assert "4 attempts in total" in logs.retry.backoff
    assert 3 in logs.lines  # cites the setting
    assert calls["/api/v1/users"].retry.has_retry is None


def test_retry_policy_with_one_attempt_means_no_retry() -> None:
    logs = _calls(RETRY_POLICY_CLIENT.format(attempts=1))["/api/v1/logs"]
    assert (logs.retry.has_retry, logs.retry.retry_count) == (False, 0)


def test_retry_count_is_resolved_from_constants() -> None:
    calls = _calls(
        "MAX_RETRIES = 4\nBACKOFF = 7.5\nclass Client(BaseClient):\n"
        "    def get(self):\n"
        "        return self._http_request('GET', '/v1/hosts', retries=MAX_RETRIES, backoff_factor=BACKOFF)\n"
    )
    retry = calls["/v1/hosts"].retry
    assert (retry.has_retry, retry.retry_count, retry.backoff) == (
        True,
        4,
        "exponential (backoff_factor=7.5)",
    )


def test_hand_written_retry_loop_is_detected() -> None:
    calls = _calls(
        "class Client(BaseClient):\n"
        "    def get(self, max_retries=3):\n"
        "        retry_count = 0\n"
        "        while retry_count <= max_retries:\n"
        "            try:\n"
        "                return self._http_request('GET', '/v1/events')\n"
        "            except DemistoException:\n"
        "                retry_count += 1\n"
        "    def pages(self):\n"
        "        while cursor:\n"
        "            self._http_request('GET', '/v1/pages')\n"
    )
    assert calls["/v1/events"].retry.has_retry is True
    assert calls["/v1/pages"].retry.has_retry is None
