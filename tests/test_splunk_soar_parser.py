from pathlib import Path

import pytest

from atlas.models import ParsedIntegration
from atlas.parsers.base import ParseError, UnitContext
from atlas.parsers.splunk_soar import SplunkSoarAppParser

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "splunk_soar_repos"


def _parse(unit: str = "okta", root: Path = FIXTURE_ROOT) -> ParsedIntegration:
    return SplunkSoarAppParser().parse(UnitContext(repo_root=root, unit_dir=root / unit))


def _use_case(parsed: ParsedIntegration, name: str):
    return next(use_case for use_case in parsed.use_cases if use_case.native_name == name)


def test_manifest_metadata() -> None:
    parsed = _parse()
    assert (parsed.name, parsed.version, parsed.support_tier, parsed.vendor_hint) == (
        "Okta",
        "3.0.0",
        "Splunk",
        "Okta",
    )
    assert parsed.raw_product_names == ["Okta"]
    assert parsed.description == "This app supports various identity management actions on Okta"
    assert parsed.evidence[0].file_path == "okta/okta.json"
    assert parsed.evidence[0].quote == '"name": "Okta",'


def test_actions_become_use_cases_and_test_connectivity_is_skipped() -> None:
    parsed = _parse()
    kinds = {use_case.native_name: use_case.content_kind for use_case in parsed.use_cases}
    assert kinds == {
        "list users": "connector_action",
        "disable user": "connector_action",
        "clear user sessions": "connector_action",
        "on poll": "data_connector",
    }
    disable = _use_case(parsed, "disable user")
    assert disable.classification_text == "disable user Disable the specified user"
    assert disable.evidence[0].quote == '"action": "disable user",'


def test_endpoints_resolve_through_constants_and_wrapper_prefix() -> None:
    parsed = _parse()
    by_key = {(endpoint.method, endpoint.path_normalized): endpoint for endpoint in parsed.endpoints}
    assert set(by_key) == {
        ("GET", "/api/v1/users"),
        ("POST", "/api/v1/users/{id}/lifecycle/suspend"),
        ("GET", "/api/v1/users/{id}"),
        ("DELETE", "/api/v1/users/{id}/sessions"),
    }
    sessions = by_key[("DELETE", "/api/v1/users/{id}/sessions")]
    cited = {(item.file_path, item.quote) for item in sessions.evidence}
    assert ("okta/okta_consts.py", 'OKTA_SESSIONS_ENDPOINT = "/users/{}/sessions"') in cited
    assert all(item.line_start for item in sessions.evidence)

    # The constant built from another constant resolves too.
    user = by_key[("GET", "/api/v1/users/{id}")]
    assert any(
        item.quote == 'OKTA_USER_ENDPOINT = OKTA_USERS_ENDPOINT + "/{user_id}"' for item in user.evidence
    )


def test_endpoint_auth_pagination_and_retry() -> None:
    parsed = _parse()
    users = next(endpoint for endpoint in parsed.endpoints if endpoint.path_normalized == "/api/v1/users")
    assert users.auth_type == "APIKey"
    assert users.pagination == "link header"
    assert (users.has_retry, users.retry_count) == (True, 3)
    assert users.rate_limit_handling == "handles HTTP 429"
    assert users.logs_errors is True
    # The literal passed down to the paginating helper is cited at the handler's call line.
    assert any("OKTA_USERS_ENDPOINT" in (item.quote or "") for item in users.evidence)


def test_actions_link_to_their_endpoints() -> None:
    parsed = _parse()
    disable = _use_case(parsed, "disable user")
    paths = sorted(parsed.endpoints[index].path_normalized for index in disable.endpoint_indexes)
    assert paths == ["/api/v1/users/{id}", "/api/v1/users/{id}/lifecycle/suspend"]
    # Test-only code under tests/ is never indexed.
    assert all("example.invalid" not in (endpoint.host or "") for endpoint in parsed.endpoints)


def test_unresolvable_handler_becomes_gap() -> None:
    parsed = _parse()
    on_poll_index = next(i for i, uc in enumerate(parsed.use_cases) if uc.native_name == "on poll")
    assert parsed.use_cases[on_poll_index].endpoint_indexes == []
    assert len(parsed.gaps) == 1
    gap = parsed.gaps[0]
    assert (gap.kind, gap.use_case_index, gap.files) == (
        "api_endpoints_from_code",
        on_poll_index,
        ["okta/okta_connector.py"],
    )


def test_release_notes_and_chronology() -> None:
    parsed = _parse()
    assert [(release.version, release.release_date) for release in parsed.releases] == [
        ("1.0.7", "2018-11-20"),
        ("2.1.0", "2021-02-24"),
        ("3.0.0", None),
    ]
    assert (parsed.first_release_date, parsed.last_release_date) == ("2018-11-20", "2021-02-24")

    sessions = _use_case(parsed, "clear user sessions")
    assert (sessions.version_added, sessions.date_added, sessions.date_source) == (
        "2.1.0",
        "2021-02-24",
        "release_notes",
    )
    assert sessions.evidence[-1].quote == "* Added a new action 'clear user sessions'"

    on_poll = _use_case(parsed, "on poll")
    assert (on_poll.version_added, on_poll.date_added) == ("3.0.0", None)
    assert on_poll.evidence[-1].file_path == "okta/release_notes/3.0.0.md"
    assert on_poll.evidence[-1].line_start == 2

    assert _use_case(parsed, "list users").version_added is None


def test_cef_field_mappings_readme_and_licence() -> None:
    parsed = _parse()
    mappings = {(m.src_field, m.dst_field) for m in parsed.field_mappings}
    assert mappings == {
        ("client.ipAddress", "sourceAddress"),
        ("actor.alternateId", "sourceUserName"),
        ("eventType", "act"),
    }
    assert all(m.target_schema == "CEF" for m in parsed.field_mappings)

    assert parsed.doc_chunks and parsed.doc_chunks[0].file_path == "okta/README.md"
    assert [(licence.tier, licence.evidence[0].line_start) for licence in parsed.licences] == [
        ("licensed", 17)
    ]


def test_missing_manifest_raises(tmp_path: Path) -> None:
    (tmp_path / "empty_app").mkdir()
    with pytest.raises(ParseError):
        _parse("empty_app", tmp_path)


def test_sdk_layout(tmp_path: Path) -> None:
    unit = tmp_path / "acmesdk"
    (unit / "src").mkdir(parents=True)
    (unit / "pyproject.toml").write_text(
        '[project]\nname = "acmesdk"\nversion = "1.2.0"\ndescription = "Acme EDR app"\n\n'
        '[tool.soar.app]\nmain_module = "src.app:app"\n',
        encoding="utf-8",
    )
    (unit / "src" / "consts.py").write_text('ACME_CONTAIN = "/devices/v1/contain"\n', encoding="utf-8")
    (unit / "src" / "app.py").write_text(
        "from soar_sdk.app import App\n"
        "from .consts import ACME_CONTAIN\n\n"
        "class Asset(BaseAsset):\n"
        "    client_id: str = AssetField(description='Client ID')\n"
        "    client_secret: str = AssetField(description='Client secret')\n\n"
        'app = App(name="Acme EDR", product_vendor="Acme", product_name="Falcon", publisher="Acme Inc")\n\n'
        "@app.test_connectivity()\n"
        "def test_connectivity(soar, asset):\n"
        '    requests.get("https://api.acme.example/ping")\n\n'
        '@app.action(description="Contain the host", action_type="contain")\n'
        "def quarantine_device(params, soar, asset):\n"
        '    return requests.post(f"https://api.acme.example{ACME_CONTAIN}")\n',
        encoding="utf-8",
    )
    parsed = _parse("acmesdk", tmp_path)
    assert (parsed.name, parsed.version, parsed.vendor_hint) == ("Acme EDR", "1.2.0", "Acme")
    assert parsed.raw_product_names == ["Falcon", "Acme Falcon", "Acme EDR"]
    assert [use_case.native_name for use_case in parsed.use_cases] == ["quarantine device"]
    endpoint = parsed.endpoints[0]
    assert (endpoint.method, endpoint.host, endpoint.path_normalized, endpoint.auth_type) == (
        "POST",
        "api.acme.example",
        "/devices/v1/contain",
        "OAuth2",
    )
    assert parsed.use_cases[0].endpoint_indexes == [0]
