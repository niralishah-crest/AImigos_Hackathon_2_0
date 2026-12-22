"""A scripted stand-in for the anthropic client, so LLM stages are tested offline."""

import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

Responder = Any | Callable[[dict], Any]


def text_block(text: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=text)


def tool_use(name: str, arguments: dict, block_id: str = "tu_1") -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", id=block_id, name=name, input=arguments)


def response(
    content: list, stop_reason: str = "end_turn", tokens: tuple[int, int] = (100, 20)
) -> SimpleNamespace:
    usage = SimpleNamespace(
        input_tokens=tokens[0],
        output_tokens=tokens[1],
        cache_creation_input_tokens=0,
        cache_read_input_tokens=0,
    )
    return SimpleNamespace(content=content, stop_reason=stop_reason, usage=usage, model="fake-model")


def json_response(data: dict) -> SimpleNamespace:
    return response([text_block(json.dumps(data))])


class _Messages:
    def __init__(self, owner: "FakeSDK"):
        self.owner = owner

    def create(self, **kwargs: Any) -> Any:
        self.owner.calls.append(kwargs)
        if not self.owner.script:
            raise AssertionError("FakeSDK: no scripted response left")
        item = self.owner.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item(kwargs) if callable(item) else item


class FakeSDK:
    def __init__(self, script: list[Responder]):
        self.script = list(script)
        self.calls: list[dict] = []
        self.messages = _Messages(self)
        self.beta = SimpleNamespace(messages=self.messages)


def last_tool_result(kwargs: dict) -> dict:
    """The JSON content of the most recent tool_result the agent sent back."""
    for message in reversed(kwargs["messages"]):
        if message["role"] == "user" and isinstance(message["content"], list):
            return json.loads(message["content"][-1]["content"])
    raise AssertionError("no tool result yet")
