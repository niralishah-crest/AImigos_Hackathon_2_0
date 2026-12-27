# Source Onboarding UI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add target products and GitHub sources from the Sources page, without editing YAML.

**Architecture:** A new `atlas.onboarding` package finds matches, recognises repositories and writes `config/onboarded.yaml`, which `load_config` merges over the hand-written files. Product links are recomputed by a cheap relink pass instead of re-parsing. Five API routes serve two React forms.

**Tech Stack:** Python 3.12, FastAPI, Pydantic, SQLite, git CLI; React 19, TypeScript, Vite. No new dependencies.

**Spec:** [2026-12-27-source-onboarding-ui-design.md](../specs/2026-12-27-source-onboarding-ui-design.md)

## Global Constraints

- The UI writes only `config/onboarded.yaml`. Hand-written YAML files are never modified.
- Only `https://github.com/<owner>/<repo>` URLs. No value reaching `git` may start with `-` or contain `..`.
- Disabled when `ATLAS_DISABLE_INDEXING` is set.
- A failed lookup is reported as "couldn't check", never as "no match".
- No LLM calls. Fetched content is parsed, never executed.
- Frontend changes go in `Frontend/` only; rebuild `Frontend/dist`.
- **No commits.** The owner verifies first, so each task ends with a passing test run instead.

## Review Focus

1. A generic alias (such as `cloud`) would pull in unrelated integrations: every integration that would move is listed in the preview, and none moves without a tick (Task 4).
2. A product deleted or renamed by hand in `products.yaml` while `onboarded.yaml` refers to it: the API still starts (Task 1).
3. A private or misspelt repository: a clear error, no credential prompt and no hang (Task 5).
4. A double click on "Add and index", or an add during a run: refused, nothing written (Task 6).
5. An app repository that fails to clone during indexing: listed as a failure, not a silent success (Task 2).

## Files

| File | Responsibility |
|---|---|
| `src/atlas/config.py` | `OnboardedConfig`, merge, `links` |
| `src/atlas/pipeline/relink.py` (new) | Plan and apply product-link changes |
| `src/atlas/pipeline/runner.py`, `store/` | Fingerprint, stored names, failure messages |
| `src/atlas/onboarding/matching.py` (new) | Name matching for search |
| `src/atlas/onboarding/catalog.py` (new) | What each source offers |
| `src/atlas/onboarding/products.py` (new) | Product preview and additions |
| `src/atlas/onboarding/repositories.py` (new) | URL check, format detection, sample |
| `src/atlas/onboarding/writer.py` (new) | Validated atomic save |
| `src/atlas/api/onboarding.py` (new) | Routes |
| `Frontend/src/components/onboarding/` (new) | Forms and run progress |

---

### Task 0: Clean baseline

- [x] `.gitignore`: anchor `data/` to `/data/`. It also ignored `tests/fixtures/.../Acme Falcon/Data/` on Windows, so fresh checkouts failed.
- [x] Restore `Data/Solution_Acme.json`; the full suite passes.

### Task 1: Merged configuration

**Files:** `src/atlas/config.py`; test `tests/test_onboarded_config.py`

**Produces:** `OnboardedConfig(products, extend_sources: dict[str, list[str]], links: dict[str, dict[str, str]], sources)`; `apply_onboarded(sources, products, onboarded) -> tuple[list[SourceConfig], list[ProductConfig]]`; `AtlasConfig.links`, `AtlasConfig.config_dir`; `load_onboarded(config_dir) -> OnboardedConfig`; `SourceConfig.selection_field -> "include" | "repos" | "queries"`.

- [ ] Failing tests: a missing file changes nothing; an existing product gains aliases and keeps its vendor; `xsoar` gains an include; a source with an empty `include` stays empty; an unknown source in `extend_sources` is skipped with a warning; a duplicate source name raises `ValueError`.
- [ ] Implement, then run the tests.

### Task 2: Relink instead of re-parse

**Files:** `pipeline/relink.py`, `pipeline/runner.py`, `pipeline/acquire.py`, `store/schema.sql`, `store/repository.py`, `api/contract.py`; tests `tests/test_relink.py`

**Produces:** `plan_relinks(connection, config) -> list[Relink]` with `Relink(integration_id, source, unit, integration, platform, current, current_needs_review, target: ProductMatch)`; `apply_relinks(connection, relinks) -> int`; `IngestPipeline.run(source_names=[])` relinks and indexes nothing; new columns `integration_units.raw_names`, `integration_units.vendor_hint`, `runs.failures`; index runs in `/api/runs` gain `counts: {new, changed, skipped, failed}` and `failures: list[str]`.

- [ ] Failing tests: a product change relinks with `units_changed == 0`; the same with `raw_names` set to NULL; a link beats name matching (`ZscalerZPA` case); a unit with no stored names whose raw name no longer resolves is left alone; a failed app clone appears in `failures`.
- [ ] Remove products from the fingerprint. Run the relink pass in every run, so hand edits to `products.yaml` still take effect.
- [ ] A linked unit is stored with `match_method = 'exact'`, because the existing table constraint allows no new value.
- [ ] Run the new tests with `test_pipeline`, `test_api` and `test_concurrency`.

### Task 3: Matching and catalogue

**Files:** `onboarding/matching.py`, `onboarding/catalog.py`, `pipeline/acquire.py` (extract `splunkbase_search`); test `tests/test_onboarding_catalog.py`

**Produces:** `match_strength(candidate, names, vendor) -> "strong" | "weak" | None`; `Catalog(config).units(source) -> list[str]`; `Catalog.apps(source, term) -> list[dict]`; `LookupFailed(Exception)`.

- [ ] Failing tests: `ZscalerZPA` is strong for `zpa`; `Zscaler` is weak by vendor; `FalconFriday` does not match `con`; a git repository with 1,100 folders lists all of them; organisation repositories are paged and cached; HTTP 403 raises `LookupFailed`.
- [ ] Use the clone in `data/raw/<source>`, else a bare blobless clone in `data/onboarding/`. All git calls have a timeout and prompts disabled.

### Task 4: Add a product

**Files:** `onboarding/products.py`, `onboarding/writer.py`; test `tests/test_onboarding_products.py`

**Produces:** `preview_product(config, connection, catalog, draft) -> dict`; `product_addition(config, connection, catalog, draft, selections) -> tuple[OnboardedConfig, list[str]]` returning the new file content and the sources to index; `save_onboarded(config, onboarded)`; `OnboardingError(Exception)`.

Each preview row has `source, platform, name, title, status, current_product, reason, selected`. Status is `new`, `indexed`, `other_product` or `unassigned`.

- [ ] Failing tests: statuses and default ticks as in the spec; a lookup failure gives that platform an `error`; an alias owned by another product is refused by name; an existing product name is extended; integrations the new names would move are listed, and unticked ones are pinned to their current product; Splunkbase ticks are per term with links per add-on; an unknown selection is refused; a failed save leaves the file unchanged.
- [ ] Implement, then run the tests.

### Task 5: Recognise a repository

**Files:** `onboarding/repositories.py`; test `tests/test_onboarding_repositories.py`

**Produces:** `parse_github_url(url) -> tuple[str, str]`; `preview_repository(config, catalog, url) -> dict`; `source_addition(config, preview, choice) -> tuple[OnboardedConfig, list[str]]`.

- [ ] Failing tests: each git format is detected from the test fixtures; Datadog and Netskope are told apart; an unknown layout is unsupported; hostile URLs are refused; a configured repository is extended; a Splunk SOAR app goes to `repos` or a new `git_multi` source; temporary clones are removed.
- [ ] Defaults for excluded files come from the configured source that uses the same parser.

### Task 6: API

**Files:** `api/onboarding.py`, `api/app.py`; test `tests/test_onboarding_api.py`

- [ ] Failing tests: the five routes work end to end; disabled mode refuses all but `GET /api/onboarding`; a save during a run is refused and writes nothing; after a save, `/api/sources` and the agent's configuration show it without a restart.
- [ ] Take the index lock before writing. Restore the previous file if the run cannot start.

### Task 7: Frontend

**Files:** `Frontend/src/components/onboarding/{ProductForm,SourceForm,RunProgress,OnboardingPanel}.tsx`, `SourcesPage.tsx`, `api/client.ts`, `api/mock/`, `types/api.ts`, `styles/app.css`, `Frontend/dist`

- [ ] Build both forms, disabled state, conflict action and run progress to the spec, with mock data.
- [ ] `npx tsc -b`, `npm run lint` and `npm run build` pass.
- [ ] Check both forms in a browser at desktop and phone widths.

### Task 8: Real run and documentation

- [ ] On a copy of the database: add Zscaler Private Access and `DataDog/integrations-extras`, check links and counts, and time the relink pass. Splunkbase search is tested here through the app.
- [ ] Update `README.md`, `Frontend/API_CONTRACT.md`, `docs/api/API_CONTRACT_IMPLEMENTED.md`, `docs/api/openapi.json`, and the design where the build differed.
- [ ] Full test suite and `ruff check`. Fresh review of the whole branch.
