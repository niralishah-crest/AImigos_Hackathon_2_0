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

Edit [config/sources.yaml](config/sources.yaml) and re-run `atlas ingest`. Only new or changed units are processed. To add more Sentinel solutions, add their folder names (globs are allowed) to `include`.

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
| Ingestion and extraction | Microsoft Sentinel parser done (deterministic), 19 solutions indexed. Other platforms not started. LLM gap-fill is an interface only. |
| Knowledge store | Schema, evidence, FTS and views done |
| Q&A agent, `POST /ask` | Not started |
| Chronology | Release-note dating done; prioritisation not started |
| Licensing | Connector and playbook prerequisites captured; vendor-doc collector not started |
