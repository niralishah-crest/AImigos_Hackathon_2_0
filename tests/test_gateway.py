"""The `gateway` provider: OpenAI-format translation, extraction and the agent, all offline."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import certifi
import httpx2
import openai
import pytest
from openai.types.chat import ChatCompletion

from atlas.agent.loop import Agent, AgentUnavailableError, load_trace
from atlas.config import LLMConfig, load_config
from atlas.llm.client import LLMClient, LLMError, LLMUnavailable
from atlas.llm.gap_fill import GapFillStage
from atlas.llm.gateway import (
    GatewayFormatError,
    from_openai,
    gateway_model,
    to_openai_messages,
    to_openai_tools,
)
from atlas.store import repository
from tests.fakes import FakeSDK, json_response
from tests.test_agent import ISOLATE_SQL
from tests.test_gap_fill import _endpoint, _store_with_gap

REAL_QUOTE = 'response = requests.get(f"{BASE_URL}/v2/alerts?cursor={cursor}", headers=self.headers)'


def completion(
    content: str | None = None,
    tools: list[tuple[str, str, str]] = (),
    finish: str | None = None,
    usage: dict | None = None,
    **extra: Any,
) -> ChatCompletion:
    """A gateway reply. `tools` holds (id, name, raw JSON arguments)."""
    message: dict = {"role": "assistant", "content": content, **extra}
    if tools:
        message["tool_calls"] = [
            {"id": i, "type": "function", "function": {"name": n, "arguments": a}} for i, n, a in tools
        ]
    return ChatCompletion.model_validate(
        {
            "id": "c1",
            "object": "chat.completion",
            "created": 1,
            "model": "Test-X-sonnet-5-5",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": finish or ("tool_calls" if tools else "stop"),
                    "message": message,
                }
            ],
            "usage": usage or {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
        }
    )


# Translation -------------------------------------------------------------------------------


def test_tools() -> None:
    schema = {"type": "object", "properties": {"q": {"type": "string"}}}
    assert to_openai_tools([{"name": "run_sql", "description": "Run.", "input_schema": schema}]) == [
        {"type": "function", "function": {"name": "run_sql", "description": "Run.", "parameters": schema}}
    ]


def test_system_prompt_and_optional_cache_marker() -> None:
    user = [{"role": "user", "content": "hi"}]
    assert to_openai_messages("S", user, cache_system=False) == [{"role": "system", "content": "S"}, *user]
    assert to_openai_messages("S", user, cache_system=True)[0]["content"] == [
        {"type": "text", "text": "S", "cache_control": {"type": "ephemeral"}}
    ]


def test_two_tool_results() -> None:
    results = [
        {"type": "tool_result", "tool_use_id": "tu_1", "content": "one"},
        {"type": "tool_result", "tool_use_id": "tu_2", "content": "bad", "is_error": True},
    ]
    sent = to_openai_messages("S", [{"role": "user", "content": results}], cache_system=False)
    assert sent[1:] == [
        {"role": "tool", "tool_call_id": "tu_1", "content": "one"},
        {"role": "tool", "tool_call_id": "tu_2", "content": "ERROR: bad"},
    ]


def test_assistant_echo() -> None:
    thinking = [{"type": "thinking", "thinking": "hm", "signature": "sig"}]
    reply = from_openai(
        completion("Checking.", [("tu_1", "run_sql", '{"query": "x"}')], thinking_blocks=thinking)
    )
    sent = to_openai_messages("S", [{"role": "assistant", "content": reply.content}], cache_system=False)
    assert sent[1] == {
        "role": "assistant",
        "content": "Checking.",
        "thinking_blocks": thinking,
        "tool_calls": [
            {"id": "tu_1", "type": "function", "function": {"name": "run_sql", "arguments": '{"query": "x"}'}}
        ],
    }


def test_reply_blocks() -> None:
    reply = from_openai(
        completion("Checking.", [("a", "run_sql", '{"query": "x"}'), ("b", "search_docs", "")])
    )
    assert [b.text for b in reply.content if b.type == "text"] == ["Checking."]
    uses = [(b.id, b.name, b.input) for b in reply.content if b.type == "tool_use"]
    assert uses == [("a", "run_sql", {"query": "x"}), ("b", "search_docs", {})]


@pytest.mark.parametrize(
    ("finish", "expected"),
    [
        ("stop", "end_turn"),
        ("tool_calls", "tool_use"),
        ("length", "max_tokens"),
        ("content_filter", "refusal"),
    ],
)
def test_stop_reasons(finish: str, expected: str) -> None:
    assert from_openai(completion("x", finish=finish)).stop_reason == expected


@pytest.mark.parametrize("arguments", ['{"query": "SEL', "[1]"])
def test_unusable_tool_arguments(arguments: str) -> None:
    with pytest.raises(GatewayFormatError, match="run_sql"):
        from_openai(completion(None, [("tu_1", "run_sql", arguments)], finish="length"))


def test_empty_arguments_are_an_error_only_when_cut_off() -> None:
    with pytest.raises(GatewayFormatError, match="max_tokens"):
        from_openai(completion(None, [("tu_1", "run_sql", "")], finish="length"))


def test_usage() -> None:
    usage = {
        "prompt_tokens": 100,
        "completion_tokens": 7,
        "total_tokens": 107,
        "prompt_tokens_details": {"cached_tokens": 40},
    }
    result = from_openai(completion("x", usage=usage)).usage
    assert (result.input_tokens, result.cache_read_input_tokens, result.output_tokens) == (60, 40, 7)


# Provider ------------------------------------------------------------------------------------


class FakeGateway:
    """Stands in for openai.OpenAI: records requests and plays back scripted replies."""

    def __init__(self, script: list):
        self.script = list(script)
        self.calls: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs: Any) -> Any:
        self.calls.append(json.loads(json.dumps(kwargs)))
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item(self.calls[-1]) if callable(item) else item


@pytest.fixture
def gateway_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setenv("ATLAS_LLM_PROVIDER", "gateway")
    monkeypatch.setenv("ATLAS_GATEWAY_MODEL_PREFIX", "Test-X-")
    for name in ("URL", "API_KEY", "CA_BUNDLE"):
        monkeypatch.delenv(f"ATLAS_GATEWAY_{name}", raising=False)
    return monkeypatch


def status_error(status: int, message: str) -> openai.APIStatusError:
    request = httpx2.Request("POST", "https://gateway.example/v1/chat/completions")
    kinds = {
        400: openai.BadRequestError,
        401: openai.AuthenticationError,
        403: openai.PermissionDeniedError,
        429: openai.RateLimitError,
        500: openai.InternalServerError,
    }
    return kinds[status](message, response=httpx2.Response(status, request=request), body=None)


def connection_error() -> openai.APIConnectionError:
    return openai.APIConnectionError(request=httpx2.Request("POST", "https://gateway.example/v1"))


def test_provider_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ATLAS_LLM_PROVIDER", "gateway")
    assert LLMConfig().active_provider() == "gateway"


def test_gateway_model() -> None:
    assert gateway_model("claude-sonnet-5-5", "Test-X-") == "Test-X-sonnet-5-5"


def _agent_script() -> list:
    def cite(sent: dict) -> ChatCompletion:
        use_case_id = json.loads(sent["messages"][-1]["content"])["rows"][0][0]
        arguments = json.dumps({"fact_table": "use_cases", "fact_ids": [use_case_id]})
        return completion(None, [("tu_2", "get_evidence", arguments)])

    def answer(sent: dict) -> ChatCompletion:
        citation = json.loads(sent["messages"][-1]["content"])["evidence"][0]["citation_id"]
        return completion(f"One playbook isolates hosts [{citation}] [E999999].")

    return [completion("Checking.", [("tu_1", "run_sql", json.dumps({"query": ISOLATE_SQL}))]), cite, answer]


def test_agent_end_to_end(ingested, gateway_env) -> None:
    config, db_path = ingested
    gateway = FakeGateway(_agent_script())
    result = Agent(config, db_path, gateway).ask("Which playbooks isolate a host for Falcon?")

    assert len(result.citations) == 1 and result.citations[0]["id"] in result.answer
    assert result.removed_citations == ["E999999"] and "E999999" not in result.answer
    assert result.usage["tool_calls"] == 2 and result.usage["cost_usd"] > 0
    assert {call["model"] for call in gateway.calls} == {"Test-X-sonnet-5-5"}
    assert set(gateway.calls[0]) == {"model", "max_tokens", "messages", "tools"}

    connection = repository.connect(db_path)
    trace = load_trace(connection, result.trace_id)
    connection.close()
    assert {call["model"] for call in trace["llm_calls"]} == {"claude-sonnet-5-5"}


def test_effort_and_prompt_cache_are_opt_in(ingested, gateway_env) -> None:
    config, db_path = ingested
    config.llm.gateway.send_effort = config.llm.gateway.prompt_cache = True
    gateway = FakeGateway([completion("Done.")])
    Agent(config, db_path, gateway).ask("x")
    assert gateway.calls[0]["reasoning_effort"] == config.llm.agent.effort
    assert gateway.calls[0]["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}


def test_agent_reports_unusable_reply(ingested, gateway_env) -> None:
    config, db_path = ingested
    cut_off = completion(None, [("tu_1", "run_sql", '{"query": "SEL')], finish="length")
    with pytest.raises(AgentUnavailableError, match="max_tokens"):
        Agent(config, db_path, FakeGateway([cut_off])).ask("x")


def test_gap_fill(ingested, sentinel_repo: Path, gateway_env) -> None:
    config, connection, relative, _ = _store_with_gap(ingested, sentinel_repo)
    gateway = FakeGateway([completion(json.dumps({"endpoints": [_endpoint(relative, REAL_QUOTE)]}))])
    run_id = repository.start_run(connection, "fill_gaps", [])
    counters = GapFillStage(config, connection, LLMClient(config.llm, connection, run_id, gateway)).run()

    assert counters["filled"] == 1
    sent = gateway.calls[0]
    assert sent["model"] == "Test-X-haiku-5-5"
    assert sent["response_format"]["type"] == "json_schema"
    assert sent["response_format"]["json_schema"]["strict"] is True
    assert sent["response_format"]["json_schema"]["schema"]["type"] == "object"
    model, cost = connection.execute("SELECT model, cost_usd FROM llm_calls").fetchone()
    assert model == "claude-haiku-5-5" and cost > 0


def test_cache_shared(ingested, sentinel_repo: Path, gateway_env) -> None:
    config, connection, relative, _ = _store_with_gap(ingested, sentinel_repo)
    run_id = repository.start_run(connection, "fill_gaps", [])
    gateway_env.setenv("ATLAS_LLM_PROVIDER", "anthropic")
    paid = FakeSDK([json_response({"endpoints": [_endpoint(relative, REAL_QUOTE)]})])
    GapFillStage(config, connection, LLMClient(config.llm, connection, run_id, paid)).run()
    with connection:
        connection.execute("UPDATE extraction_gaps SET status = 'open'")

    gateway_env.setenv("ATLAS_LLM_PROVIDER", "gateway")
    gateway = FakeGateway([])
    counters = GapFillStage(config, connection, LLMClient(config.llm, connection, run_id, gateway)).run()
    assert counters["filled"] == 1 and gateway.calls == []


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (status_error(401, "Malformed API Key"), "ATLAS_GATEWAY_API_KEY"),
        (status_error(403, "key not allowed to access model"), "ATLAS_GATEWAY_MODEL_PREFIX"),
        (status_error(401, "key not allowed to access model"), "ATLAS_GATEWAY_MODEL_PREFIX"),
        (status_error(400, "budget has been exceeded"), "budget"),
        (status_error(429, "Budget has been exceeded"), "budget"),
        (status_error(429, "slow down"), "rate limit"),
        (status_error(500, "oops"), "500"),
        (connection_error(), "VPN"),
        (openai.APITimeoutError(request=connection_error().request), "did not answer"),
        (status_error(400, "max_tokens must be greater than thinking.budget_tokens"), "error 400"),
        (json.JSONDecodeError("bad body", "", 0), "ATLAS_GATEWAY_URL"),
        ("<html>login</html>", "ATLAS_GATEWAY_URL"),
        (SimpleNamespace(choices=[]), "ATLAS_GATEWAY_URL"),
        (completion("Here are the endpoints: none."), "JSON"),
    ],
)
def test_errors_leave_gaps_open(ingested, sentinel_repo: Path, gateway_env, error, message: str) -> None:
    config, connection, _, _ = _store_with_gap(ingested, sentinel_repo)
    run_id = repository.start_run(connection, "fill_gaps", [])
    llm = LLMClient(config.llm, connection, run_id, FakeGateway([error]))
    with pytest.raises(LLMUnavailable, match=message) as raised:
        GapFillStage(config, connection, llm).run()
    if message == "budget":
        assert "rate limit" not in str(raised.value)  # the API would tell the user to simply retry
    assert connection.execute("SELECT DISTINCT status FROM extraction_gaps").fetchall()[0][0] == "open"


@pytest.mark.parametrize("finish", ["length", "content_filter"])
def test_unusable_extraction_is_an_llm_error(ingested, gateway_env, finish: str) -> None:
    config, db_path = ingested
    connection = repository.connect(db_path)
    run_id = repository.start_run(connection, "fill_gaps", [])
    llm = LLMClient(config.llm, connection, run_id, FakeGateway([completion("{", finish=finish)]))
    with pytest.raises(LLMError):
        llm.extract_json("t", "s", "u", {"type": "object"})
    connection.close()


@pytest.mark.parametrize("missing", ["URL", "API_KEY", "MODEL_PREFIX", "CA_BUNDLE"])
def test_missing_settings(ingested, gateway_env, missing: str) -> None:
    config, db_path = ingested
    ca = certifi.where()
    for name, value in {"URL": "https://g.example/v1", "API_KEY": "k", "CA_BUNDLE": ca}.items():
        gateway_env.setenv(f"ATLAS_GATEWAY_{name}", value)
    gateway_env.delenv(f"ATLAS_GATEWAY_{missing}")
    with pytest.raises(AgentUnavailableError, match=f"ATLAS_GATEWAY_{missing}"):
        Agent(config, db_path).ask("x")


def test_unreadable_certificate(ingested, gateway_env, tmp_path: Path) -> None:
    config, db_path = ingested
    gateway_env.setenv("ATLAS_GATEWAY_URL", "https://g.example/v1")
    gateway_env.setenv("ATLAS_GATEWAY_API_KEY", "k")
    gateway_env.setenv("ATLAS_GATEWAY_CA_BUNDLE", str(tmp_path / "missing.crt"))
    with pytest.raises(AgentUnavailableError, match="ATLAS_GATEWAY_CA_BUNDLE"):
        Agent(config, db_path).ask("x")


def test_shipped_config_uses_the_gateway(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("ATLAS_LLM_PROVIDER", raising=False)
    config = load_config(Path(__file__).resolve().parents[1] / "config", tmp_path)
    assert config.llm.active_provider() == "gateway"
