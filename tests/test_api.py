"""The HTTP API against the frontend contract (Frontend/API_CONTRACT.md)."""

import pytest
from fastapi.testclient import TestClient

from atlas.agent.loop import Agent, AgentAnswer, AgentUnavailableError
from atlas.api.app import create_app
from atlas.api.contract import citation_kind, grounding
from tests.test_agent import _scripted_agent_sdk

ASK_KEYS = {
    "id",
    "conversation_id",
    "question",
    "scope",
    "answer",
    "citations",
    "blocks",
    "grounding",
    "trace_id",
    "usage",
    "created_at",
}
CITATION_KEYS = {"index", "title", "url", "path", "kind", "platform", "lines", "snippet"}


class StubAgent:
    def __init__(self, error: Exception | None = None, answer: str = "Two integrations [E7], see also [D3]."):
        self.error = error
        self.answer = answer
        self.questions: list[str] = []
        self.platforms: list[str] | None = None
        self.conversations: list[str | None] = []

    def ask(
        self, question: str, platforms: list[str] | None = None, conversation_id: str | None = None
    ) -> AgentAnswer:
        self.questions.append(question)
        self.conversations.append(conversation_id)
        self.platforms = platforms
        if self.error:
            raise self.error
        return AgentAnswer(
            self.answer,
            [
                {
                    "id": "E7",
                    "title": "x.py line 3",
                    "url": "https://github.com/Azure/Azure-Sentinel/blob/abc/Solutions/X/x.py#L3",
                    "quote": "requests.get(url)",
                    "file_path": "Solutions/X/x.py",
                    "line": 3,
                },
                {"id": "D3", "title": "README.md", "url": None, "quote": "Setup steps"},
            ],
            "ar_000001",
            {"tokens_in": 10, "tokens_out": 5, "cost_usd": 0.001, "latency_ms": 12, "tool_calls": 2},
        )


def client_for(ingested, agent=None) -> TestClient:
    config, db_path = ingested
    return TestClient(create_app(config, db_path, agent or StubAgent()))


def error_of(response) -> dict:
    return response.json()["error"]


# POST /ask ---------------------------------------------------------------------------------


def test_ask_matches_contract(ingested) -> None:
    agent = StubAgent()
    reply = client_for(ingested, agent).post(
        "/ask", json={"question": "  How many integrations?  ", "conversation_id": "conv_1"}
    )
    assert reply.status_code == 200
    body = reply.json()
    assert set(body) == ASK_KEYS
    assert agent.questions == ["How many integrations?"]
    assert body["question"] == "How many integrations?" and body["conversation_id"] == "conv_1"
    assert body["answer"] == "Two integrations [1], see also [2]."
    assert body["blocks"] == [] and body["scope"] is None and body["grounding"] == "grounded"
    assert body["created_at"].endswith("Z")
    assert body["usage"] == {
        "llm_calls": 0,
        "input_tokens": 10,
        "output_tokens": 5,
        "cost_usd": 0.001,
        "latency_ms": 12,
    }

    code, doc = body["citations"]
    assert set(code) == CITATION_KEYS and set(doc) == CITATION_KEYS
    assert (code["index"], code["kind"], code["lines"], code["path"]) == (
        1,
        "code",
        [3, 3],
        "Solutions/X/x.py",
    )
    assert code["snippet"] == "requests.get(url)" and code["platform"] == "Microsoft Sentinel"
    assert (doc["index"], doc["kind"], doc["lines"], doc["url"]) == (2, "readme", None, None)


def test_ask_accepts_query_alias_and_new_conversation(ingested) -> None:
    body = client_for(ingested).post("/ask", json={"query": "How many?"}).json()
    assert body["question"] == "How many?" and body["conversation_id"].startswith("conv_")


def test_ask_passes_the_conversation_to_the_agent(ingested) -> None:
    agent = StubAgent()
    client = client_for(ingested, agent)
    first = client.post("/ask", json={"question": "What does it do?"}).json()["conversation_id"]
    client.post("/ask", json={"question": "Which of those?", "conversation_id": first})
    assert agent.conversations == [first, first]


def test_ask_grounding_values(ingested) -> None:
    empty = StubAgent(answer="Not documented in the indexed sources.")
    empty_answer = AgentAnswer("Not documented in the indexed sources.", [], "ar_000002", {})
    empty.ask = lambda question, **_: empty_answer  # type: ignore[method-assign]
    assert client_for(ingested, empty).post("/ask", json={"question": "x"}).json()["grounding"] == "not_found"
    partial = StubAgent(answer="Licensed tier: not documented [E7].")
    assert client_for(ingested, partial).post("/ask", json={"question": "x"}).json()["grounding"] == "partial"


@pytest.mark.parametrize(
    ("answer", "from_data", "label"),
    [
        ("**417 products** have no SOAR actions.", True, "computed"),
        ("Top use case: ingest events.\n\nThe licence tier is not documented.", True, "computed"),
        ("Not documented in the indexed sources. I searched Okta.", True, "not_found"),
        ("The indexed sources don't document a Datadog Okta integration.", True, "not_found"),
        ("I can't delete products.", False, "not_found"),
    ],
)
def test_uncited_answers_from_data_are_labelled_computed(answer: str, from_data: bool, label: str) -> None:
    assert grounding(AgentAnswer(answer, [], "ar_000001", {}, from_data=from_data)) == label


@pytest.mark.parametrize(
    ("payload", "message"),
    [({"question": "   "}, "question must not be empty"), ({}, "question is required")],
)
def test_ask_bad_request(ingested, payload: dict, message: str) -> None:
    reply = client_for(ingested).post("/ask", json=payload)
    assert reply.status_code == 400
    assert error_of(reply) == {"code": "bad_request", "message": message}


def test_ask_scope_is_validated_and_echoed(ingested) -> None:
    agent = StubAgent()
    client = client_for(ingested, agent)
    bad = client.post("/ask", json={"question": "x", "scope": {"platforms": ["Splunk"]}})
    assert bad.status_code == 400 and "Unknown platform: Splunk" in error_of(bad)["message"]
    ok = client.post("/ask", json={"question": "x", "scope": {"platforms": ["Microsoft Sentinel"]}}).json()
    assert ok["scope"] == {"platforms": ["Microsoft Sentinel"]}
    assert agent.platforms == ["Microsoft Sentinel"]
    assert client.post("/ask", json={"question": "x", "scope": {"platforms": []}}).json()["scope"] is None


@pytest.mark.parametrize(
    ("message", "status", "code"),
    [("Claude Code is busy or rate limited: 429", 429, "rate_limited"), ("No credentials", 500, "internal")],
)
def test_ask_llm_unavailable(ingested, message: str, status: int, code: str) -> None:
    agent = StubAgent(error=AgentUnavailableError(message, "ar_000009", [{"tool": "run_sql"}]))
    reply = client_for(ingested, agent).post("/ask", json={"question": "anything"})
    assert reply.status_code == status
    body = reply.json()
    assert body["error"] == {"code": code, "message": message}
    assert body["trace_id"] == "ar_000009" and body["partial_tool_results"] == [{"tool": "run_sql"}]


def test_unhandled_error_uses_contract_body(ingested) -> None:
    client = TestClient(
        create_app(*ingested, StubAgent(error=RuntimeError("boom"))), raise_server_exceptions=False
    )
    reply = client.post("/ask", json={"question": "x"}, headers={"Origin": "http://localhost:5173"})
    assert reply.status_code == 500 and error_of(reply)["code"] == "internal"
    assert reply.headers["access-control-allow-origin"] == "http://localhost:5173"


# Read endpoints ------------------------------------------------------------------------------


def test_overview(ingested) -> None:
    body = client_for(ingested).get("/api/overview").json()
    assert set(body["totals"]) == {
        "platforms",
        "integrations",
        "products",
        "use_cases",
        "api_endpoints",
        "field_mappings",
    }
    assert body["totals"]["integrations"] == 1 and body["totals"]["platforms"] == 1
    platform = body["platforms"][0]
    assert platform["name"] == "Microsoft Sentinel" and platform["integrations"] == 1
    assert set(platform["categories"]) == {"SIEM", "SOAR", "Observability"}
    assert sum(platform["categories"].values()) == body["totals"]["use_cases"]
    assert body["last_indexed_at"].endswith("Z")


def test_sample_questions(ingested) -> None:
    groups = client_for(ingested).get("/api/sample-questions").json()["groups"]
    assert groups and {"id", "label", "questions"} == set(groups[0]) and groups[0]["questions"]


def test_sources(ingested) -> None:
    (source,) = client_for(ingested).get("/api/sources").json()["sources"]
    assert source["id"] == "sentinel_fixture" and source["platform"] == "Microsoft Sentinel"
    assert source["category_default"] == "SIEM" and source["integrations"] == 1
    run = source["last_run"]
    assert run["run_id"].startswith("ir_") and run["status"] == "ok" and run["finished_at"].endswith("Z")
    assert run["new"] + run["changed"] + run["skipped"] == 1 and run["new"] == 1


def test_runs_and_traces_for_agent_and_index_runs(ingested) -> None:
    config, db_path = ingested
    client = TestClient(create_app(config, db_path, Agent(config, db_path, _scripted_agent_sdk())))
    answer = client.post("/ask", json={"question": "Which playbooks isolate a host for Falcon?"}).json()
    assert answer["usage"]["llm_calls"] == 3 and answer["grounding"] == "partial"  # one citation was removed
    assert answer["citations"][0]["index"] == 1 and "[1]" in answer["answer"]

    agent_runs = client.get("/api/runs?kind=agent").json()["runs"]
    assert [run["id"] for run in agent_runs] == [answer["trace_id"]]
    assert agent_runs[0]["kind"] == "agent" and agent_runs[0]["llm_calls"] == 3
    index_runs = client.get("/api/runs?kind=index").json()["runs"]
    assert index_runs[0]["id"].startswith("ir_") and index_runs[0]["label"].startswith(
        "Ingest sentinel_fixture"
    )
    assert len(client.get("/api/runs").json()["runs"]) == 2

    trace = client.get(f"/api/traces/{answer['trace_id']}").json()
    assert (
        trace["kind"] == "agent" and trace["label"] == answer["question"] and trace["model"] == "fake-model"
    )
    assert trace["totals"]["llm_calls"] == 3 and trace["started_at"].endswith("Z")
    types = [step["type"] for step in trace["steps"]]
    assert types == ["llm", "tool", "llm", "tool", "llm", "parse"]
    assert [step["id"] for step in trace["steps"]][:2] == ["s1", "s2"]
    assert all(isinstance(step["offset_ms"], int) for step in trace["steps"])
    llm = trace["steps"][0]
    assert llm["name"] == "Plan tool calls" and llm["tokens"] == {"input": 100, "output": 20}
    assert trace["steps"][4]["name"] == "Answer"
    evidence = trace["steps"][3]
    assert evidence["name"] == "get_evidence" and evidence["citations"] == [1] and evidence["tokens"] is None
    assert trace["steps"][-1]["output"] == "1 citations kept, 1 removed"

    index_trace = client.get(f"/api/traces/{index_runs[0]['id']}").json()
    assert index_trace["kind"] == "index" and index_trace["steps"][-1]["name"] == "Run summary"


def test_unknown_trace_is_404(ingested) -> None:
    client = client_for(ingested)
    for trace_id in ("ar_999999", "ir_999999", "nonsense"):
        reply = client.get(f"/api/traces/{trace_id}")
        assert reply.status_code == 404 and error_of(reply)["code"] == "not_found"


def test_runs_kind_is_validated(ingested) -> None:
    reply = client_for(ingested).get("/api/runs?kind=other")
    assert reply.status_code == 400 and error_of(reply)["code"] == "bad_request"


# Indexing ------------------------------------------------------------------------------------


def test_index_run_starts_in_background(ingested) -> None:
    config, db_path = ingested
    app = create_app(config, db_path, StubAgent())
    client = TestClient(app)
    reply = client.post("/api/index-runs", json={"source_ids": None})
    assert reply.status_code == 202
    run_id = reply.json()["run_id"]
    assert run_id.startswith("ir_")
    for thread in app.state.index_threads:
        thread.join(timeout=60)
    run = next(r for r in client.get("/api/runs?kind=index").json()["runs"] if r["id"] == run_id)
    assert run["status"] == "ok"


def test_index_run_rejections(ingested, monkeypatch: pytest.MonkeyPatch) -> None:
    client = client_for(ingested)
    unknown = client.post("/api/index-runs", json={"source_ids": ["nope"]})
    assert unknown.status_code == 400 and "Unknown source: nope" in error_of(unknown)["message"]
    monkeypatch.setenv("ATLAS_DISABLE_INDEXING", "1")
    disabled = client.post("/api/index-runs", json={"source_ids": None})
    assert disabled.status_code == 400 and "disabled" in error_of(disabled)["message"]


# CORS, earlier routes and helpers -------------------------------------------------------------


def test_cors_preflight(ingested, monkeypatch: pytest.MonkeyPatch) -> None:
    preflight = {"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST"}
    reply = client_for(ingested).options("/ask", headers=preflight)
    assert (
        reply.status_code == 200 and reply.headers["access-control-allow-origin"] == "http://localhost:5173"
    )

    monkeypatch.setenv("ATLAS_CORS_ORIGINS", "https://atlas-ui.vercel.app")
    client = client_for(ingested)
    assert client.options("/ask", headers=preflight).status_code == 400
    allowed = client.options("/ask", headers={**preflight, "Origin": "https://atlas-ui.vercel.app"})
    assert allowed.headers["access-control-allow-origin"] == "https://atlas-ui.vercel.app"


def test_earlier_routes_and_page_still_work(ingested) -> None:
    client = client_for(ingested)
    health = client.get("/health").json()
    assert health["counts"]["integrations"] == 1 and health["sources"][0]["platform"] == "Microsoft Sentinel"
    assert client.get("/runs").json()[0]["kind"] == "ingest"
    assert client.get("/traces/ar_999999").status_code == 404
    page = client.get("/")
    assert page.status_code == 200 and "IntegrationAtlas" in page.text


@pytest.mark.parametrize(
    ("citation_id", "path", "kind"),
    [
        ("W3", None, "vendor_doc"),
        ("D1", "Solutions/X/README.md", "readme"),
        ("E1", "Solutions/X/ReleaseNotes.md", "changelog"),
        ("E1", "Solutions/X/Playbooks/P/azuredeploy.json", "manifest"),
        ("E1", "Solutions/X/Data Connectors/x.py", "code"),
        ("E1", "Solutions/X/Analytic Rules/rule.yaml", "config"),
    ],
)
def test_citation_kind(citation_id: str, path: str | None, kind: str) -> None:
    assert citation_kind(citation_id, path) == kind
