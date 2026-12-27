"""Translate backend data into the frontend contract (Frontend/API_CONTRACT.md).

The agent and the store keep their own shapes (citation ids such as E123, integer run ids). This module is
the only place that knows the contract's shapes: 1-based citation numbers, `ar_`/`ir_` run ids, `Z`
timestamps, per-platform category counts and the trace waterfall.
"""

import json
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlparse

from atlas.agent.loop import AgentAnswer, parse_trace_id, trace_id_for
from atlas.config import AtlasConfig

CATEGORIES = ("SIEM", "SOAR", "Observability")
CITATION_MARKER = re.compile(r"\[([EDVW]\d+)\]")
CITATION_IN_OUTPUT = re.compile(r'"citation_id":\s*"([EDVW]\d+)"')
NOT_DOCUMENTED = re.compile(r"not documented", re.IGNORECASE)
NOTHING_FOUND = re.compile(r"not documented|\b(do|does)(n['\u2019]t| not) document", re.IGNORECASE)
INPUT_LIMIT = 2000
OUTPUT_LINE = 160
INDEX_RUN_KINDS = ("ingest", "fill_gaps", "collect_licences")
INDEX_RUN_LABELS = {"fill_gaps": "Gap fill (LLM extraction)", "collect_licences": "Vendor licence collection"}

_CODE_SUFFIXES = {".py", ".ps1", ".psm1", ".cs", ".js", ".ts", ".go", ".java", ".sh", ".kql"}
_MANIFEST_NAMES = {
    "azuredeploy.json",
    "maintemplate.json",
    "createuidefinition.json",
    "solutionmetadata.json",
}


# Small helpers ----------------------------------------------------------------------------


def iso_z(value: str | None) -> str | None:
    """`2026-12-22T10:50:53+00:00` -> `2026-12-22T10:50:53Z`."""
    if not value:
        return None
    return value[:-6] + "Z" if value.endswith("+00:00") else value


def now_z() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _duration_ms(started: str | None, finished: str | None) -> int:
    start, end = _parse(started), _parse(finished) or datetime.now(UTC)
    return max(0, int((end - start).total_seconds() * 1000)) if start else 0


def one_line(text: str | None, limit: int = OUTPUT_LINE) -> str | None:
    if not text:
        return None
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[: limit - 3] + "..."


def column(row: sqlite3.Row, name: str, default: Any = None) -> Any:
    """A column that an older store may not have yet (sqlite3.Row's `in` checks values, not names)."""
    return row[name] if name in row.keys() and row[name] is not None else default  # noqa: SIM118


def run_status(status: str) -> str:
    """The contract knows ok, error and running; an ingest where some units failed (`partial`) is an error."""
    return status if status in ("ok", "error", "running") else "error"


# Citations and answers --------------------------------------------------------------------


def citation_kind(citation_id: str, file_path: str | None) -> str:
    if citation_id[0] in "VW":
        return "vendor_doc"
    if citation_id[0] == "D":
        return "readme"
    if not file_path:
        return "config"
    path = PurePosixPath(file_path)
    name, suffix = path.name.lower(), path.suffix.lower()
    if "releasenotes" in name or "changelog" in name:
        return "changelog"
    if suffix == ".md":
        return "readme"
    if name in _MANIFEST_NAMES:
        return "manifest"
    if suffix in _CODE_SUFFIXES:
        return "code"
    return "config"


class CitationMapper:
    """Numbers an answer's citations 1, 2, ... in order and rewrites `[E123]` markers to `[1]`."""

    def __init__(self, config: AtlasConfig, citations: list[dict]):
        self.config = config
        self.citations = citations
        self.index = {citation["id"]: number for number, citation in enumerate(citations, start=1)}

    def rewrite(self, text: str) -> str:
        return CITATION_MARKER.sub(
            lambda match: f"[{self.index[match.group(1)]}]" if match.group(1) in self.index else "", text
        )

    def numbers_in(self, text: str | None) -> list[int]:
        found = [self.index[value] for value in CITATION_IN_OUTPUT.findall(text or "") if value in self.index]
        return sorted(set(found))

    def platform(self, citation: dict) -> str | None:
        if citation["id"][0] in "VW":
            return None
        url = citation.get("url") or ""
        for source in self.config.sources:
            if source.web_url and url.startswith(source.web_url):
                return source.platform
        platforms = {source.platform for source in self.config.sources}
        return platforms.pop() if len(platforms) == 1 else None

    def out(self) -> list[dict]:
        result = []
        for number, citation in enumerate(self.citations, start=1):
            file_path = citation.get("file_path")
            url = citation.get("url")
            line = citation.get("line")
            result.append(
                {
                    "index": number,
                    "title": citation.get("title") or citation["id"],
                    "url": url,
                    "path": file_path or (urlparse(url).path if url else citation.get("title")),
                    "kind": citation_kind(citation["id"], file_path),
                    "platform": self.platform(citation),
                    "lines": [line, line] if line else None,
                    "snippet": citation.get("quote"),
                }
            )
        return result


def grounding(answer: AgentAnswer) -> str:
    """grounded / partial / computed (counts and scores: from the index, but no single row to cite) / not_found."""
    if not answer.citations:
        lead = answer.answer.strip().split("\n\n")[0]
        return "computed" if answer.from_data and not NOTHING_FOUND.search(lead) else "not_found"
    if answer.removed_citations or NOT_DOCUMENTED.search(answer.answer):
        return "partial"
    return "grounded"


def ask_response(
    config: AtlasConfig,
    answer: AgentAnswer,
    *,
    question: str,
    scope: dict | None,
    conversation_id: str,
    llm_calls: int,
    created_at: str,
) -> dict:
    mapper = CitationMapper(config, answer.citations)
    usage = answer.usage
    return {
        "id": "ans_" + answer.trace_id.removeprefix("ar_"),
        "conversation_id": conversation_id,
        "question": question,
        "scope": scope,
        "answer": mapper.rewrite(answer.answer),
        "citations": mapper.out(),
        "blocks": [],
        "grounding": grounding(answer),
        "trace_id": answer.trace_id,
        "usage": {
            "llm_calls": llm_calls,
            "input_tokens": usage.get("tokens_in", 0),
            "output_tokens": usage.get("tokens_out", 0),
            "cost_usd": usage.get("cost_usd", 0.0),
            "latency_ms": usage.get("latency_ms", 0),
        },
        "created_at": created_at,
    }


# Overview, sources, sample questions -------------------------------------------------------


def indexed_platforms(connection: sqlite3.Connection) -> list[str]:
    return [
        row[0]
        for row in connection.execute(
            "SELECT DISTINCT p.name FROM platforms p JOIN integrations i ON i.platform_id = p.id ORDER BY p.name"
        )
    ]


def overview(connection: sqlite3.Connection) -> dict:
    def count(sql: str) -> int:
        return connection.execute(sql).fetchone()[0]

    platforms = []
    for name, integrations in connection.execute(
        "SELECT p.name, COUNT(i.id) FROM platforms p JOIN integrations i ON i.platform_id = p.id "
        "GROUP BY p.id ORDER BY COUNT(i.id) DESC, p.name"
    ).fetchall():
        categories = dict.fromkeys(CATEGORIES, 0)
        for category, total in connection.execute(
            "SELECT u.category, COUNT(*) FROM use_cases u JOIN integrations i ON i.id = u.integration_id "
            "JOIN platforms p ON p.id = i.platform_id WHERE p.name = ? GROUP BY u.category",
            (name,),
        ):
            categories[category] = total
        platforms.append({"name": name, "integrations": integrations, "categories": categories})

    return {
        "totals": {
            "platforms": len(platforms),
            "integrations": count("SELECT COUNT(*) FROM integrations"),
            "products": count("SELECT COUNT(DISTINCT product_id) FROM integration_products"),
            "use_cases": count("SELECT COUNT(*) FROM use_cases"),
            "api_endpoints": count("SELECT COUNT(*) FROM api_endpoints"),
            "field_mappings": count("SELECT COUNT(*) FROM field_mappings"),
        },
        "platforms": platforms,
        "last_indexed_at": iso_z(connection.execute("SELECT MAX(last_run_at) FROM sources").fetchone()[0]),
    }


def _llm_call_count(connection: sqlite3.Connection, run_id: int) -> int:
    return connection.execute("SELECT COUNT(*) FROM llm_calls WHERE run_id = ?", (run_id,)).fetchone()[0]


def sources(connection: sqlite3.Connection, config: AtlasConfig) -> list[dict]:
    result = []
    for source in config.sources:
        stored = connection.execute(
            "SELECT commit_sha FROM sources WHERE name = ?", (source.name,)
        ).fetchone()
        integrations = connection.execute(
            "SELECT COUNT(*) FROM integrations i JOIN integration_units u ON u.id = i.unit_id "
            "JOIN sources s ON s.id = u.source_id WHERE s.name = ?",
            (source.name,),
        ).fetchone()[0]
        run = connection.execute(
            "SELECT * FROM runs WHERE kind = 'ingest' AND sources LIKE ? ORDER BY id DESC LIMIT 1",
            (f'%"{source.name}"%',),
        ).fetchone()
        last_run = None
        if run:
            new = column(run, "units_new", 0)
            last_run = {
                "run_id": f"ir_{run['id']}",
                "finished_at": iso_z(run["finished_at"] or run["started_at"]),
                "status": run_status(run["status"]),
                "new": new,
                "changed": max(0, run["units_changed"] - new),
                "skipped": run["units_skipped"],
                "llm_calls": _llm_call_count(connection, run["id"]),
                "tokens": run["tokens_in"] + run["tokens_out"],
            }
        result.append(
            {
                "id": source.name,
                "name": source.repo.removesuffix(".git").removeprefix("https://github.com/")
                if source.type == "git"
                else source.name,
                "platform": source.platform,
                "category_default": source.platform_category,
                "type": source.type,
                "location": source.repo,
                "parser": source.parser,
                "integrations": integrations,
                "commit_sha": stored["commit_sha"] if stored else None,
                "last_run": last_run,
            }
        )
    return result


def sample_questions(config: AtlasConfig) -> list[dict]:
    return [group.model_dump() for group in config.sample_questions]


# Runs -------------------------------------------------------------------------------------


def runs(connection: sqlite3.Connection, kind: str | None, limit: int) -> list[dict]:
    where = ""
    if kind == "agent":
        where = "WHERE r.kind = 'ask'"
    elif kind == "index":
        where = "WHERE r.kind != 'ask'"
    rows = connection.execute(
        "SELECT r.*, a.id AS agent_run_id, a.question, a.latency_ms, "
        "(SELECT COUNT(*) FROM llm_calls c WHERE c.run_id = r.id) AS llm_call_count "
        f"FROM runs r LEFT JOIN agent_runs a ON a.run_id = r.id {where} ORDER BY r.id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    result = []
    for row in rows:
        is_agent = row["kind"] == "ask"
        result.append(
            {
                "id": trace_id_for(row["agent_run_id"])
                if is_agent and row["agent_run_id"]
                else f"ir_{row['id']}",
                "kind": "agent" if is_agent else "index",
                "label": row["question"] if is_agent else _index_label(row),
                "started_at": iso_z(row["started_at"]),
                "duration_ms": row["latency_ms"]
                if is_agent and row["latency_ms"] is not None
                else _duration_ms(row["started_at"], row["finished_at"]),
                "status": run_status(row["status"]),
                "llm_calls": row["llm_call_count"],
                "tokens": row["tokens_in"] + row["tokens_out"],
                "cost_usd": round(row["cost_usd"] or 0.0, 6),
                **({} if is_agent else _index_outcome(row)),
            }
        )
    return result


def _index_outcome(run: sqlite3.Row) -> dict:
    new = column(run, "units_new", 0)
    return {
        "counts": {
            "new": new,
            "changed": max(0, run["units_changed"] - new),
            "skipped": run["units_skipped"],
            "failed": run["units_failed"],
        },
        "failures": json.loads(column(run, "failures", "[]")),
    }


def _index_label(run: sqlite3.Row) -> str:
    if run["kind"] != "ingest":
        return INDEX_RUN_LABELS.get(run["kind"], run["kind"])
    try:
        names = json.loads(run["sources"] or "[]")
    except json.JSONDecodeError:
        names = []
    if not names:  # a product was added or changed without anything new to fetch
        return "Update product links"
    target = ", ".join(names)
    return f"Ingest {target}: {run['units_changed']} changed, {run['units_skipped']} skipped"


# Traces -----------------------------------------------------------------------------------


def trace(connection: sqlite3.Connection, config: AtlasConfig, trace_id: str) -> dict | None:
    if trace_id.startswith("ar_"):
        return _agent_trace(connection, config, trace_id)
    match = re.fullmatch(r"ir_(\d+)", trace_id)
    if match:
        return _index_trace(connection, int(match.group(1)))
    return None


def _llm_rows(connection: sqlite3.Connection, run_id: int, purpose: str | None = None) -> list[sqlite3.Row]:
    sql = (
        "SELECT purpose, model, tokens_in, tokens_out, cache_read_tokens, latency_ms, cost_usd, cached, "
        "created_at, prompt_excerpt, response_excerpt FROM llm_calls WHERE run_id = ?"
    )
    params: list[Any] = [run_id]
    if purpose:
        sql += " AND purpose = ?"
        params.append(purpose)
    return connection.execute(sql + " ORDER BY id", params).fetchall()


def _agent_trace(connection: sqlite3.Connection, config: AtlasConfig, trace_id: str) -> dict | None:
    agent_run_id = parse_trace_id(trace_id)
    if agent_run_id is None:
        return None
    run = connection.execute("SELECT * FROM agent_runs WHERE id = ?", (agent_run_id,)).fetchone()
    if not run:
        return None
    steps = connection.execute(
        "SELECT * FROM agent_steps WHERE agent_run_id = ? ORDER BY step", (agent_run_id,)
    ).fetchall()
    calls = _llm_rows(connection, run["run_id"])
    mapper = CitationMapper(config, json.loads(run["citations"] or "[]"))

    llm_steps = [step for step in steps if step["kind"] == "llm"]
    out_steps = []
    cumulative = 0
    llm_seen = 0
    for step in steps:
        offset = column(step, "offset_ms", cumulative)
        cumulative = max(cumulative, offset + step["latency_ms"])
        item: dict[str, Any] = {
            "id": f"s{step['step']}",
            "type": {"tool": "tool", "llm": "llm", "check": "parse"}[step["kind"]],
            "name": step["name"],
            "offset_ms": offset,
            "duration_ms": step["latency_ms"],
            "input": (step["input"] or "")[:INPUT_LIMIT] or None,
            "output": None,
            "rows": step["row_count"],
            "tokens": None,
            "cost_usd": None,
        }
        if step["kind"] == "tool":
            if step["is_error"]:
                item["output"] = "Error: " + (one_line(step["output"]) or "")
            elif step["row_count"] is not None:
                item["output"] = f"{step['row_count']} rows"
            else:
                item["output"] = one_line(step["output"])
            numbers = mapper.numbers_in(step["output"])
            if numbers:
                item["citations"] = numbers
        elif step["kind"] == "llm":
            call = calls[llm_seen] if llm_seen < len(calls) else None
            llm_seen += 1
            item["name"] = _llm_step_name(step, step is llm_steps[-1])
            item["output"] = one_line(step["output"]) or "Requested tool calls"
            if call:
                item["input"] = (call["prompt_excerpt"] or item["input"] or "")[:INPUT_LIMIT] or None
                item["tokens"] = {
                    "input": call["tokens_in"] + call["cache_read_tokens"],
                    "output": call["tokens_out"],
                }
                item["cost_usd"] = round(call["cost_usd"], 6)
        else:
            item["name"] = "Citation check"
            try:
                result = json.loads(step["output"] or "{}")
                item["output"] = (
                    f"{len(result.get('kept', []))} citations kept, {len(result.get('removed', []))} removed"
                )
            except json.JSONDecodeError:
                item["output"] = one_line(step["output"])
        out_steps.append(item)

    return {
        "id": trace_id,
        "kind": "agent",
        "label": run["question"],
        "started_at": iso_z(run["created_at"]),
        "duration_ms": run["latency_ms"] or cumulative,
        "status": run_status(run["status"]),
        "model": calls[0]["model"] if calls else None,
        "totals": {
            "llm_calls": len(calls),
            "input_tokens": run["tokens_in"],
            "output_tokens": run["tokens_out"],
            "cost_usd": round(run["cost_usd"] or 0.0, 6),
            "latency_ms": run["latency_ms"] or cumulative,
        },
        "steps": out_steps,
    }


def _llm_step_name(step: sqlite3.Row, is_last: bool) -> str:
    try:
        meta = json.loads(step["input"] or "{}")
    except json.JSONDecodeError:
        meta = {}
    if meta.get("provider") == "claude_code":
        return "Tool loop and answer (Claude Code)"
    return "Answer" if is_last and step["output"] else "Plan tool calls"


def _index_trace(connection: sqlite3.Connection, run_id: int) -> dict | None:
    run = connection.execute("SELECT * FROM runs WHERE id = ? AND kind != 'ask'", (run_id,)).fetchone()
    if not run:
        return None
    started = _parse(run["started_at"])
    calls = _llm_rows(connection, run_id)
    steps = []
    for number, call in enumerate(calls, start=1):
        finished = _parse(call["created_at"])
        offset = 0
        if started and finished:
            offset = max(0, int((finished - started).total_seconds() * 1000) - call["latency_ms"])
        steps.append(
            {
                "id": f"s{number}",
                "type": "cache" if call["cached"] else "llm",
                "name": call["purpose"],
                "offset_ms": offset,
                "duration_ms": call["latency_ms"],
                "input": (call["prompt_excerpt"] or "")[:INPUT_LIMIT] or None,
                "output": one_line(call["response_excerpt"]),
                "rows": None,
                "tokens": {
                    "input": call["tokens_in"] + call["cache_read_tokens"],
                    "output": call["tokens_out"],
                },
                "cost_usd": round(call["cost_usd"], 6),
            }
        )
    duration = _duration_ms(run["started_at"], run["finished_at"])
    new = column(run, "units_new", 0)
    steps.append(
        {
            "id": f"s{len(steps) + 1}",
            "type": "parse",
            "name": "Run summary",
            "offset_ms": duration,
            "duration_ms": 0,
            "input": None,
            "output": (
                f"{run['units_seen']} units seen, {new} new, {max(0, run['units_changed'] - new)} changed, "
                f"{run['units_skipped']} skipped, {run['units_failed']} failed, {run['gaps']} gaps"
            ),
            "rows": None,
            "tokens": None,
            "cost_usd": None,
        }
    )
    models = [call["model"] for call in calls if not call["cached"]]
    return {
        "id": f"ir_{run_id}",
        "kind": "index",
        "label": _index_label(run),
        "started_at": iso_z(run["started_at"]),
        "duration_ms": duration,
        "status": run_status(run["status"]),
        "model": max(set(models), key=models.count) if models else None,
        "totals": {
            "llm_calls": len(calls),
            "input_tokens": run["tokens_in"],
            "output_tokens": run["tokens_out"],
            "cost_usd": round(run["cost_usd"] or 0.0, 6),
            "latency_ms": duration,
        },
        "steps": steps,
    }
