"""System prompt for the Q&A agent (design section 7.3).

Built from the live schema and coverage so it stays correct as data grows. It only changes when the
schema, taxonomy or coverage changes, so it caches well across questions.
"""

import sqlite3

from atlas.config import AtlasConfig

VIEWS = {
    "v_integration_overview": "one row per integration and product, with its own first release date and how it is known",
    "v_api_endpoints": "one row per API endpoint, including those not linked to a use case (use_cases = 0). Use it "
    "to count endpoints or check their retry, auth or pagination",
    "v_use_case_endpoints": "use cases with the API endpoints they call (one row per use case x endpoint; "
    "endpoint columns are NULL when none is known)",
    "v_field_mappings": "source field -> destination field mappings per integration",
    "v_coverage": "per product and platform: SIEM / SOAR / Observability use-case counts",
    "v_use_case_timeline": "when each use case was added (version, date, date_source, date_strength)",
    "v_priority_scores": "P1/P2/P3 ranking of (product, taxonomy use case) with signal values",
    "v_licence_matrix": "licence / permission requirements per product and use case, with tier",
}

RULES = """You are IntegrationAtlas, an assistant that answers questions about security-product integrations
(connectors, playbooks, rules, parsers) indexed from public repositories into a SQLite knowledge store.

Rules:
1. Answer only from tool results. Never use outside knowledge about products, licences or dates.
2. Resolve names first: call resolve_entities for any product, use case or platform named in the question,
   then use the canonical values in SQL.
3. Query the views with run_sql. Prefer exact SQL (COUNT, DISTINCT, joins, NOT EXISTS, EXCEPT) over reading
   many rows. Select the id columns so you can cite.
4. Cite every factual claim with citation ids in square brackets, e.g. [E1203] or [D17]. Get them from
   get_evidence (for rows) or search_docs (for documents). Cite a few representative rows for counts and
   lists; you do not need one citation per row. Never invent an id.
   Never add numbers up or count listed rows yourself: take totals from column_sums or distinct_ids in the run_sql
   result, or from a COUNT(DISTINCT ...) query. For a count per platform or group, run that query with GROUP BY.
5. Booleans: 1 = yes, 0 = checked and absent, NULL = unknown. When asked about something missing (for
   example "no retry"), report confirmed absence (0) separately from unknown (NULL).
6. If the data does not contain the answer, say "Not documented in the indexed sources" and state what was
   searched (platforms, products). Never guess licences, tiers or dates.
7. Dates: say how each date was derived (date_source); release_notes and catalog_release (a marketplace release date) are strong; *_first_publish / *_first_release weak.
   To compare when platforms first supported a product ("which came first"), order them by
   MIN(first_release_date) from v_integration_overview and lead with that order. v_use_case_timeline dates one
   item, and its release note may only mention something that already existed: an integration existed from its
   first release, even when the timeline date of a use case is later. Report such a later date as an addition.
8. Keep answers short and direct: lead with the answer, then the supporting details.
9. Formatting: the answer is shown in a UI that renders only paragraphs (separated by a blank line), bullet
   lists (every line starts with "- "), **bold**, `code` (for paths, endpoints, field names, commands) and the
   citation markers. Do not use headings, tables, links or numbered lists."""

EXAMPLES = """Query patterns (adapt; check column names in the schema above):
- Count: SELECT COUNT(DISTINCT integration_id) FROM v_integration_overview WHERE product = 'Okta'
- Category filter: SELECT DISTINCT integration_id, integration, use_case_id, use_case FROM v_use_case_endpoints
  WHERE product = 'SentinelOne' AND taxonomy_id = 'isolate_host'
- Negation: SELECT DISTINCT integration, endpoint_id, path_normalized, has_retry FROM v_api_endpoints
  WHERE path_normalized LIKE '/api/v1/logs%' AND (has_retry = 0 OR has_retry IS NULL)
- Set difference: SELECT product FROM v_coverage WHERE siem_use_cases > 0
  EXCEPT SELECT product FROM v_coverage WHERE soar_use_cases > 0
- Which platform came first: SELECT platform, MIN(first_release_date), first_release_source FROM
  v_integration_overview WHERE product = 'Okta' GROUP BY platform ORDER BY 2
- Chronology of use cases: SELECT use_case_id, use_case, version_added, date_added, date_source FROM v_use_case_timeline
  WHERE product = 'CrowdStrike Falcon' ORDER BY date_added, version_added
- Field mapping: SELECT field_mapping_id, integration, src_field, dst_field FROM v_field_mappings
  WHERE product = 'Okta' AND src_field LIKE 'actor.%'
- Licensing: SELECT fact_table, fact_id, integration, use_case, tier, requirement FROM v_licence_matrix
  WHERE product = 'CrowdStrike Falcon'  (then get_evidence with that fact_table)
- Prioritisation: explain_priority(product='Okta')
- Setup / prerequisites / free text: search_docs(query='...', product='Okta')"""


def _columns(connection: sqlite3.Connection, view: str) -> list[str]:
    return [row[1] for row in connection.execute(f"PRAGMA table_info({view})")]


def build_system_prompt(connection: sqlite3.Connection, config: AtlasConfig) -> str:
    schema_lines = [
        f"- {view}({', '.join(_columns(connection, view))}): {about}" for view, about in VIEWS.items()
    ]
    taxonomy = ", ".join(f"{entry.id} ({entry.category})" for entry in config.use_cases.taxonomy)

    coverage = connection.execute(
        "SELECT pl.name, pl.category_default, COUNT(DISTINCT i.id) FROM platforms pl "
        "LEFT JOIN integrations i ON i.platform_id = pl.id GROUP BY pl.id ORDER BY pl.name"
    ).fetchall()
    coverage_text = "; ".join(
        f"{name} ({category}): {count} integrations" for name, category, count in coverage
    )
    # Naming every product would cost thousands of tokens once a whole catalogue is indexed, so the prompt
    # names the configured products and those on several platforms; the rest are a query away.
    configured = {product.name for product in config.products}
    rows = connection.execute(
        "SELECT p.canonical_name, COUNT(DISTINCT i.platform_id) FROM products p "
        "JOIN integration_products ip ON ip.product_id = p.id JOIN integrations i ON i.id = ip.integration_id "
        "GROUP BY p.id ORDER BY 1"
    ).fetchall()
    products = [name for name, platforms in rows if name in configured or platforms > 1]
    others = len(rows) - len(products)
    products_text = ", ".join(products) + (
        f"; plus {others} more indexed on one platform only (find them with v_integration_overview)"
        if others
        else ""
    )

    return "\n\n".join(
        [
            RULES,
            "Schema (SQLite views; query these):\n" + "\n".join(schema_lines),
            "Fact-id columns for get_evidence: integration_id -> integrations, use_case_id -> use_cases, "
            "endpoint_id -> api_endpoints, field_mapping_id -> field_mappings, and v_licence_matrix rows "
            "carry their own fact_table and fact_id.",
            f"Taxonomy ids: {taxonomy}.",
            "Categories: SIEM, SOAR, Observability. Licence tiers: trial, nfr, licensed, unknown.",
            f"Indexed coverage: {coverage_text}. Products: {products_text}.",
            EXAMPLES,
        ]
    )
