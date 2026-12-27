# IntegrationAtlas API contract

This is what the frontend expects from the backend. The TypeScript source of truth is `src/types/api.ts`. If you change a shape, update both.

## Conventions

- JSON in and out, `Content-Type: application/json`.
- Field names are `snake_case`.
- Timestamps are ISO 8601 in UTC, e.g. `2026-12-22T05:40:00Z`.
- Durations are in milliseconds (`*_ms`), money is in US dollars (`cost_usd`, a float).
- Send `null` when a value is unknown. Don't leave the key out. For booleans like `retry`, `false` means "we checked and it isn't there", and `null` means "not extracted".
- CORS: allow the frontend origin (`http://localhost:5173` in dev).
- The frontend reads the base URL from `VITE_API_BASE_URL`. If that isn't set, it uses mock data.

### Errors

Any non-2xx response should have this body:

```json
{ "error": { "code": "bad_request", "message": "question must not be empty" } }
```

| Status | `code` | When |
|---|---|---|
| 400 | `bad_request` | Missing or invalid input |
| 404 | `not_found` | Unknown trace or source id |
| 429 | `rate_limited` | LLM provider throttled us |
| 500 | `internal` | Anything else |

The UI shows `message` to the user as is, so keep it readable.

---

## Endpoints

| Method | Path | Used by |
|---|---|---|
| POST | `/ask` | Chat |
| GET | `/api/sample-questions` | Left sidebar |
| GET | `/api/overview` | Empty chat state, header counts |
| GET | `/api/sources` | Sources page |
| POST | `/api/index-runs` | "Re-index all" and per-source "Re-run" |
| GET | `/api/runs?kind=index\|agent` | Runs page |
| GET | `/api/traces/{trace_id}` | Trace panel (chat and Runs page) |

---

## POST `/ask`

The one endpoint the graders will call. Keep `answer` and `citations` stable. Everything else is extra for the UI.

### Request

```json
{
  "question": "Which integrations call /api/v1/logs but have no retry logic?",
  "conversation_id": "conv_8f2a91c0",
  "scope": { "platforms": ["Cortex XSOAR", "Splunk SOAR"] }
}
```

- `conversation_id` is optional. Send `null` (or leave it out) for the first question. The response returns one, and the UI sends it back on follow-ups.
- `scope` is optional. It comes from the "Indexed scope" list in the sidebar.
  - `null`, a missing key or an empty `platforms` list all mean "search the whole index".
  - When `platforms` is set, apply it as a filter in every query, so counts, tables, timelines and citations only cover those platforms. The answer text should say so, e.g. "On Cortex XSOAR and Splunk SOAR, there are 3 Okta integrations".
  - Platform names are exactly the `name` values from `GET /api/overview`. Return `400 bad_request` for unknown names.

### Response 200

```json
{
  "id": "ans_3k1x9q2m",
  "conversation_id": "conv_8f2a91c0",
  "question": "Which integrations call /api/v1/logs but have no retry logic?",
  "scope": { "platforms": ["Cortex XSOAR", "Splunk SOAR"] },
  "answer": "**3 of 7** integrations that call `/api/v1/logs` have no retry logic. Okta v2 on XSOAR logs the error and waits for the next poll [3].",
  "citations": [
    {
      "index": 3,
      "title": "Okta_v2.py http_request",
      "url": "https://github.com/demisto/content/blob/master/Packs/Okta/Integrations/Okta_v2/Okta_v2.py#L88-L121",
      "path": "Packs/Okta/Integrations/Okta_v2/Okta_v2.py",
      "kind": "code",
      "platform": "Cortex XSOAR",
      "lines": [88, 121],
      "snippet": null
    }
  ],
  "blocks": [
    {
      "type": "table",
      "title": "Callers of /api/v1/logs",
      "columns": [
        { "key": "integration", "label": "Integration" },
        { "key": "platform", "label": "Platform" },
        { "key": "retry", "label": "Retry", "format": "boolean" },
        { "key": "backoff", "label": "Backoff" }
      ],
      "rows": [
        { "cells": { "integration": "Okta v2", "platform": "Cortex XSOAR", "retry": false, "backoff": "none" }, "citations": [3] }
      ]
    }
  ],
  "grounding": "grounded",
  "trace_id": "tr_9d3f0a",
  "usage": {
    "llm_calls": 2,
    "input_tokens": 4410,
    "output_tokens": 352,
    "cost_usd": 0.0185,
    "latency_ms": 2470
  },
  "created_at": "2026-12-22T06:10:03Z"
}
```

### Fields

| Field | Type | Notes |
|---|---|---|
| `answer` | string | Markdown subset, see below. Required. |
| `scope` | object or null | The scope you actually applied. `null` when the whole index was searched. |
| `citations` | `Citation[]` | Every `[n]` in `answer` or in a block must have a matching `index` here. Can be empty when `grounding` is `computed` or `not_found`. |
| `blocks` | `AnswerBlock[]` | Structured results shown under the text. Send `[]` if there are none. |
| `grounding` | `"grounded" \| "partial" \| "computed" \| "not_found"` | `partial`: some claims have no evidence, for example licensing marked "not documented". `computed`: a count, total or score taken from the index, with no single source to cite. `not_found`: nothing in the index answers the question. |
| `trace_id` | string | Must resolve with `GET /api/traces/{trace_id}`. |
| `usage` | object | Totals for this question across all LLM calls. |

### Markdown subset in `answer`

The UI renders only these:

- Paragraphs, separated by a blank line
- Bullet lists: every line of the paragraph starts with `- `
- `**bold**`
- `` `code` `` for paths, endpoints, field names and commands
- Citation markers: `[1]`, or several together like `[1][2]`

Headings, links, tables and numbered lists are **not** rendered. Put tabular data in a `table` block instead.

### Citation

| Field | Type | Notes |
|---|---|---|
| `index` | int | 1-based, unique within the response |
| `title` | string | Short label, e.g. `"Okta v2 (Cortex XSOAR)"` |
| `url` | string | Link to the **exact file**, not the repo home page. Add `#L10-L20` when you know the lines. |
| `path` | string | Repo-relative path, shown in mono |
| `kind` | `"code" \| "manifest" \| "config" \| "readme" \| "changelog" \| "vendor_doc"` | |
| `platform` | string or null | Target platform the file belongs to. `null` for vendor docs. |
| `lines` | `[start, end]` or null | Inclusive |
| `snippet` | string or null | Optional short excerpt (a few lines at most) |

---

## Answer blocks

Every block has a `type` and an optional `title`. Any block item can carry `citations: number[]`, which point at `Citation.index`.

Pick the block that fits the question:

| Question shape | Block |
|---|---|
| Counts, lists, lookups, gaps, negations ("no retry") | `table` |
| "When did ...", "In what order ..." | `timeline` |
| "How does X map field Y compared with Z" | `field_mapping` |
| "What should we build first", P1/P2/P3 | `priority` |
| Free trial / NFR / licensed, required licence | `licensing` |

### `table`

```json
{
  "type": "table",
  "title": "Alert ingestion endpoints",
  "columns": [
    { "key": "platform", "label": "Platform" },
    { "key": "endpoint", "label": "Endpoint", "format": "code" },
    { "key": "use_cases", "label": "Use cases", "align": "right", "format": "number" }
  ],
  "rows": [
    { "cells": { "platform": "Splunk", "endpoint": "/sensors/entities/datafeed/v2", "use_cases": 4 }, "citations": [1] }
  ]
}
```

- `format`: `text` (default), `code` (mono), `boolean` (rendered Yes/No), `number`.
- Cell values: string, number, boolean or `null` (shown as a dash).
- A column with key `category` or `categories` gets SIEM/SOAR/Observability colour marks. For several, send a comma-separated string: `"SIEM, SOAR"`.

### `timeline`

```json
{
  "type": "timeline",
  "title": "Okta log ingestion, first supported",
  "events": [
    {
      "date": "2020-04-14",
      "version": "0.1.0",
      "platform": "Elastic",
      "label": "Okta system log data stream",
      "date_source": "changelog",
      "citations": [2]
    }
  ]
}
```

- `date`: `yyyy-mm-dd`, or `yyyy-mm` / `yyyy` if that's all you know. The UI sorts by it.
- `date_source`: `changelog`, `release_notes`, `git_history` or `metadata`. It's shown next to each event.

### `field_mapping`

```json
{
  "type": "field_mapping",
  "source_product": "Okta",
  "source_field": "actor.id",
  "mappings": [
    {
      "platform": "Splunk",
      "integration": "Add-on for Okta Identity Cloud",
      "schema": "CIM",
      "target_field": "user_id",
      "transform": "FIELDALIAS",
      "citations": [1]
    }
  ]
}
```

- `schema`: `ECS`, `CIM`, `ASIM`, `OCSF` or `none`.
- `target_field: null` means the integration doesn't map this field. Include those rows, the gap is useful.

### `priority`

```json
{
  "type": "priority",
  "formula": "0.4 × prevalence + 0.2 × momentum + 0.2 × licence access + 0.2 × gap",
  "items": [
    {
      "use_case": "Ingest system log",
      "category": "SIEM",
      "tier": "P1",
      "score": 0.86,
      "signals": [
        { "name": "Prevalence", "value": 1.0, "weight": 0.4 },
        { "name": "Momentum", "value": 0.6, "weight": 0.2 },
        { "name": "Licence", "value": 1.0, "weight": 0.2 },
        { "name": "Gap", "value": 0.7, "weight": 0.2 }
      ],
      "citations": [1, 3]
    }
  ]
}
```

- `score` and signal `value`s are normalised to 0–1.
- Send items already sorted, highest score first.
- The UI shows `formula` verbatim, so write it for people.
- Keep signal names short (under about 12 characters). They sit in a narrow column.

### `licensing`

```json
{
  "type": "licensing",
  "product": "CrowdStrike Falcon",
  "items": [
    {
      "use_case": "Contain host",
      "free_trial": "yes",
      "nfr": "yes",
      "licensed": "yes",
      "requirement": "Falcon Insight XDR",
      "citations": [1]
    }
  ]
}
```

- `free_trial`, `nfr`, `licensed`: `yes`, `no` or `not_documented`. Use `not_documented` when there's no evidence. Don't guess.

---

## GET `/api/sample-questions`

```json
{
  "groups": [
    {
      "id": "lookup",
      "label": "Lookups and counts",
      "questions": ["How many integrations exist for Okta?"]
    }
  ]
}
```

Groups render in the order given. Labels are sentence case.

## GET `/api/overview`

```json
{
  "totals": {
    "platforms": 7,
    "integrations": 214,
    "products": 63,
    "use_cases": 1182,
    "api_endpoints": 947,
    "field_mappings": 5306
  },
  "platforms": [
    {
      "name": "Cortex XSOAR",
      "integrations": 46,
      "categories": { "SIEM": 41, "SOAR": 388, "Observability": 0 }
    }
  ],
  "last_indexed_at": "2026-12-22T05:40:00Z"
}
```

`platforms` also drives the "Indexed scope" list in the sidebar, in the order you send it. `integrations` is the number shown next to each platform.

`products` is the count **after** entity resolution ("CrowdStrike", "Falcon" and "CrowdStrike Falcon" count once). `categories` are use-case counts per category on that platform. All three keys are required, send `0` when there are none.

## GET `/api/sources`

```json
{
  "sources": [
    {
      "id": "elastic",
      "name": "elastic/integrations",
      "platform": "Elastic",
      "category_default": "SIEM",
      "type": "git",
      "location": "https://github.com/elastic/integrations",
      "parser": "yaml_manifest",
      "integrations": 41,
      "commit_sha": "c08e5f1",
      "last_run": {
        "run_id": "ir_0412",
        "finished_at": "2026-12-22T05:36:00Z",
        "status": "ok",
        "new": 1,
        "changed": 3,
        "skipped": 37,
        "llm_calls": 9,
        "tokens": 26110
      }
    }
  ]
}
```

- `type`: `git` or `web`. `commit_sha` is `null` for `web`.
- `last_run` is `null` if the source has never been indexed.
- `new + changed + skipped` should equal the number of integrations found in that run. `skipped` means the hash didn't change, so no LLM calls were made.
- `status`: `ok`, `error` or `running`.

## POST `/api/index-runs`

Starts an indexing run. Return right away, don't wait for it to finish.

Request:

```json
{ "source_ids": ["elastic"] }
```

`source_ids: null` means all sources.

Response `202`:

```json
{ "run_id": "ir_0413" }
```

The run should then show up in `GET /api/runs` with `status: "running"`.

## Onboarding

Behind the **Add** forms on the Sources page. Types: `OnboardingInfo`, `ProductPreview`, `RepositoryPreview` and `SourceChoice` in `src/types/api.ts`.

| Method and path | Request | Response |
|---|---|---|
| GET `/api/onboarding` | | `enabled`, `formats`, `categories`, `products` |
| POST `/api/products/preview` | `{ "name", "vendor", "aliases" }` | `200` with matches per platform and name conflicts |
| POST `/api/products` | the same, plus `"selections": [{ "source", "name" }]` | `202 { "run_id" }` |
| POST `/api/sources/preview` | `{ "url" }` | `200` with the detected formats and integrations |
| POST `/api/sources` | `{ "url", "parser", "platform", "category", "units" }` | `202 { "run_id" }` |

- Previews save nothing.
- A platform's `error` means it could not be searched. Show it as "couldn't check", never as "no match".
- A selected integration is linked to the product. One listed but not selected keeps its current product.
- `units: null` means every integration.
- Errors are `400 bad_request`: a name that belongs to another product, an unsupported repository, adding turned off, or a run already in progress.

## GET `/api/runs`

Query: `kind=index` or `kind=agent`. Leave it out to get both. Newest first.

```json
{
  "runs": [
    {
      "id": "tr_okta_count",
      "kind": "agent",
      "label": "How many integrations exist for Okta?",
      "started_at": "2026-12-22T06:12:41Z",
      "duration_ms": 2310,
      "status": "ok",
      "llm_calls": 2,
      "tokens": 3552,
      "cost_usd": 0.0156
    },
    {
      "id": "ir_0412",
      "kind": "index",
      "label": "All 7 sources, incremental",
      "started_at": "2026-12-22T05:24:10Z",
      "duration_ms": 958000,
      "status": "ok",
      "llm_calls": 17,
      "tokens": 50330,
      "cost_usd": 0.2104
    }
  ]
}
```

- `label`: the question for `agent` runs, a short description of the sources for `index` runs.
- `id` must work with `GET /api/traces/{id}`. For agent runs, use the same id as `trace_id` in `/ask`.
- `tokens` is input plus output.
- `index` runs also have `counts` (`new`, `changed`, `skipped`, `failed`) and `failures`, a list of messages.

## GET `/api/traces/{trace_id}`

The same shape for agent runs and indexing runs.

```json
{
  "id": "tr_9d3f0a",
  "kind": "agent",
  "label": "Which integrations call /api/v1/logs but have no retry logic?",
  "started_at": "2026-12-22T06:10:03Z",
  "duration_ms": 2470,
  "status": "ok",
  "model": "claude-sonnet-5-5",
  "totals": {
    "llm_calls": 2,
    "input_tokens": 4410,
    "output_tokens": 352,
    "cost_usd": 0.0185,
    "latency_ms": 2470
  },
  "steps": [
    {
      "id": "s1",
      "type": "llm",
      "name": "Plan tool calls",
      "offset_ms": 0,
      "duration_ms": 690,
      "input": "Which integrations call /api/v1/logs but have no retry logic?",
      "output": "normalise_endpoint → query_structured",
      "rows": null,
      "tokens": { "input": 1540, "output": 96 },
      "cost_usd": 0.0061
    },
    {
      "id": "s2",
      "type": "tool",
      "name": "query_structured",
      "offset_ms": 720,
      "duration_ms": 41,
      "input": "SELECT i.name, p.name, e.retry ... WHERE ep.path = '/api/v1/logs'",
      "output": "7 rows",
      "rows": 7,
      "tokens": null,
      "cost_usd": null,
      "citations": [1, 2, 3, 4, 5, 6, 7]
    }
  ]
}
```

- `steps[].type`: `plan`, `tool`, `llm`, `parse` or `cache`. LLM steps are drawn in the accent colour.
- `offset_ms` is measured from the start of the run. The UI uses `offset_ms` and `duration_ms` to draw the waterfall, so they need to be real timings.
- `input` is shown in a mono block (SQL, tool args, a prompt excerpt). Keep it under about 2 KB, the full prompt isn't needed.
- `output` is one line saying what came back.
- `tokens` and `cost_usd` only apply to `llm` steps, send `null` otherwise.
- `model`: the main model used, or `null` if the run made no LLM calls.
