"""The `claude_code` provider: `claude -p` output parsing, extraction, the MCP tool server and the agent."""

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from atlas.agent.loop import Agent, AgentUnavailableError, load_trace
from atlas.agent.mcp_server import McpToolServer, serve, tool_names
from atlas.agent.tools import AgentTools, connect_read_only
from atlas.config import ClaudeCodeSettings, LLMConfig
from atlas.llm.claude_code import (
    ClaudeCodeError,
    ClaudeCodeUnavailable,
    build_command,
    parse_output,
    run_claude,
)
from atlas.llm.client import LLMClient
from atlas.llm.gap_fill import GapFillStage
from atlas.store import repository
from tests.test_gap_fill import _endpoint, _store_with_gap


def cli_json(result: str = "", structured=None, *, is_error: bool = False, **extra) -> str:
    data = {
        "type": "result",
        "subtype": "success",
        "is_error": is_error,
        "result": result,
        "num_turns": 2,
        "stop_reason": "end_turn",
        "modelUsage": {
            "claude-haiku-5-5": {
                "inputTokens": 100,
                "outputTokens": 20,
                "cacheReadInputTokens": 5,
                "cacheCreationInputTokens": 10,
            }
        },
    }
    if structured is not None:
        data["structured_output"] = structured
    data.update(extra)
    return json.dumps(data)


class FakeClaude:
    """Stands in for subprocess.run of `claude -p`; records commands and can act like the CLI."""

    def __init__(self, outputs: list):
        self.outputs = list(outputs)
        self.calls: list[dict] = []

    def __call__(self, command: list[str], **kwargs) -> subprocess.CompletedProcess:
        call = {"command": command, **kwargs}
        option = dict(zip(command, command[1:], strict=False))
        call["system"] = Path(option["--system-prompt-file"]).read_text(encoding="utf-8")
        if "--mcp-config" in option:
            call["mcp"] = json.loads(Path(option["--mcp-config"]).read_text(encoding="utf-8"))
        self.calls.append(call)
        output = self.outputs.pop(0)
        if callable(output):
            output = output(call)
        if isinstance(output, subprocess.CompletedProcess):
            return output
        return subprocess.CompletedProcess(command, 0, stdout=output, stderr="")


def claude_code_config(config) -> None:
    config.llm.provider = "claude_code"
    config.llm.claude_code = ClaudeCodeSettings(command="claude-fake")


# Command line and output parsing ----------------------------------------------------------


def test_command_isolates_the_cli(tmp_path: Path) -> None:
    command = build_command(
        "claude",
        model="claude-sonnet-5-5",
        system_prompt_file=tmp_path / "s.md",
        effort="medium",
        json_schema={"type": "object"},
        mcp_config_file=tmp_path / "m.json",
        allowed_tools=["mcp__atlas__run_sql"],
    )
    option = dict(zip(command, command[1:], strict=False))
    assert command[:2] == ["claude", "-p"]
    assert option["--tools"] == "" and option["--setting-sources"] == ""
    assert option["--permission-mode"] == "dontAsk"
    assert "--strict-mcp-config" in command and "--no-session-persistence" in command
    assert option["--allowedTools"] == "mcp__atlas__run_sql"
    assert json.loads(option["--json-schema"]) == {"type": "object"}


def test_parse_success_sums_usage() -> None:
    result = parse_output(subprocess.CompletedProcess([], 0, cli_json("hi", {"a": 1}), ""), 42)
    assert (result.text, result.structured, result.model) == ("hi", {"a": 1}, "claude-haiku-5-5")
    assert (result.tokens_in, result.tokens_out, result.cache_write, result.cache_read) == (100, 20, 10, 5)
    assert result.latency_ms == 42


@pytest.mark.parametrize(
    ("stdout", "stderr", "error"),
    [
        ("", "Not logged in. Please run /login", ClaudeCodeUnavailable),
        (cli_json("Invalid API key · Please run /login", is_error=True), "", ClaudeCodeUnavailable),
        (cli_json("overloaded", is_error=True, api_error_status=529), "", ClaudeCodeUnavailable),
        (cli_json("boom", is_error=True, subtype="error_during_execution"), "", ClaudeCodeError),
        ("not json", "", ClaudeCodeError),
    ],
)
def test_parse_errors(stdout: str, stderr: str, error: type) -> None:
    with pytest.raises(error):
        parse_output(subprocess.CompletedProcess([], 1, stdout, stderr), 0)


def test_timeout_is_unavailable() -> None:
    def slow(command, **kwargs):
        raise subprocess.TimeoutExpired(command, 1)

    with pytest.raises(ClaudeCodeUnavailable):
        run_claude(ClaudeCodeSettings(command="x"), model="m", system="s", prompt="p", runner=slow)


def test_provider_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    config = LLMConfig()
    assert config.active_provider() == "anthropic"
    monkeypatch.setenv("ATLAS_LLM_PROVIDER", "claude-code")
    assert config.active_provider() == "claude_code"
    monkeypatch.setenv("ATLAS_LLM_PROVIDER", "openai")
    with pytest.raises(ValueError):
        config.active_provider()


# Extraction (gap-fill) through the CLI ---------------------------------------------------


def test_gap_fill_via_claude_code(ingested, sentinel_repo: Path) -> None:
    config, connection, relative, _ = _store_with_gap(ingested, sentinel_repo)
    claude_code_config(config)
    real_quote = 'response = requests.get(f"{BASE_URL}/v2/alerts?cursor={cursor}", headers=self.headers)'
    fake = FakeClaude([cli_json("", {"endpoints": [_endpoint(relative, real_quote)]})])
    run_id = repository.start_run(connection, "fill_gaps", [])
    counters = GapFillStage(config, connection, LLMClient(config.llm, connection, run_id, runner=fake)).run()

    assert counters["filled"] == 1 and counters["facts_added"] == 1
    option = dict(zip(fake.calls[0]["command"], fake.calls[0]["command"][1:], strict=False))
    assert option["--model"] == config.llm.models.extraction
    assert json.loads(option["--json-schema"])["type"] == "object"
    assert "def helper" not in fake.calls[0]["input"]
    logged = connection.execute(
        "SELECT model, tokens_in, tokens_out, cache_read_tokens FROM llm_calls"
    ).fetchone()
    assert tuple(logged) == ("claude-haiku-5-5", 110, 20, 5)


# MCP tool server ---------------------------------------------------------------------------


@pytest.fixture
def mcp(ingested, tmp_path: Path):
    config, db_path = ingested
    connection = connect_read_only(db_path)
    yield McpToolServer(AgentTools(connection, config), tmp_path / "log.jsonl", max_tool_calls=2)
    connection.close()


def test_mcp_protocol_lists_and_calls_tools(mcp: McpToolServer) -> None:
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "get_evidence", "arguments": {"fact_table": "integrations", "fact_ids": [1]}},
        },
        {"jsonrpc": "2.0", "id": 4, "method": "nope"},
    ]
    stdin = io.BytesIO("".join(json.dumps(r) + "\n" for r in requests).encode())
    stdout = io.BytesIO()
    serve(mcp, stdin, stdout)
    replies = [json.loads(line) for line in stdout.getvalue().decode().splitlines()]

    assert [reply["id"] for reply in replies] == [1, 2, 3, 4]  # no reply to the notification
    assert replies[0]["result"]["protocolVersion"] == "2025-06-18"
    names = {tool["name"] for tool in replies[1]["result"]["tools"]}
    assert {name.removeprefix("mcp__atlas__") for name in tool_names()} == names
    assert replies[2]["result"]["isError"] is False
    assert replies[3]["error"]["code"] == -32601

    logged = json.loads(mcp.log_path.read_text(encoding="utf-8").splitlines()[0])
    assert logged["name"] == "get_evidence" and logged["citations"]
    assert logged["citations"][0]["id"].startswith("E")


def test_mcp_enforces_tool_budget(mcp: McpToolServer) -> None:
    for _ in range(2):
        assert mcp.call("run_sql", {"query": "SELECT 1"})[1] is False
    text, is_error = mcp.call("run_sql", {"query": "SELECT 1"})
    assert is_error and "budget" in text


def test_mcp_server_runs_as_a_process(ingested, tmp_path: Path) -> None:
    config, db_path = ingested
    config_json = tmp_path / "config.json"
    config_json.write_text(config.model_dump_json(), encoding="utf-8")
    import sys

    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "run_sql", "arguments": {"query": "SELECT COUNT(*) AS n FROM integrations"}},
        },
    ]
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "atlas.agent.mcp_server",
            "--db",
            str(db_path),
            "--config-json",
            str(config_json),
            "--log",
            str(tmp_path / "l.jsonl"),
        ],
        input="".join(json.dumps(r) + "\n" for r in requests),
        capture_output=True,
        text=True,
        timeout=60,
    )
    replies = [json.loads(line) for line in completed.stdout.splitlines()]
    assert replies[1]["result"]["isError"] is False, completed.stderr
    assert '"n"' in replies[1]["result"]["content"][0]["text"]


# Agent through the CLI ---------------------------------------------------------------------


def _act_like_claude(answer: str):
    """Simulate `claude -p`: start our MCP server config's tools in-process, call one, then answer."""

    def run(call: dict) -> str:
        server_args = call["mcp"]["mcpServers"]["atlas"]["args"]
        option = dict(zip(server_args, server_args[1:], strict=False))
        from atlas.config import AtlasConfig

        config = AtlasConfig.model_validate_json(Path(option["--config-json"]).read_text(encoding="utf-8"))
        connection = connect_read_only(Path(option["--db"]))
        try:
            server = McpToolServer(
                AgentTools(connection, config), Path(option["--log"]), int(option["--max-tool-calls"])
            )
            server.call("get_evidence", {"fact_table": "integrations", "fact_ids": [1]})
        finally:
            connection.close()
        return cli_json(answer, modelUsage={"claude-sonnet-5-5": {"inputTokens": 900, "outputTokens": 80}})

    return run


def test_agent_via_claude_code_checks_citations_and_traces(ingested) -> None:
    config, db_path = ingested
    claude_code_config(config)
    fake = FakeClaude([_act_like_claude("One integration [E1] and a made-up one [E999].")])
    answer = Agent(config, db_path, runner=fake).ask("What is integration 1?")

    assert answer.answer == "One integration [E1] and a made-up one."
    assert [c["id"] for c in answer.citations] == ["E1"]
    assert answer.removed_citations == ["E999"]
    assert answer.usage["tool_calls"] == 1 and answer.usage["tokens_in"] == 900

    call = fake.calls[0]
    option = dict(zip(call["command"], call["command"][1:], strict=False))
    assert option["--model"] == config.llm.models.agent
    assert option["--allowedTools"].split(",") == tool_names()
    assert "mcp__atlas__" in call["system"]
    assert call["input"] == "What is integration 1?"

    connection = repository.connect(db_path)
    trace = load_trace(connection, answer.trace_id)
    connection.close()
    assert [step["kind"] for step in trace["steps"]] == ["tool", "llm", "check"]
    assert trace["llm_calls"][0]["model"] == "claude-sonnet-5-5"


def test_agent_via_claude_code_not_logged_in(ingested) -> None:
    config, db_path = ingested
    claude_code_config(config)
    fake = FakeClaude([subprocess.CompletedProcess([], 1, "", "Not logged in · Please run /login")])
    with pytest.raises(AgentUnavailableError, match="not logged in"):
        Agent(config, db_path, runner=fake).ask("anything")


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to delete a folder in use")
def test_answer_survives_a_scratch_folder_that_cannot_be_deleted() -> None:
    held = []

    def runner(command, **kwargs):
        held.append(open(Path(kwargs["cwd"]) / "held.txt", "w"))  # noqa: SIM115 - kept open on purpose
        return subprocess.CompletedProcess(command, 0, cli_json("done"), "")

    try:
        result = run_claude(ClaudeCodeSettings(), model="m", system="s", prompt="p", runner=runner)
    finally:
        for file in held:
            file.close()
    assert result.text == "done"
