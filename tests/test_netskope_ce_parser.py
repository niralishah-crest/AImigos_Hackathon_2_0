import shutil
from pathlib import Path

import pytest

from atlas.models import ParsedIntegration
from atlas.parsers.base import ParseError, UnitContext
from atlas.parsers.netskope_ce import NetskopeCePluginParser, product_from_folder

FIXTURE_REPO = Path(__file__).parent / "fixtures" / "netskope_ce_repo"


@pytest.fixture
def netskope_repo(tmp_path: Path) -> Path:
    target = tmp_path / "netskope_ce_repo"
    shutil.copytree(FIXTURE_REPO, target)
    return target


def _parse(repo: Path, plugin: str) -> ParsedIntegration:
    return NetskopeCePluginParser().parse(UnitContext(repo_root=repo, unit_dir=repo / plugin))


def _endpoint(parsed: ParsedIntegration, method: str, path: str):
    return next(e for e in parsed.endpoints if (e.method, e.path_normalized) == (method, path))


def _use_case(parsed: ParsedIntegration, name: str):
    return next(u for u in parsed.use_cases if u.native_name == name)


def _paths(parsed: ParsedIntegration, indexes: list[int]) -> set[tuple[str | None, str]]:
    return {(parsed.endpoints[i].method, parsed.endpoints[i].path_normalized) for i in indexes}


# Metadata ---------------------------------------------------------------------


def test_manifest_metadata() -> None:
    parsed = _parse(FIXTURE_REPO, "okta_ztre")
    assert (parsed.name, parsed.version, parsed.support_tier) == ("Okta (CRE)", "1.1.0", "Netskope")
    assert parsed.raw_product_names == ["Okta"]
    assert "Cloud Risk Exchange (CRE)" in parsed.description
    assert parsed.evidence[0].file_path == "okta_ztre/manifest.json"


def test_module_and_product_names() -> None:
    parsed = _parse(FIXTURE_REPO, "crowdstrike")
    assert "Cloud Threat Exchange (CTE)" in parsed.description
    assert product_from_folder("armis_centrix_ztre") == "armis centrix"
    assert product_from_folder("mimecast_cre") == "mimecast"


def test_missing_manifest_raises(tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    with pytest.raises(ParseError):
        NetskopeCePluginParser().parse(UnitContext(repo_root=tmp_path, unit_dir=tmp_path / "empty"))


# Risk Exchange: entities and actions ------------------------------------------


def test_entities_become_data_connectors_linked_by_branch() -> None:
    parsed = _parse(FIXTURE_REPO, "okta_ztre")
    users = _use_case(parsed, "Fetch Users")
    apps = _use_case(parsed, "Fetch Applications")
    assert users.content_kind == apps.content_kind == "data_connector"
    assert "risk scores" in users.classification_text
    assert _paths(parsed, users.endpoint_indexes) == {
        ("GET", "/api/v1/users"),
        ("GET", "/api/v1/users/{id}/risk"),
    }
    assert _paths(parsed, apps.endpoint_indexes) == {("GET", "/api/v1/apps")}


def test_actions_skip_no_action_and_link_branches() -> None:
    parsed = _parse(FIXTURE_REPO, "okta_ztre")
    actions = [u for u in parsed.use_cases if u.content_kind == "connector_action"]
    assert [a.native_name for a in actions] == ["Add to group", "Remove from group"]
    assert actions[0].classification_text == "Add to group"
    assert _paths(parsed, actions[0].endpoint_indexes) == {("PUT", "/api/v1/groups/{id}/users/{id}")}
    assert _paths(parsed, actions[1].endpoint_indexes) == {("DELETE", "/api/v1/groups/{id}/users/{id}")}
    assert actions[0].evidence[0].quote == 'ActionWithoutParams(label="Add to group", value="add"),'
    assert parsed.gaps == []


def test_endpoint_behaviour_and_evidence() -> None:
    parsed = _parse(FIXTURE_REPO, "okta_ztre")
    users = _endpoint(parsed, "GET", "/api/v1/users")
    assert users.path_raw == "{base_url}/api/v1/users"
    assert (users.auth_type, users.pagination) == ("APIKey", "LinkHeader")
    assert (users.has_retry, users.retry_count, users.backoff) == (True, 4, "fixed 60s")
    assert users.rate_limit_handling == "HTTP 429 retry honouring x-rate-limit-reset"
    assert users.logs_errors is True
    first = users.evidence[0]
    assert first.file_path == "okta_ztre/main.py"
    assert first.quote == 'url_endpoint = f"{base_url}/api/v1/users"'
    # validate() calls the same endpoint: evidence is merged, not a second endpoint
    assert any("limit=1" in (item.quote or "") for item in users.evidence)


def test_entity_field_mappings() -> None:
    parsed = _parse(FIXTURE_REPO, "okta_ztre")
    mapping = next(m for m in parsed.field_mappings if m.dst_field == "Primary Email")
    assert (mapping.src_field, mapping.target_schema, mapping.context) == (
        "profile.email",
        "Netskope CE",
        "USERS_FIELD_MAPPING",
    )
    assert mapping.evidence[0].file_path == "okta_ztre/utils/constants.py"
    assert mapping.evidence[0].quote == '"Primary Email": {"key": "profile.email"},'


def test_changelog_versions_and_use_case_chronology() -> None:
    parsed = _parse(FIXTURE_REPO, "okta_ztre")
    assert [r.version for r in parsed.releases] == ["1.0.0", "1.1.0"]
    assert _use_case(parsed, "Fetch Users").version_added == "1.1.0"
    assert _use_case(parsed, "Fetch Applications").version_added == "1.0.0"
    # mentioned only under "Fixed": not taken as the version that added the action
    assert _use_case(parsed, "Remove from group").version_added is None


def test_readme_doc_chunks() -> None:
    parsed = _parse(FIXTURE_REPO, "okta_ztre")
    titles = [chunk.title for chunk in parsed.doc_chunks]
    assert "Okta (CRE) - Description" in titles
    assert any(chunk.file_path == "okta_ztre/manifest.json" for chunk in parsed.doc_chunks)


# Threat Exchange: pull and push --------------------------------------------------


def test_pull_indicators_is_threat_intel_connector() -> None:
    parsed = _parse(FIXTURE_REPO, "crowdstrike")
    pull = _use_case(parsed, "Pull indicators")
    assert pull.content_kind == "data_connector"
    assert "threat intelligence indicators" in pull.classification_text
    assert "IOC Management" in pull.description
    assert _paths(parsed, pull.endpoint_indexes) == {
        ("GET", "/iocs/combined/indicator/v1"),
        ("POST", "/oauth2/token"),
    }
    assert pull.version_added == "1.0.0"


def test_constant_endpoints_resolve_with_format_and_defaults() -> None:
    parsed = _parse(FIXTURE_REPO, "crowdstrike")
    iocs = _endpoint(parsed, "GET", "/iocs/combined/indicator/v1")
    assert iocs.pagination == "Offset"
    assert iocs.auth_type == "OAuth2"
    assert set(iocs.backoff.split("; ")) == {"fixed 60s", "Retry-After header"}
    assert iocs.evidence[0].file_path == "crowdstrike/utils/crowdstrike_constants.py"
    # method comes from the helper's default (method: str = "GET")
    assert _endpoint(parsed, "GET", "/indicators/queries/devices/v1").path_raw == (
        "{base_url}/indicators/queries/devices/v1"
    )
    assert not any("vendored" in (e.host or "") for e in parsed.endpoints)


def test_push_actions_link_by_action_value_and_record_gaps() -> None:
    parsed = _parse(FIXTURE_REPO, "crowdstrike")
    share = _use_case(parsed, "Perform Action")
    isolate = _use_case(parsed, "Isolate/Remediate Hosts")
    tag = _use_case(parsed, "Tag Hosts")
    assert share.content_kind == isolate.content_kind == "connector_action"
    assert isolate.classification_text.startswith("Isolate/Remediate Hosts")
    assert ("POST", "/iocs/entities/indicators/v1") in _paths(parsed, share.endpoint_indexes)
    assert _paths(parsed, isolate.endpoint_indexes) == {
        ("GET", "/indicators/queries/devices/v1"),
        ("POST", "/devices/entities/devices-actions/v2"),
        ("POST", "/oauth2/token"),
    }
    assert tag.endpoint_indexes == []
    gap = next(g for g in parsed.gaps if g.use_case_index == parsed.use_cases.index(tag))
    assert gap.kind == "api_endpoints_from_code"
    assert "crowdstrike/main.py" in gap.files


def test_dated_changelog_sets_release_date() -> None:
    parsed = _parse(FIXTURE_REPO, "crowdstrike")
    release = next(r for r in parsed.releases if r.version == "2.0.0")
    assert release.release_date == "2024-03-01"
    isolate = _use_case(parsed, "Isolate/Remediate Hosts")
    assert (isolate.version_added, isolate.date_added, isolate.date_source) == (
        "2.0.0",
        "2024-03-01",
        "release_notes",
    )
    assert (parsed.first_release_date, parsed.last_release_date) == ("2024-03-01", "2024-03-01")


def test_indicator_field_mappings() -> None:
    parsed = _parse(FIXTURE_REPO, "crowdstrike")
    pairs = {(m.src_field, m.dst_field) for m in parsed.field_mappings}
    assert {
        ("value", "Indicator.value"),
        ("created_on", "Indicator.firstSeen"),
        ("description", "Indicator.comments"),
    } <= pairs


# Robustness ----------------------------------------------------------------------


def test_stub_fetch_records_is_not_a_use_case(netskope_repo: Path) -> None:
    main = netskope_repo / "okta_ztre" / "main.py"
    text = main.read_text(encoding="utf-8").replace("def get_entities", "def _unused_get_entities")
    text = text.replace(
        "    def fetch_records(self, entity: str) -> list:\n",
        '    def fetch_records(self, entity: str) -> list:\n        """Stub."""\n        return []\n\n'
        "    def _old_fetch_records(self, entity: str) -> list:\n",
    )
    main.write_text(text, encoding="utf-8")
    parsed = _parse(netskope_repo, "okta_ztre")
    assert [u.content_kind for u in parsed.use_cases] == ["connector_action", "connector_action"]


def test_unparsable_code_falls_back_to_regex_and_gap(netskope_repo: Path) -> None:
    main = netskope_repo / "okta_ztre" / "main.py"
    main.write_text(main.read_text(encoding="utf-8") + "\ndef broken(:\n", encoding="utf-8")
    parsed = _parse(netskope_repo, "okta_ztre")
    assert parsed.use_cases == []
    paths = {e.path_normalized for e in parsed.endpoints}
    assert "/api/v1/users" in paths
    assert any(g.files == ["okta_ztre/main.py"] for g in parsed.gaps)
