from fastapi.testclient import TestClient

from atlas.agent.loop import AgentAnswer, AgentUnavailableError
from atlas.api.app import create_app


class StubAgent:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.questions: list[str] = []

    def ask(self, question: str) -> AgentAnswer:
        self.questions.append(question)
        if self.fail:
            raise AgentUnavailableError("Claude API unavailable", "ar_000001", [{"tool": "run_sql"}])
        return AgentAnswer(
            "Two integrations [E1].",
            [{"id": "E1", "title": "x.json line 3", "url": "https://example/x.json#L3", "quote": "q"}],
            "ar_000001",
            {"tokens_in": 10, "tokens_out": 5, "cost_usd": 0.0, "latency_ms": 12, "tool_calls": 2},
        )


def test_ask_contract(ingested) -> None:
    config, db_path = ingested
    agent = StubAgent()
    client = TestClient(create_app(config, db_path, agent))

    ok = client.post("/ask", json={"query": "  How many integrations?  "})
    assert ok.status_code == 200
    body = ok.json()
    assert set(body) == {"schema_version", "answer", "citations", "trace_id", "usage", "status"}
    assert agent.questions == ["How many integrations?"]

    assert client.post("/ask", json={"query": "   "}).status_code == 422
    assert client.post("/ask", json={}).status_code == 422


def test_ask_returns_503_with_partial_results(ingested) -> None:
    config, db_path = ingested
    client = TestClient(create_app(config, db_path, StubAgent(fail=True)))
    reply = client.post("/ask", json={"query": "anything"})
    assert reply.status_code == 503
    assert reply.json()["partial_tool_results"] == [{"tool": "run_sql"}]


def test_health_runs_traces_and_ui(ingested) -> None:
    config, db_path = ingested
    client = TestClient(create_app(config, db_path, StubAgent()))
    health = client.get("/health").json()
    assert health["counts"]["integrations"] == 1 and health["sources"][0]["platform"] == "Microsoft Sentinel"
    runs = client.get("/runs").json()
    assert runs[0]["kind"] == "ingest"
    assert client.get("/traces/ar_999999").status_code == 404
    assert client.get("/traces/nonsense").status_code == 404
    page = client.get("/")
    assert page.status_code == 200 and "IntegrationAtlas" in page.text
