# IntegrationAtlas API: implementation notes

The backend on branch `all-stages-ui` implements the frontend contract, [Frontend/API_CONTRACT.md](../../Frontend/API_CONTRACT.md). That file stays the reference for request and response shapes. This page lists only where the implementation narrows or extends it, how to configure it, and the extra endpoints.

- Server: FastAPI, app version `0.2.0`. Start it with `uv run atlas serve`, or `python -m atlas serve` (default `http://127.0.0.1:8000`).
- Schema generated from the code: [openapi.json](openapi.json). It is also served live at `/openapi.json`, with interactive docs at `/docs`.
- Code: routes in `src/atlas/api/app.py`; contract shapes in `src/atlas/api/contract.py`.

## Endpoints

| Method | Path | Contract | Notes |
|---|---|---|---|
| POST | `/ask` | yes | See below |
| GET | `/api/sample-questions` | yes | Groups from `config/sample_questions.yaml` |
| GET | `/api/overview` | yes | |
| GET | `/api/sources` | yes | |
| POST | `/api/index-runs` | yes | Runs ingest in a background thread |
| GET | `/api/runs?kind=index\|agent` | yes | Also takes `limit` (default 50, 1–200) |
| GET | `/api/traces/{trace_id}` | yes | `ar_...` for questions, `ir_...` for index runs |
| GET | `/api/onboarding` | yes | Whether adding is enabled, formats, categories, products |
| POST | `/api/products/preview`, `/api/sources/preview` | yes | Save nothing |
| POST | `/api/products`, `/api/sources` | yes | Save to `config/onboarded.yaml` and index in the background |
| GET | `/health` | no | Store counts and sources; used by the built-in page |
| GET | `/traces/{trace_id}`, `/runs` | no | Earlier raw shapes, kept for the built-in page and scripts |
| GET | `/` | no | Built-in chat page (HTML) |

## Configuration

| Environment variable | Default | Effect |
|---|---|---|
| `ATLAS_CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Comma-separated origins allowed to call the API |
| `ATLAS_CORS_ORIGIN_REGEX` | none | Extra allowed origins as a regex, e.g. `https://atlas-ui-.*\.vercel\.app` for Vercel previews |
| `ATLAS_DISABLE_INDEXING` | off | `1` makes `POST /api/index-runs` and the four onboarding `POST` routes return 400 (for hosts that can't run ingest) |
| `ATLAS_LLM_PROVIDER` | from `config/llm.yaml` | `anthropic`, `claude_code` or `gateway` |

## Where the implementation differs from the contract

### `POST /ask`

| Contract | Implementation |
|---|---|
| Request field `question` | Accepted. `query` is also accepted, as an alias. Leading and trailing spaces are removed; 1–2000 characters. |
| `conversation_id` | Echoed back, or a new `conv_<12 hex>` id when missing. The last 3 answered questions with the same id are given to the agent, so a follow-up such as "which of those..." works. Facts and citations are still looked up again for every answer. |
| `scope.platforms` | Validated (unknown names return 400) and echoed back. **Not applied as a filter yet.** Only Microsoft Sentinel is indexed, so results are the same. |
| `blocks` | **Always `[]`.** All results are in the answer text. |
| `grounding` | Without citations: `computed` when a query returned the data and the answer doesn't open with "not documented", else `not_found`. With citations: `partial` when the citation check removed an id, or the answer says something is "not documented"; otherwise `grounded`. |
| `citations[].lines` | `[line, line]`: evidence is recorded per line, never as a range. `null` when unknown. |
| `citations[].kind` | Derived from the citation type and file name: vendor pages → `vendor_doc`; repository docs and `.md` → `readme`; `ReleaseNotes.md` / changelogs → `changelog`; `azuredeploy.json`, `mainTemplate.json`, `createUiDefinition.json`, `SolutionMetadata.json` → `manifest`; `.py`, `.ps1`, `.cs`, `.js`, `.ts`, `.go`, `.java`, `.sh`, `.kql` → `code`; other files (connector JSON, analytic rule YAML) → `config`. |
| `citations[].platform` | From the source whose repository the URL points at; `null` for vendor pages. |
| `usage.llm_calls` | With the `claude_code` provider, a whole question is one call. |
| `id` | `ans_` plus the trace digits, e.g. `ans_000013` for trace `ar_000013`. |

An LLM failure returns 429 `rate_limited` when the message mentions a rate limit or busy service, otherwise 500 `internal`. The body adds two keys next to `error`: `trace_id` (the failed run's trace) and `partial_tool_results` (the tool calls made before the failure).

### Errors

All routes return `{"error": {"code", "message"}}`:

| Status | `code` | When |
|---|---|---|
| 400 | `bad_request` | Invalid input (`question is required`, `question must not be empty`, unknown platform or source, invalid `kind`), indexing disabled, or an indexing run already in progress |
| 404 | `not_found` | Unknown trace id or path |
| 429 | `rate_limited` | The LLM provider is rate limited or busy |
| 500 | `internal` | The LLM is unavailable (e.g. no credentials), the knowledge store hasn't been built, or an unexpected error (logged on the server) |

Error responses, 500s included, carry CORS headers, so the UI can show `message`.

### `GET /api/sources`

- `type` is the configured source type: `git`, or `local` for a folder on disk (the contract lists `git` and `web`).
- `name` is `owner/repo` for GitHub sources.
- `last_run` is the latest ingest run that included the source. `new` counts units indexed for the first time; `changed` counts re-indexed units, without the new ones; `skipped` counts unchanged units. Runs recorded before this change have `new: 0` (the counter didn't exist).

### `GET /api/runs`

- `id`: questions use their trace id (`ar_000013`); other runs use `ir_<run id>`.
- `kind`: `agent` for questions. Index runs are ingest, gap fill (`atlas fill-gaps`) and licence collection (`atlas collect-licences`), so the Runs page also shows the LLM extraction runs.
- `status`: an ingest where some units failed (`partial` internally) is reported as `error`.

### `GET /api/traces/{id}`

- Agent traces:
  - **Step types:** `tool`, `llm` and `parse` (the citation check). There are no `plan` or `cache` steps.
  - **LLM step names:** with the `anthropic` provider, "Plan tool calls" or "Answer". With `claude_code`, one step, "Tool loop and answer (Claude Code)", spans the whole question, and the tool calls fall inside it.
  - **Tokens and cost:** given on LLM steps.
  - **Citations:** tool steps that returned cited evidence list the citation numbers.
- Index-run traces: one `llm` step (or `cache` for a cached response) per LLM call, then a `parse` step called "Run summary" with the unit counters. Ingest runs make no LLM calls, so they show only the summary. Offsets are derived from timestamps with one-second resolution.
- `offset_ms` is recorded per step from now on. For questions asked before this change it is estimated from the step durations.

### `POST /api/index-runs`

- Validates `source_ids` (unknown ids return 400) and returns 202 `{"run_id": "ir_<id>"}` right away. The run shows `running` in `/api/runs` until it finishes.
- One indexing run at a time per server. A second request while one is running returns 400.
- It indexes only; it does not run gap filling. Run `atlas fill-gaps` for that.

## Built-in page

`GET /` serves a small chat page that uses `/ask` (contract shape), `/health`, `/runs` and `/traces/{id}`. It is meant for quick checks without the React app.
