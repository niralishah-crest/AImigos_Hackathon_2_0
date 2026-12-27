import json
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from atlas.api import onboarding
from atlas.api.app import create_app
from atlas.config import AtlasConfig
from atlas.store import repository
from tests.onboarding_helpers import FakeCatalog, make_repo

ZPA = {"name": "Zscaler Private Access", "vendor": "Zscaler", "aliases": ["zpa"]}
URL = "https://github.com/acme/integrations"


class StubAgent:
    def ask(self, *_args: object, **_kwargs: object) -> None:
        raise AssertionError("not used")


@pytest.fixture
def client(onboarding_config: AtlasConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.delenv("ATLAS_DISABLE_INDEXING", raising=False)
    monkeypatch.setattr(onboarding, "Catalog", FakeCatalog)
    return TestClient(create_app(onboarding_config, tmp_path / "atlas.db", StubAgent()))


def _finished_run(client: TestClient, run_id: str) -> dict:
    for thread in client.app.state.index_threads:
        thread.join(timeout=60)
    return next(run for run in client.get("/api/runs?kind=index").json()["runs"] if run["id"] == run_id)


def _message(reply) -> str:
    assert reply.status_code == 400, reply.text
    return reply.json()["error"]["message"]


def test_add_a_product(client: TestClient, onboarding_config: AtlasConfig) -> None:
    preview = client.post("/api/products/preview", json=ZPA)
    assert preview.status_code == 200 and len(preview.json()["platforms"]) == 4
    assert not (onboarding_config.config_dir / "onboarded.yaml").exists()

    selections = [{"source": "xsoar", "name": "ZscalerZPA"}]
    reply = client.post("/api/products", json={**ZPA, "selections": selections})
    assert reply.status_code == 202
    run = _finished_run(client, reply.json()["run_id"])
    assert run["status"] == "ok" and run["failures"] == []
    assert run["counts"] == {"new": 1, "changed": 0, "skipped": 1, "failed": 0}
    # Visible to the API and to the agent's configuration without a restart.
    names = [product["name"] for product in client.get("/api/onboarding").json()["products"]]
    assert ZPA["name"] in names and ZPA["name"] in [p.name for p in onboarding_config.products]
    xsoar = next(s for s in client.get("/api/sources").json()["sources"] if s["id"] == "xsoar")
    assert xsoar["integrations"] == 2


def test_add_a_source(
    client: TestClient, onboarding_config: AtlasConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = json.dumps({"app_id": "acme", "tile": {"title": "Acme Cloud"}})
    clone_url = make_repo(
        tmp_path / "repo", {"acme_cloud/manifest.json": manifest, "bad/manifest.json": "[]"}
    )
    real = onboarding.preview_repository
    calls = []

    def local(config: AtlasConfig, catalog: object, url: str) -> dict:
        calls.append(url)
        return real(config, catalog, url, clone_url)

    monkeypatch.setattr(onboarding, "preview_repository", local)
    saved = onboarding.save_onboarded

    def save_with_local_clone(config: AtlasConfig, onboarded: object):
        undo = saved(config, onboarded)
        config.source("acme_integrations").repo = clone_url
        return undo

    monkeypatch.setattr(onboarding, "save_onboarded", save_with_local_clone)
    preview = client.post("/api/sources/preview", json={"url": URL}).json()
    assert preview["formats"][0]["sample"]["name"] == "Acme Cloud"
    reply = client.post("/api/sources", json={"url": URL})
    run = _finished_run(client, reply.json()["run_id"])
    assert calls == [URL]  # saving reused the preview
    assert run["counts"]["new"] == 1 and run["counts"]["failed"] == 1 and "bad" in run["failures"][0]
    source = next(s for s in client.get("/api/sources").json()["sources"] if s["id"] == "acme_integrations")
    assert source["platform"] == "Datadog" and source["integrations"] == 1


def test_disabled_deployment(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ATLAS_DISABLE_INDEXING", "1")
    assert client.get("/api/onboarding").json()["enabled"] is False
    for path, body in [
        ("/api/products/preview", ZPA),
        ("/api/products", ZPA),
        ("/api/sources/preview", {"url": URL}),
        ("/api/sources", {"url": URL}),
    ]:
        assert "turned off" in _message(client.post(path, json=body))


def test_nothing_is_written_while_a_run_is_active(
    client: TestClient, onboarding_config: AtlasConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()

    def slow_run(_config: object, _db: object, _names: object, _run: object, lock: threading.Lock) -> None:
        release.wait(30)
        lock.release()

    monkeypatch.setattr("atlas.api.app._index_in_background", slow_run)
    first = client.post("/api/products", json={"name": "First Product"})
    second = client.post("/api/products", json={"name": "Second Product"})
    release.set()
    assert first.status_code == 202 and "already in progress" in _message(second)
    text = (onboarding_config.config_dir / "onboarded.yaml").read_text(encoding="utf-8")
    assert "First Product" in text and "Second Product" not in text


def test_run_that_cannot_start_is_undone(
    client: TestClient, onboarding_config: AtlasConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(repository, "start_run", lambda *_args: 1 / 0)
        assert client.post("/api/products", json={"name": "Acme"}).status_code == 500
    assert not (onboarding_config.config_dir / "onboarded.yaml").exists()
    assert "Acme" not in [product.name for product in onboarding_config.products]
    assert client.post("/api/products", json={"name": "Acme"}).status_code == 202  # the lock was released


def test_bad_requests_name_the_problem(client: TestClient) -> None:
    assert "two letters" in _message(client.post("/api/products/preview", json={"name": "!"}))
    assert "repository address" in _message(client.post("/api/sources/preview", json={"url": "file:///x"}))
    taken = client.post("/api/products", json={"name": "ZPA", "aliases": ["zia"]})
    assert "belongs to Zscaler Internet Access" in _message(taken)
