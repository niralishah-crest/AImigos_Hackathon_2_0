"""Datadog and Splunkbase parsers, Splunkbase filtering, cone checkouts and the per-source citation links."""

import json
from pathlib import Path

import pytest

from atlas.config import SourceConfig
from atlas.models import Evidence
from atlas.parsers.base import UnitContext
from atlas.parsers.datadog import DatadogIntegrationParser
from atlas.parsers.splunkbase import SplunkbaseAppParser
from atlas.pipeline.acquire import AcquireError, cone_folders, splunkbase_matches
from atlas.store.repository import make_linker

DATADOG_PIPELINE = """\
id: acme
pipeline:
  type: pipeline
  name: Acme Cloud
  filter:
    query: source:acme
  processors:
    - type: pipeline
      name: Alerts
      filter:
        query: service:alerts
      processors:
        - type: attribute-remapper
          name: Map `device_username` to `usr.name`
          sources:
            - device_username
          target: usr.name
    - type: pipeline
      name: Check `timestamp` is greater
      filter:
        query: "@timestamp_difference:>=0"
      processors: []
    - type: pipeline
      name: Auth Events
      filter:
        query: service:auth-events
      processors:
        - type: attribute-remapper
          sources:
            - auth_user_id
            - user_id
          target: usr.id
"""


@pytest.fixture
def datadog_unit(tmp_path: Path) -> UnitContext:
    unit = tmp_path / "acme_cloud"
    (unit / "assets" / "logs").mkdir(parents=True)
    (unit / "assets" / "dashboards").mkdir()
    (unit / "manifest.json").write_text(
        json.dumps(
            {
                "app_id": "acme_cloud",
                "tile": {"title": "Acme Cloud", "description": "Gain insights into Acme events."},
                "author": {"name": "Datadog"},
                "assets": {"integration": {"source_type_name": "Acme Cloud"}},
            },
            indent=2,
        )
    )
    (unit / "assets" / "logs" / "acme.yaml").write_text(DATADOG_PIPELINE)
    (unit / "assets" / "logs" / "acme_tests.yaml").write_text("tests: []\n")
    (unit / "assets" / "dashboards" / "overview.json").write_text(
        json.dumps({"title": "Acme - Overview"}, indent=2)
    )
    (unit / "CHANGELOG.md").write_text(
        "# CHANGELOG\n\n## 1.1.0 / 2025-08-01\n\n***Added***:\n\n* Auth events\n\n"
        "## 1.0.0 / 2025-06-20\n\n***Added***:\n\n* Initial Release\n"
    )
    (unit / "README.md").write_text("## Overview\nAcme Cloud logs.\n")
    return UnitContext(repo_root=tmp_path, unit_dir=unit)


def test_datadog_use_cases_skip_computed_sub_pipelines(datadog_unit: UnitContext) -> None:
    parsed = DatadogIntegrationParser().parse(datadog_unit)
    assert parsed.name == "Acme Cloud"
    assert parsed.version == "1.1.0"
    assert parsed.first_release_date == "2025-06-20"
    assert [(u.native_name, u.content_kind) for u in parsed.use_cases] == [
        ("Alerts", "data_connector"),
        ("Auth Events", "data_connector"),
        ("Acme - Overview", "workbook"),
    ]
    assert all(
        u.version_added == "1.0.0" and u.date_source == "integration_first_release" for u in parsed.use_cases
    )


def test_datadog_remappers_cite_their_target_line(datadog_unit: UnitContext) -> None:
    mappings = DatadogIntegrationParser().parse(datadog_unit).field_mappings
    assert [(m.src_field, m.dst_field, m.context) for m in mappings] == [
        ("device_username", "usr.name", "Alerts"),
        ("auth_user_id", "usr.id", "Auth Events"),
        ("user_id", "usr.id", "Auth Events"),
    ]
    evidence = mappings[0].evidence[0]
    assert evidence.file_path == "acme_cloud/assets/logs/acme.yaml"
    assert evidence.quote == "target: usr.name"
    assert DATADOG_PIPELINE.splitlines()[evidence.line_start - 1].strip() == "target: usr.name"


def test_datadog_releases_are_dated(datadog_unit: UnitContext) -> None:
    releases = DatadogIntegrationParser().parse(datadog_unit).releases
    assert [(r.version, r.release_date) for r in releases] == [
        ("1.0.0", "2025-06-20"),
        ("1.1.0", "2025-08-01"),
    ]
    assert releases[1].notes == "Auth events"


SPLUNKBASE_APP = {
    "uid": 5082,
    "appid": "TA-crowdstrike-falcon-event-streams",
    "title": "CrowdStrike Falcon Event Streams Technical Add-On",
    "type": "addon",
    "description": "Collects detection events from the CrowdStrike Falcon Event Streams API.",
    "created_by": {"display_name": "CrowdStrike"},
    "matched_query": "crowdstrike",
    "releases": [
        {
            "title": "3.1.0",
            "published_time": "2024-02-01T10:00:00+00:00",
            "notes": "<p>Fixed &amp; improved</p>",
        },
        {"title": "1.0.0", "published_time": "2020-07-15T10:00:00+00:00", "notes": ""},
    ],
}


def test_splunkbase_app_becomes_one_dated_use_case(tmp_path: Path) -> None:
    unit = tmp_path / "5082"
    unit.mkdir()
    (unit / "app.json").write_text(json.dumps(SPLUNKBASE_APP, indent=2))
    parsed = SplunkbaseAppParser().parse(UnitContext(repo_root=tmp_path, unit_dir=unit))
    assert parsed.version == "3.1.0"
    assert parsed.first_release_date == "2020-07-15"
    assert parsed.support_tier == "Built by CrowdStrike"
    assert parsed.raw_product_names == [SPLUNKBASE_APP["title"], "crowdstrike"]
    [use_case] = parsed.use_cases
    assert use_case.content_kind == "data_connector"
    assert (use_case.version_added, use_case.date_added, use_case.date_source) == (
        "1.0.0",
        "2020-07-15",
        "catalog_release",
    )
    assert parsed.releases[1].notes == "Fixed & improved"
    assert parsed.releases[1].evidence[0].quote == '"title": "3.1.0",'


@pytest.mark.parametrize(
    ("app", "expected"),
    [
        ({"title": "Splunk Add-on for Okta Identity Cloud", "appid": "x", "type": "addon"}, True),
        ({"title": "Some App", "appid": "TA-okta-sso", "type": "addon"}, True),
        ({"title": "Oktapus Dashboards", "appid": "x", "type": "addon"}, False),
        ({"title": "Okta App", "appid": "x", "type": "app"}, False),
        ({"title": "Okta Add-on", "appid": "x", "type": "addon", "is_archived": True}, False),
    ],
)
def test_splunkbase_matches_whole_words_and_types(app: dict, expected: bool) -> None:
    assert splunkbase_matches(app, "okta", ["addon"]) is expected


def test_cone_folders_need_explicit_names() -> None:
    base = {"name": "e", "platform": "Elastic", "platform_category": "SIEM", "repo": "r", "parser": "p"}
    source = SourceConfig(**base, units_root="packages", include=["okta", "crowdstrike"], sparse_cone=True)
    assert cone_folders(source) == ["packages/okta", "packages/crowdstrike"]
    with pytest.raises(AcquireError):
        cone_folders(SourceConfig(**base, units_root="packages", include=["ok*"], sparse_cone=True))


def test_linkers_per_source_type() -> None:
    base = {"name": "s", "platform": "P", "platform_category": "SOAR", "parser": "p"}
    evidence = Evidence(file_path="okta/okta_connector.py", line_start=12)

    soar = SourceConfig(**base, type="git_multi", repo="https://github.com/splunk-soar-connectors/")
    linker = make_linker(soar, None)
    assert (
        linker.url(evidence)
        == "https://github.com/splunk-soar-connectors/okta/blob/HEAD/okta_connector.py#L12"
    )
    assert linker.folder_url("okta") == "https://github.com/splunk-soar-connectors/okta"
    assert soar.web_url == "https://github.com/splunk-soar-connectors"

    splunkbase = SourceConfig(**base, type="splunkbase", repo="https://splunkbase.splunk.com/api/v1")
    linker = make_linker(splunkbase, None)
    assert (
        linker.url(Evidence(file_path="5082/app.json", line_start=3))
        == "https://splunkbase.splunk.com/app/5082"
    )

    git = SourceConfig(**base, repo="https://github.com/demisto/content.git")
    assert make_linker(git, "abc").url(evidence) == (
        "https://github.com/demisto/content/blob/abc/okta/okta_connector.py#L12"
    )
