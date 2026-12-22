from pathlib import Path

from atlas.llm.client import LLMClient
from atlas.llm.gap_fill import GapFillStage, http_relevant_source, verify_quote
from atlas.store import repository
from tests.fakes import FakeSDK, json_response

CODE = """import requests

LOG_LEVEL = "INFO"
BASE_URL = "https://api.acme.example"


def helper(x):
    return x + 1


class AcmeClient:
    def get_alerts(self, cursor):
        response = requests.get(f"{BASE_URL}/v2/alerts?cursor={cursor}", headers=self.headers)
        return response.json()
"""


def _endpoint(file: str, quote: str, path: str = "https://api.acme.example/v2/alerts") -> dict:
    return {
        "file": file,
        "method": "GET",
        "url_or_path": path,
        "auth_type": "Bearer token",
        "pagination": "cursor",
        "has_retry": False,
        "retry_count": None,
        "backoff": None,
        "quote": quote,
    }


def _store_with_gap(ingested, sentinel_repo: Path):
    config, db_path = ingested
    code_path = sentinel_repo / "Solutions" / "Acme Falcon" / "Data Connectors" / "AcmeFunction" / "main.py"
    code_path.parent.mkdir(parents=True)
    code_path.write_text(CODE, encoding="utf-8")
    relative = code_path.relative_to(sentinel_repo).as_posix()

    connection = repository.connect(db_path)
    integration_id, use_case_id = connection.execute(
        "SELECT integration_id, id FROM use_cases WHERE content_kind = 'data_connector' LIMIT 1"
    ).fetchone()
    with connection:
        connection.execute(
            "INSERT INTO extraction_gaps (integration_id, use_case_id, kind, detail, files) "
            "VALUES (?, ?, 'api_endpoints_from_code', 'extract API calls', ?)",
            (integration_id, use_case_id, f'["{relative}"]'),
        )
    return config, connection, relative, use_case_id


def test_only_http_calling_code_is_sent() -> None:
    sliced = http_relevant_source(CODE, ".py")
    assert "get_alerts" in sliced and "BASE_URL" in sliced
    assert "def helper" not in sliced and "LOG_LEVEL" not in sliced


def test_verified_facts_are_stored_and_hallucinations_dropped(ingested, sentinel_repo: Path) -> None:
    config, connection, relative, use_case_id = _store_with_gap(ingested, sentinel_repo)
    real_quote = 'response = requests.get(f"{BASE_URL}/v2/alerts?cursor={cursor}", headers=self.headers)'
    sdk = FakeSDK(
        [
            json_response(
                {
                    "endpoints": [
                        _endpoint(relative, real_quote),
                        _endpoint(relative, "requests.post(BASE_URL + '/v1/hosts')", "/v1/hosts"),
                    ]
                }
            )
        ]
    )
    run_id = repository.start_run(connection, "fill_gaps", [])
    counters = GapFillStage(config, connection, LLMClient(config.llm, connection, run_id, sdk)).run()

    assert counters["filled"] == 1 and counters["facts_added"] == 1
    assert counters["facts_dropped_unverified"] == 1
    row = connection.execute(
        "SELECT e.path_normalized, e.pagination, e.has_retry, ev.method, ev.line_start, ev.confidence "
        "FROM api_endpoints e JOIN evidence ev ON ev.fact_table = 'api_endpoints' AND ev.fact_id = e.id "
        "WHERE ev.method = 'llm'"
    ).fetchone()
    assert tuple(row) == ("/v2/alerts", "cursor", 0, "llm", 13, 0.8)
    assert (
        connection.execute(
            "SELECT COUNT(*) FROM use_case_api ua JOIN api_endpoints e ON e.id = ua.endpoint_id "
            "WHERE ua.use_case_id = ? AND e.path_normalized = '/v2/alerts'",
            (use_case_id,),
        ).fetchone()[0]
        == 1
    )
    assert (
        connection.execute(
            "SELECT status FROM extraction_gaps WHERE kind = 'api_endpoints_from_code'"
        ).fetchone()[0]
        == "filled"
    )
    sent = sdk.calls[0]
    assert sent["output_config"]["format"]["type"] == "json_schema"
    assert "def helper" not in sent["messages"][0]["content"]
    logged = connection.execute("SELECT tokens_in, tokens_out, cached FROM llm_calls").fetchone()
    assert tuple(logged) == (100, 20, 0)


def test_rerun_uses_cache_and_budget_leaves_gaps_open(ingested, sentinel_repo: Path) -> None:
    config, connection, relative, _ = _store_with_gap(ingested, sentinel_repo)
    real_quote = 'response = requests.get(f"{BASE_URL}/v2/alerts?cursor={cursor}", headers=self.headers)'
    sdk = FakeSDK([json_response({"endpoints": [_endpoint(relative, real_quote)]})])
    run_id = repository.start_run(connection, "fill_gaps", [])
    GapFillStage(config, connection, LLMClient(config.llm, connection, run_id, sdk)).run()

    with connection:
        connection.execute("UPDATE extraction_gaps SET status = 'open'")
    GapFillStage(config, connection, LLMClient(config.llm, connection, run_id, sdk)).run()
    assert len(sdk.calls) == 1  # second answer came from llm_cache
    assert connection.execute("SELECT COUNT(*) FROM llm_calls WHERE cached = 1").fetchone()[0] == 1

    with connection:
        connection.execute("UPDATE extraction_gaps SET status = 'open'")
    config.llm.extraction.run_token_budget = 0
    counters = GapFillStage(config, connection, LLMClient(config.llm, connection, run_id, FakeSDK([]))).run()
    assert counters["left_open_budget"] == 1
    assert connection.execute("SELECT status FROM extraction_gaps").fetchone()[0] == "open"


def test_verify_quote_is_whitespace_insensitive(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = call(\n    'a',   'b')\n", encoding="utf-8")
    assert verify_quote(tmp_path, "a.py", "call( 'a', 'b')")
    assert not verify_quote(tmp_path, "a.py", "call('c')")
    assert not verify_quote(tmp_path, "missing.py", "x")
