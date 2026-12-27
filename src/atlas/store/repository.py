import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from atlas.config import SPLUNKBASE_WEB, ProductConfig, SourceConfig, TaxonomyEntry
from atlas.models import Evidence, ParsedEndpoint, ParsedIntegration, ParsedUseCase
from atlas.normalize.endpoints import normalise_auth_type
from atlas.normalize.products import ProductMatch, normalise_name

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# How long a writer waits for another one (parallel questions each log their run and steps).
LOCK_TIMEOUT_SECONDS = 30.0


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path, timeout=LOCK_TIMEOUT_SECONDS)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


MAX_STORED_FAILURES = 100

# Columns added after a table was first released. CREATE TABLE IF NOT EXISTS does not change an
# existing table, so they are added here.
_ADDED_COLUMNS = {
    "llm_calls": {
        "cache_read_tokens": "INTEGER NOT NULL DEFAULT 0",
        "cached": "INTEGER NOT NULL DEFAULT 0",
        "prompt_excerpt": "TEXT",
        "response_excerpt": "TEXT",
    },
    "agent_steps": {"offset_ms": "INTEGER"},
    "agent_runs": {"conversation_id": "TEXT"},
    "runs": {"units_new": "INTEGER NOT NULL DEFAULT 0", "failures": "TEXT"},
    "integration_units": {"raw_names": "TEXT", "vendor_hint": "TEXT"},
}


def init_schema(connection: sqlite3.Connection) -> None:
    """Create missing tables and refresh the views, as one transaction.

    The script drops and recreates every view. Without the transaction, a question answered at the same
    time could find a view missing.
    """
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    try:
        connection.executescript(f"BEGIN IMMEDIATE;\n{schema}\nCOMMIT;")
    except sqlite3.Error:
        if connection.in_transaction:
            connection.rollback()
        raise
    for table, columns in _ADDED_COLUMNS.items():
        existing = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
        for name, definition in columns.items():
            if name not in existing:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
    connection.commit()


def sync_reference_data(
    connection: sqlite3.Connection, taxonomy: list[TaxonomyEntry], products: list[ProductConfig]
) -> None:
    with connection:
        connection.executemany(
            "INSERT INTO use_case_taxonomy (id, label, category) VALUES (?, ?, ?) "
            "ON CONFLICT (id) DO UPDATE SET label = excluded.label, category = excluded.category",
            [(entry.id, entry.label, entry.category) for entry in taxonomy],
        )
        for product in products:
            product_id = _upsert_product(connection, product.name, product.vendor, needs_review=False)
            connection.executemany(
                "INSERT INTO product_aliases (alias, product_id) VALUES (?, ?) "
                "ON CONFLICT (alias) DO UPDATE SET product_id = excluded.product_id",
                [(normalise_name(alias), product_id) for alias in [product.name, *product.aliases]],
            )


def _upsert_product(connection: sqlite3.Connection, name: str, vendor: str | None, needs_review: bool) -> int:
    row = connection.execute("SELECT id FROM products WHERE canonical_name = ?", (name,)).fetchone()
    if row:
        if not needs_review:
            connection.execute(
                "UPDATE products SET vendor = ?, needs_review = 0 WHERE id = ?", (vendor, row["id"])
            )
        return row["id"]
    cursor = connection.execute(
        "INSERT INTO products (canonical_name, vendor, needs_review) VALUES (?, ?, ?)",
        (name, vendor, int(needs_review)),
    )
    return cursor.lastrowid


def upsert_source(connection: sqlite3.Connection, source: SourceConfig, commit_sha: str | None) -> int:
    with connection:
        connection.execute(
            "INSERT INTO platforms (name, category_default) VALUES (?, ?) "
            "ON CONFLICT (name) DO UPDATE SET category_default = excluded.category_default",
            (source.platform, source.platform_category),
        )
        platform_id = connection.execute(
            "SELECT id FROM platforms WHERE name = ?", (source.platform,)
        ).fetchone()["id"]
        connection.execute(
            "INSERT INTO sources (name, platform_id, repo_url, commit_sha, last_run_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (name) DO UPDATE SET platform_id = excluded.platform_id, repo_url = excluded.repo_url, "
            "commit_sha = excluded.commit_sha, last_run_at = excluded.last_run_at",
            (source.name, platform_id, source.repo, commit_sha, _now()),
        )
    return connection.execute("SELECT id FROM sources WHERE name = ?", (source.name,)).fetchone()["id"]


def stored_unit_hashes(connection: sqlite3.Connection, source_id: int) -> dict[str, str]:
    rows = connection.execute(
        "SELECT u.path, u.content_hash FROM integration_units u "
        "JOIN integrations i ON i.unit_id = u.id WHERE u.source_id = ?",
        (source_id,),
    )
    return {row["path"]: row["content_hash"] for row in rows}


def stored_unit_products(connection: sqlite3.Connection, source_id: int) -> dict[str, str]:
    rows = connection.execute(
        "SELECT u.path, p.canonical_name FROM integration_units u JOIN integrations i ON i.unit_id = u.id "
        "JOIN integration_products ip ON ip.integration_id = i.id JOIN products p ON p.id = ip.product_id "
        "WHERE u.source_id = ?",
        (source_id,),
    )
    return {row["path"]: row["canonical_name"] for row in rows}


class EvidenceLinker:
    """Builds citation URLs pinned to the indexed commit, e.g. .../blob/<sha>/<path>#L12."""

    def __init__(self, web_url: str | None, commit_sha: str | None):
        self._web_url = web_url if web_url and commit_sha else None
        self._commit = commit_sha

    def url(self, evidence: Evidence) -> str | None:
        if not self._web_url:
            return None
        anchor = f"#L{evidence.line_start}" if evidence.line_start else ""
        return f"{self._web_url}/blob/{self._commit}/{quote(evidence.file_path)}{anchor}"

    def folder_url(self, folder: str) -> str | None:
        if not self._web_url:
            return None
        return f"{self._web_url}/tree/{self._commit}/{quote(folder)}"


class MultiRepoLinker(EvidenceLinker):
    """One repository per unit (Splunk SOAR connectors): the first path segment is the repository.

    Links use the repository's default branch (HEAD) because each repository has its own commit.
    """

    def __init__(self, owner_url: str):
        super().__init__(owner_url, "HEAD")

    @staticmethod
    def _split(path: str) -> tuple[str, str]:
        repo, _, rest = path.partition("/")
        return repo, rest

    def url(self, evidence: Evidence) -> str | None:
        repo, rest = self._split(evidence.file_path)
        anchor = f"#L{evidence.line_start}" if evidence.line_start else ""
        return f"{self._web_url}/{quote(repo)}/blob/HEAD/{quote(rest)}{anchor}"

    def folder_url(self, folder: str) -> str | None:
        repo, rest = self._split(folder)
        return f"{self._web_url}/{quote(repo)}" + (f"/tree/HEAD/{quote(rest)}" if rest else "")


class SplunkbaseLinker(EvidenceLinker):
    """Splunkbase units are app records saved as <uid>/app.json; citations link to the app page."""

    def __init__(self) -> None:
        super().__init__(SPLUNKBASE_WEB, "catalog")

    def url(self, evidence: Evidence) -> str | None:
        return self.folder_url(evidence.file_path)

    def folder_url(self, folder: str) -> str | None:
        return f"{SPLUNKBASE_WEB}/app/{quote(folder.split('/')[0])}"


def make_linker(source: SourceConfig, commit_sha: str | None) -> EvidenceLinker:
    if source.type == "git_multi":
        return MultiRepoLinker(source.repo.rstrip("/"))
    if source.type == "splunkbase":
        return SplunkbaseLinker()
    return EvidenceLinker(source.web_url, commit_sha)


def replace_integration(
    connection: sqlite3.Connection,
    *,
    source_id: int,
    unit_path: str,
    content_hash: str,
    parsed: ParsedIntegration,
    product: ProductMatch,
    taxonomy_ids: list[str],
    categories: list[str],
    linker: EvidenceLinker,
) -> int:
    """Atomically replace everything known about one unit. Returns the integration id."""
    raw_names = json.dumps(parsed.raw_product_names)
    with connection:
        unit_row = connection.execute(
            "SELECT id FROM integration_units WHERE source_id = ? AND path = ?", (source_id, unit_path)
        ).fetchone()
        if unit_row:
            unit_id = unit_row["id"]
            connection.execute("DELETE FROM integrations WHERE unit_id = ?", (unit_id,))
            connection.execute(
                "UPDATE integration_units SET content_hash = ?, last_indexed_at = ?, raw_names = ?, "
                "vendor_hint = ? WHERE id = ?",
                (content_hash, _now(), raw_names, parsed.vendor_hint, unit_id),
            )
        else:
            unit_id = connection.execute(
                "INSERT INTO integration_units (source_id, path, content_hash, last_indexed_at, raw_names, "
                "vendor_hint) VALUES (?, ?, ?, ?, ?, ?)",
                (source_id, unit_path, content_hash, _now(), raw_names, parsed.vendor_hint),
            ).lastrowid

        platform_id = connection.execute(
            "SELECT platform_id FROM sources WHERE id = ?", (source_id,)
        ).fetchone()["platform_id"]
        writer = _FactWriter(connection, linker)
        integration_id = connection.execute(
            "INSERT INTO integrations (unit_id, platform_id, name, version, description, first_release_date, "
            "last_release_date, support_tier, repo_path, url) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                unit_id,
                platform_id,
                parsed.name,
                parsed.version,
                parsed.description,
                parsed.first_release_date,
                parsed.last_release_date,
                parsed.support_tier,
                unit_path,
                linker.folder_url(unit_path),
            ),
        ).lastrowid
        writer.integration_id = integration_id
        writer.evidence("integrations", integration_id, parsed.evidence)

        replace_product_link(connection, integration_id, product)

        endpoint_ids = [writer.endpoint(endpoint) for endpoint in parsed.endpoints]
        use_case_ids = []
        for use_case, taxonomy_id, category in zip(parsed.use_cases, taxonomy_ids, categories, strict=True):
            use_case_id = writer.use_case(use_case, taxonomy_id, category)
            use_case_ids.append(use_case_id)
            connection.executemany(
                "INSERT OR IGNORE INTO use_case_api (use_case_id, endpoint_id) VALUES (?, ?)",
                [(use_case_id, endpoint_ids[index]) for index in use_case.endpoint_indexes],
            )

        for mapping in parsed.field_mappings:
            fact_id = connection.execute(
                "INSERT INTO field_mappings (integration_id, src_field, dst_field, target_schema, transform, context) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    integration_id,
                    mapping.src_field,
                    mapping.dst_field,
                    mapping.target_schema,
                    mapping.transform,
                    mapping.context,
                ),
            ).lastrowid
            writer.evidence("field_mappings", fact_id, mapping.evidence)

        for licence in parsed.licences:
            use_case_id = use_case_ids[licence.use_case_index] if licence.use_case_index is not None else None
            fact_id = connection.execute(
                "INSERT INTO licence_requirements (integration_id, use_case_id, tier, requirement, note) "
                "VALUES (?, ?, ?, ?, ?)",
                (integration_id, use_case_id, licence.tier, licence.requirement, licence.note),
            ).lastrowid
            writer.evidence("licence_requirements", fact_id, licence.evidence)

        for release in parsed.releases:
            fact_id = connection.execute(
                "INSERT INTO releases (integration_id, version, release_date, notes) VALUES (?, ?, ?, ?)",
                (integration_id, release.version, release.release_date, release.notes),
            ).lastrowid
            writer.evidence("releases", fact_id, release.evidence)

        connection.executemany(
            "INSERT INTO doc_chunks (integration_id, file_path, url, title, text) VALUES (?, ?, ?, ?, ?)",
            [
                (
                    integration_id,
                    chunk.file_path,
                    linker.url(Evidence(file_path=chunk.file_path)),
                    chunk.title,
                    chunk.text,
                )
                for chunk in parsed.doc_chunks
            ],
        )

        connection.executemany(
            "INSERT INTO extraction_gaps (integration_id, use_case_id, kind, detail, files) VALUES (?, ?, ?, ?, ?)",
            [
                (
                    integration_id,
                    use_case_ids[gap.use_case_index] if gap.use_case_index is not None else None,
                    gap.kind,
                    gap.detail,
                    json.dumps(gap.files),
                )
                for gap in parsed.gaps
            ],
        )
    return integration_id


class _FactWriter:
    def __init__(self, connection: sqlite3.Connection, linker: EvidenceLinker):
        self.connection = connection
        self.linker = linker
        self.integration_id: int | None = None

    def evidence(self, fact_table: str, fact_id: int, items: list[Evidence]) -> None:
        self.connection.executemany(
            "INSERT INTO evidence (integration_id, fact_table, fact_id, url, file_path, line_start, line_end, quote, "
            "method, confidence) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    self.integration_id,
                    fact_table,
                    fact_id,
                    self.linker.url(item),
                    item.file_path,
                    item.line_start,
                    item.line_end,
                    item.quote,
                    item.method,
                    item.confidence,
                )
                for item in items
            ],
        )

    def endpoint(self, endpoint: ParsedEndpoint) -> int:
        fact_id = self.connection.execute(
            "INSERT INTO api_endpoints (integration_id, method, host, path_raw, path_normalized, auth_type, pagination, "
            "rate_limit_handling, has_retry, retry_count, backoff, logs_errors) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.integration_id,
                endpoint.method,
                endpoint.host,
                endpoint.path_raw,
                endpoint.path_normalized,
                normalise_auth_type(endpoint.auth_type),
                endpoint.pagination,
                endpoint.rate_limit_handling,
                _bool(endpoint.has_retry),
                endpoint.retry_count,
                endpoint.backoff,
                _bool(endpoint.logs_errors),
            ),
        ).lastrowid
        self.evidence("api_endpoints", fact_id, endpoint.evidence)
        return fact_id

    def use_case(self, use_case: ParsedUseCase, taxonomy_id: str, category: str) -> int:
        fact_id = self.connection.execute(
            "INSERT INTO use_cases (integration_id, taxonomy_id, native_name, content_kind, category, description, "
            "version_added, date_added, date_source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.integration_id,
                taxonomy_id,
                use_case.native_name,
                use_case.content_kind,
                category,
                use_case.description,
                use_case.version_added,
                use_case.date_added,
                use_case.date_source,
            ),
        ).lastrowid
        self.evidence("use_cases", fact_id, use_case.evidence)
        return fact_id


def _bool(value: bool | None) -> int | None:
    return None if value is None else int(value)


def replace_product_link(connection: sqlite3.Connection, integration_id: int, product: ProductMatch) -> None:
    """Link the integration to exactly this product. The caller owns the transaction."""
    product_id = _upsert_product(
        connection, product.canonical_name, product.vendor, needs_review=product.method == "unresolved"
    )
    connection.execute("DELETE FROM integration_products WHERE integration_id = ?", (integration_id,))
    connection.execute(
        "INSERT INTO integration_products (integration_id, product_id, raw_name, match_method) VALUES (?, ?, ?, ?)",
        (integration_id, product_id, product.raw_name, product.method),
    )


def prune_unlinked_review_products(connection: sqlite3.Connection) -> int:
    """Drop needs-review placeholders no integration links to any more (e.g. after an alias was added)."""
    with connection:
        return connection.execute(
            "DELETE FROM products WHERE needs_review = 1 "
            "AND NOT EXISTS (SELECT 1 FROM integration_products ip WHERE ip.product_id = products.id)"
        ).rowcount


def start_run(connection: sqlite3.Connection, kind: str, sources: list[str]) -> int:
    with connection:
        return connection.execute(
            "INSERT INTO runs (kind, started_at, sources) VALUES (?, ?, ?)",
            (kind, _now(), json.dumps(sources)),
        ).lastrowid


def finish_run(
    connection: sqlite3.Connection,
    run_id: int,
    status: str,
    counters: dict[str, int],
    failures: list[str] | None = None,
) -> None:
    allowed = {
        "units_seen",
        "units_new",
        "units_changed",
        "units_skipped",
        "units_failed",
        "gaps",
        "tokens_in",
        "tokens_out",
        "cost_usd",
    }
    assignments = ", ".join(f"{key} = :{key}" for key in counters if key in allowed)
    with connection:
        connection.execute(
            "UPDATE runs SET finished_at = :finished_at, status = :status, failures = :failures"
            f"{', ' + assignments if assignments else ''} "
            "WHERE id = :run_id",
            {
                **counters,
                "finished_at": _now(),
                "status": status,
                "failures": json.dumps(failures[:MAX_STORED_FAILURES]) if failures else None,
                "run_id": run_id,
            },
        )
