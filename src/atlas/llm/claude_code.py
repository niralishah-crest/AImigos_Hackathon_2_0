"""Run Claude through the local Claude Code CLI (`claude -p`), using its own login.

This is the `claude_code` provider: for people who have Claude Code but no API key or Console account.
Each call is one headless `claude -p` process with:
- the system prompt replaced (`--system-prompt-file`), so Claude Code's own coding instructions are not sent;
- built-in tools off (`--tools ""`) and no user, project or local settings, hooks or MCP servers;
- only the MCP servers and tools passed in (the agent's read-only database tools);
- `--permission-mode dontAsk`, so anything not pre-approved is denied instead of prompting.

Usage counts against the Claude Code plan's limits, not an API bill.
"""

import json
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from atlas.config import ClaudeCodeSettings

Runner = Callable[..., subprocess.CompletedProcess]

_AUTH_HINTS = ("not logged in", "please run /login", "invalid api key", "authentication", "oauth token")
_BUSY_HINTS = ("rate limit", "usage limit", "overloaded", "529", "too many requests")


class ClaudeCodeUnavailable(Exception):
    """The CLI is missing, not logged in, rate limited, or timed out."""


class ClaudeCodeError(Exception):
    """The CLI ran but returned no usable answer."""


@dataclass
class CLIResult:
    text: str
    structured: Any
    model: str | None
    tokens_in: int
    tokens_out: int
    cache_write: int
    cache_read: int
    latency_ms: int
    num_turns: int
    stop_reason: str | None


def build_command(
    executable: str,
    *,
    model: str,
    system_prompt_file: Path,
    effort: str | None = None,
    json_schema: dict | None = None,
    mcp_config_file: Path | None = None,
    allowed_tools: Sequence[str] = (),
) -> list[str]:
    command = [
        executable,
        "-p",
        "--output-format",
        "json",
        "--model",
        model,
        "--system-prompt-file",
        str(system_prompt_file),
        "--tools",
        "",
        "--setting-sources",
        "",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--permission-mode",
        "dontAsk",
    ]
    if effort:
        command += ["--effort", effort]
    if json_schema is not None:
        command += ["--json-schema", json.dumps(json_schema, separators=(",", ":"))]
    if mcp_config_file is not None:
        command += ["--mcp-config", str(mcp_config_file)]
    if allowed_tools:
        command += ["--allowedTools", ",".join(allowed_tools)]
    return command


def run_claude(
    settings: ClaudeCodeSettings,
    *,
    model: str,
    system: str,
    prompt: str,
    effort: str | None = None,
    json_schema: dict | None = None,
    mcp_config: dict | None = None,
    allowed_tools: Sequence[str] = (),
    runner: Runner | None = None,
) -> CLIResult:
    executable = shutil.which(settings.command) or (settings.command if runner else None)
    if executable is None:
        raise ClaudeCodeUnavailable(
            f"Claude Code CLI `{settings.command}` not found on PATH. Install Claude Code, or set "
            "llm.claude_code.command in config/llm.yaml to its full path."
        )
    run = runner or subprocess.run

    # A scratch directory as the working directory keeps the project's CLAUDE.md and settings out of the call.
    # Windows can't delete it while a child of the CLI still holds it; that must not lose the answer.
    with tempfile.TemporaryDirectory(prefix="atlas-claude-", ignore_cleanup_errors=True) as scratch:
        workdir = Path(scratch)
        system_file = workdir / "system.md"
        system_file.write_text(system, encoding="utf-8")
        mcp_file = None
        if mcp_config is not None:
            mcp_file = workdir / "mcp.json"
            mcp_file.write_text(json.dumps(mcp_config), encoding="utf-8")
        command = build_command(
            executable,
            model=model,
            system_prompt_file=system_file,
            effort=effort,
            json_schema=json_schema,
            mcp_config_file=mcp_file,
            allowed_tools=allowed_tools,
        )
        started = time.monotonic()
        try:
            completed = run(
                command,
                input=prompt,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=workdir,
                timeout=settings.timeout_seconds,
            )
        except subprocess.TimeoutExpired as error:
            raise ClaudeCodeUnavailable(
                f"Claude Code did not answer within {settings.timeout_seconds}s"
            ) from error
        latency_ms = int((time.monotonic() - started) * 1000)
    return parse_output(completed, latency_ms)


def parse_output(completed: subprocess.CompletedProcess, latency_ms: int) -> CLIResult:
    stdout = (completed.stdout or "").strip()
    stderr = (completed.stderr or "").strip()
    try:
        data = json.loads(stdout.splitlines()[-1]) if stdout else None
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict):
        _raise_for_text(f"{stdout}\n{stderr}", completed.returncode)

    if data.get("is_error") or data.get("subtype") not in (None, "success"):
        message = str(data.get("result") or data.get("subtype") or "unknown error")
        status = data.get("api_error_status")
        if (isinstance(status, int) and (status == 429 or status >= 500)) or _matches(message, _BUSY_HINTS):
            raise ClaudeCodeUnavailable(f"Claude Code is busy or rate limited: {message}")
        if status in (401, 403) or _matches(message, _AUTH_HINTS):
            raise ClaudeCodeUnavailable(
                f"Claude Code is not logged in: {message}. Run `claude` and use /login."
            )
        raise ClaudeCodeError(f"Claude Code returned an error: {message}")

    model, tokens_in, tokens_out, cache_write, cache_read = _usage(data)
    return CLIResult(
        text=str(data.get("result") or ""),
        structured=data.get("structured_output"),
        model=model,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cache_write=cache_write,
        cache_read=cache_read,
        latency_ms=latency_ms,
        num_turns=int(data.get("num_turns") or 0),
        stop_reason=data.get("stop_reason"),
    )


def _usage(data: dict) -> tuple[str | None, int, int, int, int]:
    """Totals across the whole `claude -p` session; the model is the one that wrote the most output."""
    per_model = data.get("modelUsage") or {}
    if per_model:
        model = max(per_model, key=lambda name: per_model[name].get("outputTokens") or 0)
        totals = [0, 0, 0, 0]
        for usage in per_model.values():
            totals[0] += usage.get("inputTokens") or 0
            totals[1] += usage.get("outputTokens") or 0
            totals[2] += usage.get("cacheCreationInputTokens") or 0
            totals[3] += usage.get("cacheReadInputTokens") or 0
        return model, *totals
    usage = data.get("usage") or {}
    return (
        None,
        usage.get("input_tokens") or 0,
        usage.get("output_tokens") or 0,
        usage.get("cache_creation_input_tokens") or 0,
        usage.get("cache_read_input_tokens") or 0,
    )


def _matches(text: str, hints: Sequence[str]) -> bool:
    lowered = text.lower()
    return any(hint in lowered for hint in hints)


def _raise_for_text(text: str, returncode: int) -> None:
    text = text.strip()
    if _matches(text, _AUTH_HINTS):
        raise ClaudeCodeUnavailable("Claude Code is not logged in. Run `claude` and use /login.")
    if _matches(text, _BUSY_HINTS):
        raise ClaudeCodeUnavailable(f"Claude Code is busy or rate limited: {text[:300]}")
    raise ClaudeCodeError(f"Claude Code exited with code {returncode} and no JSON result: {text[:500]}")
