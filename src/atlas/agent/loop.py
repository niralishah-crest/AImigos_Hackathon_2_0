"""The Q&A agent loop (design section 7).

A manual Messages API tool loop, so every step can be traced to `agent_steps` and the answer can be
citation-checked before it is returned. Each question is one `runs` row (kind 'ask') plus one
`agent_runs` row; its LLM calls go to `llm_calls`.
"""

import json
import re
import sqlite3
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from atlas.agent.mcp_server import tool_names
from atlas.agent.prompt import build_system_prompt
from atlas.agent.tools import TOOL_DEFINITIONS, AgentTools, Citation, connect_read_only
from atlas.config import AtlasConfig
from atlas.llm.claude_code import Runner
from atlas.llm.client import LLMClient, LLMError, LLMUnavailable
from atlas.store import repository

SCHEMA_VERSION = "1"
CITATION_MARKER = re.compile(r"\[((?:[EDVW]\d+)(?:\s*,\s*[EDVW]\d+)*)\]")
NOT_FOUND = "Not documented in the indexed sources."
STEP_OUTPUT_CHARS = 8000
MAX_TURNS_SLACK = 4
DATA_TOOLS = {"run_sql", "explain_priority"}
CONTEXT_TURNS = 3
CONTEXT_ANSWER_CHARS = 3000


@dataclass
class AgentAnswer:
    answer: str
    citations: list[dict]
    trace_id: str
    usage: dict
    status: str = "ok"
    removed_citations: list[str] = field(default_factory=list)
    from_data: bool = False  # a query returned rows, so an answer without citations is still computed

    def to_dict(self) -> dict:
        return {
            "schema_version": SCHEMA_VERSION,
            "answer": self.answer,
            "citations": self.citations,
            "trace_id": self.trace_id,
            "usage": self.usage,
            "status": self.status,
        }


class AgentUnavailableError(Exception):
    def __init__(self, message: str, trace_id: str, partial: list[dict]):
        super().__init__(message)
        self.trace_id = trace_id
        self.partial = partial


def trace_id_for(agent_run_id: int) -> str:
    return f"ar_{agent_run_id:06d}"


def parse_trace_id(trace_id: str) -> int | None:
    match = re.fullmatch(r"ar_(\d+)", trace_id)
    return int(match.group(1)) if match else None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _dump(block: Any) -> Any:
    if hasattr(block, "model_dump"):
        return block.model_dump(exclude_none=True)
    if isinstance(block, dict):
        return block
    return {key: value for key, value in vars(block).items() if not key.startswith("_")}


def check_citations(answer: str, known: dict[str, Citation]) -> tuple[str, list[str], list[str]]:
    """Keep only citation ids a tool returned in this run. Returns (answer, kept ids in order, removed ids)."""
    kept: list[str] = []
    removed: list[str] = []

    def replace(match: re.Match) -> str:
        ids = [value.strip() for value in match.group(1).split(",")]
        valid = [value for value in ids if value in known]
        removed.extend(value for value in ids if value not in known)
        for value in valid:
            if value not in kept:
                kept.append(value)
        return "".join(f"[{value}]" for value in valid)

    cleaned = CITATION_MARKER.sub(replace, answer)
    cleaned = re.sub(r"[ \t]+([.,;:])", r"\1", cleaned)
    return cleaned.strip(), kept, removed


def scoped_question(question: str, platforms: list[str] | None) -> str:
    if not platforms:
        return question
    names = ", ".join(f"'{name}'" for name in platforms)
    return (
        f"{question}\n\n(Scope set by the user: consider only integrations on these platforms: {names}. "
        f"Filter every query on platform IN ({names}) and say that the answer is limited to them.)"
    )


def earlier_turns(connection: sqlite3.Connection, conversation_id: str) -> list[tuple[str, str]]:
    """The last answered questions of a conversation, oldest first, as (question, answer)."""
    rows = connection.execute(
        "SELECT question, answer FROM agent_runs WHERE conversation_id = ? AND status = 'ok' "
        "AND answer IS NOT NULL ORDER BY id DESC LIMIT ?",
        (conversation_id, CONTEXT_TURNS),
    ).fetchall()
    return [(row["question"], row["answer"]) for row in reversed(rows)]


def question_in_context(question: str, turns: list[tuple[str, str]]) -> str:
    """Put earlier turns before the question, so "those" and "it" can be resolved."""
    if not turns:
        return question
    parts = []
    for asked, answer in turns:
        # Citation ids are only valid in the run that fetched them.
        text = re.sub(r" ?" + CITATION_MARKER.pattern, "", answer)
        if len(text) > CONTEXT_ANSWER_CHARS:
            text = text[:CONTEXT_ANSWER_CHARS] + " ... (shortened)"
        parts.append(f"User: {asked}\nYou: {text}")
    history = "\n\n".join(parts)
    return (
        "Earlier turns of this conversation, oldest first. Use them only to work out what the new question "
        'refers to (for example "those", "it" or a platform or product it leaves out), and keep to that '
        "subject. Query the tools again for every fact and citation. If the new question stands on its own, "
        f"ignore them.\n<earlier_turns>\n{history}\n</earlier_turns>\n\nNew question: {question}"
    )


class Agent:
    def __init__(self, config: AtlasConfig, db_path: Path, sdk: Any = None, runner: Runner | None = None):
        self.config = config
        self.db_path = db_path
        self.sdk = sdk
        self.runner = runner

    def ask(
        self, question: str, platforms: list[str] | None = None, conversation_id: str | None = None
    ) -> AgentAnswer:
        """Answer `question`; with `platforms`, only integrations on those platforms are considered.

        With `conversation_id`, the last turns of that conversation are given to the model as context.
        """
        started = time.monotonic()
        writer = repository.connect(self.db_path)
        reader = connect_read_only(self.db_path)
        try:
            turns = earlier_turns(writer, conversation_id) if conversation_id else []
            run_id = repository.start_run(writer, "ask", [])
            with writer:
                agent_run_id = writer.execute(
                    "INSERT INTO agent_runs (run_id, question, conversation_id, created_at) VALUES (?, ?, ?, ?)",
                    (run_id, question, conversation_id, _now()),
                ).lastrowid
            trace = _Trace(writer, agent_run_id)
            llm = LLMClient(self.config.llm, writer, run_id, self.sdk, self.runner)
            tools = AgentTools(reader, self.config)
            system = build_system_prompt(reader, self.config)
            loop = self._loop_claude_code if llm.provider == "claude_code" else self._loop
            try:
                prompt = question_in_context(scoped_question(question, platforms), turns)
                text, tool_calls = loop(prompt, system, llm, tools, trace)
            except (LLMUnavailable, LLMError) as error:
                self._finish(writer, run_id, agent_run_id, llm, None, [], "error", 0, started)
                raise AgentUnavailableError(
                    str(error), trace_id_for(agent_run_id), trace.partial()
                ) from error

            answer, kept, removed = check_citations(text or NOT_FOUND, tools.citations)
            trace.step(
                "check",
                "citation_check",
                {"cited": kept + removed},
                {"kept": kept, "removed": removed},
                is_error=bool(removed),
            )
            citations = [_citation_out(tools.citations[value]) for value in kept]
            usage = self._finish(
                writer, run_id, agent_run_id, llm, answer, citations, "ok", tool_calls, started
            )
            return AgentAnswer(
                answer,
                citations,
                trace_id_for(agent_run_id),
                usage,
                removed_citations=removed,
                from_data=trace.data_used,
            )
        finally:
            reader.close()
            writer.close()

    def _loop(
        self, question: str, system: str, llm: LLMClient, tools: AgentTools, trace: "_Trace"
    ) -> tuple[str, int]:
        settings = self.config.llm.agent
        messages: list[dict] = [{"role": "user", "content": question}]
        tool_calls = 0
        for _turn in range(settings.max_tool_calls + MAX_TURNS_SLACK):
            turn_started = time.monotonic()
            response = llm.agent_turn(system, messages, TOOL_DEFINITIONS)
            content = list(response.content)
            texts = "".join(block.text for block in content if getattr(block, "type", None) == "text")
            trace.step(
                "llm",
                getattr(response, "model", None) or self.config.llm.models.agent,
                {"stop_reason": response.stop_reason},
                texts or None,
                latency_ms=int((time.monotonic() - turn_started) * 1000),
            )
            if response.stop_reason == "refusal":
                return "The model declined to answer this question.", tool_calls
            if response.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": content})
                continue
            tool_uses = [block for block in content if getattr(block, "type", None) == "tool_use"]
            if not tool_uses:
                return texts, tool_calls

            # Pass the assistant turn back unchanged (thinking blocks included).
            messages.append({"role": "assistant", "content": content})
            results = []
            for block in tool_uses:
                tool_calls += 1
                step_started = time.monotonic()
                if tool_calls > settings.max_tool_calls:
                    result_text = (
                        f"Tool budget of {settings.max_tool_calls} calls reached. Answer now from the results "
                        "you already have, and say what you could not check."
                    )
                    is_error, row_count = True, None
                else:
                    arguments = block.input if isinstance(block.input, dict) else json.loads(block.input)
                    result = tools.execute(block.name, arguments)
                    result_text, is_error, row_count = result.content, result.is_error, result.row_count
                trace.step(
                    "tool",
                    block.name,
                    block.input,
                    result_text,
                    row_count=row_count,
                    is_error=is_error,
                    latency_ms=int((time.monotonic() - step_started) * 1000),
                )
                item = {"type": "tool_result", "tool_use_id": block.id, "content": result_text}
                if is_error:
                    item["is_error"] = True
                results.append(item)
            messages.append({"role": "user", "content": results})
        return "", tool_calls

    def _loop_claude_code(
        self, question: str, system: str, llm: LLMClient, tools: AgentTools, trace: "_Trace"
    ) -> tuple[str, int]:
        """Run the whole tool loop in one `claude -p`, with the tools served by atlas.agent.mcp_server."""
        settings = self.config.llm.agent
        with tempfile.TemporaryDirectory(prefix="atlas-agent-", ignore_cleanup_errors=True) as scratch:
            workdir = Path(scratch)
            log_path = workdir / "tool_calls.jsonl"
            config_path = workdir / "config.json"
            config_path.write_text(self.config.model_dump_json(), encoding="utf-8")
            mcp_config = {
                "mcpServers": {
                    "atlas": {
                        "type": "stdio",
                        "command": sys.executable,
                        # Import atlas from this checkout even when the package isn't installed.
                        "env": {"PYTHONPATH": str(Path(__file__).resolve().parents[2])},
                        "args": [
                            "-m",
                            "atlas.agent.mcp_server",
                            "--db",
                            str(self.db_path.resolve()),
                            "--config-json",
                            str(config_path),
                            "--log",
                            str(log_path),
                            "--max-tool-calls",
                            str(settings.max_tool_calls),
                        ],
                    }
                }
            }
            system_text = (
                system
                + "\n\nThe tools above are provided by the `atlas` MCP server, named mcp__atlas__<tool>."
            )
            cli_offset = trace.elapsed_ms()
            try:
                result = llm.agent_via_claude_code(system_text, question, mcp_config, tool_names())
            finally:
                tool_calls = self._replay_tool_log(log_path, tools, trace)
        trace.step(
            "llm",
            result.model or self.config.llm.models.agent,
            {"provider": "claude_code", "turns": result.num_turns, "stop_reason": result.stop_reason},
            result.text or None,
            latency_ms=result.latency_ms,
            offset_ms=cli_offset,
        )
        if result.stop_reason == "refusal":
            return "The model declined to answer this question.", tool_calls
        return result.text, tool_calls

    @staticmethod
    def _replay_tool_log(log_path: Path, tools: AgentTools, trace: "_Trace") -> int:
        if not log_path.exists():
            return 0
        count = 0
        for line in log_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            entry = json.loads(line)
            count += 1
            for citation in entry.get("citations") or []:
                tools.citations[citation["id"]] = Citation(**citation)
            started_at = entry.get("started_at")
            trace.step(
                "tool",
                entry["name"],
                entry.get("input"),
                entry.get("output"),
                row_count=entry.get("row_count"),
                is_error=bool(entry.get("is_error")),
                latency_ms=entry.get("latency_ms") or 0,
                offset_ms=max(0, int((started_at - trace.wall_started) * 1000)) if started_at else None,
            )
        return count

    def _finish(
        self,
        writer: sqlite3.Connection,
        run_id: int,
        agent_run_id: int,
        llm: LLMClient,
        answer: str | None,
        citations: list[dict],
        status: str,
        tool_calls: int,
        started: float,
    ) -> dict:
        latency_ms = int((time.monotonic() - started) * 1000)
        usage = {
            "tokens_in": llm.tokens_in,
            "tokens_out": llm.tokens_out,
            "cost_usd": round(llm.cost_usd, 6),
            "latency_ms": latency_ms,
            "tool_calls": tool_calls,
        }
        with writer:
            writer.execute(
                "UPDATE agent_runs SET answer = ?, citations = ?, status = ?, tool_calls = ?, tokens_in = ?, "
                "tokens_out = ?, cost_usd = ?, latency_ms = ? WHERE id = ?",
                (
                    answer,
                    json.dumps(citations),
                    status,
                    tool_calls,
                    llm.tokens_in,
                    llm.tokens_out,
                    llm.cost_usd,
                    latency_ms,
                    agent_run_id,
                ),
            )
        repository.finish_run(
            writer,
            run_id,
            status,
            {"tokens_in": llm.tokens_in, "tokens_out": llm.tokens_out, "cost_usd": llm.cost_usd},
        )
        return usage


def _citation_out(citation: Citation) -> dict:
    data = {"id": citation.id, "title": citation.title, "url": citation.url, "quote": citation.quote}
    if citation.file_path:
        data["file_path"] = citation.file_path
    if citation.line:
        data["line"] = citation.line
    return data


class _Trace:
    def __init__(self, connection: sqlite3.Connection, agent_run_id: int):
        self.connection = connection
        self.agent_run_id = agent_run_id
        self.count = 0
        self._partial: list[dict] = []
        self.data_used = False
        self.started = time.monotonic()
        self.wall_started = time.time()

    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)

    def step(
        self,
        kind: str,
        name: str,
        input_value: Any,
        output: Any,
        *,
        row_count: int | None = None,
        is_error: bool = False,
        latency_ms: int = 0,
        offset_ms: int | None = None,
    ) -> None:
        """Record a finished step. Its start offset defaults to now minus its duration."""
        self.count += 1
        if offset_ms is None:
            offset_ms = max(0, self.elapsed_ms() - latency_ms)
        input_text = input_value if isinstance(input_value, str) else json.dumps(input_value, default=str)
        output_text = output if isinstance(output, str) or output is None else json.dumps(output, default=str)
        if kind == "tool":
            self.data_used |= name in DATA_TOOLS and bool(row_count) and not is_error
            self._partial.append({"tool": name, "input": input_value, "output": (output_text or "")[:2000]})
        with self.connection:
            self.connection.execute(
                "INSERT INTO agent_steps (agent_run_id, step, kind, name, input, output, row_count, is_error, "
                "latency_ms, offset_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    self.agent_run_id,
                    self.count,
                    kind,
                    name,
                    input_text,
                    (output_text or "")[:STEP_OUTPUT_CHARS] or None,
                    row_count,
                    int(is_error),
                    latency_ms,
                    offset_ms,
                ),
            )

    def partial(self) -> list[dict]:
        return self._partial


def load_trace(connection: sqlite3.Connection, trace_id: str) -> dict | None:
    agent_run_id = parse_trace_id(trace_id)
    if agent_run_id is None:
        return None
    run = connection.execute("SELECT * FROM agent_runs WHERE id = ?", (agent_run_id,)).fetchone()
    if not run:
        return None
    steps = [
        dict(row)
        for row in connection.execute(
            "SELECT step, kind, name, input, output, row_count, is_error, latency_ms, offset_ms FROM agent_steps "
            "WHERE agent_run_id = ? ORDER BY step",
            (agent_run_id,),
        )
    ]
    llm_calls = [
        dict(row)
        for row in connection.execute(
            "SELECT purpose, model, tokens_in, tokens_out, cache_read_tokens, latency_ms, cost_usd, created_at "
            "FROM llm_calls WHERE run_id = ? ORDER BY id",
            (run["run_id"],),
        )
    ]
    data = dict(run)
    data["citations"] = json.loads(data["citations"] or "[]")
    data["trace_id"] = trace_id
    data["steps"] = steps
    data["llm_calls"] = llm_calls
    return data
