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
