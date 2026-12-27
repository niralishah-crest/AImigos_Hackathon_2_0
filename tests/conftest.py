import shutil
from pathlib import Path

import pytest

from atlas.config import AtlasConfig, GatewaySettings, OnboardedConfig, SourceConfig, load_config
from tests import onboarding_helpers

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
    config = load_config(PROJECT_ROOT / "config", tmp_path / "data", OnboardedConfig())
    config.llm.provider = "anthropic"  # FakeSDK imitates this SDK; gateway tests switch by environment
    config.llm.gateway = GatewaySettings()  # defaults, whatever the shipped config turns on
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


@pytest.fixture(scope="session")
def _onboarding_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("onboarding")
    onboarding_helpers.build_store(root)
    return root


@pytest.fixture
def onboarding_config(_onboarding_template: Path, tmp_path: Path) -> AtlasConfig:
    """A small multi-platform configuration with `sentinel` and `xsoar` indexed (tmp_path/atlas.db)."""
    for name in ("config", "data"):
        shutil.copytree(_onboarding_template / name, tmp_path / name)
    shutil.copy(_onboarding_template / "atlas.db", tmp_path)
    return onboarding_helpers.onboarding_config(tmp_path)


@pytest.fixture
def onboarding_store(onboarding_config: AtlasConfig, tmp_path: Path):
    from atlas.store import repository

    connection = repository.connect(tmp_path / "atlas.db")
    yield connection
    connection.close()
