"""HTTP API and chat UI (design section 8). Run with `atlas serve`."""

from pathlib import Path
from typing import Protocol

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator

from atlas.agent.loop import Agent, AgentAnswer, AgentUnavailableError, load_trace
from atlas.agent.tools import connect_read_only
from atlas.config import AtlasConfig

STATIC_DIR = Path(__file__).with_name("static")


class AskRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    include_trace: bool = False

    @field_validator("query")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("query must not be blank")
        return value.strip()


class Asker(Protocol):
    def ask(self, question: str) -> AgentAnswer: ...


def create_app(config: AtlasConfig, db_path: Path, agent: Asker | None = None) -> FastAPI:
    app = FastAPI(title="IntegrationAtlas", version="0.1.0", description="Map every connector. Ask anything.")
    asker = agent or Agent(config, db_path)

    def reader():
        if not db_path.exists():
            raise HTTPException(status_code=503, detail="Knowledge store not built yet. Run `atlas ingest`.")
        return connect_read_only(db_path)

    @app.post("/ask")
    def ask(request: AskRequest) -> JSONResponse:
        try:
            answer = asker.ask(request.query)
        except AgentUnavailableError as error:
            return JSONResponse(
                status_code=503,
                content={
                    "detail": str(error),
                    "trace_id": error.trace_id,
                    "partial_tool_results": error.partial,
                },
            )
        body = answer.to_dict()
        if request.include_trace:
            connection = reader()
            try:
                body["trace"] = load_trace(connection, answer.trace_id)
            finally:
                connection.close()
        return JSONResponse(body)

    @app.get("/traces/{trace_id}")
    def trace(trace_id: str) -> dict:
        connection = reader()
        try:
            data = load_trace(connection, trace_id)
        finally:
            connection.close()
        if data is None:
            raise HTTPException(status_code=404, detail=f"Unknown trace {trace_id}")
        return data

    @app.get("/runs")
    def runs(limit: int = 30) -> list[dict]:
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
