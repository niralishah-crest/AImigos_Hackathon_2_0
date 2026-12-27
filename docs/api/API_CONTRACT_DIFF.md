# API contract difference report

This report compares two documents:

- **Contract**: `API_CONTRACT.md`, the frontend's expected API (source of truth `src/types/api.ts` in the frontend).
- **Implemented**: [API_CONTRACT_IMPLEMENTED.md](API_CONTRACT_IMPLEMENTED.md), what the backend serves on branch `all-stages-sentinel` (commit `53091f7`).

Every "Implemented" statement was checked against responses captured from the running code on 2026-12-24.

## Status on `all-stages-ui`

The backend was changed to follow the contract (plan items B1–B16 in [UI_INTEGRATION_PLAN.md](../UI_INTEGRATION_PLAN.md), except B17, hosted mode). What's left:

| Contract feature | Status |
|---|---|
| `POST /ask` request and response shape, citations `[n]`, errors, CORS | Done |
| `/api/overview`, `/api/sample-questions`, `/api/sources`, `/api/runs`, `/api/traces/{id}`, `POST /api/index-runs` | Done |
| `blocks` | Always `[]` (B14 not done) |
| `conversation_id` follow-ups | Done (B15): the last 3 answered turns are given to the agent |
| `scope.platforms` | Validated and echoed; not applied as a filter yet (B16) |
| Hosting on Vercel (B17) | Not done |

[API_CONTRACT_IMPLEMENTED.md](API_CONTRACT_IMPLEMENTED.md) lists the remaining small differences. The rest of this report describes the API **before** these changes, for reference.

## Summary (before the changes)

The frontend cannot run against the backend as it is. The two sides agree on the overall idea (a cited answer, a trace id, a runs list), but not on paths, field names or shapes:

- **1 of 7** contract endpoints exists, `POST /ask`, and its request is incompatible: the contract sends `question`, the backend requires `query`. Every call from the frontend would get a 422.
- **2 more** exist at a different path and with a different shape: `/api/traces/{id}` is served as `/traces/{id}`, and `/api/runs` as `/runs`.
- **4** are missing: `/api/sample-questions`, `/api/overview`, `/api/sources`, `POST /api/index-runs`. `/health` covers part of `/api/overview`.
- **CORS** is not enabled. A frontend on `http://localhost:5173` is blocked by the browser even where paths match.
- **Errors** use FastAPI's `{"detail": ...}` and status 422/503, not `{"error": {"code", "message"}}` with 400/429/500.
- **Answer content**: the backend returns no `blocks`, no `grounding`, no `scope` and no `conversation_id`. Citations use string ids (`[E34741]`), while the contract uses 1-based numbers (`[3]`).

Most gaps can be closed in the backend with an adapter layer under `/api/...`, without changing the agent. Only scope filtering, conversations and structured blocks need new agent behaviour. See [Recommended changes](#recommended-changes).

## Endpoint coverage

| Contract endpoint | Implemented | Status |
|---|---|---|
| `POST /ask` | `POST /ask` | Path matches; request and response differ |
| `GET /api/sample-questions` | none | Missing (the built-in chat page has its own hard-coded examples) |
| `GET /api/overview` | `GET /health` (partial) | Different path and shape |
| `GET /api/sources` | none (`/health.sources` is partial) | Missing |
| `POST /api/index-runs` | none (CLI `atlas ingest` only) | Missing |
| `GET /api/runs?kind=index\|agent` | `GET /runs?limit=N` | Different path, filter and shape |
| `GET /api/traces/{trace_id}` | `GET /traces/{trace_id}` | Different path; agent runs only; different shape |

Implemented but not in the contract:

| Endpoint | Notes |
|---|---|
| `GET /health` | Counts and sources. Could back `/api/overview`. |
| `GET /` | Built-in chat page (HTML). |
| `GET /openapi.json`, `GET /docs` | FastAPI's schema and interactive docs. |

## Conventions

| Topic | Contract | Implemented | Impact |
|---|---|---|---|
| Path prefix | `/api/...` (except `/ask`) | No prefix | All read endpoints 404 for the frontend |
| CORS | Allow `http://localhost:5173` | No CORS middleware; preflight returns 405 | Browser blocks every cross-origin call |
| Error body | `{"error": {"code", "message"}}` | `{"detail": string}`, or `{"detail": [validation errors]}` for 422 | Frontend can't show error messages |
| Error statuses | 400, 404, 429, 500 | 404, 422, 503, 500 | 422 instead of 400 for bad input; 503 instead of 429 for LLM throttling (and for LLM unavailable generally) |
| Timestamp format | `2026-12-22T05:40:00Z` | `2026-12-22T10:50:53+00:00` | Same instant, both ISO 8601; most parsers accept both. Low impact |
| Unknown values | Always send the key with `null` | Some keys are left out (`Citation.file_path`, `Citation.line`, `Run.trace_id`) | Frontend checks for `null` may see `undefined` |
| Booleans | JSON `true`/`false` | `is_error` is `0`/`1` | Low impact; type mismatch in TypeScript |
| Token fields | `input_tokens`, `output_tokens`, `tokens` (sum) | `tokens_in`, `tokens_out` | Rename needed |
| Mock fallback | Frontend uses mocks when `VITE_API_BASE_URL` is unset | n/a | The frontend still works on mocks, so the mismatch is easy to miss |

## `POST /ask`

### Request

| Field | Contract | Implemented | Impact |
|---|---|---|---|
| Question text | `question` (string) | `query` (string, 1–2000 characters, required) | **Breaking.** The frontend's request returns 422 `Field required` |
| `conversation_id` | Optional; follow-ups reuse it | Not supported; ignored | Each question is answered on its own; follow-ups lose context |
| `scope.platforms` | Optional filter, 400 for unknown names | Not supported; ignored | No filtering. Only one platform (Microsoft Sentinel) is indexed today, so results are unaffected for now |
| `include_trace` | not in contract | Optional boolean; adds `trace` to the response | Extra; harmless |

### Response

| Field | Contract | Implemented | Impact |
|---|---|---|---|
| `id` | `ans_...` | missing | Use `trace_id` as the answer id |
| `conversation_id` | string | missing | See request |
| `question` | echo of the question | missing | Frontend must keep it locally |
| `scope` | applied scope or `null` | missing | |
| `answer` | Markdown subset, markers `[1]` | Markdown, markers `[E34741]` | **Breaking** for citation rendering: marker format differs |
| `citations[]` | see Citation below | different fields | **Breaking**, see below |
| `blocks[]` | `table`, `timeline`, `field_mapping`, `priority`, `licensing` | missing | No structured results; everything is in the answer text. Answers may contain Markdown the UI doesn't render (the agent isn't told the UI's subset) |
| `grounding` | `grounded` / `partial` / `not_found` | missing | Can be derived: no citations means `not_found` |
| `trace_id` | `tr_...` | `ar_000002` | Opaque string on both sides; prefix differs. Fine |
| `usage.llm_calls` | int | missing (`usage.tool_calls` instead) | Available in the trace (`llm_calls` list length) |
| `usage.input_tokens` / `output_tokens` | ints | `tokens_in` / `tokens_out` | Rename |
| `usage.cost_usd`, `usage.latency_ms` | float, int | same names | Match |
| `created_at` | timestamp | missing in `/ask` (present in the trace) | |
| `schema_version` | not in contract | `"1"` | Extra |
| `status` | not in contract | `"ok"` | Extra |

### Citation

| Field | Contract | Implemented | Impact |
|---|---|---|---|
| Identifier | `index`: int, 1-based | `id`: string such as `E34741`, `D12`, `V3`, `W8` | **Breaking.** Map ids to 1-based indexes in order of first use, and rewrite markers in `answer` |
| `title` | string | string | Match |
| `url` | string, exact file with `#L10-L20` | string or null, exact file at the commit with `#L5` | Close match; single line, not a range |
| `path` | string | `file_path`, left out when unknown | Rename; send `null` |
| `kind` | `code` / `manifest` / `config` / `readme` / `changelog` / `vendor_doc` | missing | Partly derivable: prefix `W`/`V` means `vendor_doc`, `D` means `readme`; for `E`, from the file extension |
| `platform` | string or null | missing | Always `Microsoft Sentinel` today; `null` for `V`/`W` |
| `lines` | `[start, end]` or null | `line` (single int), left out when unknown | Convert to `[line, line]` |
| `snippet` | string or null | `quote` (verbatim source text) | Rename |

### Errors from `/ask`

| Case | Contract | Implemented |
|---|---|---|
| Empty question | 400 `bad_request` | 422 with a validation list |
| LLM throttled | 429 `rate_limited` | 503 with `detail`, `trace_id`, `partial_tool_results` |
| LLM unavailable or unusable answer | 500 `internal` | 503 (same body as above) |
| Unknown scope platform | 400 `bad_request` | Ignored (scope not supported) |

## `GET /api/overview` versus `GET /health`

| Contract field | Implemented (`/health`) | Notes |
|---|---|---|
| `totals.platforms` | `counts.platforms` | Match after renaming |
| `totals.integrations` | `counts.integrations` | Match |
| `totals.products` | `counts.products` | Match; both count after entity resolution |
| `totals.use_cases` | `counts.use_cases` | Match |
| `totals.api_endpoints` | missing | Available in the store (`api_endpoints` table) |
| `totals.field_mappings` | missing | Available in the store (`field_mappings` table) |
| `platforms[].name` / `.integrations` | missing (only global counts) | Derivable per platform from the store |
| `platforms[].categories` (SIEM, SOAR, Observability; all keys required) | `use_cases_by_category`, global, only categories present | Needs per-platform grouping and zero-filling |
| `last_indexed_at` | `sources[].last_run_at` | Take the latest |
| not in contract | `status`, `sources[]` | Extra |

## `GET /api/sources`

Missing. `/health.sources` has `name`, `platform`, `commit_sha` and `last_run_at`. The contract also needs `id`, `category_default`, `type`, `location`, `parser`, `integrations` and `last_run` (with `new`, `changed`, `skipped`, `llm_calls`, `tokens`). All of these exist in `config/sources.yaml` and the `runs` table. The contract's source `type` is `git` or `web`; the backend's is `git` or `local`.

## `POST /api/index-runs`

Missing. Indexing runs only from the command line (`atlas ingest`), and it runs synchronously. The contract needs a 202 response with a run id, and the run to appear in `/api/runs` with `status: "running"`. The `runs` table already records `running`; what's missing is the endpoint and running the pipeline in the background.

## `GET /api/runs` versus `GET /runs`

| Topic | Contract | Implemented |
|---|---|---|
| Path | `/api/runs` | `/runs` |
| Body | `{"runs": [...]}` | Bare list `[...]` |
| Filter | `kind=index` or `kind=agent` | `limit` only (1–200, default 30) |
| `id` | string that works with the traces endpoint, e.g. `tr_...`, `ir_...` | int run id; `trace_id` (`ar_...`) only on `ask` runs |
| `kind` | `agent` or `index` | `ask`, `ingest`, `fill_gaps`, `collect_licences` |
| `label` | the question, or a description of the sources | `question` (ask runs) or `sources` (a JSON-encoded string, e.g. `"[\"sentinel\"]"`) |
| `started_at` | timestamp | match |
| `duration_ms` | int | missing; `latency_ms` on ask runs, otherwise compute from `finished_at - started_at` |
| `status` | `ok`, `error`, `running` | `ok`, `error`, `running`, `partial` |
| `llm_calls` | int | missing (in the `llm_calls` table) |
| `tokens` | input plus output | `tokens_in`, `tokens_out` |
| `cost_usd` | float | match |
| Extras | | `finished_at`, `units_*`, `gaps`, `agent_run_id` |

## `GET /api/traces/{id}` versus `GET /traces/{id}`

| Topic | Contract | Implemented |
|---|---|---|
| Path | `/api/traces/{id}` | `/traces/{id}` |
| Run kinds | agent and indexing runs, same shape | Agent runs only (`ar_...`); indexing runs have no trace (404) |
| `id` | string | `id` (int) plus `trace_id` (string) |
| `kind` | `agent` or `index` | missing |
| `label` | question | `question` |
| `started_at` | timestamp | `created_at` |
| `duration_ms` | int | `latency_ms` |
| `status` | string | match (`ok`, `error`) |
| `model` | main model or null | missing at the top level; in `llm_calls[].model` and on `llm` steps |
| `totals` | `{llm_calls, input_tokens, output_tokens, cost_usd, latency_ms}` | Flat top-level fields `tokens_in`, `tokens_out`, `cost_usd`, `latency_ms`, `tool_calls`; `llm_calls` is a list |
| `steps[].id` | `s1`, `s2`, ... | `step` (int) |
| `steps[].type` | `plan`, `tool`, `llm`, `parse`, `cache` | `kind`: `tool`, `llm`, `check` |
| `steps[].name` | readable label, e.g. "Plan tool calls" | tool name, model id or `citation_check` |
| `steps[].offset_ms` | real start offset, drives the waterfall | **missing**; only `latency_ms` per step. Offsets can be approximated by summing durations, but not exactly |
| `steps[].duration_ms` | int | `latency_ms` |
| `steps[].input` | text, under about 2 KB | JSON text, not truncated |
| `steps[].output` | one line summary, e.g. "7 rows" | full raw output, up to 8000 characters |
| `steps[].rows` | int or null | `row_count` |
| `steps[].tokens`, `steps[].cost_usd` | per LLM step | missing on steps; per call in `llm_calls[]` |
| `steps[].citations` | indexes | missing; citation ids are inside the `get_evidence` / `search_docs` output text |
| Extras | | `answer`, `citations`, `run_id`, `tool_calls`, `is_error` per step, `llm_calls[]` with `cache_read_tokens` |

A difference that depends on the provider: with the `claude_code` provider, the whole tool loop runs inside one CLI call, so a trace has a single `llm` step, recorded after the tool steps, with no per-turn token split. The contract's waterfall (a planning LLM step, then tools, then more LLM steps) can only be drawn exactly with the `anthropic` provider.

## `GET /api/sample-questions`

Missing. A source exists: `eval/questions.yaml` (66 questions in 14 categories), and the built-in chat page has a few hard-coded examples. Serving groups from the YAML `category` field would match the contract's `{groups: [{id, label, questions}]}` shape.

## Recommended changes

Ordered by what unblocks the frontend first. "Adapter" means a thin translation in `src/atlas/api/`, with no change to the agent or the store.

| # | Change | Side | Effort | Unblocks |
|---|---|---|---|---|
| 1 | Accept `question` in `/ask` (keep `query` as an alias for the CLI page and existing tests) | Backend adapter | Small | Every `/ask` call |
| 2 | Add CORS for `http://localhost:5173` (configurable) | Backend | Small | All cross-origin calls |
| 3 | Error handler that returns `{"error": {"code", "message"}}` with 400 / 404 / 429 / 500 | Backend adapter | Small | Readable errors in the UI |
| 4 | Map citations: 1-based `index`, rewrite `[E34741]` markers to `[n]`; rename `file_path` → `path`, `quote` → `snippet`, `line` → `lines`; add `kind` and `platform`; always send `null` | Backend adapter | Small–medium | Citation rendering |
| 5 | Add `id`, `question`, `created_at`, `grounding`, `blocks: []`, `scope: null`, `conversation_id`; rename usage fields | Backend adapter | Small | Full `/ask` shape |
| 6 | `/api/overview`, `/api/sources`, `/api/sample-questions` from the store, `sources.yaml` and `questions.yaml` | Backend | Medium | Sidebar, header, Sources page |
| 7 | `/api/runs` and `/api/traces/{id}` with the contract shapes (`{runs}`, `kind` filter, `label`, `duration_ms`, `totals`, step `offset_ms`) | Backend (record a step start time in `agent_steps`) | Medium | Runs page, trace waterfall |
| 8 | `POST /api/index-runs` running ingest in the background | Backend | Medium | Re-index buttons |
| 9 | Agent output for `blocks` (a `table` block from `run_sql` results is the cheapest start), and the Markdown subset in the system prompt | Backend agent | Medium–large | Structured results |
| 10 | `scope.platforms` filtering and `conversation_id` follow-ups | Backend agent | Large | Needed only once more platforms are indexed, or for follow-up questions |

Decisions for the team:

- **Which contract wins for `/ask`?** The contract says graders call `/ask` and that `answer` and `citations` must stay stable. If the graders were given the contract's shape, the backend must change (items 1, 4 and 5). If they were given `query`, keep accepting both.
- **Citation markers**: numeric `[n]` (contract) or source ids `[E34741]` (backend). Numeric is friendlier in the UI; ids make the source type visible and are what the citation check works on. The adapter in item 4 keeps ids internally and sends numbers to the frontend.
- **Trace waterfall with the `claude_code` provider**: accept a single LLM step, or require the `anthropic` provider for demos that show the trace.
