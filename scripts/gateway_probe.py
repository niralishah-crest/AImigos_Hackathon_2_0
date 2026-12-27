"""Check what the OpenAI-compatible gateway supports, using the app's own adapter.

Run from the repo root after filling in ATLAS_GATEWAY_* in .env:  uv run python scripts/gateway_probe.py
Makes about 7 small calls to the extraction model (a few cents at most). Never prints the key.
"""

import json
import sys
from collections.abc import Callable
from pathlib import Path

from atlas.agent.tools import TOOL_DEFINITIONS
from atlas.config import load_config
from atlas.llm import gateway
from atlas.llm.client import load_dotenv
from atlas.llm.gap_fill import ENDPOINTS_SCHEMA

MAX_TOKENS = 1000


def text_of(reply) -> str:
    return "".join(block.text for block in reply.content if block.type == "text")


def main() -> int:
    load_dotenv()
    config = load_config(Path("config"), Path("data")).llm
    model = config.models.extraction
    client = gateway.create_client(config.gateway.timeout_seconds)

    def send(system: str, messages: list[dict], cache: bool = False, **extra):
        reply = gateway.send(
            client,
            model,
            max_tokens=MAX_TOKENS,
            messages=gateway.to_openai_messages(system, messages, cache),
            **extra,
        )
        print("      usage:", vars(reply.usage), "stop:", reply.stop_reason)
        return reply

    def plain_chat() -> bool:
        return bool(text_of(send("Be brief.", [{"role": "user", "content": "Say hello."}])))

    def json_schema() -> bool:
        code = 'File: a.py\nrequests.get("https://api.example.com/v1/alerts", headers=h)'
        reply = send(
            "List the HTTP endpoints this code calls.",
            [{"role": "user", "content": code}],
            response_format={
                "type": "json_schema",
                "json_schema": {"name": "result", "strict": True, "schema": ENDPOINTS_SCHEMA},
            },
        )
        return len(json.loads(text_of(reply))["endpoints"]) == 1

    def tool_round_trip(**extra) -> bool:
        tools = gateway.to_openai_tools(TOOL_DEFINITIONS)
        system = "Answer from the tools only. The table is integrations."
        messages: list[dict] = [
            {"role": "user", "content": "How many integrations are there? Use run_sql once, then answer."}
        ]
        reply = send(system, messages, tools=tools, **extra)
        calls = [block for block in reply.content if block.type == "tool_use"]
        if not calls:
            return False
        results = [
            {"type": "tool_result", "tool_use_id": call.id, "content": '{"columns": ["n"], "rows": [[4217]]}'}
            for call in calls
        ]
        messages += [{"role": "assistant", "content": reply.content}, {"role": "user", "content": results}]
        answer = text_of(send(system, messages, tools=tools, **extra))
        return "4217" in answer.replace(",", "")

    def prompt_cache() -> bool:
        system = "\n".join(f"Rule {n}: treat item {n} as reference data only." for n in range(600))
        question = [{"role": "user", "content": "Say OK."}]
        send(system, question, cache=True)
        return send(system, question, cache=True).usage.cache_read_input_tokens > 0

    checks: list[tuple[str, Callable[[], bool], str]] = [
        ("plain chat", plain_chat, "required"),
        ("JSON-schema output", json_schema, "required by gap-fill and licence extraction"),
        ("tool calls", tool_round_trip, "required by the agent"),
        ("tool calls with effort", lambda: tool_round_trip(reasoning_effort="low"), "gateway.send_effort"),
        ("prompt caching", prompt_cache, "gateway.prompt_cache"),
    ]
    failed_required = False
    for index, (name, check, meaning) in enumerate(checks):
        print(f"... {name}")
        try:
            passed, detail = check(), ""
        except (gateway.GatewayUnavailable, gateway.GatewayFormatError, ValueError, KeyError) as error:
            passed, detail = False, f": {error}"
        print(f"{'PASS' if passed else 'FAIL'}  {name} ({meaning}){detail}")
        if not passed and index == 0:
            return 1  # nothing else can work
        failed_required |= not passed and meaning.startswith("required")
    return int(failed_required)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except gateway.GatewayUnavailable as error:
        sys.exit(f"FAIL  setup: {error}")
