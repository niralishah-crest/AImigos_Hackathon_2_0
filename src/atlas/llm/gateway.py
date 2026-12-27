"""OpenAI chat format <-> the Anthropic message shapes used by the agent loop and extraction.

The hackathon's gateway serves Claude behind an OpenAI-compatible API. Translating here lets the agent
loop, tools and citation check stay the same for every provider.
"""

import json
import os
import ssl
from types import SimpleNamespace
from typing import Any

URL_ENV = "ATLAS_GATEWAY_URL"
API_KEY_ENV = "ATLAS_GATEWAY_API_KEY"
MODEL_PREFIX_ENV = "ATLAS_GATEWAY_MODEL_PREFIX"
CA_BUNDLE_ENV = "ATLAS_GATEWAY_CA_BUNDLE"

# Carries the gateway's assistant message through the agent loop, so it goes back exactly as received
# (fields the OpenAI format doesn't define, such as thinking blocks, included).
RAW_MESSAGE = "openai_message"

_STOP_REASONS = {
    "stop": "end_turn",
    "tool_calls": "tool_use",
    "length": "max_tokens",
    "content_filter": "refusal",
}


class GatewayFormatError(Exception):
    """The gateway replied, but the reply can't be used."""


class GatewayUnavailable(Exception):
    """The gateway is not set up, can't be reached, or refused the request."""


def _setting(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise GatewayUnavailable(f"{name} is not set. Add it to .env (see .env.example).")
    return value


def create_client(timeout_seconds: int) -> Any:
    # openai 3.x is built on httpx2, so the custom TLS client must be an httpx2 one.
    import httpx2
    from openai import OpenAI

    url, api_key, ca_bundle = _setting(URL_ENV), _setting(API_KEY_ENV), _setting(CA_BUNDLE_ENV)
    try:
        context = ssl.create_default_context(cafile=ca_bundle)
    except (OSError, ssl.SSLError) as error:
        raise GatewayUnavailable(f"{CA_BUNDLE_ENV}: can't load the certificate file ({error})") from error
    return OpenAI(
        base_url=url,
        api_key=api_key,
        timeout=timeout_seconds,
        max_retries=2,
        http_client=httpx2.Client(verify=context, timeout=timeout_seconds),
    )


def send(client: Any, model: str, **request: Any) -> SimpleNamespace:
    """One chat completion for a `claude-*` model name, returned in the Anthropic response shape."""
    import openai

    gateway_name = gateway_model(model, _setting(MODEL_PREFIX_ENV))
    try:
        completion = client.chat.completions.create(model=gateway_name, **request)
    except openai.APITimeoutError as error:  # a subclass of APIConnectionError, so it comes first
        raise GatewayUnavailable("The AI gateway did not answer in time.") from error
    except openai.APIConnectionError as error:
        raise GatewayUnavailable(
            "Can't reach the AI gateway. Connect to the company network or VPN, and check the hosts file entry "
            f"and {CA_BUNDLE_ENV}."
        ) from error
    except openai.APIStatusError as error:
        raise GatewayUnavailable(_explain(error, gateway_name)) from error
    except (openai.APIError, json.JSONDecodeError) as error:
        raise GatewayUnavailable(f"The AI gateway's reply was not usable. Check {URL_ENV}.") from error
    if not getattr(completion, "choices", None):  # e.g. an HTML page from a wrong URL
        raise GatewayUnavailable(f"The AI gateway's reply had no answer in it. Check {URL_ENV}.")
    response = from_openai(completion)
    response.model = model  # logs, prices and the extraction cache use the plain name
    return response


def _explain(error: Any, gateway_name: str) -> str:
    text = str(error)
    if "budget has been exceeded" in text.lower():
        return "The AI gateway's team budget is used up."
    if "not allowed to access model" in text.lower():
        return f"The gateway key can't use model {gateway_name}. Check {MODEL_PREFIX_ENV}."
    if error.status_code == 401:
        return f"The AI gateway rejected the key. Check {API_KEY_ENV}."
    if error.status_code == 429:
        return "The AI gateway's rate limit was reached. Try again shortly."
    return f"AI gateway error {error.status_code}: {text[:300]}"


def to_openai_tools(tools: list[dict]) -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool["description"],
                "parameters": tool["input_schema"],
            },
        }
        for tool in tools
    ]


def to_openai_messages(system: str, messages: list[dict], cache_system: bool) -> list[dict]:
    system_content: Any = system
    if cache_system:
        system_content = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
    converted: list[dict] = [{"role": "system", "content": system_content}]
    for message in messages:
        content = message["content"]
        if isinstance(content, str):
            converted.append({"role": message["role"], "content": content})
        elif message["role"] == "assistant":
            converted.extend(block.message for block in content if block.type == RAW_MESSAGE)
        else:
            converted.extend(_tool_message(result) for result in content)
    return converted


def _tool_message(result: dict) -> dict:
    # The OpenAI format has no error flag on tool results, so say it in the text.
    prefix = "ERROR: " if result.get("is_error") else ""
    return {"role": "tool", "tool_call_id": result["tool_use_id"], "content": prefix + result["content"]}


def from_openai(completion: Any) -> SimpleNamespace:
    choice = completion.choices[0]
    message = choice.message
    content = []
    if message.content:
        content.append(SimpleNamespace(type="text", text=message.content))
    for call in message.tool_calls or []:
        content.append(
            SimpleNamespace(
                type="tool_use",
                id=call.id,
                name=call.function.name,
                input=_arguments(call.function.name, call.function.arguments, choice.finish_reason),
            )
        )
    content.append(SimpleNamespace(type=RAW_MESSAGE, message=message.model_dump(exclude_none=True)))
    return SimpleNamespace(
        content=content,
        stop_reason=_STOP_REASONS.get(choice.finish_reason, choice.finish_reason),
        model=completion.model,
        usage=_usage(completion.usage),
    )


def _arguments(tool: str, raw: str, finish_reason: str) -> dict:
    if not raw and finish_reason != "length":
        return {}  # a tool called without arguments
    try:
        arguments = json.loads(raw)
    except json.JSONDecodeError as error:
        reason = "cut off at max_tokens" if finish_reason == "length" else "not valid JSON"
        raise GatewayFormatError(f"arguments for tool {tool} were {reason}") from error
    if not isinstance(arguments, dict):
        raise GatewayFormatError(f"arguments for tool {tool} were not an object")
    return arguments


def _usage(usage: Any) -> SimpleNamespace:
    details = getattr(usage, "prompt_tokens_details", None)
    cached = getattr(details, "cached_tokens", 0) or 0
    prompt = getattr(usage, "prompt_tokens", 0) or 0
    return SimpleNamespace(
        input_tokens=prompt - cached,  # OpenAI counts cached tokens inside the prompt total
        output_tokens=getattr(usage, "completion_tokens", 0) or 0,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=cached,
    )


def gateway_model(model: str, prefix: str) -> str:
    return prefix + model.removeprefix("claude-")
