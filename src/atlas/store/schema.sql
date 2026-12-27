-- IntegrationAtlas knowledge store. Design: docs/records/001-storage-and-extraction.md
-- Conventions:
--   * Deleting an integration cascades to every fact and evidence row it owns (atomic replace).
--   * Boolean facts use 1 = yes, 0 = checked and absent, NULL = unknown.

-- Registry and incremental state ---------------------------------------------

CREATE TABLE IF NOT EXISTS platforms (
    id               INTEGER PRIMARY KEY,
    name             TEXT NOT NULL UNIQUE,
    category_default TEXT NOT NULL CHECK (category_default IN ('SIEM', 'SOAR', 'Observability'))
);

CREATE TABLE IF NOT EXISTS sources (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    platform_id INTEGER NOT NULL REFERENCES platforms(id),
    repo_url    TEXT NOT NULL,
    commit_sha  TEXT,
    last_run_at TEXT
);

CREATE TABLE IF NOT EXISTS integration_units (
    id              INTEGER PRIMARY KEY,
    source_id       INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    path            TEXT NOT NULL,
    content_hash    TEXT NOT NULL,
    last_indexed_at TEXT NOT NULL,
    raw_names       TEXT,  -- JSON list of the names the product was resolved from
    vendor_hint     TEXT,
    UNIQUE (source_id, path)
);

-- Entities ---------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS products (
    id             INTEGER PRIMARY KEY,
    canonical_name TEXT NOT NULL UNIQUE,
    vendor         TEXT,
    needs_review   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS product_aliases (
    alias      TEXT PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS integrations (
    id                 INTEGER PRIMARY KEY,
    unit_id            INTEGER NOT NULL UNIQUE REFERENCES integration_units(id) ON DELETE CASCADE,
    platform_id        INTEGER NOT NULL REFERENCES platforms(id),
    name               TEXT NOT NULL,
    version            TEXT,
    description        TEXT,
    first_release_date TEXT,
    last_release_date  TEXT,
    support_tier       TEXT,
    repo_path          TEXT NOT NULL,
    url                TEXT
);

CREATE TABLE IF NOT EXISTS integration_products (
    integration_id INTEGER NOT NULL REFERENCES integrations(id) ON DELETE CASCADE,
    product_id     INTEGER NOT NULL REFERENCES products(id),
    raw_name       TEXT NOT NULL,
    match_method   TEXT NOT NULL CHECK (match_method IN ('exact', 'contains', 'fuzzy', 'unresolved')),
    PRIMARY KEY (integration_id, product_id)
);

-- Facts ------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS use_case_taxonomy (
    id       TEXT PRIMARY KEY,
    label    TEXT NOT NULL,
    category TEXT NOT NULL CHECK (category IN ('SIEM', 'SOAR', 'Observability'))
);

CREATE TABLE IF NOT EXISTS use_cases (
    id             INTEGER PRIMARY KEY,
    integration_id INTEGER NOT NULL REFERENCES integrations(id) ON DELETE CASCADE,
    taxonomy_id    TEXT NOT NULL REFERENCES use_case_taxonomy(id),
    native_name    TEXT NOT NULL,
    content_kind   TEXT NOT NULL,
    category       TEXT NOT NULL CHECK (category IN ('SIEM', 'SOAR', 'Observability')),
    description    TEXT,
    version_added  TEXT,
    date_added     TEXT,
    date_source    TEXT
);

CREATE TABLE IF NOT EXISTS api_endpoints (
    id                  INTEGER PRIMARY KEY,
    integration_id      INTEGER NOT NULL REFERENCES integrations(id) ON DELETE CASCADE,
    method              TEXT,
    host                TEXT,
    path_raw            TEXT NOT NULL,
    path_normalized     TEXT NOT NULL,
    auth_type           TEXT,
    pagination          TEXT,
    rate_limit_handling TEXT,
    has_retry           INTEGER,
    retry_count         INTEGER,
    backoff             TEXT,
    logs_errors         INTEGER
);

CREATE TABLE IF NOT EXISTS use_case_api (
    use_case_id INTEGER NOT NULL REFERENCES use_cases(id) ON DELETE CASCADE,
    endpoint_id INTEGER NOT NULL REFERENCES api_endpoints(id) ON DELETE CASCADE,
    PRIMARY KEY (use_case_id, endpoint_id)
);

CREATE TABLE IF NOT EXISTS field_mappings (
    id             INTEGER PRIMARY KEY,
    integration_id INTEGER NOT NULL REFERENCES integrations(id) ON DELETE CASCADE,
    src_field      TEXT NOT NULL,
    dst_field      TEXT NOT NULL,
    target_schema  TEXT,
    transform      TEXT,
    context        TEXT
);

CREATE TABLE IF NOT EXISTS licence_requirements (
    id             INTEGER PRIMARY KEY,
    integration_id INTEGER NOT NULL REFERENCES integrations(id) ON DELETE CASCADE,
    use_case_id    INTEGER REFERENCES use_cases(id) ON DELETE CASCADE,
    tier           TEXT NOT NULL CHECK (tier IN ('trial', 'nfr', 'licensed', 'unknown')),
    requirement    TEXT NOT NULL,
    note           TEXT
);

CREATE TABLE IF NOT EXISTS releases (
    id             INTEGER PRIMARY KEY,
    integration_id INTEGER NOT NULL REFERENCES integrations(id) ON DELETE CASCADE,
    version        TEXT NOT NULL,
    release_date   TEXT,
    notes          TEXT NOT NULL
);

-- Provenance -------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS evidence (
    id             INTEGER PRIMARY KEY,
    integration_id INTEGER NOT NULL REFERENCES integrations(id) ON DELETE CASCADE,
    fact_table     TEXT NOT NULL,
    fact_id        INTEGER NOT NULL,
    url            TEXT,
    file_path      TEXT NOT NULL,
    line_start     INTEGER,
    line_end       INTEGER,
    quote          TEXT,
    method         TEXT NOT NULL CHECK (method IN ('deterministic', 'llm')),
    confidence     REAL NOT NULL DEFAULT 1.0
);

CREATE INDEX IF NOT EXISTS idx_evidence_fact ON evidence (fact_table, fact_id);

-- Search -----------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS doc_chunks (
    id             INTEGER PRIMARY KEY,
    integration_id INTEGER NOT NULL REFERENCES integrations(id) ON DELETE CASCADE,
    file_path      TEXT NOT NULL,
    url            TEXT,
    title          TEXT NOT NULL,
    text           TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS doc_chunks_fts USING fts5(
    title, text, content = 'doc_chunks', content_rowid = 'id'
);

CREATE TRIGGER IF NOT EXISTS doc_chunks_ai AFTER INSERT ON doc_chunks BEGIN
    INSERT INTO doc_chunks_fts (rowid, title, text) VALUES (new.id, new.title, new.text);
END;

CREATE TRIGGER IF NOT EXISTS doc_chunks_ad AFTER DELETE ON doc_chunks BEGIN
    INSERT INTO doc_chunks_fts (doc_chunks_fts, rowid, title, text) VALUES ('delete', old.id, old.title, old.text);
END;

-- Observability and LLM work queue ---------------------------------------------

CREATE TABLE IF NOT EXISTS runs (
    id            INTEGER PRIMARY KEY,
    kind          TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    status        TEXT NOT NULL DEFAULT 'running',
    sources       TEXT NOT NULL,
    units_seen    INTEGER NOT NULL DEFAULT 0,
    units_new     INTEGER NOT NULL DEFAULT 0,
    units_changed INTEGER NOT NULL DEFAULT 0,
    units_skipped INTEGER NOT NULL DEFAULT 0,
    units_failed  INTEGER NOT NULL DEFAULT 0,
    gaps          INTEGER NOT NULL DEFAULT 0,
    tokens_in     INTEGER NOT NULL DEFAULT 0,
    tokens_out    INTEGER NOT NULL DEFAULT 0,
    cost_usd      REAL NOT NULL DEFAULT 0,
    failures      TEXT  -- JSON list of messages
);

CREATE TABLE IF NOT EXISTS llm_calls (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    purpose     TEXT NOT NULL,
    model       TEXT NOT NULL,
    prompt_hash TEXT NOT NULL,
    tokens_in   INTEGER NOT NULL,
    tokens_out  INTEGER NOT NULL,
    latency_ms  INTEGER NOT NULL,
    cost_usd    REAL NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS extraction_gaps (
    id             INTEGER PRIMARY KEY,
    integration_id INTEGER NOT NULL REFERENCES integrations(id) ON DELETE CASCADE,
    use_case_id    INTEGER REFERENCES use_cases(id) ON DELETE CASCADE,
    kind           TEXT NOT NULL,
    detail         TEXT NOT NULL,
    files          TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'filled', 'rejected'))
);

-- LLM cache and agent traces (design section 12) ------------------------------------

CREATE TABLE IF NOT EXISTS llm_cache (
    prompt_hash TEXT PRIMARY KEY,
    model       TEXT NOT NULL,
    response    TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_runs (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    question    TEXT NOT NULL,
    answer      TEXT,
    citations   TEXT,
    status      TEXT NOT NULL DEFAULT 'running',
    tool_calls  INTEGER NOT NULL DEFAULT 0,
    tokens_in   INTEGER NOT NULL DEFAULT 0,
    tokens_out  INTEGER NOT NULL DEFAULT 0,
    cost_usd    REAL NOT NULL DEFAULT 0,
    latency_ms  INTEGER,
    created_at  TEXT NOT NULL,
    conversation_id TEXT
);

CREATE TABLE IF NOT EXISTS agent_steps (
    id           INTEGER PRIMARY KEY,
    agent_run_id INTEGER NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
    step         INTEGER NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('llm', 'tool', 'check')),
    name         TEXT NOT NULL,
    input        TEXT,
    output       TEXT,
    row_count    INTEGER,
    is_error     INTEGER NOT NULL DEFAULT 0,
    latency_ms   INTEGER NOT NULL DEFAULT 0,
    offset_ms    INTEGER
);

-- Prioritisation (design section 10), recomputed after each ingest ---------------

CREATE TABLE IF NOT EXISTS priority_scores (
    product_id            INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    taxonomy_id           TEXT NOT NULL REFERENCES use_case_taxonomy(id),
    target_platform       TEXT,
    implemented           INTEGER NOT NULL,
    prevalence            REAL NOT NULL,
    momentum              REAL NOT NULL,
    licence_accessibility REAL NOT NULL,
    foundation            REAL NOT NULL,
    gap                   REAL NOT NULL,
    score                 REAL NOT NULL,
    band                  TEXT NOT NULL CHECK (band IN ('P1', 'P2', 'P3')),
    explanation           TEXT NOT NULL,
    PRIMARY KEY (product_id, taxonomy_id)
);

-- Vendor licensing docs (design section 11) ----------------------------------------

CREATE TABLE IF NOT EXISTS vendor_docs (
    id           INTEGER PRIMARY KEY,
    product_id   INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    url          TEXT NOT NULL UNIQUE,
    content_hash TEXT NOT NULL,
    fetched_at   TEXT NOT NULL,
    text         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS vendor_doc_chunks (
    id            INTEGER PRIMARY KEY,
    vendor_doc_id INTEGER NOT NULL REFERENCES vendor_docs(id) ON DELETE CASCADE,
    title         TEXT NOT NULL,
    text          TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS vendor_doc_chunks_fts USING fts5(
    title, text, content = 'vendor_doc_chunks', content_rowid = 'id'
);

CREATE TRIGGER IF NOT EXISTS vendor_doc_chunks_ai AFTER INSERT ON vendor_doc_chunks BEGIN
    INSERT INTO vendor_doc_chunks_fts (rowid, title, text) VALUES (new.id, new.title, new.text);
END;

CREATE TRIGGER IF NOT EXISTS vendor_doc_chunks_ad AFTER DELETE ON vendor_doc_chunks BEGIN
    INSERT INTO vendor_doc_chunks_fts (vendor_doc_chunks_fts, rowid, title, text)
    VALUES ('delete', old.id, old.title, old.text);
END;

CREATE TABLE IF NOT EXISTS product_licence_features (
    id            INTEGER PRIMARY KEY,
    product_id    INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    vendor_doc_id INTEGER NOT NULL REFERENCES vendor_docs(id) ON DELETE CASCADE,
    tier          TEXT NOT NULL CHECK (tier IN ('trial', 'nfr', 'licensed', 'unknown')),
    vendor_tier   TEXT,
    feature       TEXT NOT NULL,
    taxonomy_id   TEXT REFERENCES use_case_taxonomy(id),
    quote         TEXT NOT NULL,
    confidence    REAL NOT NULL DEFAULT 0.8
);

-- Views: the agent's query surface (design section 6.5) ------------------------------
-- Dropped and recreated on every schema init so definition changes reach existing databases.
-- Each view exposes the fact ids get_evidence needs (integration_id, use_case_id, ...).

DROP VIEW IF EXISTS v_integration_overview;
CREATE VIEW v_integration_overview AS
SELECT i.id AS integration_id,
       i.name AS integration,
       pl.name AS platform,
       pl.category_default AS platform_category,
       p.canonical_name AS product,
       p.vendor,
       i.version,
       NULLIF(i.first_release_date, '') AS first_release_date,
       -- release_history: the oldest dated release. publisher_metadata: stated by the publisher only.
       -- An XSOAR pack's first release is dated from the pack's `created` field, so it counts as metadata.
       CASE WHEN COALESCE(i.first_release_date, '') = '' THEN NULL
            WHEN i.first_release_date = r.first_dated AND pl.name <> 'Cortex XSOAR' THEN 'release_history'
            ELSE 'publisher_metadata' END AS first_release_source,
       CASE WHEN COALESCE(i.first_release_date, '') = '' THEN NULL
            WHEN i.first_release_date = r.first_dated AND pl.name <> 'Cortex XSOAR' THEN 'strong'
            ELSE 'medium' END AS first_release_strength,
       i.last_release_date,
       i.support_tier,
       i.url
FROM integrations i
JOIN platforms pl ON pl.id = i.platform_id
LEFT JOIN (SELECT integration_id, MIN(NULLIF(release_date, '')) AS first_dated
           FROM releases GROUP BY integration_id) r ON r.integration_id = i.id
LEFT JOIN integration_products ip ON ip.integration_id = i.id
LEFT JOIN products p ON p.id = ip.product_id;

DROP VIEW IF EXISTS v_api_endpoints;
CREATE VIEW v_api_endpoints AS
SELECT e.id AS endpoint_id,
       i.id AS integration_id,
       i.name AS integration,
       pl.name AS platform,
       p.canonical_name AS product,
       e.method,
       e.host,
       e.path_normalized,
       e.auth_type,
       e.pagination,
       e.rate_limit_handling,
       e.has_retry,
       e.retry_count,
       e.backoff,
       (SELECT COUNT(*) FROM use_case_api ua WHERE ua.endpoint_id = e.id) AS use_cases
FROM api_endpoints e
JOIN integrations i ON i.id = e.integration_id
JOIN platforms pl ON pl.id = i.platform_id
LEFT JOIN integration_products ip ON ip.integration_id = i.id
LEFT JOIN products p ON p.id = ip.product_id;

DROP VIEW IF EXISTS v_use_case_endpoints;
CREATE VIEW v_use_case_endpoints AS
SELECT i.id AS integration_id,
       i.name AS integration,
       pl.name AS platform,
       p.canonical_name AS product,
       uc.id AS use_case_id,
       uc.native_name AS use_case,
       uc.content_kind,
       uc.taxonomy_id,
       uc.category,
       e.id AS endpoint_id,
       e.method,
       e.host,
       e.path_normalized,
       e.auth_type,
       e.pagination,
       e.rate_limit_handling,
       e.has_retry,
       e.retry_count,
       e.backoff
FROM use_cases uc
JOIN integrations i ON i.id = uc.integration_id
JOIN platforms pl ON pl.id = i.platform_id
LEFT JOIN integration_products ip ON ip.integration_id = i.id
LEFT JOIN products p ON p.id = ip.product_id
LEFT JOIN use_case_api ua ON ua.use_case_id = uc.id
LEFT JOIN api_endpoints e ON e.id = ua.endpoint_id;

DROP VIEW IF EXISTS v_field_mappings;
CREATE VIEW v_field_mappings AS
SELECT fm.id AS field_mapping_id,
       i.id AS integration_id,
       i.name AS integration,
       pl.name AS platform,
       p.canonical_name AS product,
       fm.src_field,
       fm.dst_field,
       fm.target_schema,
       fm.transform,
       fm.context
FROM field_mappings fm
JOIN integrations i ON i.id = fm.integration_id
JOIN platforms pl ON pl.id = i.platform_id
LEFT JOIN integration_products ip ON ip.integration_id = i.id
LEFT JOIN products p ON p.id = ip.product_id;

DROP VIEW IF EXISTS v_coverage;
CREATE VIEW v_coverage AS
SELECT p.canonical_name AS product,
       pl.name AS platform,
       SUM(uc.category = 'SIEM') AS siem_use_cases,
       SUM(uc.category = 'SOAR') AS soar_use_cases,
       SUM(uc.category = 'Observability') AS observability_use_cases,
       COUNT(DISTINCT uc.taxonomy_id) AS distinct_taxonomy_ids,
       COUNT(DISTINCT i.id) AS integrations
FROM products p
JOIN integration_products ip ON ip.product_id = p.id
JOIN integrations i ON i.id = ip.integration_id
JOIN platforms pl ON pl.id = i.platform_id
LEFT JOIN use_cases uc ON uc.integration_id = i.id
GROUP BY p.id, pl.id;

DROP VIEW IF EXISTS v_use_case_timeline;
CREATE VIEW v_use_case_timeline AS
SELECT uc.id AS use_case_id,
       i.id AS integration_id,
       pl.name AS platform,
       p.canonical_name AS product,
       i.name AS integration,
       uc.native_name AS use_case,
       uc.taxonomy_id,
       uc.category,
       uc.version_added,
       uc.date_added,
       uc.date_source,
       CASE uc.date_source
           WHEN 'release_notes' THEN 'strong'
           WHEN 'catalog_release' THEN 'strong'
           WHEN 'playbook_metadata' THEN 'medium'
           WHEN 'git_history' THEN 'medium'
           ELSE 'weak'
       END AS date_strength
FROM use_cases uc
JOIN integrations i ON i.id = uc.integration_id
JOIN platforms pl ON pl.id = i.platform_id
LEFT JOIN integration_products ip ON ip.integration_id = i.id
LEFT JOIN products p ON p.id = ip.product_id;

DROP VIEW IF EXISTS v_priority_scores;
CREATE VIEW v_priority_scores AS
SELECT p.canonical_name AS product,
       ps.taxonomy_id,
       t.label AS use_case_label,
       t.category,
       ps.target_platform,
       ps.implemented,
       ps.prevalence,
       ps.momentum,
       ps.licence_accessibility,
       ps.foundation,
       ps.gap,
       ps.score,
       ps.band,
       ps.explanation
FROM priority_scores ps
JOIN products p ON p.id = ps.product_id
JOIN use_case_taxonomy t ON t.id = ps.taxonomy_id;

DROP VIEW IF EXISTS v_licence_matrix;
CREATE VIEW v_licence_matrix AS
SELECT 'licence_requirements' AS fact_table,
       lr.id AS fact_id,
       p.canonical_name AS product,
       pl.name AS platform,
       i.name AS integration,
       uc.native_name AS use_case,
       uc.taxonomy_id,
       lr.tier,
       lr.requirement,
       'integration requirement' AS source_kind
FROM licence_requirements lr
JOIN integrations i ON i.id = lr.integration_id
JOIN platforms pl ON pl.id = i.platform_id
LEFT JOIN integration_products ip ON ip.integration_id = i.id
LEFT JOIN products p ON p.id = ip.product_id
LEFT JOIN use_cases uc ON uc.id = lr.use_case_id
UNION ALL
SELECT 'product_licence_features', f.id, p.canonical_name, NULL, NULL, NULL, f.taxonomy_id, f.tier,
       f.feature || COALESCE(' (' || f.vendor_tier || ')', ''), 'vendor documentation'
FROM product_licence_features f
JOIN products p ON p.id = f.product_id;
