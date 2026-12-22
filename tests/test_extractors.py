from atlas.parsers.kql import extract_mappings
from atlas.parsers.release_notes import parse_date, parse_release_table


def test_kql_extracts_simple_assignments_only() -> None:
    query = (
        "source | extend userId = iff(tostring(actor.id) == 'unknown', '', tostring(actor.id)) "
        "| project TimeGenerated = todatetime(published), OriginalUserId = tostring(actor.id), "
        "Flag = true, HostName = device['hostname'], Plain"
    )
    mappings = {(m.src_field, m.dst_field, m.transform) for m in extract_mappings(query)}
    assert mappings == {
        ("published", "TimeGenerated", "todatetime"),
        ("actor.id", "OriginalUserId", "tostring"),
        ("device.hostname", "HostName", None),
    }


def test_kql_bracket_quoted_root_columns() -> None:
    query = (
        "source | project TimeGenerated = datetime(1970-01-01) + totimespan(tolong(['x-cs-timestamp']) * 1sec), "
        "Date = ['date'], CsBytes = toint(['cs-bytes']), Nested = ['http-info'].host"
    )
    mappings = {(m.src_field, m.dst_field, m.transform) for m in extract_mappings(query)}
    assert mappings == {
        ("date", "Date", None),
        ("cs-bytes", "CsBytes", "toint"),
        ("http-info.host", "Nested", None),
    }


def test_kql_project_rename() -> None:
    mappings = extract_mappings("T | project-rename SrcIpAddr = client_ip_s, DstPort = port_d")
    assert [(m.src_field, m.dst_field) for m in mappings] == [
        ("client_ip_s", "SrcIpAddr"),
        ("port_d", "DstPort"),
    ]


def test_release_table_sorted_oldest_first() -> None:
    markdown = (
        "| **Version** | **Date** | **Change History** |\n|---|---|---|\n"
        "| 3.0.10 | 08-11-2024 | Updated **Parser** <br> fix |\n"
        "| 3.0.9  | 17-10-2024 | Fixed CCP connector |\n"
    )
    rows = parse_release_table(markdown)
    assert [(row.version, row.release_date) for row in rows] == [
        ("3.0.9", "2024-10-17"),
        ("3.0.10", "2024-11-08"),
    ]
    assert rows[1].notes == "Updated **Parser**   fix"


def test_parse_date_rejects_invalid() -> None:
    assert parse_date("31-02-2024") is None
    assert parse_date("2024-02-03") == "2024-02-03"
