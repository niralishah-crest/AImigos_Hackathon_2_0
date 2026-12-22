# IntegrationAtlas: System Design Document

**End-to-end design: ingestion, extraction, knowledge store, Q&A agent, API and UI, chronology, prioritisation, licensing, observability, evaluation and demo**

| | |
|---|---|
| **Project** | IntegrationAtlas, Crest Data Hackathon 2.0, Problem Statement 1 |
| **Status** | Approved. Stages 1–4 of the pipeline and the store are implemented for Microsoft Sentinel; everything else is designed and not yet built. |
| **Date** | 2026-12-18 |
| **Related** | `IntegrationAtlas_Explained.md` (problem walkthrough), `docs/records/001-storage-and-extraction.md` (decision record), `README.md` (how to run) |

---

## Contents

1. [Summary](#1-summary)
2. [Requirements, goals and non-goals](#2-requirements-goals-and-non-goals)
3. [Architecture overview](#3-architecture-overview)
4. [Technology choices](#4-technology-choices)
5. [Stage A: Ingestion and extraction pipeline](#5-stage-a-ingestion-and-extraction-pipeline)
6. [Stage B: Knowledge store](#6-stage-b-knowledge-store)
7. [Stage C: Q&A agent](#7-stage-c-qa-agent)
8. [Stage D: API (`POST /ask`) and chat UI](#8-stage-d-api-post-ask-and-chat-ui)
9. [Stage E: Chronology](#9-stage-e-chronology)
10. [Stage F: Prioritisation (P1 / P2 / P3)](#10-stage-f-prioritisation-p1--p2--p3)
11. [Stage G: Licensing](#11-stage-g-licensing)
12. [Stage H: Traceability and observability](#12-stage-h-traceability-and-observability)
13. [Stage I: Evaluation](#13-stage-i-evaluation)
14. [Stage J: Demo and architecture note](#14-stage-j-demo-and-architecture-note)
15. [Repository layout](#15-repository-layout)
16. [Build plan and status](#16-build-plan-and-status)
17. [Risks and mitigations](#17-risks-and-mitigations)
18. [How the design maps to the evaluation criteria](#18-how-the-design-maps-to-the-evaluation-criteria)
19. [Glossary](#19-glossary)

---

## 1. Summary

IntegrationAtlas reads integrations (connectors, add-ons, content packs, plugins) from SIEM, SOAR and observability platforms. It extracts structured facts from them, stores those facts with citations, and answers natural-language questions through a grounded agent.

The core design decisions:

| Decision | Choice | Why |
|---|---|---|
| Knowledge store | **SQLite, shaped like a graph (entity + link tables), plus FTS5** | Most questions are counts, joins, negations and set differences, which need exact queries. Vector search alone can't answer them. |
| Extraction | **Deterministic parsing first; LLM only for recorded gaps** | Accuracy (30% of the score) and low token use (part of 10%) |
| Hallucination control | **Every LLM fact needs a verbatim quote that we verify in the source** | Facts we can't verify are dropped |
| Provenance | **Every stored fact has an evidence row (file, line, quote, commit-pinned URL)** | The agent cites from the database and never invents links |
| Onboarding | **Config-driven sources, plus fingerprint-based incremental runs** | A new source needs no code changes, and re-runs only process what changed |
| Agent | **Tool-using LLM over read-only SQL, evidence lookup and doc search** | Exact answers to multi-hop questions, with a citation behind every claim |
| Prioritisation | **Transparent weighted score over indexed signals, weights in config** | Explainable P1 / P2 / P3 that is "based on the indexed data", as the brief requires |
| Observability | **Every pipeline run, LLM call and agent step logged in the same DB** | One trace view explains every answer and its cost |

---

## 2. Requirements, goals and non-goals

### 2.1 Requirements (from the problem statement)

| ID | Requirement |
|---|---|
| R1 | Read data sources across SIEM, SOAR and observability platforms: **at least 4 platforms, at least 50 integrations** |
| R2 | Extract per integration: source product, target platform, use cases, API endpoints (method, auth, pagination, rate limit), field mappings (OCSF / ECS / CIM), error handling (retry, backoff, logging), category per use case, version and date per use case, licence and permissions |
| R3 | Count the same product under different names as one product |
| R4 | Store knowledge so it can be queried, including relationships |
| R5 | Q&A agent with multi-hop answers, citations to source files, and a chat UI that shows citations as links |
| R6 | Chronological order of use cases per platform |
| R7 | P1 / P2 / P3 prioritisation, based on indexed data, with a documented method |
| R8 | Licensing: Free Trial / NFR / Licensed features, and the licence needed per use case, with every claim cited |
| R9 | Onboard a new data source through config, processing only what's new |
| R10 | `POST /ask` endpoint returning an answer plus citations |
| R11 | Eval report: extraction accuracy, answer accuracy, indexing tokens, and how we measured them |
| R12 | Short demo and a one-page architecture note |
| R13 (good to have) | Log every indexing and agent run (sources, LLM calls, prompts, tokens, latency, cost, retrieval steps) in a simple view |

### 2.2 Goals

| # | Goal | Score area |
|---|---|---|
| G1 | Exact answers to counts, joins, negations and gaps | Answer quality, 30% |
| G2 | Accurate extraction and correct product counts | Extraction, 30% |
| G3 | SIEM, SOAR and Observability all covered, beyond the minimums | Coverage, 15% |
| G4 | Ingestion, storage and agent cleanly separated | Architecture, 15% |
| G5 | Config-only onboarding, low and measured token use, an eval report | Engineering, 10% |

### 2.3 Non-goals

- Production concerns: multi-user auth, horizontal scaling, high availability.
- Real-time ingestion. Batch runs are enough.
- Crawling login-gated sources. We use public data only.

---

## 3. Architecture overview

```mermaid
flowchart LR
    subgraph CFG["Config"]
        S[sources.yaml]
        P[products.yaml]
        U[use_cases.yaml]
        PR[priority.yaml]
        V[vendor_docs.yaml]
    end

    subgraph ING["A: Ingestion pipeline"]
        A1[Acquire] --> A2[Discover + fingerprint] --> A3[Diff]
        A3 --> A4[Deterministic parse] --> A5[LLM gap-fill] --> A6[Normalise] --> A7[Load + evidence]
        VD[Vendor-doc collector] --> A6
    end

    subgraph DB["B: Knowledge store - SQLite"]
        F[(Facts + evidence)]
        X[(FTS5 doc search)]
        O[(Runs, LLM calls, agent traces)]
        VW[(Views: overview, timeline, gaps, priority)]
    end

    subgraph AG["C: Q&A agent"]
        T[Tools: resolve, run_sql, get_evidence, search_docs]
        L[LLM tool loop]
        C[Citation check]
    end

    subgraph API["D: Serving"]
        R[POST /ask]
        UI[Chat UI]
        TR[Trace view]
    end

    S --> A1
    V --> VD
    P --> A6
    U --> A6
    A7 --> F
    A7 --> X
    F --> VW
    PR --> VW
    VW --> T
    F --> T
    X --> T
    T <--> L --> C --> R
    R --> UI
    O --> TR
    ING -.logs.-> O
    AG -.logs.-> O
```

### Layer boundaries

| Layer | Owns | Reads | Writes | Interface |
|---|---|---|---|---|
| A: Ingestion | Parsers, normalisers, LLM extraction | Source repos, vendor docs, config | Facts, evidence, docs, run logs | `replace_integration(unit, parsed facts)` |
| B: Store | Schema, views | — | — | SQL schema + views |
| C: Agent | Tools, prompts, answer composition | Store (read-only) | Agent traces only | `ask(question) -> Answer` |
| D: Serving | HTTP API, UI, trace view | Agent, store (read-only) | — | `POST /ask`, `GET /traces/{id}` |

Each layer can be tested on its own. Parsers are tested on fixtures, the agent on a seeded DB, and the API with a stubbed agent.

---

## 4. Technology choices

| Concern | Choice | Alternatives considered | Reason |
|---|---|---|---|
| Language and tooling | Python 3.12, `uv`, `ruff`, `pytest` | — | Team familiarity; rich parsing ecosystem |
| Validation and models | Pydantic v2 | dataclasses | Validates config and LLM JSON output for free |
| Store | SQLite + FTS5 | Postgres, Neo4j, vector DB | See section 6.1 |
| Source acquisition | `git` shallow, blobless, sparse checkout | GitHub API, full clone | Fast and small; content pinned to a commit SHA |
| LLM access | Thin provider-neutral client; model names in config | Direct SDK calls everywhere | One place to log tokens, cost and latency, and to swap models |
| Models | Small, cheap model for extraction and classification; stronger model for the agent | One model everywhere | Extraction is high-volume and simple; answering needs reasoning |
| API | FastAPI + uvicorn | Flask | Typed request/response models and auto-generated OpenAPI docs |
| Chat UI and trace view | One static HTML/JS page served by FastAPI | Streamlit, React app | One process serves API, UI and traces, with no extra build step |

---

## 5. Stage A: Ingestion and extraction pipeline

### 5.1 Pipeline stages

```
sources.yaml -> [1 Acquire] -> [2 Discover + fingerprint] -> [3 Diff] -> [4 Deterministic parse]
                                                                               |
                [7 Load + evidence] <- [6 Normalise] <- [5 LLM gap-fill (targeted)]
```

| Stage | Input | Output | Key rule |
|---|---|---|---|
| 1 Acquire | Source config | Local checkout + commit SHA | Download only configured folders; never fetch archives or images |
| 2 Discover + fingerprint | Checkout | List of units with fingerprints | One folder = one integration unit |
| 3 Diff | Fingerprints vs DB | Units to process | Unchanged units are skipped |
| 4 Deterministic parse | Unit files | Parsed facts + evidence + gaps | Never guess; record a gap instead |
| 5 LLM gap-fill | Gaps + small file slices | Extra facts with quotes | Quote must verify, or the fact is dropped |
| 6 Normalise | Raw facts | Canonical products, taxonomy ids, normalised paths | Unknown products go to a review queue |
| 7 Load | Normalised facts | DB rows | Atomic replace per integration |

### 5.2 Stage 1: Acquire

- Git sources use `git clone --depth 1 --filter=blob:none --no-checkout` and a **non-cone sparse checkout**. The patterns are generated from `include` and `exclude_globs`, so package archives and images are never downloaded.
- The commit SHA is recorded per source. It pins every citation URL: `.../blob/<sha>/<path>#L<line>`.
- A `local` source type (a directory path) is supported for tests and offline work.
- Later sources that aren't git repos (e.g. vendor doc pages) use the vendor-doc collector (section 11) and the same fingerprinting.

### 5.3 Stages 2–3: Discover, fingerprint and diff

Unit fingerprint:

```
sha256( parser_name@parser_version
      | digest(products.yaml + use_cases.yaml)
      | for each relevant file, sorted: relative_path \0 bytes \0 )
```

- **Unchanged fingerprint:** skip the unit. Zero parsing, zero tokens.
- **Changed parser version or normalisation config:** every unit's fingerprint changes, so a full rebuild happens automatically. LLM results are still served from cache.
- **Excluded files** (archives, images) never affect the fingerprint.
- LLM cache key: `(prompt_template_version, model, input_hash)`.

### 5.4 Stage 4: Deterministic parsing

Parsers are **reusable strategies** selected by name in config. Each platform parser combines shared extractors.

| Shared extractor | Extracts | Used for |
|---|---|---|
| Manifest parser (JSON / YAML) | Name, version, dates, categories, declared products | XSOAR `pack_metadata.json`, Elastic `manifest.yml`, Datadog / Netskope `manifest.json`, Sentinel solution JSON |
| Command / action list | Actions, which become use cases | XSOAR integration YAML `script.commands`, Splunk SOAR connector JSON `actions` |
| Declarative poller config | Endpoint, method, auth, paging, retry count, rate limit | Sentinel CCP/CCF `RestApiPoller` |
| KQL / pipeline transform | Field mappings (`dst = src`) | Sentinel DCR `transformKql`, KQL parsers, Elastic ingest pipelines |
| Conf parser | Extractions, `FIELDALIAS`, `EVAL`, CIM mappings | Splunk `props.conf`, `transforms.conf` |
| Changelog parser | Version, date, change text | Sentinel `ReleaseNotes.md`, Elastic `changelog.yml`, XSOAR `ReleaseNotes/`, Datadog `CHANGELOG.md` |
| Workflow / Swagger parser | API calls inside automations; connector operations | Logic Apps playbooks, custom connector Swagger |
| Python AST scan | HTTP calls, auth headers, pagination loops, retry signals (`tenacity`, `backoff`, `urllib3.Retry`, 429 handling, sleep in loop), logging | XSOAR, Splunk SOAR, Netskope, Splunk modular inputs, Datadog checks |
| Git pickaxe (fallback) | First commit that introduced a command (its "date added") | Sources with no changelog |

**Platform parser plan**

| Platform | Unit | Main extractors | Category coverage |
|---|---|---|---|
| Microsoft Sentinel (**done**) | `Solutions/<name>` | Manifest, poller config, KQL transform, changelog, workflow/Swagger | SIEM (+ SOAR via playbooks) |
| Cortex XSOAR | `Packs/<name>` | Manifest, command list, Python AST, changelog | SOAR |
| Elastic | `packages/<name>` | Manifest, ingest pipeline, changelog, agent input config | SIEM + Observability |
| Datadog | `<integration>/` | Manifest, `metadata.csv` metrics, Python AST, changelog | Observability |
| Splunk SOAR (optional) | `<connector>/` | Connector JSON actions, Python AST | SOAR |
| Netskope CE (optional) | `<plugin>/` | Manifest, Python AST | SIEM / threat intel |

**Parser rules**

- Read only what the package manifest lists, so deprecated leftovers and duplicate copies (e.g. Sentinel "XDR Detections") aren't counted.
- Emit `(fact, file_path, line, quote)` for every fact.
- Anything uncertain becomes an `ExtractionGap` (e.g. a connector implemented in code). Parsers never guess.

### 5.5 Stage 5: LLM gap-fill

The LLM is called only for recorded gaps, and each call gets small, focused input.

| Gap kind | Input sent to the LLM | Output schema |
|---|---|---|
| `api_endpoints_from_code` | Only the functions that make HTTP calls, plus their client class | `[{method, path, auth_type, pagination, has_retry, retry_count, backoff, quote}]` |
| `use_cases_from_description` | Connector description + table names | `[{taxonomy_id (enum), native_name, quote}]` |
| `field_mappings_complex` | The transform snippet | `[{src_field, dst_field, target_schema (enum), quote}]` |
| `licence_from_docs` | README "Prerequisites" section or a vendor doc chunk | `[{requirement, tier (enum), use_case_hint, quote}]` |

Guardrails:

1. **Structured output only.** JSON schema with enums. The output is validated with Pydantic, and invalid output is retried once, then the gap is marked `rejected`.
2. **Quote verification.** Each fact's quote must be found in the cited file (whitespace-insensitive), or the fact is dropped.
3. Facts are stored with `method = 'llm'` and a confidence value, so the eval report measures them separately.
4. Every call is logged to `llm_calls` (prompt hash, tokens, latency, cost) and cached.
5. A per-run token budget is set in config. If it's reached, the remaining gaps stay `open` for the next run.

### 5.6 Stage 6: Normalisation

**Products** (R3):

1. Exact alias match (`config/products.yaml`).
2. Whole-word *contains* match, longest alias first.
3. Fuzzy match (similarity ≥ 0.9).
4. Otherwise `needs_review = 1`. Unknown names are never silently made canonical.

`match_method` is stored on every link, and `atlas review products` lists the contains, fuzzy and unresolved matches for a person to confirm.

**Use cases:**

- A fixed taxonomy in `config/use_cases.yaml`, e.g. `ingest_alerts`, `ingest_audit_logs`, `isolate_host`, `disable_user`, `enrich_user`, `collect_metrics`.
- Each taxonomy id carries its category (SIEM / SOAR / Observability). That's how category per use case (R2) is assigned.
- Ordered regex rules come first, then a fallback per content kind. The LLM classifies only leftovers, and only into the enum.

**Endpoints:**

- Strip the scheme, host, query and fragment. Resolve template expressions (ARM `concat`, `{{param}}`, Logic Apps `@{...}`). Replace IDs with `{id}`. Lowercase the result.
- For example, `https://{{domain}}/api/v1/logs?limit=1000` becomes `/api/v1/logs`.

**Field schemas:**

- Target schema is detected from context: ECS for Elastic pipelines, CIM for Splunk `FIELDALIAS` / data-model tags, ASIM for Sentinel `ASim*` / `_Im_*`, OCSF where declared.

### 5.7 Stage 7: Load

- **Atomic replace per integration:** delete the integration (cascades to all its facts and evidence) and re-insert, in one transaction.
- The run counters (seen / changed / skipped / failed / gaps / tokens / cost) are written to `runs`.

### 5.8 Onboarding a new source (R9)

```yaml
# config/sources.yaml
sources:
  - name: sentinel
    platform: Microsoft Sentinel
    platform_category: SIEM
    type: git                         # or: local
    repo: https://github.com/Azure/Azure-Sentinel.git
    branch: master
    units_root: Solutions             # one sub-folder = one integration
    parser: sentinel_solution         # parser strategy chosen by name
    include: ["Okta*", "CrowdStrike*", "SentinelOne"]
    exclude_globs: ["Package/**", "**/*.zip", "**/*.png"]
```

| Change | What you do | What the next run processes |
|---|---|---|
| More integrations on an existing platform | Add names or globs to `include` | Only the new units |
| A new repo for an existing parser strategy | Add a `sources` entry | Only that source |
| A new alias or taxonomy rule | Edit `products.yaml` / `use_cases.yaml` | Every unit (fingerprint changed); LLM results come from cache |
| A brand-new file format | New parser strategy (code) | Only that source |

---

## 6. Stage B: Knowledge store

### 6.1 Options considered

| Option | Strengths | Weaknesses | Verdict |
|---|---|---|---|
| Vector store only | Easy semantic search | Can't count, negate or do set difference; fails about half the question types | Rejected |
| Graph DB (Neo4j) | Natural fit for relationships | Extra infrastructure; LLM-written Cypher is less reliable than SQL; our queries are joins and aggregates | Rejected for now |
| Postgres | Same power as SQLite, concurrent writers | A server to run, with no benefit at our scale | Upgrade path |
| **SQLite + FTS5** | Exact queries; single file; LLMs write SQL well; built-in full-text search | Single writer (fine for batch) | **Chosen** |

### 6.2 Conceptual model

```mermaid
erDiagram
    PLATFORM ||--o{ INTEGRATION : hosts
    PRODUCT ||--o{ INTEGRATION_PRODUCT : "integrated by"
    INTEGRATION ||--o{ INTEGRATION_PRODUCT : covers
    INTEGRATION ||--o{ USE_CASE : implements
    USE_CASE }o--|| USE_CASE_TAXONOMY : "classified as"
    USE_CASE ||--o{ USE_CASE_API : calls
    API_ENDPOINT ||--o{ USE_CASE_API : "called by"
    INTEGRATION ||--o{ API_ENDPOINT : uses
    INTEGRATION ||--o{ FIELD_MAPPING : maps
    INTEGRATION ||--o{ LICENCE_REQUIREMENT : requires
    USE_CASE ||--o{ LICENCE_REQUIREMENT : requires
    PRODUCT ||--o{ PRODUCT_LICENCE_FEATURE : "offers per tier"
    INTEGRATION ||--o{ RELEASE : "released as"
    INTEGRATION ||--o{ EVIDENCE : "cited by"
    INTEGRATION ||--o{ DOC_CHUNK : documents
```

### 6.3 Tables

**Registry and incremental state**

| Table | Purpose | Key columns |
|---|---|---|
| `platforms` | Target platforms | `name`, `category_default` |
| `sources` | Configured data sources | `name`, `platform_id`, `repo_url`, `commit_sha`, `last_run_at` |
| `integration_units` | Incremental state | `source_id`, `path`, `content_hash`, `last_indexed_at` |

**Entities**

| Table | Purpose | Key columns |
|---|---|---|
| `products` | Canonical source products | `canonical_name`, `vendor`, `needs_review` |
| `product_aliases` | Alias to product | `alias`, `product_id` |
| `integrations` | One per unit | `name`, `platform_id`, `version`, `first_release_date`, `last_release_date`, `url` |
| `integration_products` | Integration to product | `raw_name`, `match_method` |

**Facts**

| Table | Purpose | Key columns |
|---|---|---|
| `use_case_taxonomy` | Canonical use cases | `id`, `label`, `category` |
| `use_cases` | One per content item | `taxonomy_id`, `native_name`, `content_kind`, `category`, `version_added`, `date_added`, `date_source` |
| `api_endpoints` | APIs called, including error handling | `method`, `path_normalized`, `auth_type`, `pagination`, `rate_limit_handling`, `has_retry`, `retry_count`, `backoff`, `logs_errors` |
| `use_case_api` | Use case to endpoint | — |
| `field_mappings` | Field transformations | `src_field`, `dst_field`, `target_schema`, `transform`, `context` |
| `licence_requirements` | Licence or permission needed by an integration or use case | `use_case_id`, `tier`, `requirement`, `note` |
| `product_licence_features` *(planned)* | What each tier of a source product includes, from vendor docs | `product_id`, `tier`, `feature`, `taxonomy_id` (nullable) |
| `releases` | Version history | `version`, `release_date`, `notes` |

**Provenance, search, observability**

| Table | Purpose |
|---|---|
| `evidence` | Citation for every fact: `fact_table`, `fact_id`, `url`, `file_path`, `line_start`, `line_end`, `quote`, `method`, `confidence` |
| `doc_chunks` + `doc_chunks_fts` | README and vendor doc text for keyword search |
| `runs`, `llm_calls` | Pipeline runs and LLM usage |
| `agent_runs`, `agent_steps` *(planned)* | One row per question, one per tool call or LLM call (section 12) |
| `extraction_gaps` | LLM work queue: `kind`, `detail`, `files`, `status` |

### 6.4 Storage rules

1. **Every fact has evidence.** A fact without evidence is a bug, and a test asserts this.
2. **Negatives are explicit.** `1` = yes, `0` = checked and absent, `NULL` = unknown.
3. **Normalise on write.** Queries compare canonical values only.
4. **Atomic replace per integration.** Delete and re-insert in one transaction.
5. **Citations are commit-pinned.** URLs stay valid as repos move on.

### 6.5 Views (the agent's main query surface)

| View | Answers |
|---|---|
| `v_integration_overview` | Integration, platform, product, version, URL |
| `v_use_case_endpoints` | Use case, taxonomy, category, endpoint, auth, paging, retry |
| `v_field_mappings` *(planned)* | Product, platform, source field, target field, schema |
| `v_coverage` *(planned)* | Per product: SIEM / SOAR / Observability use-case counts per platform |
| `v_use_case_timeline` *(planned)* | Platform, product, use case, version and date added, date source |
| `v_priority_scores` *(planned)* | Per product and use case: signal values, score, P1 / P2 / P3 (section 10) |
| `v_licence_matrix` *(planned)* | Per product and use case: required tier, with evidence |

---

## 7. Stage C: Q&A agent

### 7.1 Approach

A **tool-using LLM loop**. The model plans, calls tools against the store, and composes the answer **only from what the tools returned**, citing evidence IDs. A deterministic post-check then validates the citations.

```mermaid
sequenceDiagram
    participant U as User / POST /ask
    participant A as Agent loop
    participant T as Tools
    participant DB as SQLite (read-only)
    U->>A: question
    A->>T: resolve_entities("Falcon", "isolate host")
    T->>DB: aliases, taxonomy
    T-->>A: product=CrowdStrike Falcon, use_case=isolate_host
    A->>T: run_sql(SELECT ... FROM v_use_case_endpoints ...)
    T->>DB: query (row limit, timeout)
    T-->>A: rows + fact ids
    A->>T: get_evidence(fact ids)
    T-->>A: citations (url, quote) with ids [E1..En]
    A->>A: compose answer citing [E#]
    A->>A: citation check (every [E#] came from a tool call)
    A-->>U: answer + citations + trace_id
```

### 7.2 Tools

| Tool | Input | Output | Notes |
|---|---|---|---|
| `resolve_entities(text)` | Free-text names | Canonical products, taxonomy ids, platforms, with confidence | Uses aliases + fuzzy match, so "Falcon" maps to CrowdStrike Falcon before any SQL |
| `run_sql(query)` | SELECT statement | Rows (max 200) + the `fact_table` / `fact_id` columns for each row | Read-only connection, write statements blocked by an authoriser, 5 s timeout |
| `get_evidence(fact_table, fact_ids)` | Fact references | `[{evidence_id, url, file_path, line, quote}]` | The only source of citations |
| `search_docs(query, product?, platform?)` | Keywords | Top doc chunks with URLs | FTS5; fallback for unstructured questions |
| `explain_priority(product, use_case?)` | Names | Signal values, weights, score, band | Backed by `v_priority_scores` |

### 7.3 Prompt contents

- **Role and rules:**
  - Answer only from tool results.
  - Cite every claim as `[E#]`.
  - Say "not documented in the indexed sources" when the data is missing.
  - Never guess licences or dates.
- **Compact schema:** the views and their columns, plus enum values (taxonomy ids, categories, tiers).
- **One worked example per question type** (question, then the tool calls).
- **Current platforms and counts,** so the model knows the coverage.

### 7.4 Question types and query patterns

| Type | Example | Pattern |
|---|---|---|
| Count | How many integrations exist for Okta? | `COUNT(DISTINCT integration_id)` over `v_integration_overview` |
| Lookup | Which use cases does Splunk's Okta integration implement? | Filter by product + platform |
| Multi-hop join | Which platforms implement CrowdStrike alert ingestion, and with which APIs? | Product → use case (`ingest_alerts`) → endpoints |
| Category filter | Which SOAR platforms support "isolate host" for SentinelOne? | `taxonomy_id = 'isolate_host' AND category = 'SOAR'` |
| Comparison | How does Splunk map Okta's `actor.id` compared with Sentinel's? | `v_field_mappings WHERE src_field = 'actor.id'`, grouped by platform |
| Negation | Which integrations call `/api/v1/logs` but have no retry logic? | `has_retry = 0` (and `IS NULL` reported separately as unknown) |
| Set difference | Products with SIEM integrations but no SOAR actions? | `EXCEPT` over `v_coverage` |
| Chronology | In what order were CrowdStrike use cases added to Sentinel? | `v_use_case_timeline ORDER BY date_added` |
| Prioritisation | Which Okta use cases should we build first? | `v_priority_scores` + `explain_priority` |
| Licensing | Which CrowdStrike licence does "isolate host" need? | `v_licence_matrix` + vendor doc evidence |
| Open-ended | What does the Okta connector require for setup? | `search_docs` |

**Example (negation):**

```sql
SELECT DISTINCT integration, platform, use_case, has_retry
FROM v_use_case_endpoints
WHERE path_normalized = '/api/v1/logs' AND (has_retry = 0 OR has_retry IS NULL);
```

The answer separates "confirmed no retry" (`0`) from "retry behaviour unknown" (`NULL`).

### 7.5 Guardrails

- **Read-only database access:** the SQLite URI is opened with `mode=ro`, an authoriser denies any write, and a progress handler enforces the timeout.
- **Bounded loop:** at most 8 tool calls per question, plus a token budget per question.
- **Citation check:** every `[E#]` in the answer must map to an evidence row returned during this run. Unknown citations are removed, and a claim left with no citation is flagged in the trace.
- **Honest gaps:** an empty result produces a "not found in indexed data" answer that says which platforms and sources were searched.

### 7.6 Answer format

```json
{
  "answer": "Two platforms implement CrowdStrike alert ingestion ... [E1] [E2]",
  "citations": [
    {"id": "E1", "title": "CrowdStrikeAPI_PollingConfig.json (Sentinel)",
     "url": "https://github.com/Azure/Azure-Sentinel/blob/<sha>/Solutions/.../CrowdStrikeAPI_PollingConfig.json#L21",
     "quote": "\"apiEndpoint\": \"...'/alerts/queries/alerts/v2'...\""}
  ],
  "trace_id": "ar_000123",
  "usage": {"tokens_in": 4210, "tokens_out": 380, "cost_usd": 0.004, "latency_ms": 2900}
}
```

---

## 8. Stage D: API (`POST /ask`) and chat UI

### 8.1 Endpoints

| Method and path | Purpose |
|---|---|
| `POST /ask` | Ask a question; returns the answer, citations, trace id and usage (R10) |
| `GET /traces/{trace_id}` | Full trace of one answer: tool calls, SQL, rows, LLM calls, tokens, cost |
| `GET /runs` | Recent indexing and agent runs with counters and cost |
| `GET /health` | Liveness, plus DB stats (integrations, platforms, last indexed commit) |
| `GET /` | Chat UI |

### 8.2 `POST /ask` contract

**Request**

```json
{ "query": "Which SOAR platforms support isolate host for SentinelOne?",
  "include_trace": false }
```

**Response:** the format in section 7.6. Status codes:

| Code | When |
|---|---|
| 200 | Answer produced, including "not found in indexed data" answers |
| 422 | Empty or invalid query |
| 503 | LLM unavailable after retries. The body still includes any partial tool results. |

Graders will likely call this endpoint with the hidden questions, so the response shape is **stable and versioned** (`"schema_version": "1"`).

### 8.3 Chat UI

- A single page with a message thread and input box.
- Citation markers `[E1]` render as links. Hovering shows the quote; clicking opens the source file at the cited line.
- Each answer has a **"Why this answer?"** link that opens the trace view.
- A header shows coverage: platforms, integrations, products, and the last indexed commit per source.

---

## 9. Stage E: Chronology

**Sources of dates, by precedence:**

1. Release notes / changelog entry that mentions the use case: `date_source = release_notes`.
2. Item metadata date (e.g. playbook `lastUpdateTime`, rule version date): `date_source = item_metadata`.
3. Git pickaxe, i.e. the first commit containing the command or item (needs a deeper fetch for that source): `date_source = git_history`.
4. The integration's first publish date: `date_source = integration_first_publish`.

**Matching:** a use case gets the earliest release (oldest version first) whose notes mention one of its names (native name, connector title, playbook folder).

**Outputs:**

- `v_use_case_timeline`: platform, product, use case, version, date and date source.
- The agent answers "order in which use cases were added" by sorting this view, and states when dates come from weaker sources (3–4).

---

## 10. Stage F: Prioritisation (P1 / P2 / P3)

### 10.1 Unit of ranking

We rank **(source product, taxonomy use case)** pairs. This answers "for product X, which use case should we take to market first?", optionally for a target platform.

### 10.2 Signals (all computed from indexed data)

| Signal | Definition | Range | Rationale |
|---|---|---|---|
| `prevalence` | Platforms implementing the use case for this product ÷ platforms with any integration for the product | 0–1 | Widely implemented means proven demand |
| `momentum` | Share of those implementations added in the last 24 months | 0–1 | Recently added means rising demand |
| `licence_accessibility` | 1.0 = base / trial / no licence noted; 0.5 = unknown; 0.0 = premium add-on required | 0–1 | Customers deprioritise what they can't licence (R8) |
| `foundation` | 1.0 for ingestion; 0.7 detection / enrichment; 0.5 response actions (configurable per taxonomy id) | 0–1 | Ingestion is a prerequisite for everything else |
| `gap` | 1 if the target platform lacks the use case while others have it, else 0 (only when a target platform is given) | 0 / 1 | Market opportunity |

### 10.3 Score and bands

```
score = w_prev * prevalence + w_mom * momentum + w_lic * licence_accessibility
      + w_found * foundation + w_gap * gap

default weights (config/priority.yaml): prev 0.35, mom 0.15, lic 0.20, found 0.15, gap 0.15
P1: score >= 0.60    P2: 0.35 <= score < 0.60    P3: score < 0.35
```

- Weights and thresholds live in config, so the method is documented and tunable without code changes.
- `explain_priority` returns every signal value with its evidence, e.g. "prevalence 3/4 platforms [E…]; licence: requires Falcon Insight [E…]". The ranking is therefore explainable and cited.
- The eval report includes a sensitivity check: how many bands change if each weight moves by ±0.05.

---

## 11. Stage G: Licensing

### 11.1 Two inputs

| Input | Where from | Stored in |
|---|---|---|
| What an integration or use case requires | Connector permission blocks, playbook prerequisites, README prerequisites | `licence_requirements` (+ evidence) |
| What each product tier includes (Free Trial / NFR / Licensed) | Vendor public docs: pricing, feature-tier and API-permission pages | `product_licence_features` (+ evidence) |

### 11.2 Vendor-doc collector

```yaml
# config/vendor_docs.yaml
vendor_docs:
  - product: CrowdStrike Falcon
    urls:
      - https://www.crowdstrike.com/products/bundles/   # example; verify per product
  - product: Okta
    urls: [ ... ]
```

- It fetches pages, strips the HTML, chunks the text into `doc_chunks`, and fingerprints each page, so only changed pages are reprocessed.
- The LLM extracts `{tier, feature, taxonomy_hint, quote}` under the same **quote verification** as stage 5.
- Free Trial / NFR / Licensed mapping:
  - vendor tiers are mapped onto the three buckets in config (e.g. "Falcon Go" counts as Licensed);
  - NFR availability is recorded only when a source states it.

### 11.3 Rules

- **Every licensing claim cites a source.** There is no default tier.
- **No evidence means `tier = unknown`,** and the agent says "not documented".
- Licence accessibility feeds the prioritisation score (section 10).

---

## 12. Stage H: Traceability and observability

### 12.1 What we log

| Event | Table | Fields |
|---|---|---|
| Indexing run | `runs` | Sources, units seen / changed / skipped / failed, gaps, tokens, cost, status, duration |
| LLM call (indexing or agent) | `llm_calls` | Run id, purpose, model, prompt hash, prompt and response (truncated), tokens in / out, latency, cost |
| Question | `agent_runs` | Question, answer, citations, total tokens, cost, latency, status |
| Agent step | `agent_steps` | Step number, tool name, input (e.g. the SQL), row count, fact ids returned, latency |

Cost is computed as tokens × a per-model price table in config.

### 12.2 Trace view

- **Runs list:** time, kind (index / ask), status, tokens, cost, latency.
- **Answer trace:** question, then each step (resolved entities, the SQL with returned rows, evidence fetched, LLM calls), then the final answer and citation check.
- **Index run detail:** per-source counters, gaps opened and filled, and LLM tokens by gap kind.

This view is the demo's answer to "why did the agent say that, and what did it cost?".

---

## 13. Stage I: Evaluation

### 13.1 Extraction accuracy

- **Ground truth:**
  - 15–20 integrations hand-labelled across all platforms, including the products the sample questions mention (Okta, CrowdStrike, SentinelOne).
  - Stored as YAML in `eval/ground_truth/<platform>/<integration>.yaml`.
- **Per field group:** products, use cases (taxonomy id), endpoints (method + path), auth, pagination, retry, field mappings, dates, licences.
- **Metrics:**
  - precision, recall and F1 per field group;
  - product-count accuracy over the full dataset (distinct canonical products vs a hand-checked list);
  - deterministic and LLM facts reported separately.
- **Command:** `atlas eval extraction`, which writes `eval/reports/extraction.md`.

### 13.2 Answer accuracy

- **Question set:** 50+ questions covering every type in section 7.4. Each has:
  - the expected answer (a value or set), and
  - the expected supporting files.
- **Scoring:**
  - **counts and sets:** exact match / set F1;
  - **free text:** an LLM judge with a rubric (correct, partially correct, wrong, unsupported), plus manual spot-checks of 20% to calibrate the judge;
  - **citations:** precision (the cited file supports the claim) and recall (the expected files are cited).
- Latency and cost per answer come from `agent_runs`.
- **Command:** `atlas eval answers`, which writes `eval/reports/answers.md`.

### 13.3 Token and cost reporting

- **Indexing tokens:** total, per platform and per integration, from `llm_calls`.
- **Incremental re-run cost:** should be about 0 when nothing changed. We show it.
- **Savings estimate:** the characters handled by deterministic parsing ÷ 4 approximates the tokens an LLM-only pipeline would have spent.

### 13.4 Eval report outline

1. Dataset: platforms, integrations, products, use cases.
2. Method: ground truth, question set, judge prompt, calibration.
3. Results: extraction table, answer table, citation table.
4. Tokens and cost: indexing (full and incremental), cost per answer.
5. Known weaknesses and next steps.

---

## 14. Stage J: Demo and architecture note

### 14.1 Demo script (about 6 minutes)

1. **Coverage.** Header stats: platforms, integrations, products, SIEM / SOAR / Observability split.
2. **Hard questions in chat:** count, multi-hop, negation (`/api/v1/logs` with no retry), coverage gap, field-mapping comparison. Click a citation to open the exact source line.
3. **Chronology and prioritisation.** "Which Okta use cases first?", then open `explain_priority`.
4. **Licensing.** A cited licence answer, and an honest "not documented" answer.
5. **Onboarding.** Add a platform or solutions in `sources.yaml`, re-run, and show that only new units were processed and that the unchanged ones cost 0 tokens.
6. **Trace view.** Why the agent answered that way, and what it cost.

### 14.2 One-page architecture note outline

- The diagram from section 3.
- Storage choice and why (section 6.1).
- Extraction strategy: deterministic first, quote-verified LLM.
- Entity resolution and taxonomy.
- The prioritisation formula.
- Trade-offs and what we'd do next.

---

## 15. Repository layout

```
config/                sources.yaml, products.yaml, use_cases.yaml, priority.yaml*, vendor_docs.yaml*
docs/records/          design decision records
src/atlas/
  config.py            config models
  models.py            parser output: platform-neutral facts + evidence
  pipeline/            acquire, discover (fingerprint), runner
  parsers/             platform parsers + shared extractors (kql, release_notes, ...)
  normalize/           endpoints, products, use_cases
  llm/                 client*, gap_fill (interface done), prompts*
  store/               schema.sql, repository
  agent/*              tools, loop, citation check
  api/*                FastAPI app, static UI, trace view
  eval/*               extraction + answer evaluation
eval/*                 ground_truth/, questions.yaml, reports/
tests/                 unit + pipeline tests with offline fixtures
(* = planned)
```

---

## 16. Build plan and status

| # | Milestone | Deliverable | Status |
|---|---|---|---|
| 1 | Store + pipeline skeleton + Sentinel parser | Stages 1–4, 6, 7; schema; 39 tests | **Done** |
| 2 | Sentinel scaled to ~15–20 solutions; product review pass | 19 solutions, 18 products, 0 needing review; 54 tests | **Done** |
| 3 | XSOAR, Elastic and Datadog parsers | At least 4 platforms, at least 50 integrations, all 3 categories | Planned |
| 4 | LLM client + gap-fill with quote verification | Stage 5, `llm_calls` logging, cache | Planned |
| 5 | Agent tools + loop + citation check | `atlas ask` CLI | Planned |
| 6 | API + chat UI + trace view | `POST /ask`, `/`, `/traces/{id}` | Planned |
| 7 | Chronology views, prioritisation, licensing collector | `v_use_case_timeline`, `v_priority_scores`, `v_licence_matrix` | Planned |
| 8 | Ground truth + question set + eval harness | Eval report | Planned |
| 9 | Architecture note + demo rehearsal | One-page note, demo | Planned |

**Critical path:** 3 (qualification gate) → 5 → 6 (`POST /ask`) → 8 (eval). The other milestones can run in parallel across team members.

---

## 17. Risks and mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| Product over- or under-merging | Wrong counts (30% bucket) | `match_method` audit, review queue, alias tuning, product-count check in the eval |
| Taxonomy too coarse or too fine | Comparison questions fail | Fixed taxonomy with explicit rules; tuned on the ground truth |
| LLM hallucination in extraction | Wrong facts | Quote verification, enums, `method` + `confidence` on evidence |
| Agent writes wrong SQL | Wrong answers | Views simplify queries; worked examples per question type; entity resolution before SQL; eval per question type |
| Agent cites unsupported sources | Citation score loss | Citations only from `get_evidence`, plus a post-check |
| Inferred facts (e.g. platform-default retry) | Overstated claims | Lower confidence, documented; agent wording reflects it |
| Weak licensing data | Licensing questions unanswered | Vendor-doc collector, explicit `unknown`, "not documented" answers |
| Duplicate content in sources | Double counting | Parse only manifest-listed content; skip known duplicates |
| Shallow clone has no git history | No git-based dating | Changelogs first; deepen only the sources that need it |
| Hidden questions differ from the samples | Answer score loss | Generic tools + views rather than hard-coded queries; broad question set in the eval |

---

## 18. How the design maps to the evaluation criteria

| Criterion | Weight | Delivered by |
|---|---|---|
| Answer quality | 30% | Exact SQL over normalised facts (section 7), entity resolution before querying, commit-pinned citations with a post-check |
| Extraction and indexing | 30% | Deterministic-first parsing (5.4), quote-verified LLM gap-fill (5.5), product resolution with audit (5.6) |
| Coverage | 15% | Reusable parser strategies; plan spans SIEM, SOAR and Observability (5.4) |
| Architecture | 15% | Four layers with narrow interfaces (section 3); justified storage choice (6.1); one-page note (14.2) |
| Engineering and demo | 10% | Config-only onboarding (5.8), fingerprint-based incremental runs, LLM cache and token logging (12), eval harness (13), demo script (14.1) |

---

## 19. Glossary

| Term | Meaning |
|---|---|
| Unit | One folder in a source repo that holds one integration (Sentinel solution, XSOAR pack, Elastic package) |
| Fingerprint | Hash of parser version, normalisation config and a unit's files; decides whether to re-process it |
| Evidence | File, line, quote and method backing a stored fact; the source of every citation |
| Gap | A fact deterministic parsing couldn't extract; queued for the LLM stage |
| Taxonomy | The fixed list of canonical use cases used to compare integrations across platforms |
| Multi-hop question | A question that needs several linked lookups |
| CCP / CCF | Sentinel Codeless Connector Platform / Framework: declarative API pollers |
| DCR | Data Collection Rule: Sentinel's ingestion-time KQL transform |
| OCSF / ECS / CIM / ASIM | Normalisation schemas: Open Cybersecurity Schema Framework / Elastic Common Schema / Splunk Common Information Model / Sentinel Advanced Security Information Model |
| NFR | Not For Resale: a partner licence for development, testing and demos |
| GTM | Go-to-market: which use case to build or sell first |
