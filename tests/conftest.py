import shutil
from pathlib import Path

import pytest

from atlas.config import AtlasConfig, SourceConfig, load_config

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_REPO = Path(__file__).parent / "fixtures" / "sentinel_repo"


@pytest.fixture
def sentinel_repo(tmp_path: Path) -> Path:
    """A writable copy of the fixture repo so tests can modify files."""
    target = tmp_path / "sentinel_repo"
    shutil.copytree(FIXTURE_REPO, target)
    return target


@pytest.fixture
def atlas_config(tmp_path: Path, sentinel_repo: Path) -> AtlasConfig:
    config = load_config(PROJECT_ROOT / "config", tmp_path / "data")
    config.sources = [
        SourceConfig(
            name="sentinel_fixture",
            platform="Microsoft Sentinel",
            platform_category="SIEM",
            type="local",
            repo=str(sentinel_repo),
            units_root="Solutions",
            parser="sentinel_solution",
            exclude_globs=["Package/**", "**/*.zip"],
        )
    ]
    return config


@pytest.fixture
def ingested(atlas_config: AtlasConfig, tmp_path: Path):
    """A store built from the fixture repo; returns (config, db_path)."""
    from atlas.pipeline.runner import IngestPipeline
    from atlas.store import repository

    db_path = tmp_path / "atlas.db"
    connection = repository.connect(db_path)
    IngestPipeline(atlas_config, connection).run()
    connection.close()
    return atlas_config, db_path


@pytest.fixture(autouse=True)
def _default_llm_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests choose their provider explicitly; a developer's ATLAS_LLM_PROVIDER must not leak in."""
    monkeypatch.delenv("ATLAS_LLM_PROVIDER", raising=False)
