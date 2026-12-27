"""The agent's tools as a stdio MCP server, for the `claude_code` provider.

`claude -p` starts this process (see atlas.agent.loop) and calls the same AgentTools the API loop uses, on
a read-only connection. Each call is appended to a JSON-lines log with its output and the citations it
minted; after `claude -p` exits, the loop reads the log to write the trace and run the citation check.
The tool budget is enforced here, because the CLI has no per-tool-call limit.

Protocol: MCP over stdio, newline-delimited JSON-RPC 2.0 (initialize, tools/list, tools/call, ping).
"""

import argparse
import json
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, BinaryIO

from atlas.agent.tools import TOOL_DEFINITIONS, AgentTools, connect_read_only
from atlas.config import AtlasConfig

SERVER_NAME = "atlas"
DEFAULT_PROTOCOL = "2025-06-18"


def tool_names() -> list[str]:
    """Tool names as Claude Code exposes them (for --allowedTools)."""
    return [f"mcp__{SERVER_NAME}__{definition['name']}" for definition in TOOL_DEFINITIONS]


class McpToolServer:
    def __init__(self, tools: AgentTools, log_path: Path, max_tool_calls: int):
        self.tools = tools
        self.log_path = log_path
        self.max_tool_calls = max_tool_calls
        self.calls = 0

    def handle(self, message: dict) -> dict | None:
        method = message.get("method")
        message_id = message.get("id")
        if message_id is None:  # a notification, e.g. notifications/initialized
            return None
        if method == "initialize":
            requested = (message.get("params") or {}).get("protocolVersion") or DEFAULT_PROTOCOL
            result: Any = {
                "protocolVersion": requested,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": "1"},
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {
                "tools": [
                    {
                        "name": definition["name"],
                        "description": definition["description"],
                        "inputSchema": definition["input_schema"],
                    }
                    for definition in TOOL_DEFINITIONS
                ]
            }
        elif method == "tools/call":
            params = message.get("params") or {}
            text, is_error = self.call(str(params.get("name")), params.get("arguments") or {})
            result = {"content": [{"type": "text", "text": text}], "isError": is_error}
        else:
            return {
                "jsonrpc": "2.0",
                "id": message_id,
                "error": {"code": -32601, "message": f"Unknown method {method}"},
            }
        return {"jsonrpc": "2.0", "id": message_id, "result": result}

    def call(self, name: str, arguments: dict) -> tuple[str, bool]:
        self.calls += 1
        started = time.monotonic()
        started_at = time.time()
        before = set(self.tools.citations)
        if self.calls > self.max_tool_calls:
            text = (
                f"Tool budget of {self.max_tool_calls} calls reached. Answer now from the results you already "
                "have, and say what you could not check."
            )
            is_error, row_count = True, None
        else:
            result = self.tools.execute(name, arguments)
            text, is_error, row_count = result.content, result.is_error, result.row_count
        minted = [asdict(self.tools.citations[key]) for key in self.tools.citations if key not in before]
        entry = {
            "name": name,
            "input": arguments,
            "output": text,
            "is_error": is_error,
            "row_count": row_count,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "started_at": started_at,
            "citations": minted,
        }
        with self.log_path.open("a", encoding="utf-8") as log:
            log.write(json.dumps(entry, default=str) + "\n")
        return text, is_error


def serve(server: McpToolServer, stdin: BinaryIO, stdout: BinaryIO) -> None:
    for raw in stdin:
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            reply: dict | None = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }
        else:
            reply = server.handle(message) if isinstance(message, dict) else None
        if reply is not None:
            stdout.write((json.dumps(reply, default=str) + "\n").encode("utf-8"))
            stdout.flush()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="IntegrationAtlas agent tools as an MCP server")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--config-json", type=Path, required=True, help="AtlasConfig dumped as JSON")
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--max-tool-calls", type=int, default=8)
    args = parser.parse_args(argv)

    config = AtlasConfig.model_validate_json(args.config_json.read_text(encoding="utf-8"))
    connection = connect_read_only(args.db)
    try:
        server = McpToolServer(AgentTools(connection, config), args.log, args.max_tool_calls)
        serve(server, sys.stdin.buffer, sys.stdout.buffer)
    finally:
        connection.close()


if __name__ == "__main__":
    main()
