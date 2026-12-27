"""Deployment pieces: the public database export, its download step and the /ask limits."""

import gzip
import importlib.util
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from atlas.api.rate_limit import AskRateLimiter
from atlas.store import repository
from atlas.store.export import export_public_db
from tests.test_api import StubAgent, client_for, error_of

SECRET = "zebra-private-question"
FETCH_DB = Path(__file__).parents[1] / "deploy" / "fetch_db.py"


@pytest.fixture
def store_with_question(ingested) -> Path:
    _, db_path = ingested
    with closing(repository.connect(db_path)) as connection:
        run_id = repository.start_run(connection, "ask", [])
        connection.execute(
            "INSERT INTO agent_runs (run_id, question, answer, status, created_at) VALUES (?, ?, ?, 'ok', 'now')",
            (run_id, SECRET, SECRET),
        )
        connection.execute(
            "INSERT INTO llm_cache (prompt_hash, model, response, created_at) VALUES ('h', 'm', ?, 'now')",
            (SECRET,),
        )
        connection.commit()
    return db_path


def _count(db_path: Path, table: str) -> int:
    with closing(sqlite3.connect(db_path)) as connection:
        return connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_export_keeps_facts_and_drops_questions(store_with_question: Path, tmp_path: Path) -> None:
    packed = tmp_path / "out" / "atlas.db.gz"
    export_public_db(store_with_question, packed)
    content = gzip.decompress(packed.read_bytes())
    exported = tmp_path / "exported.db"
    exported.write_bytes(content)

    assert SECRET.encode() not in content
    assert _count(exported, "agent_runs") == 0
    assert _count(exported, "evidence") == _count(store_with_question, "evidence") > 0
    assert _count(store_with_question, "agent_runs") == 1


def test_fetch_db_verifies_checksum(store_with_question: Path, tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("fetch_db", FETCH_DB)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    packed = tmp_path / "atlas.db.gz"
    checksum = export_public_db(store_with_question, packed)

    module.fetch(packed.as_uri(), checksum, tmp_path / "data" / "atlas.db")
    assert _count(tmp_path / "data" / "atlas.db", "integrations") > 0

    with pytest.raises(SystemExit, match="Checksum mismatch"):
        module.fetch(packed.as_uri(), "0" * 64, tmp_path / "bad.db")
    assert not (tmp_path / "bad.db").exists()


def test_limiter_windows() -> None:
    now = [0.0]
    limiter = AskRateLimiter(per_minute=2, per_day=3, clock=lambda: now[0])
    assert limiter.check("a") is None
    assert limiter.check("a") is None
    assert limiter.check("a")[1] == 60
    assert limiter.check("b") is None
    now[0] = 61
    assert "daily" in limiter.check("a")[0]
    now[0] = 86401
    assert limiter.check("a") is None


def test_ask_returns_429_with_cors(ingested, monkeypatch) -> None:
    monkeypatch.setenv("ATLAS_ASK_PER_MINUTE", "1")
    agent = StubAgent()
    client = client_for(ingested, agent)
    origin = {"Origin": "http://localhost:5173"}

    def ask(address: str):
        headers = {**origin, "X-Forwarded-For": f"{address}, 10.0.0.1"}
        return client.post("/ask", json={"question": "x"}, headers=headers)

    assert ask("1.1.1.1").status_code == 200
    blocked = ask("1.1.1.1")
    assert blocked.status_code == 429
    assert error_of(blocked)["code"] == "rate_limited"
    assert int(blocked.headers["retry-after"]) > 0
    assert blocked.headers["access-control-allow-origin"] == origin["Origin"]
    assert ask("2.2.2.2").status_code == 200
    assert len(agent.questions) == 2


def test_no_limit_by_default(ingested) -> None:
    client = client_for(ingested)
    assert all(client.post("/ask", json={"question": "x"}).status_code == 200 for _ in range(15))


def test_bad_limit_is_rejected(monkeypatch) -> None:
    monkeypatch.setenv("ATLAS_ASK_PER_DAY", "lots")
    with pytest.raises(ValueError, match="ATLAS_ASK_PER_DAY"):
        AskRateLimiter.from_env()
