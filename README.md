# IntegrationAtlas

*Map every connector. Ask anything.* Hackathon 2.0, Problem Statement 1.

The design is in [docs/records/001-storage-and-extraction.md](docs/records/001-storage-and-extraction.md). The problem statement is explained in [IntegrationAtlas_Explained.md](IntegrationAtlas_Explained.md).

## Quick start

```bash
uv sync                 # install dependencies (Python 3.12+)
uv run atlas ingest     # fetch configured sources, extract facts, load data/atlas.db (incremental)
uv run atlas stats      # counts of indexed facts
uv run pytest           # tests (offline; they use tests/fixtures)
```

`atlas ingest --source sentinel` limits the run to one source. `--force` re-processes units even if they're unchanged.

## Adding data

Edit [config/sources.yaml](config/sources.yaml) and re-run `atlas ingest`. Only new or changed units are processed.

| Platform | Source | Parser | Indexed |
|---|---|---|---|
| Microsoft Sentinel | `Azure/Azure-Sentinel` `Solutions/` (all) | `sentinel_solution` | 601 solutions (12 folders have no manifest) |
| Cortex XSOAR | `demisto/content` `Packs/` | `xsoar_pack` | 23 packs |
| Splunk SOAR | one repo per app in `splunk-soar-connectors` | `splunk_soar_app` | 18 apps |
| Elastic Security | `elastic/integrations` `packages/` | `elastic_package` | 18 packages |
| Netskope Cloud Exchange | `netskopeoss/ta_cloud_exchange_plugins` | `netskope_ce_plugin` | 18 plugins |
| Datadog | `DataDog/integrations-core` | `datadog_integration` | 2 (the others for these products have no public source) |
| Splunk (Splunkbase add-ons) | public Splunkbase API | `splunkbase_app` | 39 add-ons, catalogue data only (packages need a Splunk login) |

Outside Sentinel, only the products in the original Sentinel list are indexed; add folder or repo names to `include` / `repos` / `queries` to widen that.

| File | Purpose |
|---|---|
| `config/sources.yaml` | Which repos and folders to read, and which parser to use |
| `config/products.yaml` | Canonical products and their aliases (entity resolution) |
| `config/use_cases.yaml` | Use-case taxonomy and keyword classification rules |

Changing the parser version, `products.yaml` or `use_cases.yaml` changes every unit's fingerprint, so the next run re-processes everything. The fingerprint does not cover parser code, so bump the parser's `version` whenever you change it or a shared extractor (`kql.py`, `release_notes.py`).

When you add a solution, run `atlas stats`. If `products needing review` is above 0, add the product or an alias to `products.yaml`.

## Layout

```
src/atlas/
  config.py            config models (pydantic)
  models.py            parser output: platform-neutral facts + evidence
  pipeline/            acquire (sparse git) -> discover + hash -> runner
  parsers/             per-platform parsers + shared KQL / release-note extractors
  normalize/           endpoints, product resolution, use-case taxonomy
  llm/gap_fill.py      LLM stage interface (not implemented yet; gaps are queued)
  store/               schema.sql + repository (atomic per-integration replace)
```

## Status

| Pillar | State |
|---|---|
| Ingestion and extraction | Seven platforms indexed with deterministic parsers (see Adding data). LLM gap-fill handles `api_endpoints_from_code` gaps. |
| Knowledge store | Schema, evidence, FTS and views done |
| Q&A agent, `POST /ask` | Not started |
| Chronology | Release-note dating done; prioritisation not started |
| Licensing | Connector and playbook prerequisites captured; vendor-doc collector not started |
