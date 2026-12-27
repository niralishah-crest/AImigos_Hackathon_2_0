"""Questions asked at the same time must not disturb each other's view of the store."""

import sqlite3
import threading

from atlas.agent.loop import Agent
from atlas.agent.tools import connect_read_only
from atlas.store import repository


def test_asking_does_not_rebuild_the_schema(ingested, monkeypatch) -> None:
    config, db_path = ingested

    def fail(_connection) -> None:
        raise AssertionError("init_schema must not run per question")

    monkeypatch.setattr(repository, "init_schema", fail)
    monkeypatch.setattr(
        "atlas.agent.loop.build_system_prompt", lambda *_: (_ for _ in ()).throw(RuntimeError("reached"))
    )
    try:
        Agent(config, db_path).ask("How many integrations?")
    except RuntimeError as error:
        assert str(error) == "reached"


def test_views_stay_readable_while_the_schema_is_refreshed(ingested) -> None:
    _, db_path = ingested
    errors: list[str] = []

    def refresh() -> None:
        for _ in range(10):
            connection = repository.connect(db_path)
            try:
                repository.init_schema(connection)
            except sqlite3.Error as error:
                errors.append(f"refresh: {error}")
            finally:
                connection.close()

    def read() -> None:
        for _ in range(60):
            connection = connect_read_only(db_path)
            try:
                connection.execute("SELECT COUNT(*) FROM v_coverage").fetchone()
            except sqlite3.Error as error:
                errors.append(f"read: {error}")
            finally:
                connection.close()

    threads = [threading.Thread(target=target) for target in (refresh, refresh, refresh, read, read, read)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
