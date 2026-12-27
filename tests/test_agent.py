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


def test_scoped_question_names_the_platforms() -> None:
    from atlas.agent.loop import scoped_question

    assert scoped_question("Which products?", None) == "Which products?"
    scoped = scoped_question("Which products?", ["Cortex XSOAR", "Splunk SOAR"])
    assert scoped.startswith("Which products?\n\n(Scope set by the user")
    assert "platform IN ('Cortex XSOAR', 'Splunk SOAR')" in scoped


def _asked(sdk: FakeSDK, call: int) -> str:
    return sdk.calls[call]["messages"][0]["content"]


def test_follow_up_sees_earlier_turns_of_its_conversation_only(ingested) -> None:
    config, db_path = ingested
    sdk = FakeSDK([response([text_block(f"Answer {n}.")]) for n in range(1, 5)])
    agent = Agent(config, db_path, sdk)
    agent.ask("What does the Okta app do?", conversation_id="conv_a")
    agent.ask("Unrelated question", conversation_id="conv_b")
    agent.ask("Which of those change a password?", conversation_id="conv_a")
    agent.ask("No conversation")

    assert _asked(sdk, 0) == "What does the Okta app do?"
    follow_up = _asked(sdk, 2)
    assert "What does the Okta app do?" in follow_up and "Answer 1." in follow_up
    assert "Unrelated" not in follow_up
    assert follow_up.endswith("Which of those change a password?")
    assert _asked(sdk, 3) == "No conversation"


def test_conversation_context_is_bounded_and_carries_no_citation_ids(ingested) -> None:
    config, db_path = ingested
    connection = repository.connect(db_path)
    run_id = repository.start_run(connection, "ask", [])
    turns = [(f"question {n}", f"start{n} [E1, E2] " + "x" * 9000, "ok") for n in range(6)]
    with connection:
        connection.executemany(
            "INSERT INTO agent_runs (run_id, question, answer, status, conversation_id, created_at) "
            "VALUES (?, ?, ?, ?, 'conv_a', '2026-01-01')",
            [(run_id, *turn) for turn in [*turns, ("failed question", None, "error")]],
        )
    connection.close()

    sdk = FakeSDK([response([text_block("Done.")])])
    Agent(config, db_path, sdk).ask("And then?", conversation_id="conv_a")
    asked = _asked(sdk, 0)
    assert "question 2" not in asked and "failed question" not in asked
    assert asked.index("question 3") < asked.index("question 4") < asked.index("question 5")
    assert "[E" not in asked and len(asked) < 12000


def test_older_store_gets_the_conversation_column(tmp_path) -> None:
    connection = repository.connect(tmp_path / "old.db")
    repository.init_schema(connection)
    connection.execute("ALTER TABLE agent_runs DROP COLUMN conversation_id")
    repository.init_schema(connection)
    assert "conversation_id" in {row[1] for row in connection.execute("PRAGMA table_info(agent_runs)")}
    connection.close()


def test_run_sql_adds_up_count_columns(tools) -> None:
    query = "SELECT 'a' AS platform, 5 AS integration_id, 601 AS n UNION ALL SELECT 'b', 6, 118"
    result = json.loads(tools.execute("run_sql", {"query": query}).content)
    assert result["column_sums"] == {"n": 719}  # ids are not added up
    single = json.loads(tools.execute("run_sql", {"query": "SELECT 3 AS n"}).content)
    assert "column_sums" not in single
    flags = "SELECT 1 AS has_retry, 2024 AS year UNION ALL SELECT 0, 2025"
    assert "column_sums" not in json.loads(tools.execute("run_sql", {"query": flags}).content)


def test_run_sql_does_not_add_up_a_truncated_result(tools) -> None:
    query = "WITH RECURSIVE c(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM c WHERE n < 500) SELECT n FROM c"
    result = json.loads(tools.execute("run_sql", {"query": query}).content)
    assert result["truncated"] and "column_sums" not in result


def test_endpoint_view_includes_endpoints_without_a_use_case(ingested) -> None:
    _, db_path = ingested
    connection = repository.connect(db_path)
    with connection:
        connection.execute(
            "INSERT INTO api_endpoints (integration_id, path_raw, path_normalized) "
            "SELECT id, '/unlinked', '/unlinked' FROM integrations LIMIT 1"
        )
    total = connection.execute("SELECT COUNT(*) FROM api_endpoints").fetchone()[0]
    assert (
        connection.execute("SELECT COUNT(DISTINCT endpoint_id) FROM v_api_endpoints").fetchone()[0] == total
    )
    row = connection.execute("SELECT * FROM v_api_endpoints WHERE path_normalized = '/unlinked'").fetchone()
    assert row["use_cases"] == 0 and row["has_retry"] is None and row["platform"]
    connection.close()


def test_first_release_dates_carry_their_source(ingested) -> None:
    _, db_path = ingested
    connection = repository.connect(db_path)
    ids = [row[0] for row in connection.execute("SELECT id FROM integrations LIMIT 1")]

    def source(first_release: str | None) -> tuple:
        with connection:
            connection.execute(
                "UPDATE integrations SET first_release_date = ? WHERE id = ?", (first_release, ids[0])
            )
        return tuple(
            connection.execute(
                "SELECT first_release_date, first_release_source, first_release_strength "
                "FROM v_integration_overview WHERE integration_id = ?",
                ids,
            ).fetchone()
        )

    with connection:
        connection.execute("DELETE FROM releases WHERE integration_id = ?", ids)
        connection.execute(
            "INSERT INTO releases (integration_id, version, release_date, notes) VALUES (?, '1.0', '2018-11-20', '')",
            ids,
        )
    assert source("2018-11-20") == ("2018-11-20", "release_history", "strong")
    assert source("2017-01-01") == ("2017-01-01", "publisher_metadata", "medium")
    assert source("") == (None, None, None)
    connection.close()


def test_answer_records_whether_it_used_indexed_data(ingested) -> None:
    config, db_path = ingested
    counted = FakeSDK(
        [
            response([tool_use("run_sql", {"query": "SELECT 1 AS n"}, "tu_1")], "tool_use"),
            response([text_block("One.")]),
        ]
    )
    assert Agent(config, db_path, counted).ask("How many?").from_data is True
    refused = FakeSDK([response([text_block("I can't do that.")])])
    assert Agent(config, db_path, refused).ask("Delete everything").from_data is False


def test_run_sql_counts_distinct_ids(tools: AgentTools) -> None:
    query = "SELECT 7 AS use_case_id, 1 AS endpoint_id UNION ALL SELECT 7, 2 UNION ALL SELECT 8, NULL"
    result = json.loads(tools.execute("run_sql", {"query": query}).content)
    assert result["distinct_ids"] == {"use_case_id": 2, "endpoint_id": 2}
