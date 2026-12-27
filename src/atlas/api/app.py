"""HTTP API (design section 8). Run with `atlas serve`.

The frontend contract (Frontend/API_CONTRACT.md) is served by `POST /ask` and the `/api/...` routes; the
shapes are built in atlas.api.contract. `/health`, `/traces/{id}` and `/runs` keep their earlier shapes for
the built-in page at `/` and for scripts.

Errors use the contract's body, `{"error": {"code", "message"}}`, on every route.
Environment:
- ATLAS_CORS_ORIGINS: comma-separated origins allowed to call the API (default: the Vite dev server).
- ATLAS_CORS_ORIGIN_REGEX: optional regex for more origins, e.g. Vercel preview URLs.
- ATLAS_DISABLE_INDEXING=1: refuse `POST /api/index-runs` and adding products or sources (for hosts that
  can't run ingest).
- ATLAS_ASK_PER_MINUTE: questions per client per minute; ATLAS_ASK_PER_DAY: questions per day in total
  (default: no limit).
"""

import logging
import os
import re
import threading
import uuid
from pathlib import Path
from typing import Literal, Protocol

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import AliasChoices, BaseModel, Field, field_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from atlas.agent.loop import Agent, AgentAnswer, AgentUnavailableError, load_trace
from atlas.agent.tools import connect_read_only
from atlas.api import contract, onboarding
from atlas.api.onboarding import Prepare, indexing_disabled
from atlas.api.rate_limit import AskRateLimiter
from atlas.config import AtlasConfig
from atlas.store import repository

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).with_name("static")
DEFAULT_CORS_ORIGINS = "http://localhost:5173,http://127.0.0.1:5173"
ERROR_CODES = {
    400: "bad_request",
    404: "not_found",
    405: "bad_request",
    422: "bad_request",
    429: "rate_limited",
}
_BUSY = re.compile(r"rate limit|busy|overloaded|usage limit|too many requests", re.IGNORECASE)


class AskScope(BaseModel):
    platforms: list[str] = Field(default_factory=list)


class AskRequest(BaseModel):
    # The contract sends `question`; `query` is kept for the built-in page and older clients.
    question: str = Field(min_length=1, max_length=2000, validation_alias=AliasChoices("question", "query"))
    conversation_id: str | None = Field(default=None, max_length=100)
    scope: AskScope | None = None
    include_trace: bool = False

    @field_validator("question")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("question must not be empty")
        return value.strip()


class IndexRunRequest(BaseModel):
    source_ids: list[str] | None = None


class Asker(Protocol):
    def ask(
        self, question: str, platforms: list[str] | None = None, conversation_id: str | None = None
    ) -> AgentAnswer: ...


def error_body(status: int, message: str, **extra: object) -> JSONResponse:
    code = ERROR_CODES.get(status, "internal")
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}, **extra})


def _validation_message(error: RequestValidationError) -> str:
    first = error.errors()[0] if error.errors() else {}
    field = ".".join(str(part) for part in first.get("loc", ()) if part not in ("body", "query"))
    if first.get("type") == "missing":
        return f"{field or 'question'} is required"
    message = str(first.get("msg", "invalid request")).removeprefix("Value error, ")
    return message if not field or field in message else f"{field}: {message}"


def create_app(config: AtlasConfig, db_path: Path, agent: Asker | None = None) -> FastAPI:
    app = FastAPI(title="IntegrationAtlas", version="0.2.0", description="Map every connector. Ask anything.")
    asker = agent or Agent(config, db_path)
    app.state.index_threads = []
    index_lock = threading.Lock()
    limiter = AskRateLimiter.from_env()

    if db_path.exists():  # bring an older store up to date (new columns) before serving
        connection = repository.connect(db_path)
        try:
            repository.init_schema(connection)
        finally:
            connection.close()

    # Errors ---------------------------------------------------------------------------

    @app.exception_handler(RequestValidationError)
    async def on_validation(_request: Request, error: RequestValidationError) -> JSONResponse:
        return error_body(400, _validation_message(error))

    @app.exception_handler(StarletteHTTPException)
    async def on_http(_request: Request, error: StarletteHTTPException) -> JSONResponse:
        message = error.detail if isinstance(error.detail, str) else "Request failed"
        return error_body(error.status_code, message)

    @app.middleware("http")
    async def on_crash(request: Request, call_next):  # inside CORS, so even 500s carry CORS headers
        try:
            return await call_next(request)
        except Exception:
            logger.exception("Unhandled error on %s %s", request.method, request.url.path)
            return error_body(500, "Something went wrong on the server. Check the backend logs.")

    origins = [
        o.strip() for o in os.environ.get("ATLAS_CORS_ORIGINS", DEFAULT_CORS_ORIGINS).split(",") if o.strip()
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_origin_regex=os.environ.get("ATLAS_CORS_ORIGIN_REGEX") or None,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type"],
    )

    def reader():
        if not db_path.exists():
            raise HTTPException(status_code=500, detail="Knowledge store not built yet. Run `atlas ingest`.")
        return connect_read_only(db_path)

    # Contract: ask ----------------------------------------------------------------------

    @app.post("/ask")
    def ask(request: AskRequest, http_request: Request) -> JSONResponse:
        scope = None
        if request.scope and request.scope.platforms:
            connection = reader()
            try:
                known = contract.indexed_platforms(connection)
            finally:
                connection.close()
            unknown = [name for name in request.scope.platforms if name not in known]
            if unknown:
                return error_body(
                    400, f"Unknown platform: {', '.join(unknown)}. Indexed platforms: {', '.join(known)}"
                )
            scope = {"platforms": request.scope.platforms}

        limited = limiter.check(_client_address(http_request))
        if limited:
            message, wait_seconds = limited
            reply = error_body(429, message)
            reply.headers["Retry-After"] = str(wait_seconds)
            return reply

        conversation_id = request.conversation_id or f"conv_{uuid.uuid4().hex[:12]}"
        try:
            answer = asker.ask(
                request.question,
                platforms=scope["platforms"] if scope else None,
                conversation_id=conversation_id,
            )
        except AgentUnavailableError as error:
            status = 429 if _BUSY.search(str(error)) else 500
            return error_body(status, str(error), trace_id=error.trace_id, partial_tool_results=error.partial)

        trace_data = None
        connection = reader()
        try:
            trace_data = load_trace(connection, answer.trace_id)
        finally:
            connection.close()
        body = contract.ask_response(
            config,
            answer,
            question=request.question,
            scope=scope,
            conversation_id=conversation_id,
            llm_calls=len(trace_data["llm_calls"]) if trace_data else 0,
            created_at=contract.iso_z(trace_data["created_at"]) if trace_data else contract.now_z(),
        )
        if request.include_trace and trace_data:
            body["trace"] = trace_data
        return JSONResponse(body)

    # Contract: read endpoints -------------------------------------------------------------

    @app.get("/api/overview")
    def api_overview() -> dict:
        connection = reader()
        try:
            return contract.overview(connection)
        finally:
            connection.close()

    @app.get("/api/sample-questions")
    def api_sample_questions() -> dict:
        return {"groups": contract.sample_questions(config)}

    @app.get("/api/sources")
    def api_sources() -> dict:
        connection = reader()
        try:
            return {"sources": contract.sources(connection, config)}
        finally:
            connection.close()

    @app.get("/api/runs")
    def api_runs(kind: Literal["index", "agent"] | None = None, limit: int = 50) -> dict:
        connection = reader()
        try:
            return {"runs": contract.runs(connection, kind, min(max(limit, 1), 200))}
        finally:
            connection.close()

    @app.get("/api/traces/{trace_id}")
    def api_trace(trace_id: str) -> dict:
        connection = reader()
        try:
            data = contract.trace(connection, config, trace_id)
        finally:
            connection.close()
        if data is None:
            raise HTTPException(status_code=404, detail=f"Unknown trace {trace_id}")
        return data

    # Contract: indexing --------------------------------------------------------------------

    @app.post("/api/index-runs", status_code=202)
    def api_index_runs(request: IndexRunRequest) -> JSONResponse:
        if indexing_disabled():
            return error_body(
                400, "Indexing is disabled on this deployment. Run `atlas ingest` and redeploy."
            )
        known = [source.name for source in config.sources]
        names = request.source_ids or known
        unknown = [name for name in names if name not in known]
        if unknown:
            return error_body(400, f"Unknown source: {', '.join(unknown)}. Sources: {', '.join(known)}")
        return start_run(lambda: (names, lambda: None))

    def start_run(prepare: Prepare) -> JSONResponse:
        """Take the index lock, prepare, and index in the background. A failure to start undoes `prepare`."""
        if not index_lock.acquire(blocking=False):
            return error_body(400, "An indexing run is already in progress. Wait for it to finish.")
        undo = None
        try:
            names, undo = prepare()
            connection = repository.connect(db_path)
            try:
                repository.init_schema(connection)
                run_id = repository.start_run(connection, "ingest", names)
            finally:
                connection.close()
            thread = threading.Thread(
                target=_index_in_background, args=(config, db_path, names, run_id, index_lock), daemon=True
            )
            thread.start()
        except Exception:
            try:
                if undo:
                    undo()
            finally:
                index_lock.release()
            raise
        app.state.index_threads.append(thread)
        return JSONResponse(status_code=202, content={"run_id": f"ir_{run_id}"})

    onboarding.register(app, config, db_path, start_run, error_body)

    # Earlier shapes, used by the built-in page ------------------------------------------------

    @app.get("/traces/{trace_id}")
    def legacy_trace(trace_id: str) -> dict:
        connection = reader()
        try:
            data = load_trace(connection, trace_id)
        finally:
            connection.close()
        if data is None:
            raise HTTPException(status_code=404, detail=f"Unknown trace {trace_id}")
        return data

    @app.get("/runs")
    def legacy_runs(limit: int = 30) -> list[dict]:
        connection = reader()
        try:
            rows = connection.execute(
                "SELECT r.id, r.kind, r.started_at, r.finished_at, r.status, r.sources, r.units_seen, r.units_changed, "
                "r.units_skipped, r.units_failed, r.gaps, r.tokens_in, r.tokens_out, r.cost_usd, "
                "a.id AS agent_run_id, a.question, a.latency_ms "
                "FROM runs r LEFT JOIN agent_runs a ON a.run_id = r.id ORDER BY r.id DESC LIMIT ?",
                (min(max(limit, 1), 200),),
            ).fetchall()
        finally:
            connection.close()
        result = []
        for row in rows:
            item = dict(row)
            if item["agent_run_id"]:
                item["trace_id"] = f"ar_{item['agent_run_id']:06d}"
            result.append(item)
        return result

    @app.get("/health")
    def health() -> dict:
        connection = reader()
        try:
            counts = {
                "platforms": connection.execute(
                    "SELECT COUNT(DISTINCT platform_id) FROM integrations"
                ).fetchone()[0],
                "integrations": connection.execute("SELECT COUNT(*) FROM integrations").fetchone()[0],
                "products": connection.execute(
                    "SELECT COUNT(DISTINCT product_id) FROM integration_products"
                ).fetchone()[0],
                "use_cases": connection.execute("SELECT COUNT(*) FROM use_cases").fetchone()[0],
            }
            categories = {
                row[0]: row[1]
                for row in connection.execute("SELECT category, COUNT(*) FROM use_cases GROUP BY category")
            }
            sources = [
                dict(row)
                for row in connection.execute(
                    "SELECT s.name, p.name AS platform, s.commit_sha, s.last_run_at FROM sources s "
                    "JOIN platforms p ON p.id = s.platform_id ORDER BY s.name"
                )
            ]
        finally:
            connection.close()
        return {"status": "ok", "counts": counts, "use_cases_by_category": categories, "sources": sources}

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    return app


def _client_address(request: Request) -> str:
    """The caller behind the host's proxy. The header can be forged, so the daily total is the real cap."""
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return forwarded or (request.client.host if request.client else "unknown")


def _index_in_background(
    config: AtlasConfig, db_path: Path, names: list[str], run_id: int, lock: threading.Lock
) -> None:
    from atlas.pipeline.runner import IngestPipeline

    connection = repository.connect(db_path)
    try:
        IngestPipeline(config, connection).run(names, run_id=run_id)
    except Exception:
        logger.exception("Background indexing run %s failed", run_id)
        row = connection.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row and row["status"] == "running":
            repository.finish_run(connection, run_id, "error", {})
    finally:
        connection.close()
        lock.release()
