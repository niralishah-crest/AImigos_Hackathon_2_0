import json

import anthropic
import httpx2
import pytest

from atlas.agent.loop import Agent, AgentUnavailableError, check_citations, load_trace
from atlas.agent.prompt import build_system_prompt
from atlas.agent.tools import MAX_ROWS, AgentTools, Citation, connect_read_only
from atlas.store import repository
from tests.fakes import FakeSDK, last_tool_result, response, text_block, tool_use

ISOLATE_SQL = (
    "SELECT DISTINCT use_case_id, use_case, endpoint_id, path_normalized FROM v_use_case_endpoints "
    "WHERE product = 'CrowdStrike Falcon' AND taxonomy_id = 'isolate_host'"
)


@pytest.fixture
def tools(ingested):
    config, db_path = ingested
    connection = connect_read_only(db_path)
    yield AgentTools(connection, config)
    connection.close()


def test_run_sql_is_read_only(tools: AgentTools) -> None:
    for statement in (
        "DELETE FROM products",
        "WITH x AS (SELECT 1) INSERT INTO products (canonical_name) SELECT 'x'",
        "SELECT 1; DROP TABLE products",
        "PRAGMA writable_schema = 1",
    ):
        assert tools.execute("run_sql", {"query": statement}).is_error, statement
    result = json.loads(tools.execute("run_sql", {"query": "SELECT * FROM evidence"}).content)
    assert result["row_count"] <= MAX_ROWS


def test_tools_resolve_query_and_cite(tools: AgentTools) -> None:
    resolved = json.loads(tools.execute("resolve_entities", {"text": "Falcon contain host"}).content)
    assert resolved["products"][0]["product"] == "CrowdStrike Falcon"
    assert resolved["taxonomy_candidates"][0]["taxonomy_id"] == "isolate_host"

    rows = json.loads(tools.execute("run_sql", {"query": ISOLATE_SQL}).content)["rows"]
    assert rows and rows[0][1] == "Isolate endpoint - Acme"

    evidence = json.loads(
        tools.execute("get_evidence", {"fact_table": "use_cases", "fact_ids": [rows[0][0]]}).content
    )
    citation_id = evidence["evidence"][0]["citation_id"]
    assert citation_id.startswith("E") and citation_id in tools.citations
    assert evidence["evidence"][0]["file_path"].endswith("azuredeploy.json")

    docs = json.loads(tools.execute("search_docs", {"query": "isolate endpoint"}).content)
    assert all(item["citation_id"][0] in "DW" for item in docs["results"])


def test_citation_check_removes_unknown_ids() -> None:
    known = {"E1": Citation("E1", "t", None, None), "D2": Citation("D2", "t", None, None)}
    answer, kept, removed = check_citations("Yes [E1] and [E99, D2]. Also [W5].", known)
    assert answer == "Yes [E1] and [D2]. Also."
    assert kept == ["E1", "D2"] and removed == ["E99", "W5"]


def test_system_prompt_lists_views_and_coverage(ingested) -> None:
    config, db_path = ingested
    prompt = build_system_prompt(connect_read_only(db_path), config)
    assert "v_use_case_endpoints(" in prompt and "isolate_host (SOAR)" in prompt
    assert "Microsoft Sentinel (SIEM): 1 integrations" in prompt


def _scripted_agent_sdk() -> FakeSDK:
    def cite(kwargs: dict):
        use_case_id = last_tool_result(kwargs)["rows"][0][0]
        return response(
            [tool_use("get_evidence", {"fact_table": "use_cases", "fact_ids": [use_case_id]}, "tu_2")],
            "tool_use",
        )

    def answer(kwargs: dict):
        citation = last_tool_result(kwargs)["evidence"][0]["citation_id"]
        return response(
            [text_block(f"One playbook isolates hosts: Isolate endpoint - Acme [{citation}] [E999999].")]
        )

    return FakeSDK(
        [
            response(
                [text_block("Checking."), tool_use("run_sql", {"query": ISOLATE_SQL}, "tu_1")], "tool_use"
            ),
            cite,
            answer,
        ]
    )


def test_agent_answers_with_checked_citations_and_trace(ingested) -> None:
    config, db_path = ingested
    sdk = _scripted_agent_sdk()
    result = Agent(config, db_path, sdk).ask("Which playbooks isolate a host for Falcon?")

    assert "[E999999]" not in result.answer and result.removed_citations == ["E999999"]
    assert len(result.citations) == 1 and result.citations[0]["id"] in result.answer
    assert result.usage["tool_calls"] == 2 and result.usage["tokens_in"] == 300
    body = result.to_dict()
    assert body["schema_version"] == "1" and body["trace_id"].startswith("ar_")

    first_call = sdk.calls[0]
    assert (
        first_call["fallbacks"] == "default"
        and first_call["system"][0]["cache_control"]["type"] == "ephemeral"
    )
    assert {tool["name"] for tool in first_call["tools"]} >= {"run_sql", "get_evidence", "resolve_entities"}

    trace = load_trace(repository.connect(db_path), result.trace_id)
    kinds = [(step["kind"], step["name"]) for step in trace["steps"]]
    assert ("tool", "run_sql") in kinds and ("tool", "get_evidence") in kinds
    assert kinds[-1] == ("check", "citation_check") and trace["steps"][-1]["is_error"] == 1
    assert len(trace["llm_calls"]) == 3 and trace["status"] == "ok"


def test_tool_budget_is_enforced(ingested) -> None:
    config, db_path = ingested
    config.llm.agent.max_tool_calls = 1
    sdk = FakeSDK(
        [
            response(
                [
                    tool_use("run_sql", {"query": "SELECT 1"}, "tu_1"),
                    tool_use("run_sql", {"query": "SELECT 2"}, "tu_2"),
                ],
                "tool_use",
            ),
            response([text_block("Not documented in the indexed sources.")]),
        ]
    )
    result = Agent(config, db_path, sdk).ask("anything")
    second_results = sdk.calls[1]["messages"][-1]["content"]
    assert second_results[1]["is_error"] is True and "budget" in second_results[1]["content"]
    assert result.answer == "Not documented in the indexed sources."


def test_agent_unavailable_keeps_partial_trace(ingested) -> None:
    config, db_path = ingested
    error = anthropic.APIConnectionError(
        request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    )
    sdk = FakeSDK([response([tool_use("run_sql", {"query": "SELECT 1"})], "tool_use"), error])
    with pytest.raises(AgentUnavailableError) as raised:
        Agent(config, db_path, sdk).ask("anything")
    assert raised.value.partial[0]["tool"] == "run_sql"
    trace = load_trace(repository.connect(db_path), raised.value.trace_id)
    assert trace["status"] == "error"
