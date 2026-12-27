# UI integration and deployment plan

This plan covers merging the `ui` branch into the backend (branch `all-stages-ui`), what each side must change before the app works end to end, and how to deploy the whole app on Vercel.

## State after the merge

- The `ui` branch merged into `all-stages-ui` with no conflicts. It only adds files; the backend is unchanged.
- The UI exists twice, as `Frontend/` and `hackathone-2/`. The two folders are byte-for-byte identical.
- Each folder also contains a committed `dist/` (build output).
- The UI builds cleanly: `npm ci && npm run build` in `Frontend/` (Node 24, Vite 8, React 19).
- Without `VITE_API_BASE_URL` the UI runs on mock data. With it set to the backend URL, it calls the endpoints in `Frontend/API_CONTRACT.md`. That file is identical to the contract compared in [api/API_CONTRACT_DIFF.md](api/API_CONTRACT_DIFF.md).
- Pointed at today's backend, the UI fails:
  - `POST /ask` returns 422, because the UI sends `question` and the backend requires `query`.
  - Every `/api/...` call returns 404.
  - Every cross-origin call is blocked, because CORS is not enabled.
  - If `/ask` did succeed, the answer view would crash on the missing `blocks` field (`blocks.map`).
  - Citation markers like `[E34741]` would show as plain text: the UI only links `[1]`-style markers.

## Approach

Keep the UI's contract as the source of truth, and adapt the backend to it. The UI is already built against `API_CONTRACT.md` and deployed. The backend changes are mostly a translation layer in `src/atlas/api/` and leave the agent and the store as they are.

## Status

Implemented on `all-stages-ui`: B1–B13 and B15. B16 is partial: the scope is validated and echoed, but not applied as a filter. Not done: B14 (`table` blocks), B17 (hosted mode for Vercel), and the frontend items F1–F5. Details are in [api/API_CONTRACT_IMPLEMENTED.md](api/API_CONTRACT_IMPLEMENTED.md).

To run the full app locally:

```bash
uv run atlas serve                     # or: python -m atlas serve  (backend on http://127.0.0.1:8000)
cd Frontend
echo VITE_API_BASE_URL=http://127.0.0.1:8000 > .env.local
npm install && npm run dev             # UI on http://localhost:5173
```

## Required changes

Priority: **Must** means the UI doesn't work without it. **Should** means the UI works, but a feature is empty or degraded. **Nice** is an improvement.

### Backend

| # | Change | Priority | Notes |
|---|---|---|---|
| B1 | `POST /ask` accepts `question` (keep `query` as an alias for the built-in page and tests); accepts `conversation_id` and `scope` | Must | Unknown platform names in `scope` return 400 |
| B2 | `/ask` response in the contract shape: `id`, `conversation_id`, `question`, `scope`, `answer`, `citations`, `blocks`, `grounding`, `trace_id`, `usage`, `created_at` | Must | `blocks: []` until B12. `grounding`: `not_found` when no citations, otherwise `grounded`. Usage renamed to `llm_calls`, `input_tokens`, `output_tokens` |
| B3 | Citation mapping: number citations 1, 2, ... in order of first use and rewrite `[E34741]` to `[1]` in `answer`. Fields: `index`, `title`, `url`, `path`, `kind`, `platform`, `lines` (`[line, line]`), `snippet` (from `quote`), with `null` instead of missing keys | Must | The citation check keeps working on ids internally; numbering happens after it. `kind`: `W`/`V` give `vendor_doc`, `D` gives `readme`, `E` comes from the file type (`.py`/`.ps1`/`.cs` code, `azuredeploy.json`/`mainTemplate.json` manifest, `.json`/`.yaml` config, `.md` readme, `ReleaseNotes.md` changelog) |
| B4 | CORS middleware; allowed origins from an environment variable (`ATLAS_CORS_ORIGINS`, e.g. `http://localhost:5173,https://<frontend>.vercel.app`) | Must | |
| B5 | Error handler returning `{"error": {"code", "message"}}`: validation 400 `bad_request`, unknown trace 404 `not_found`, LLM rate limit 429 `rate_limited`, everything else (LLM unavailable included) 500 `internal` | Must | The UI shows `message` as is |
| B6 | `GET /api/overview`: totals including `api_endpoints` and `field_mappings`; per-platform `integrations` and `categories` with all three keys (zero-filled); `last_indexed_at` | Must | Drives the header and the scope list |
| B7 | `GET /api/sample-questions`: groups from `eval/questions.yaml` (by `category`, a few questions each) | Must | Left sidebar; it shows an error state without it |
| B8 | `GET /api/runs?kind=index\|agent` returning `{runs: [...]}`: string `id` (`ar_...` for questions, `ir_<run id>` for index runs), `kind` (`ask` → `agent`; `ingest`, `fill_gaps`, `collect_licences` → `index`), `label`, `duration_ms`, `llm_calls`, `tokens`, `status` | Must | Map `partial` to `error` (or add `partial` to the UI's `RunStatus`, see F5) |
| B9 | `GET /api/traces/{id}` in the contract shape: `kind`, `label`, `started_at`, `duration_ms`, `model`, `totals`, and steps with `id`, `type`, `offset_ms`, `duration_ms`, `input` (cut to about 2 KB), a one-line `output`, `rows`, `tokens`, `cost_usd` | Must | Needs a new `offset_ms` column in `agent_steps`, written by the trace logger. Step types: `tool` → `tool`, `llm` → `llm`, `check` → `parse` |
| B10 | Traces for index runs (`ir_...`): one step per LLM call and the run counters | Should | Until then, the Runs page shows an error when an index run's trace is opened |
| B11 | `GET /api/sources` from `config/sources.yaml` and the `runs` table, with `last_run` counters (`new`, `changed`, `skipped`, `llm_calls`, `tokens`) | Must | Sources page. Map source `type: local` to `git` or add `local` to the UI type |
| B12 | `POST /api/index-runs`: start ingest in a background thread and return 202 `{run_id}`; the run shows `running` in `/api/runs` | Must locally, disabled on Vercel | On Vercel, return 400 with "Indexing is disabled on this deployment" (setting `ATLAS_DISABLE_INDEXING=1`) |
| B13 | Tell the agent the UI's Markdown subset (paragraphs, `- ` lists, `**bold**`, `` `code` ``; no headings, tables, links or numbered lists) in the system prompt | Should | Otherwise some answers render with raw `#` or `|` characters |
| B14 | `table` blocks: build one from the agent's last successful `run_sql` result when the answer is list-shaped | Should | Other block types (timeline, priority, licensing, field mapping) need the agent to return structured output: Nice |
| B15 | `conversation_id` follow-ups: store the conversation on `agent_runs` and pass earlier questions and answers to the agent | Nice | Until then each question is answered on its own; the id is still returned so the UI works |
| B16 | `scope.platforms` filtering | Nice | Only Microsoft Sentinel is indexed, so it has no effect yet; echo the scope back |
| B17 | Hosted mode: an app entrypoint that builds the app from environment variables (`ATLAS_DB_PATH`, `ATLAS_CONFIG_DIR`), and copies a read-only database to `/tmp` at start-up so the agent can record runs | Must for Vercel | See [Deploying on Vercel](#deploying-on-vercel) |

### Frontend

| # | Change | Priority | Notes |
|---|---|---|---|
| F1 | Keep one copy of the UI: delete `hackathone-2/` (identical to `Frontend/`) | Should | **First check which folder the Vercel project's Root Directory points at**, and change it to `Frontend` if needed |
| F2 | Stop committing build output: delete `Frontend/dist/` from git; Vercel builds it | Should | Root `.gitignore` now ignores `node_modules/` and `.env.local` |
| F3 | Add `Frontend/.env.example` with `VITE_API_BASE_URL=` (the README refers to it, but it is missing) | Should | |
| F4 | Show progress for slow answers: a question takes 15–40 seconds | Nice | The pending state exists; a "this can take up to a minute" hint helps |
| F5 | If the backend reports `partial` run status or `local` source type (B8, B11), add them to `RunStatus` and `DataSource.type` | Nice | Not needed if the backend maps them |

No frontend change is required for the app to work once B1–B9, B11 and B17 are done.

## Deploying on Vercel

### What Vercel supports, and what that means here

From Vercel's documentation:
- FastAPI runs as a single Vercel Function on the Python runtime.
- The filesystem is read-only apart from `/tmp`, which is per instance and not kept.
- Function duration: Hobby 300 s, Pro up to 800 s.
- Python bundles: up to 500 MB.

| Backend feature | On Vercel |
|---|---|
| Answering questions (`/ask`) | Works. 15–40 s per question is within the 300 s limit |
| Database | Works read-only: ship a snapshot of `atlas.db` (6 MB) with the deployment and copy it to `/tmp` at start-up |
| Runs and traces written by questions | Kept only in that instance's `/tmp`. A trace can 404 if the next request reaches another instance, and history resets on cold starts |
| Indexing (`POST /api/index-runs`, git clone of Azure-Sentinel) | Not possible. Index locally and redeploy the new snapshot |
| `claude_code` provider (your Claude Code login) | Not possible: Vercel has no `claude` CLI or login. The hosted backend needs `ANTHROPIC_API_KEY` |

There are two ways to deploy. Pick **A** if the team has an Anthropic API key, **B** if not.

### Option A: frontend and backend both on Vercel

Two Vercel projects from the same repository: the frontend project that already exists, and a new backend project.

**1. Prepare the backend (one-time code changes, B17):**

1. Add `main.py` at the repository root so Vercel finds the app:
   ```python
   import sys
   from pathlib import Path

   sys.path.insert(0, str(Path(__file__).parent / "src"))
   from atlas.api.main import app  # noqa: E402,F401
   ```
2. Add `src/atlas/api/main.py`, which builds `app` from `ATLAS_CONFIG_DIR` (default `config`) and `ATLAS_DB_PATH`, copies the database to `/tmp/atlas.db` when its folder is read-only, and adds CORS (B4).
3. Add `requirements.txt` at the root with the runtime dependencies (`anthropic`, `fastapi`, `httpx`, `pydantic`, `pyyaml`), or rely on `pyproject.toml`. Vercel reads either.
4. Add `vercel.json` at the root:
   ```json
   {
     "functions": {
       "main.py": {
         "maxDuration": 300,
         "excludeFiles": "{Frontend,hackathone-2,tests,data/raw,docs,eval}/**"
       }
     }
   }
   ```
5. Ship the database. `data/` is gitignored, so commit a snapshot:
   ```bash
   uv run atlas ingest          # and optionally: uv run atlas fill-gaps
   mkdir -p deploy && cp data/atlas.db deploy/atlas.db
   git add deploy/atlas.db
   ```
   Repeat this after every re-index.

**2. Create the backend project:**

1. On vercel.com: **Add New → Project**, import `AImigos_Hackathon_2_0`, in the same team as the frontend project.
2. Framework Preset: **FastAPI** (or Other). Root Directory: the repository root. No build command.
3. Production branch: the branch you deploy (e.g. `all-stages-ui`, or `main` after merging).
4. Environment variables:

   | Name | Value |
   |---|---|
   | `ANTHROPIC_API_KEY` | the team's API key (mark it Sensitive) |
   | `ATLAS_LLM_PROVIDER` | `anthropic` |
   | `ATLAS_DB_PATH` | `deploy/atlas.db` |
   | `ATLAS_CORS_ORIGINS` | `https://<frontend-project>.vercel.app` (plus preview domains if needed) |
   | `ATLAS_DISABLE_INDEXING` | `1` |

5. Deploy. Check `https://<backend-project>.vercel.app/health` and `/api/overview`.

**3. Point the frontend at the backend** (the teammate who owns the frontend project):

1. Frontend project → **Settings → General**: Root Directory `Frontend` (see F1), Framework Preset Vite, build `npm run build`, output `dist`.
2. **Settings → Environment Variables**: `VITE_API_BASE_URL` = `https://<backend-project>.vercel.app` (no trailing slash).
3. **Redeploy**. Vite bakes `VITE_*` variables in at build time, so setting the variable alone changes nothing.
4. Open the site: the header should no longer show "Mock data". Ask a sample question, then open its trace.

### Option B: frontend on Vercel, backend on your machine

This option has no API key: the backend uses your Claude Code login.

1. Start the backend locally, with `ATLAS_LLM_PROVIDER=claude_code` in `.env`:
   ```bash
   uv run atlas serve --host 127.0.0.1 --port 8000
   ```
2. Expose it with a tunnel, for example Cloudflare's: `cloudflared tunnel --url http://localhost:8000`. It prints a public `https://....trycloudflare.com` URL.
3. Set `ATLAS_CORS_ORIGINS` to the frontend's Vercel URL and restart the backend.
4. In the frontend project, set `VITE_API_BASE_URL` to the tunnel URL and redeploy.

Limits:
- It works only while your computer, the backend and the tunnel are running.
- Anyone with the URL can ask questions, and every question uses your Claude Code plan. Share it only for a demo.
- A quick tunnel's URL changes on each start, so every restart needs a frontend redeploy. A named Cloudflare tunnel keeps the URL.

### If runs and traces need to persist

Vercel's `/tmp` can't keep data between requests. If the Runs page must show full history in production, host the backend somewhere with a persistent disk, such as Render, Railway or Fly.io. The FastAPI app runs unchanged there with `uvicorn`, and the frontend stays on Vercel. The other option is moving the store to a hosted database, which is a larger change.

## Order of work

1. Backend B1–B5 (`/ask`, citations, CORS, errors). After this, chat works against a local backend.
2. B6, B7, B8, B9, B11 (overview, sample questions, runs, traces, sources). After this, every page works.
3. B17 and Option A steps 1–2 (backend on Vercel), then step 3 (frontend pointed at it).
4. F1–F3 cleanup, coordinated with the frontend owner.
5. Should and Nice items as time allows: B13, B14, B10, B12 locally, then B15 and B16.

Sources for the Vercel limits:
- [Deploy a FastAPI App on Vercel](https://vercel.com/docs/frameworks/backend/fastapi)
- [Fluid compute](https://vercel.com/docs/fluid-compute)
- [Vercel Functions Limits](https://vercel.com/docs/functions/limitations)
- [Using the Python Runtime with Vercel Functions](https://vercel.com/docs/functions/runtimes/python)
