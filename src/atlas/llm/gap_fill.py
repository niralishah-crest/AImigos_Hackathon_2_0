"""Stage 5: LLM gap-fill (design section 5.5).

Works on the `extraction_gaps` queue in the database, after ingest, so a run that stops at its
token budget leaves the remaining gaps open for the next run. Guardrails:
  * only the HTTP-calling parts of the code are sent (small, focused input);
  * structured JSON output, validated with Pydantic and retried once, else the gap is rejected;
  * every fact needs a quote found verbatim (whitespace-insensitive) in a file the gap names;
  * facts are stored with evidence method 'llm' and confidence below 1.0.
Re-ingesting a changed integration re-creates its gaps; the prompt cache makes refilling free.
"""

import ast
import json
import logging
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

from atlas.config import AtlasConfig
from atlas.llm.client import LLMClient, LLMError
from atlas.models import Evidence
from atlas.normalize.endpoints import normalise_auth_type, split_endpoint
from atlas.parsers.base import find_line
from atlas.store.repository import EvidenceLinker

logger = logging.getLogger(__name__)

LLM_CONFIDENCE = 0.8
_HTTP_MARKERS = re.compile(
    r"requests\.|aiohttp|httpx|urllib|urlopen|\.(get|post|put|patch|delete|request)\(|https?://|/api/|endpoint|url",
    re.IGNORECASE,
)
_CODE_SUFFIXES = {".py", ".ps1", ".js", ".ts", ".cs", ".java", ".go"}


def verify_quote(repo_root: Path, file_path: str, quote: str) -> bool:
    """Reject hallucinated facts: the quote must appear (whitespace-insensitive) in the cited file."""
    if not quote or not quote.strip():
        return False
    path = repo_root / file_path
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    return " ".join(quote.split()) in " ".join(text.split())


# Output schema -------------------------------------------------------------------------

Method = Literal["GET", "POST", "PUT", "PATCH", "DELETE"]


class LLMEndpoint(BaseModel):
    file: str
    method: Method | None
    url_or_path: str
    auth_type: str | None
    pagination: str | None
    has_retry: bool | None
    retry_count: int | None
    backoff: str | None
    quote: str


class LLMEndpoints(BaseModel):
    endpoints: list[LLMEndpoint]


def _nullable(schema: dict) -> dict:
    return {"anyOf": [schema, {"type": "null"}]}


ENDPOINTS_SCHEMA = {
    "type": "object",
    "properties": {
        "endpoints": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "file": {"type": "string"},
                    "method": _nullable(
                        {"type": "string", "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"]}
                    ),
                    "url_or_path": {"type": "string"},
                    "auth_type": _nullable({"type": "string"}),
                    "pagination": _nullable({"type": "string"}),
                    "has_retry": _nullable({"type": "boolean"}),
                    "retry_count": _nullable({"type": "integer"}),
                    "backoff": _nullable({"type": "string"}),
                    "quote": {"type": "string"},
                },
                "required": [
                    "file",
                    "method",
                    "url_or_path",
                    "auth_type",
                    "pagination",
                    "has_retry",
                    "retry_count",
                    "backoff",
                    "quote",
                ],
                "additionalProperties": False,
            },
        }
    },
    "required": ["endpoints"],
    "additionalProperties": False,
}

ENDPOINTS_SYSTEM = """You extract facts from the source code of a security-product connector.
List every HTTP API endpoint the code calls on the vendor's API (not Azure/Microsoft endpoints used only to
write data into Sentinel).

For each endpoint:
- file: the path shown in the "=== FILE: ... ===" header the code came from.
- method: the HTTP method, or null if the code does not show it.
- url_or_path: the URL or path as written (keep placeholders such as {id} or variable names).
- auth_type: how the call authenticates (for example OAuth2, API key, Basic, Bearer token), or null if not shown.
- pagination: how results are paged (for example cursor, offset, next link, page token), or null.
- has_retry: true if the code retries this call, false if it clearly does not, null if you cannot tell.
- retry_count and backoff: the retry count and backoff strategy if the code shows them, else null.
- quote: one line copied exactly, character for character, from that file, that shows the URL or path.

Report only what the code shows. Do not guess values the code does not contain; use null instead.
If the code makes no vendor API calls, return an empty list."""


# Code slicing ------------------------------------------------------------------------


def http_relevant_source(text: str, suffix: str) -> str:
    """Keep only the module constants, functions and classes that look like they make HTTP calls."""
    if suffix != ".py":
        return text
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    lines = text.splitlines()
    kept: list[str] = []
    for node in tree.body:
        segment = "\n".join(lines[node.lineno - 1 : node.end_lineno])
        if isinstance(node, ast.Import | ast.ImportFrom):
            continue
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Assign) and (
            _HTTP_MARKERS.search(segment)
        ):
            kept.append(segment)
    return "\n\n".join(kept) or text


def build_code_prompt(repo_root: Path, files: list[str], max_chars: int) -> str:
    parts, used = [], 0
    for file_path in files:
        path = repo_root / file_path
        if not path.is_file() or path.suffix.lower() not in _CODE_SUFFIXES:
            continue
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        relevant = http_relevant_source(text, path.suffix.lower())
        block = f"=== FILE: {file_path} ===\n{relevant}\n"
        if used + len(block) > max_chars:
            block = block[: max(0, max_chars - used)]
        if block:
            parts.append(block)
            used += len(block)
        if used >= max_chars:
            break
    return "\n".join(parts)


# Stage -------------------------------------------------------------------------------


@dataclass
class OpenGap:
    id: int
    integration_id: int
    use_case_id: int | None
    kind: str
    detail: str
    files: list[str]
    source_name: str
    commit_sha: str | None


class GapFillStage:
    handled_kinds = ("api_endpoints_from_code",)

    def __init__(self, config: AtlasConfig, connection: sqlite3.Connection, llm: LLMClient):
        self.config = config
        self.connection = connection
        self.llm = llm
        self.counters: Counter = Counter()

    def repo_root(self, source_name: str) -> Path:
        source = self.config.source(source_name)
        if source.type == "local":
            return Path(source.repo).resolve()
        return self.config.data_dir / "raw" / source.name

    def open_gaps(self, limit: int | None = None) -> list[OpenGap]:
        placeholders = ",".join("?" for _ in self.handled_kinds)
        rows = self.connection.execute(
            f"SELECT g.id, g.integration_id, g.use_case_id, g.kind, g.detail, g.files, s.name AS source_name, "
            f"s.commit_sha FROM extraction_gaps g JOIN integrations i ON i.id = g.integration_id "
            f"JOIN integration_units u ON u.id = i.unit_id JOIN sources s ON s.id = u.source_id "
            f"WHERE g.status = 'open' AND g.kind IN ({placeholders}) ORDER BY g.id"
            + (f" LIMIT {int(limit)}" if limit else ""),
            self.handled_kinds,
        ).fetchall()
        return [
            OpenGap(
                id=row["id"],
                integration_id=row["integration_id"],
                use_case_id=row["use_case_id"],
                kind=row["kind"],
                detail=row["detail"],
                files=json.loads(row["files"]),
                source_name=row["source_name"],
                commit_sha=row["commit_sha"],
            )
            for row in rows
        ]

    def run(self, limit: int | None = None) -> Counter:
        budget = self.config.llm.extraction.run_token_budget
        for gap in self.open_gaps(limit):
            if self.llm.tokens_used >= budget:
                self.counters["left_open_budget"] += 1
                continue
            try:
                self._fill_endpoints(gap)
            except LLMError as error:
                logger.warning("Gap %s rejected: %s", gap.id, error)
                self._set_status(gap.id, "rejected")
                self.counters["rejected"] += 1
        return self.counters

    def _fill_endpoints(self, gap: OpenGap) -> None:
        repo_root = self.repo_root(gap.source_name)
        code = build_code_prompt(repo_root, gap.files, self.config.llm.extraction.max_input_chars)
        if not code:
            self._set_status(gap.id, "rejected")
            self.counters["rejected"] += 1
            return
        user = f"Task: {gap.detail}\n\n{code}"

        parsed: LLMEndpoints | None = None
        for attempt in range(2):
            data = self.llm.extract_json(
                f"gap:{gap.kind}", ENDPOINTS_SYSTEM, user + ("\n" * attempt), ENDPOINTS_SCHEMA
            )
            try:
                parsed = LLMEndpoints.model_validate(data)
                break
            except ValidationError as error:
                logger.info("Gap %s: invalid output on attempt %d: %s", gap.id, attempt + 1, error)
        if parsed is None:
            raise LLMError("output failed validation twice")

        allowed_files = set(gap.files)
        accepted = []
        for endpoint in parsed.endpoints:
            if endpoint.file in allowed_files and verify_quote(repo_root, endpoint.file, endpoint.quote):
                accepted.append(endpoint)
            else:
                self.counters["facts_dropped_unverified"] += 1

        self._store(gap, repo_root, accepted)
        status = "filled" if accepted else "rejected"
        self._set_status(gap.id, status)
        self.counters[status] += 1
        self.counters["facts_added"] += len(accepted)

    def _store(self, gap: OpenGap, repo_root: Path, endpoints: list[LLMEndpoint]) -> None:
        source = self.config.source(gap.source_name)
        linker = EvidenceLinker(source.web_url, gap.commit_sha)
        with self.connection:
            for endpoint in endpoints:
                host, path = split_endpoint(endpoint.url_or_path)
                fact_id = self.connection.execute(
                    "INSERT INTO api_endpoints (integration_id, method, host, path_raw, path_normalized, auth_type, "
                    "pagination, rate_limit_handling, has_retry, retry_count, backoff, logs_errors) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, NULL)",
                    (
                        gap.integration_id,
                        endpoint.method,
                        host,
                        endpoint.url_or_path,
                        path,
                        normalise_auth_type(endpoint.auth_type),
                        endpoint.pagination,
                        None if endpoint.has_retry is None else int(endpoint.has_retry),
                        endpoint.retry_count,
                        endpoint.backoff,
                    ),
                ).lastrowid
                text = (repo_root / endpoint.file).read_text(encoding="utf-8-sig", errors="replace")
                line = find_line(text, endpoint.quote.strip())
                evidence = Evidence(
                    file_path=endpoint.file,
                    line_start=line,
                    line_end=line,
                    quote=endpoint.quote.strip()[:500],
                    method="llm",
                    confidence=LLM_CONFIDENCE,
                )
                self.connection.execute(
                    "INSERT INTO evidence (integration_id, fact_table, fact_id, url, file_path, line_start, line_end, "
                    "quote, method, confidence) VALUES (?, 'api_endpoints', ?, ?, ?, ?, ?, ?, 'llm', ?)",
                    (
                        gap.integration_id,
                        fact_id,
                        linker.url(evidence),
                        evidence.file_path,
                        evidence.line_start,
                        evidence.line_end,
                        evidence.quote,
                        evidence.confidence,
                    ),
                )
                if gap.use_case_id is not None:
                    self.connection.execute(
                        "INSERT OR IGNORE INTO use_case_api (use_case_id, endpoint_id) VALUES (?, ?)",
                        (gap.use_case_id, fact_id),
                    )

    def _set_status(self, gap_id: int, status: str) -> None:
        with self.connection:
            self.connection.execute("UPDATE extraction_gaps SET status = ? WHERE id = ?", (status, gap_id))
