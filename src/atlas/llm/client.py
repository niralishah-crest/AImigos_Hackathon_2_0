"""The single place IntegrationAtlas calls Claude.

Every call is logged to `llm_calls` (tokens, cost, latency, prompt hash). Extraction calls are
cached by prompt hash in `llm_cache`, so re-running unchanged gaps costs no tokens.
Three providers (config `llm.provider`, or ATLAS_LLM_PROVIDER):
- anthropic: the Anthropic SDK. Credentials from `ant auth login`, or ANTHROPIC_API_KEY (e.g. from .env).
- claude_code: the local `claude -p` CLI with the user's Claude Code login (see atlas.llm.claude_code).
- gateway: an OpenAI-compatible gateway serving Claude, set up with ATLAS_GATEWAY_* (see atlas.llm.gateway).
"""

import hashlib
import json
import logging
import os
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from atlas.config import AgentSettings, ExtractionSettings, LLMConfig
from atlas.llm import gateway
from atlas.llm.claude_code import (
    ClaudeCodeError,
    ClaudeCodeUnavailable,
    CLIResult,
    Runner,
    run_claude,
)

logger = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
EXCERPT_CHARS = 2000


class LLMError(Exception):
    """The model answered, but not usably (refusal, truncated or invalid output)."""


class LLMUnavailable(Exception):
    """The API could not be reached or rejected the credentials, even after SDK retries."""


def load_dotenv(path: Path = Path(".env")) -> None:
    """Minimal .env loader: KEY=VALUE lines; existing environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        if value:
            os.environ.setdefault(key.strip(), value)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _text_of(response: Any) -> str:
    return "".join(block.text for block in response.content if getattr(block, "type", None) == "text")


def _usage(response: Any) -> tuple[int, int, int, int]:
    usage = response.usage
    return (
        getattr(usage, "input_tokens", 0) or 0,
        getattr(usage, "output_tokens", 0) or 0,
        getattr(usage, "cache_creation_input_tokens", 0) or 0,
        getattr(usage, "cache_read_input_tokens", 0) or 0,
    )


class LLMClient:
    def __init__(
        self,
        config: LLMConfig,
        connection: sqlite3.Connection,
        run_id: int,
        sdk: Any = None,
        runner: Runner | None = None,
    ):
        self.config = config
        self.provider = config.active_provider()
        self._runner = runner
        self.connection = connection
        self.run_id = run_id
        self._sdk = sdk
        self.tokens_in = 0
        self.tokens_out = 0
        self.cost_usd = 0.0

    @property
    def sdk(self) -> Any:
        if self._sdk is None:
            if self.provider == "gateway":
                self._sdk = gateway.create_client(self.config.gateway.timeout_seconds)
            else:
                import anthropic

                self._sdk = anthropic.Anthropic()
        return self._sdk

    @property
    def tokens_used(self) -> int:
        return self.tokens_in + self.tokens_out

    # Extraction: one structured-output call, cached by prompt hash ----------------------

    def extract_json(self, purpose: str, system: str, user: str, schema: dict) -> dict:
        model = self.config.models.extraction
        settings = self.config.extraction
        prompt_hash = hashlib.sha256(
            json.dumps([model, system, user, schema], sort_keys=True).encode()
        ).hexdigest()

        cached = self.connection.execute(
            "SELECT response FROM llm_cache WHERE prompt_hash = ?", (prompt_hash,)
        ).fetchone()
        if cached:
            self._log(purpose, model, prompt_hash, 0, 0, 0, 0, 0, user, cached[0], cached=True)
            return json.loads(cached[0])

        if self.provider == "claude_code":
            data = self._extract_via_claude_code(purpose, system, user, schema, prompt_hash)
            text = json.dumps(data)
            with self.connection:
                self.connection.execute(
                    "INSERT OR REPLACE INTO llm_cache (prompt_hash, model, response, created_at) VALUES (?, ?, ?, ?)",
                    (prompt_hash, model, text, _now()),
                )
            return data

        started = time.monotonic()
        messages = [{"role": "user", "content": user}]
        if self.provider == "gateway":
            response = self._send_to_gateway(
                model,
                settings,
                messages=gateway.to_openai_messages(system, messages, cache_system=False),
                response_format={
                    "type": "json_schema",
                    "json_schema": {"name": "result", "strict": True, "schema": schema},
                },
            )
        else:
            response = self._call(
                self.sdk.messages.create,
                model=model,
                max_tokens=settings.max_tokens,
                system=system,
                messages=messages,
                output_config={
                    "effort": settings.effort,
                    "format": {"type": "json_schema", "schema": schema},
                },
            )
        latency_ms = int((time.monotonic() - started) * 1000)
        tokens_in, tokens_out, cache_write, cache_read = _usage(response)
        text = _text_of(response)
        self._log(
            purpose,
            model,
            prompt_hash,
            tokens_in,
            tokens_out,
            cache_write,
            cache_read,
            latency_ms,
            user,
            text,
        )

        if response.stop_reason == "refusal":
            raise LLMError(f"{purpose}: model declined the request")
        if response.stop_reason == "max_tokens":
            raise LLMError(f"{purpose}: output truncated at max_tokens")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as error:
            if self.provider == "gateway":
                # A complete reply that isn't JSON means the gateway ignored the schema. Every call would
                # fail the same way, so stop the run instead of rejecting each item.
                raise LLMUnavailable(
                    "The AI gateway did not return JSON. Run scripts/gateway_probe.py."
                ) from error
            raise LLMError(f"{purpose}: invalid JSON ({error})") from error

        with self.connection:
            self.connection.execute(
                "INSERT OR REPLACE INTO llm_cache (prompt_hash, model, response, created_at) VALUES (?, ?, ?, ?)",
                (prompt_hash, model, text, _now()),
            )
        return data

    def _extract_via_claude_code(
        self, purpose: str, system: str, user: str, schema: dict, prompt_hash: str
    ) -> dict:
        model = self.config.models.extraction
        result = self._run_claude(
            model=model, system=system, prompt=user, effort=self.config.extraction.effort, json_schema=schema
        )
        self._log_cli(purpose, model, prompt_hash, user, result)
        if result.stop_reason == "refusal":
            raise LLMError(f"{purpose}: model declined the request")
        data = result.structured
        if data is None:
            try:
                data = json.loads(result.text)
            except json.JSONDecodeError as error:
                raise LLMError(f"{purpose}: no structured output from Claude Code ({error})") from error
        if not isinstance(data, dict):
            raise LLMError(f"{purpose}: structured output is not an object")
        return data

    # Agent via Claude Code: the whole tool loop runs inside one `claude -p` --------------

    def agent_via_claude_code(
        self, system: str, question: str, mcp_config: dict, allowed_tools: list[str]
    ) -> CLIResult:
        model = self.config.models.agent
        result = self._run_claude(
            model=model,
            system=system,
            prompt=question,
            effort=self.config.agent.effort,
            mcp_config=mcp_config,
            allowed_tools=allowed_tools,
        )
        prompt_hash = hashlib.sha256(question.encode()).hexdigest()
        self._log_cli("agent", model, prompt_hash, question, result)
        return result

    def _run_claude(self, **kwargs: Any) -> CLIResult:
        try:
            return run_claude(self.config.claude_code, runner=self._runner, **kwargs)
        except ClaudeCodeUnavailable as error:
            raise LLMUnavailable(str(error)) from error
        except ClaudeCodeError as error:
            raise LLMError(str(error)) from error

    def _log_cli(self, purpose: str, model: str, prompt_hash: str, prompt: str, result: CLIResult) -> None:
        self._log(
            purpose,
            result.model or model,
            prompt_hash,
            result.tokens_in,
            result.tokens_out,
            result.cache_write,
            result.cache_read,
            result.latency_ms,
            prompt,
            result.text if result.structured is None else json.dumps(result.structured),
        )

    # Agent: one turn of the tool loop -------------------------------------------------

    def agent_turn(self, system: str, messages: list, tools: list[dict]) -> Any:
        model = self.config.models.agent
        settings = self.config.agent
        started = time.monotonic()
        if self.provider == "gateway":
            response = self._send_to_gateway(
                model,
                settings,
                messages=gateway.to_openai_messages(system, messages, self.config.gateway.prompt_cache),
                tools=gateway.to_openai_tools(tools),
            )
        else:
            response = self._anthropic_turn(model, system, messages, tools)
        latency_ms = int((time.monotonic() - started) * 1000)
        tokens_in, tokens_out, cache_write, cache_read = _usage(response)
        prompt_hash = hashlib.sha256(json.dumps(messages[-1], default=str).encode()).hexdigest()
        self._log(
            "agent",
            getattr(response, "model", None) or model,
            prompt_hash,
            tokens_in,
            tokens_out,
            cache_write,
            cache_read,
            latency_ms,
            json.dumps(messages[-1], default=str),
            _text_of(response),
        )
        return response

    def _anthropic_turn(self, model: str, system: str, messages: list, tools: list[dict]) -> Any:
        settings = self.config.agent
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": settings.max_tokens,
            # System prompt and tools never change between questions: cache them.
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "tools": tools,
            "messages": messages,
            "output_config": {"effort": settings.effort},
        }
        if settings.fallbacks:
            create = self.sdk.beta.messages.create
            kwargs.update(betas=[FALLBACK_BETA], fallbacks=settings.fallbacks)
        else:
            create = self.sdk.messages.create
        return self._call(create, **kwargs)

    # Internals ------------------------------------------------------------------------

    def _send_to_gateway(
        self, model: str, settings: AgentSettings | ExtractionSettings, **request: Any
    ) -> Any:
        if self.config.gateway.send_effort:
            request["reasoning_effort"] = settings.effort
        try:
            return gateway.send(self.sdk, model, max_tokens=settings.max_tokens, **request)
        except gateway.GatewayUnavailable as error:
            raise LLMUnavailable(str(error)) from error
        except gateway.GatewayFormatError as error:
            raise LLMError(str(error)) from error

    def _call(self, create: Any, **kwargs: Any) -> Any:
        try:
            import anthropic
        except ImportError:  # pragma: no cover - the dependency is declared
            return create(**kwargs)
        try:
            return create(**kwargs)
        except TypeError as error:
            # Raised by the SDK when no API key, auth token or `ant auth login` profile is found.
            if "authentication" in str(error).lower():
                raise LLMUnavailable(
                    "No Claude API credentials. Run `ant auth login` or set ANTHROPIC_API_KEY (e.g. in .env)."
                ) from error
            raise
        except anthropic.AuthenticationError as error:
            raise LLMUnavailable(
                "Claude API credentials missing or invalid. Run `ant auth login` or set ANTHROPIC_API_KEY."
            ) from error
        except (anthropic.APIConnectionError, anthropic.RateLimitError) as error:
            raise LLMUnavailable(f"Claude API unavailable: {error}") from error
        except anthropic.APIStatusError as error:
            if error.status_code >= 500:
                raise LLMUnavailable(f"Claude API error {error.status_code}") from error
            raise

    def _log(
        self,
        purpose: str,
        model: str,
        prompt_hash: str,
        tokens_in: int,
        tokens_out: int,
        cache_write: int,
        cache_read: int,
        latency_ms: int,
        prompt: str,
        response: str,
        cached: bool = False,
    ) -> None:
        cost = self.config.cost(model, tokens_in, tokens_out, cache_write, cache_read)
        self.tokens_in += tokens_in + cache_write + cache_read
        self.tokens_out += tokens_out
        self.cost_usd += cost
        with self.connection:
            self.connection.execute(
                "INSERT INTO llm_calls (run_id, purpose, model, prompt_hash, tokens_in, tokens_out, latency_ms, cost_usd, "
                "created_at, cache_read_tokens, cached, prompt_excerpt, response_excerpt) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    self.run_id,
                    purpose,
                    model,
                    prompt_hash,
                    tokens_in + cache_write,
                    tokens_out,
                    latency_ms,
                    cost,
                    _now(),
                    cache_read,
                    int(cached),
                    prompt[:EXCERPT_CHARS],
                    response[:EXCERPT_CHARS],
                ),
            )
