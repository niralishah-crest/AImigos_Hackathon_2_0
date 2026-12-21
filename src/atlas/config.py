from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

Category = Literal["SIEM", "SOAR", "Observability"]


class SourceConfig(BaseModel):
    name: str
    platform: str
    platform_category: Category
    type: Literal["git", "local"] = "git"
    repo: str = Field(description="Git URL for type=git, directory path for type=local")
    branch: str = "main"
    units_root: str = "."
    parser: str
    include: list[str] = Field(default_factory=list)
    exclude_globs: list[str] = Field(default_factory=list)

    @property
    def web_url(self) -> str | None:
        if self.type != "git":
            return None
        return self.repo.removesuffix(".git")


class ProductConfig(BaseModel):
    name: str
    vendor: str | None = None
    aliases: list[str] = Field(default_factory=list)


class TaxonomyEntry(BaseModel):
    id: str
    label: str
    category: Category


class TaxonomyRule(BaseModel):
    id: str
    content_kinds: list[str]
    pattern: str


class UseCaseConfig(BaseModel):
    taxonomy: list[TaxonomyEntry]
    rules: list[TaxonomyRule]
    fallback: dict[str, str]


class AtlasConfig(BaseModel):
    sources: list[SourceConfig]
    products: list[ProductConfig]
    use_cases: UseCaseConfig
    data_dir: Path

    def source(self, name: str) -> SourceConfig:
        for source in self.sources:
            if source.name == name:
                return source
        raise KeyError(f"Unknown source: {name}")


def _read_yaml(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def load_config(config_dir: Path, data_dir: Path) -> AtlasConfig:
    return AtlasConfig(
        sources=_read_yaml(config_dir / "sources.yaml").get("sources", []),
        products=_read_yaml(config_dir / "products.yaml").get("products", []),
        use_cases=_read_yaml(config_dir / "use_cases.yaml"),
        data_dir=data_dir,
    )
