# 001: Knowledge store and extraction pipeline

- **Status:** Accepted, scaffolding in progress (first platform: Microsoft Sentinel)
- **Date:** 2026-12-18
- **Context:** IntegrationAtlas, Hackathon 2.0 (see `IntegrationAtlas_Explained.md`)

## Decision

We use **one SQLite database, shaped like a graph (entity tables plus link tables), plus FTS5** as the single source of truth. It is filled by a **staged, incremental, config-driven pipeline**. Deterministic parsing runs first. An LLM fills only the remaining gaps, and every fact it returns must include a quote we can verify in the source.

## Why

| Option | Verdict |
|---|---|
| Vector store only | Rejected. It can't do counts, negation ("no retry") or set difference (coverage gaps), and about half the required questions need them. |
| Graph DB (Neo4j) | Good fit for the data, but adds infrastructure. LLM-written Cypher is less reliable than SQL, and our queries are mostly joins and aggregates. |
| **SQLite + FTS5** | **Chosen.** Exact counts, joins, `NOT EXISTS` and `EXCEPT`; single file with no infrastructure; LLMs write SQL well; FTS5 gives keyword search over docs. Postgres is the upgrade path. |

Multi-hop questions become joins. A recursive CTE handles anything deeper.

## Storage rules

1. **Every fact has evidence.** The `evidence` table holds the file path, line range, quote, extraction method and confidence. Citations come from the DB and are never generated.
2. **Negatives are explicit.** `has_retry = 0` means we checked and found none. `NULL` means unknown.
3. **Normalise on write.** Product aliases, the use-case taxonomy and endpoint paths are cleaned before insert.
4. **Integrations are replaced atomically.** A changed integration is deleted (the cascade removes all its facts and evidence) and re-inserted in one transaction.

## Schema (summary)

The authoritative version is in `src/atlas/store/schema.sql`.

- Registry and incremental state: `sources`, `platforms`, `integration_units(content_hash)`
- Entities: `products`, `product_aliases`, `integrations`, `integration_products(match_method)`
- Facts:
  - `use_case_taxonomy`, `use_cases(category, version_added, date_added)`
  - `api_endpoints(method, path_normalized, auth, pagination, rate_limit, has_retry, retry_count, backoff)`, `use_case_api`
  - `field_mappings(src_field, dst_field, target_schema)`
  - `licence_requirements(tier)`
  - `releases`
- Provenance: `evidence`
- Search: `doc_chunks` + `doc_chunks_fts`
- Observability: `runs`, `llm_calls`, `extraction_gaps`

## Pipeline

```
sources.yaml -> 1 Acquire -> 2 Discover + hash -> 3 Diff -> 4 Deterministic parse
                 7 Load + evidence <- 6 Normalise <- 5 LLM gap-fill (targeted)
```

1. **Acquire:** shallow, blobless, sparse git checkout driven by config. Record the commit SHA.
2. **Discover + hash:** one folder is one integration unit. The hash covers the parser name and version plus the file contents.
3. **Diff:** skip a unit if its hash is unchanged. Only new or changed units are processed.
4. **Deterministic parse:** parser profiles are selected by config.
5. **LLM gap-fill:** only for gaps recorded in `extraction_gaps`. Small inputs, strict schema, verbatim quote required. A fact is rejected if its quote isn't found in the source file.
6. **Normalise:** product entity resolution (alias dictionary, then contains-match, then fuzzy match, otherwise `needs_review`); use-case taxonomy by keyword rules; endpoint path normalisation.
7. **Load:** atomic replace per integration, plus run logging.

## Licensing

A separate, config-driven vendor-doc collector feeds `doc_chunks` and `licence_requirements`. If no evidence is found, the tier is `unknown`, and the agent answers "not documented".

## Build order

1. Schema, config, incremental loop, one platform (**Microsoft Sentinel**).
2. Deterministic parsers for 4 platforms spanning SIEM, SOAR and Observability (e.g. Sentinel, XSOAR, Elastic, Datadog).
3. Product resolution and use-case taxonomy.
4. LLM gap-fill with quote verification.
5. Chronology, then the licensing side pipeline.
6. Ground-truth set (10–20 integrations) for the eval report.

## Implementation notes (Sentinel scaffold)

- **Integration unit = one Sentinel solution folder** (`Solutions/<name>`), matching how Content Hub ships solutions. Use cases are taken from the items the solution manifest (`Data/Solution_*.json`) lists, so deprecated code left in the folder is ignored.
- **Use case granularity:** one use case per content item. That is one per data-connector stream (each `RestApiPoller` entry), analytic rule, hunting query, playbook, workbook and parser.
- **Error handling merged into `api_endpoints`.** Considered: a separate `error_handling` table. Chose: columns on the endpoint, because retry and rate-limit behaviour is configured per endpoint in CCP/CCF pollers, and "endpoint X with no retry" becomes a single-table filter.
- **Field mappings** come from DCR `transformKql` (`project`/`extend` assignments). Only simple column-to-column assignments (optionally wrapped in a `to*()` cast) are extracted. Complex expressions are left for LLM gap-fill.
- **Chronology:** `ReleaseNotes.md` (version, DD-MM-YYYY date, change text). A use case gets the earliest release row that mentions its name. Otherwise it falls back to the solution `firstPublishDate`, recorded in `date_source`.
- **Acquisition uses `--depth 1`.** Git history isn't available, so a git-pickaxe chronology fallback would need a deeper fetch later.
- **Connectors implemented in code** (Azure Functions) have no declarative API config. They're recorded as `extraction_gaps` for the LLM stage.
- **The unit fingerprint includes the normalisation config.** The hash covers the parser name and version plus a digest of `use_cases.yaml`. Otherwise a taxonomy change would be skipped by the incremental run and leave stale classifications. Products are left out since 2026-12-27: each run re-resolves product links from the names stored per unit (`pipeline/relink.py`).
- **Playbook custom connectors** (`Microsoft.Web/customApis` with a Swagger spec) yield one `connector_action` use case per operation. For example, Okta "Suspend User" maps to `disable_user`. These are the integration's real SOAR capabilities.
- **Logic Apps actions without an explicit `retryPolicy`** are recorded as `has_retry = 1` with the platform default (exponential, 4 retries) at confidence 0.7, because the platform applies retries implicitly. `retryPolicy: none` is recorded as `has_retry = 0`.
- **Product name matching does not split camelCase**, so "CrowdStrike" stays one token and matches the alias "crowdstrike". Folder names such as `CofenseTriage` therefore need their own alias (`cofensetriage`).

### Milestone 2 (19 Sentinel solutions)

- **Product granularity is the vendor product, not the solution.** `NetskopeWebTx` and `Netskopev2` both resolve to Netskope. `Tenable App` resolves to Tenable Vulnerability Management; Tenable Identity Exposure is a separate product for when its content is split out. VirusTotal and Google Threat Intelligence stay separate products under vendor Google.
- **Manifest fields can be a string where a list is expected** (Infoblox playbook `prerequisites`). The parser wraps them with `_as_list`; before that, it stored one licence row per character.
- **"Azure subscription" is not a vendor licence.** It is removed before tier matching, so only vendor subscriptions and licences give `licensed`.
- **Unlinked needs-review placeholders are pruned at the end of each run.** Otherwise adding an alias leaves the old unresolved product behind and inflates the review count.
- **KQL bracket-quoted root columns** (`['cs-bytes']`, used for names with hyphens) are extracted as simple mappings.
- **Not every connector calls an API.** Blob-storage CCF connectors (NetskopeWebTx) and agent-based ones (Corelight) correctly have no `api_endpoints` and no gap.
- **Known noise:** playbook `prerequisites` include setup steps (for example, "create a Teams channel"), and they are stored as `unknown`-tier licence requirements. The licensing collector (milestone 7) should filter or reclassify them.
