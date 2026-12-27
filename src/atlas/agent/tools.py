"""Agent tools (design section 7.2). The agent reads the store only through these.

Citations are minted here and nowhere else: `get_evidence` returns E<id> (repository evidence) and
V<id> (vendor licensing pages), `search_docs` returns D<id> (repository docs) and W<id> (vendor page
text). The loop's citation check accepts only ids a tool returned during the same question.
"""

import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from atlas.config import AtlasConfig
from atlas.normalize.products import ProductResolver, normalise_name

MAX_ROWS = 200
MAX_CELL_CHARS = 300
SQL_TIMEOUT_SECONDS = 5.0
MAX_EVIDENCE = 40
_NOT_A_COUNT = re.compile(r"(^|_)(id|has|is|year|month|line|gap|retry|implemented)(_|$)", re.IGNORECASE)

EVIDENCE_TABLES = [
    "integrations",
    "use_cases",
    "api_endpoints",
    "field_mappings",
    "licence_requirements",
    "releases",
    "product_licence_features",
]

_ALLOWED_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}
if hasattr(sqlite3, "SQLITE_RECURSIVE"):
    _ALLOWED_ACTIONS.add(sqlite3.SQLITE_RECURSIVE)


# FTS5 reads `PRAGMA data_version` internally; table_info lets the agent inspect a view's columns.
_ALLOWED_PRAGMAS = {"data_version", "table_info", "table_xinfo"}


def _authorizer(action: int, arg1: Any, *_: Any) -> int:
    if action in _ALLOWED_ACTIONS:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA and str(arg1).lower() in _ALLOWED_PRAGMAS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def connect_read_only(db_path: Path) -> sqlite3.Connection:
    """mode=ro connection plus an authoriser that denies anything but reads (defence in depth)."""
    connection = sqlite3.connect(
        f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True, check_same_thread=False, timeout=30.0
    )
    connection.row_factory = sqlite3.Row
    connection.set_authorizer(_authorizer)
    return connection


TOOL_DEFINITIONS: list[dict] = [
    {
        "name": "resolve_entities",
        "description": (
            "Map free-text names to canonical values before writing SQL: products (e.g. 'Falcon' -> "
            "'CrowdStrike Falcon'), taxonomy use-case ids (e.g. 'contain a host' -> 'isolate_host') and "
            "platforms. Call this first whenever the question names a product, use case or platform."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"text": {"type": "string", "description": "The names or phrases to resolve."}},
            "required": ["text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "run_sql",
        "description": (
            "Run one read-only SQLite SELECT against the knowledge store (views listed in the system prompt). "
            f"Returns at most {MAX_ROWS} rows. Include the id columns (integration_id, use_case_id, endpoint_id, "
            "field_mapping_id, fact_id) so you can fetch evidence for the rows you use."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "A single SELECT (or WITH ... SELECT)."}
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_evidence",
        "description": (
            "Fetch citations for facts: source file, line, verbatim quote and URL. Every claim in the answer "
            "must cite an id returned here (E# or V#) or by search_docs (D# or W#)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "fact_table": {"type": "string", "enum": EVIDENCE_TABLES},
                "fact_ids": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "Ids from run_sql rows.",
                },
            },
            "required": ["fact_table", "fact_ids"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_docs",
        "description": (
            "Keyword search over integration READMEs and collected vendor licensing pages. Use for setup, "
            "prerequisites or other unstructured questions the views cannot answer."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "product": {"type": "string", "description": "Optional canonical product name to filter by."},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "explain_priority",
        "description": (
            "Priority (P1/P2/P3) of use cases for a product, with every signal value and the formula inputs. "
            "Use for 'which use cases should we build first' questions."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "product": {"type": "string"},
                "taxonomy_id": {"type": "string", "description": "Optional: one use case only."},
            },
            "required": ["product"],
            "additionalProperties": False,
        },
    },
]


@dataclass
class Citation:
    id: str
    title: str
    url: str | None
    quote: str | None
    file_path: str | None = None
    line: int | None = None


@dataclass
class ToolResult:
    content: str
    is_error: bool = False
    row_count: int | None = None


@dataclass
class AgentTools:
    """Tool implementations bound to one read-only connection and one question's citation registry."""

    connection: sqlite3.Connection
    config: AtlasConfig
    citations: dict[str, Citation] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.resolver = ProductResolver(self.config.products)

    def execute(self, name: str, arguments: dict) -> ToolResult:
        handler = getattr(self, f"tool_{name}", None)
        if handler is None:
            return ToolResult(f"Unknown tool {name}", is_error=True)
        try:
            return handler(**arguments)
        except TypeError as error:
            return ToolResult(f"Invalid arguments for {name}: {error}", is_error=True)
        except sqlite3.Error as error:
            return ToolResult(f"SQL error: {error}", is_error=True)

    # resolve_entities ------------------------------------------------------------------

    def tool_resolve_entities(self, text: str) -> ToolResult:
        padded = f" {normalise_name(text)} "
        products: dict[str, dict] = {}
        for product in self.config.products:
            for alias in [product.name, *product.aliases]:
                if f" {normalise_name(alias)} " in padded:
                    products[product.name] = {
                        "product": product.name,
                        "vendor": product.vendor,
                        "matched": alias,
                    }
        if not products:
            for phrase in re.split(r"[,;]| and ", text):
                if phrase.strip():
                    match = self.resolver.resolve(phrase)
                    if match.method != "unresolved":
                        products[match.canonical_name] = {
                            "product": match.canonical_name,
                            "vendor": match.vendor,
                            "matched": f"{phrase.strip()} ({match.method})",
                        }

        words = set(normalise_name(text).split())
        taxonomy = []
        for entry in self.config.use_cases.taxonomy:
            label_words = set(normalise_name(f"{entry.label} {entry.id.replace('_', ' ')}").split())
            overlap = len(words & label_words)
            rule_hit = any(
                rule.id == entry.id and re.search(rule.pattern, text, re.IGNORECASE)
                for rule in self.config.use_cases.rules
            )
            score = overlap + (2 if rule_hit else 0)
            if score:
                taxonomy.append(
                    {
                        "taxonomy_id": entry.id,
                        "label": entry.label,
                        "category": entry.category,
                        "score": score,
                    }
                )
        taxonomy.sort(key=lambda item: -item["score"])

        platforms = [row[0] for row in self.connection.execute("SELECT name FROM platforms ORDER BY name")]
        mentioned = [name for name in platforms if normalise_name(name) in normalise_name(text)]
        result = {
            "products": list(products.values()),
            "taxonomy_candidates": taxonomy[:6],
            "platforms_mentioned": mentioned,
            "indexed_platforms": platforms,
        }
        return ToolResult(json.dumps(result))

    # run_sql ---------------------------------------------------------------------------

    def tool_run_sql(self, query: str) -> ToolResult:
        stripped = query.strip().rstrip(";")
        if not re.match(r"^\s*(select|with)\b", stripped, re.IGNORECASE):
            return ToolResult("Only SELECT or WITH ... SELECT queries are allowed.", is_error=True)
        deadline = time.monotonic() + SQL_TIMEOUT_SECONDS
        self.connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)
        try:
            cursor = self.connection.execute(stripped)
            rows = cursor.fetchmany(MAX_ROWS + 1)
        except sqlite3.OperationalError as error:
            if "interrupted" in str(error):
                return ToolResult(f"Query exceeded {SQL_TIMEOUT_SECONDS:.0f}s; simplify it.", is_error=True)
            raise
        finally:
            self.connection.set_progress_handler(None, 0)
        columns = [description[0] for description in cursor.description or []]
        truncated = len(rows) > MAX_ROWS
        data = [[_cell(value) for value in row] for row in rows[:MAX_ROWS]]
        result = {"columns": columns, "rows": data, "row_count": len(data), "truncated": truncated}
        sums = {} if truncated else _column_sums(columns, data)
        if sums:
            result["column_sums"] = sums
        distinct = {} if truncated else _distinct_ids(columns, data)
        if distinct:
            result["distinct_ids"] = distinct
        return ToolResult(json.dumps(result, default=str), row_count=len(data))

    # get_evidence ----------------------------------------------------------------------

    def tool_get_evidence(self, fact_table: str, fact_ids: list[int]) -> ToolResult:
        if fact_table not in EVIDENCE_TABLES:
            return ToolResult(f"fact_table must be one of {EVIDENCE_TABLES}", is_error=True)
        ids = [int(value) for value in fact_ids][:MAX_EVIDENCE]
        if not ids:
            return ToolResult("fact_ids is empty", is_error=True)
        placeholders = ",".join("?" for _ in ids)
        items = []
        if fact_table == "product_licence_features":
            rows = self.connection.execute(
                f"SELECT f.id, f.feature, f.vendor_tier, f.quote, d.url FROM product_licence_features f "
                f"JOIN vendor_docs d ON d.id = f.vendor_doc_id WHERE f.id IN ({placeholders})",
                ids,
            )
            for row in rows:
                citation = Citation(
                    f"V{row['id']}", f"{row['vendor_tier']}: {row['feature']}", row["url"], row["quote"]
                )
                self.citations[citation.id] = citation
                items.append(_citation_dict(citation, fact_id=row["id"]))
        else:
            rows = self.connection.execute(
                f"SELECT id, fact_id, url, file_path, line_start, quote, method, confidence FROM evidence "
                f"WHERE fact_table = ? AND fact_id IN ({placeholders}) ORDER BY fact_id, id",
                [fact_table, *ids],
            )
            for row in rows:
                title = f"{Path(row['file_path']).name}" + (
                    f" line {row['line_start']}" if row["line_start"] else ""
                )
                citation = Citation(
                    f"E{row['id']}", title, row["url"], row["quote"], row["file_path"], row["line_start"]
                )
                self.citations[citation.id] = citation
                items.append(
                    _citation_dict(
                        citation, fact_id=row["fact_id"], method=row["method"], confidence=row["confidence"]
                    )
                )
        if not items:
            return ToolResult(
                json.dumps({"evidence": [], "note": "No evidence stored for these ids."}), row_count=0
            )
        return ToolResult(json.dumps({"evidence": items}), row_count=len(items))

    # search_docs -----------------------------------------------------------------------

    def tool_search_docs(self, query: str, product: str | None = None) -> ToolResult:
        terms = [term for term in re.findall(r"\w+", query.lower()) if len(term) > 2][:12]
        if not terms:
            return ToolResult("Query has no searchable words.", is_error=True)
        match = " OR ".join(f'"{term}"' for term in terms)
        results = []

        params: list[Any] = [match]
        product_filter = ""
        if product:
            product_filter = (
                " AND dc.integration_id IN (SELECT ip.integration_id FROM integration_products ip "
                "JOIN products p ON p.id = ip.product_id WHERE p.canonical_name = ?)"
            )
            params.append(product)
        for row in self.connection.execute(
            "SELECT dc.id, dc.title, dc.url, dc.file_path, snippet(doc_chunks_fts, 1, '', '', ' ... ', 40) AS snip "
            "FROM doc_chunks_fts JOIN doc_chunks dc ON dc.id = doc_chunks_fts.rowid "
            f"WHERE doc_chunks_fts MATCH ?{product_filter} ORDER BY rank LIMIT 6",
            params,
        ):
            citation = Citation(f"D{row['id']}", row["title"], row["url"], row["snip"], row["file_path"])
            self.citations[citation.id] = citation
            results.append(_citation_dict(citation))

        vendor_params: list[Any] = [match]
        vendor_filter = ""
        if product:
            vendor_filter = " AND d.product_id IN (SELECT id FROM products WHERE canonical_name = ?)"
            vendor_params.append(product)
        for row in self.connection.execute(
            "SELECT c.id, c.title, d.url, snippet(vendor_doc_chunks_fts, 1, '', '', ' ... ', 40) AS snip "
            "FROM vendor_doc_chunks_fts JOIN vendor_doc_chunks c ON c.id = vendor_doc_chunks_fts.rowid "
            f"JOIN vendor_docs d ON d.id = c.vendor_doc_id WHERE vendor_doc_chunks_fts MATCH ?{vendor_filter} "
            "ORDER BY rank LIMIT 4",
            vendor_params,
        ):
            citation = Citation(f"W{row['id']}", row["title"], row["url"], row["snip"])
            self.citations[citation.id] = citation
            results.append(_citation_dict(citation))
        return ToolResult(json.dumps({"results": results}), row_count=len(results))

    # explain_priority ------------------------------------------------------------------

    def tool_explain_priority(self, product: str, taxonomy_id: str | None = None) -> ToolResult:
        match = self.resolver.resolve(product)
        canonical = match.canonical_name
        sql = (
            "SELECT product, taxonomy_id, use_case_label, category, implemented, prevalence, momentum, "
            "licence_accessibility, foundation, gap, score, band, explanation FROM v_priority_scores WHERE product = ?"
        )
        params: list[Any] = [canonical]
        if taxonomy_id:
            sql += " AND taxonomy_id = ?"
            params.append(taxonomy_id)
        sql += " ORDER BY score DESC LIMIT 15"
        rows = [dict(row) for row in self.connection.execute(sql, params)]
        weights = self.config.priority.weights
        result = {
            "product": canonical,
            "formula": " + ".join(f"{weight} * {name}" for name, weight in weights.items()),
            "bands": self.config.priority.bands,
            "rows": rows,
            "note": "implemented = 1 means the product already has this use case on an indexed platform.",
        }
        if not rows:
            result["note"] = (
                f"No priority rows for {canonical!r}. Check the product name with resolve_entities."
            )
        return ToolResult(json.dumps(result), row_count=len(rows))


def _column_sums(columns: list[str], rows: list[list[Any]]) -> dict[str, int]:
    """Totals of the count-like columns, so the model never has to add numbers up itself."""
    if len(rows) < 2:
        return {}
    sums = {}
    for index, name in enumerate(columns):
        values = [row[index] for row in rows]
        if not _NOT_A_COUNT.search(name) and all(type(value) is int for value in values):
            sums[name] = sum(values)
    return sums


def _distinct_ids(columns: list[str], rows: list[list[Any]]) -> dict[str, int]:
    """How many different facts the rows hold; joins repeat them, so rows cannot simply be counted."""
    if len(rows) < 2:
        return {}
    counts = {}
    for index, name in enumerate(columns):
        values = {row[index] for row in rows if row[index] is not None}
        if name.endswith("_id") and values and all(type(value) is int for value in values):
            counts[name] = len(values)
    return counts


def _cell(value: Any) -> Any:
    if isinstance(value, str) and len(value) > MAX_CELL_CHARS:
        return value[:MAX_CELL_CHARS] + "..."
    return value


def _citation_dict(citation: Citation, **extra: Any) -> dict:
    data = {"citation_id": citation.id, "title": citation.title, "url": citation.url, "quote": citation.quote}
    if citation.file_path:
        data["file_path"] = citation.file_path
    if citation.line:
        data["line"] = citation.line
    data.update(extra)
    return data
