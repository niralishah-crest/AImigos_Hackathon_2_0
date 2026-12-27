import logging
import os
from pathlib import Path
from typing import Literal, get_args

import yaml
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

Category = Literal["SIEM", "SOAR", "Observability"]


class SourceConfig(BaseModel):
    name: str
    platform: str
    platform_category: Category
    type: Literal["git", "git_multi", "splunkbase", "local"] = "git"
    repo: str = Field(
        description="Git URL (git), owner URL such as https://github.com/org (git_multi), "
        "API base URL (splunkbase) or directory path (local)"
    )
    branch: str = "main"
    units_root: str = "."
    parser: str
    include: list[str] = Field(default_factory=list)
    exclude_globs: list[str] = Field(default_factory=list)
    sparse_cone: bool = Field(
        default=False,
        description="git: check out whole unit folders in cone mode with a sparse index, so paths elsewhere in "
        "the repository are never expanded (needed when they are invalid on Windows); exclude_globs then "
        "only apply to hashing and parsing",
    )
    repos: list[str] = Field(
        default_factory=list, description="git_multi: repositories under `repo`, one integration unit each"
    )
    queries: list[str] = Field(
        default_factory=list, description="splunkbase: search terms; each matching app becomes one unit"
    )
    app_types: list[str] = Field(
        default_factory=lambda: ["addon"], description="splunkbase: app types to keep"
    )

    @property
    def selection_field(self) -> Literal["include", "repos", "queries"]:
        """The list that says which of the source's integrations are indexed."""
        if self.type == "git_multi":
            return "repos"
        return "queries" if self.type == "splunkbase" else "include"

    @property
    def indexes_everything(self) -> bool:
        return self.selection_field == "include" and not self.include

    @property
    def web_url(self) -> str | None:
        """URL prefix every citation link of this source starts with (None when there is none)."""
        if self.type == "git":
            return self.repo.removesuffix(".git")
        if self.type == "git_multi":
            return self.repo.rstrip("/")
        if self.type == "splunkbase":
            return SPLUNKBASE_WEB
        return None


SPLUNKBASE_WEB = "https://splunkbase.splunk.com"


class ProductConfig(BaseModel):
    name: str
    vendor: str | None = None
    aliases: list[str] = Field(default_factory=list)
    # Aliases too generic to look for inside a longer name ("falcon" is also in "FalconFriday").
    exact_only: list[str] = Field(default_factory=list)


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


class ModelPrice(BaseModel):
    input: float
    output: float


class LLMModels(BaseModel):
    agent: str = "claude-sonnet-5-5"
    extraction: str = "claude-haiku-5-5"


class AgentSettings(BaseModel):
    effort: str = "medium"
    max_tool_calls: int = 8
    max_tokens: int = 16000
    fallbacks: str | None = "default"


class ExtractionSettings(BaseModel):
    effort: str = "low"
    max_tokens: int = 8000
    max_input_chars: int = 24000
    run_token_budget: int = 400000


Provider = Literal["anthropic", "claude_code", "gateway"]
PROVIDER_ENV = "ATLAS_LLM_PROVIDER"


class ClaudeCodeSettings(BaseModel):
    """Settings for provider `claude_code`: calls go through the local `claude` CLI and its login."""

    command: str = "claude"
    timeout_seconds: int = 600


class GatewaySettings(BaseModel):
    """Settings for provider `gateway`. The URL, key, model prefix and CA file come from ATLAS_GATEWAY_*."""

    timeout_seconds: int = 120
    send_effort: bool = False
    prompt_cache: bool = False


class LLMConfig(BaseModel):
    # anthropic: the Anthropic SDK (`ant auth login` or ANTHROPIC_API_KEY).
    # claude_code: `claude -p` with your Claude Code login.
    # gateway: an OpenAI-compatible gateway that serves Claude. ATLAS_LLM_PROVIDER overrides this.
    provider: Provider = "anthropic"
    claude_code: ClaudeCodeSettings = Field(default_factory=ClaudeCodeSettings)
    gateway: GatewaySettings = Field(default_factory=GatewaySettings)
    models: LLMModels = Field(default_factory=LLMModels)
    agent: AgentSettings = Field(default_factory=AgentSettings)
    extraction: ExtractionSettings = Field(default_factory=ExtractionSettings)
    prices: dict[str, ModelPrice] = Field(default_factory=dict)

    def active_provider(self) -> Provider:
        value = os.environ.get(PROVIDER_ENV, "").strip().lower().replace("-", "_")
        if value in get_args(Provider):
            return value  # type: ignore[return-value]
        if value:
            raise ValueError(f"{PROVIDER_ENV} must be one of {', '.join(get_args(Provider))}, not {value!r}")
        return self.provider

    def cost(
        self, model: str, tokens_in: int, tokens_out: int, cache_write: int = 0, cache_read: int = 0
    ) -> float:
        price = self.prices.get(model)
        if not price:
            return 0.0
        billed_in = tokens_in + cache_write * 1.25 + cache_read * 0.1
        return (billed_in * price.input + tokens_out * price.output) / 1_000_000


class FoundationRule(BaseModel):
    match: str
    value: float


class PriorityConfig(BaseModel):
    target_platform: str | None = None
    momentum_window_months: int = 24
    weights: dict[str, float] = Field(
        default_factory=lambda: {
            "prevalence": 0.35,
            "momentum": 0.15,
            "licence_accessibility": 0.20,
            "foundation": 0.15,
            "gap": 0.15,
        }
    )
    bands: dict[str, float] = Field(default_factory=lambda: {"p1": 0.60, "p2": 0.35})
    licence_scores: dict[str, float] = Field(
        default_factory=lambda: {"none_noted": 1.0, "trial": 1.0, "nfr": 1.0, "unknown": 0.5, "licensed": 0.0}
    )
    foundation: list[FoundationRule] = Field(default_factory=lambda: [FoundationRule(match="", value=0.5)])
    exclude_taxonomy: list[str] = Field(default_factory=list)

    def foundation_value(self, taxonomy_id: str) -> float:
        for rule in self.foundation:
            if taxonomy_id.startswith(rule.match):
                return rule.value
        return 0.5

    def band(self, score: float) -> str:
        if score >= self.bands["p1"]:
            return "P1"
        return "P2" if score >= self.bands["p2"] else "P3"


class VendorDocSource(BaseModel):
    product: str
    urls: list[str]


class VendorDocsConfig(BaseModel):
    tier_buckets: dict[str, list[str]] = Field(default_factory=dict)
    vendor_docs: list[VendorDocSource] = Field(default_factory=list)


class SampleQuestionGroup(BaseModel):
    id: str
    label: str
    questions: list[str]


class OnboardedConfig(BaseModel):
    """config/onboarded.yaml: what was added from the Sources page, merged over the hand-written files."""

    products: list[ProductConfig] = Field(default_factory=list)
    extend_sources: dict[str, list[str]] = Field(
        default_factory=dict, description="source name -> names appended to its include / repos / queries"
    )
    links: dict[str, dict[str, str]] = Field(
        default_factory=dict, description="source name -> unit folder -> product; wins over name matching"
    )
    sources: list[SourceConfig] = Field(default_factory=list)


class AtlasConfig(BaseModel):
    sources: list[SourceConfig]
    products: list[ProductConfig]
    use_cases: UseCaseConfig
    data_dir: Path
    llm: LLMConfig = Field(default_factory=LLMConfig)
    priority: PriorityConfig = Field(default_factory=PriorityConfig)
    vendor_docs: VendorDocsConfig = Field(default_factory=VendorDocsConfig)
    sample_questions: list[SampleQuestionGroup] = Field(default_factory=list)
    links: dict[str, dict[str, str]] = Field(default_factory=dict)
    config_dir: Path | None = None
    # The hand-written products, without additions from the UI. None: no distinction is made.
    base_products: list[ProductConfig] | None = None

    def source(self, name: str) -> SourceConfig:
        for source in self.sources:
            if source.name == name:
                return source
        raise KeyError(f"Unknown source: {name}")


def _read_yaml(path: Path, optional: bool = False) -> dict:
    if optional and not path.exists():
        return {}
    with path.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def _extended(values: list[str], additions: list[str]) -> list[str]:
    result = list(values)
    seen = {value.casefold() for value in values}
    for value in additions:
        if value.casefold() not in seen:
            seen.add(value.casefold())
            result.append(value)
    return result


def merge_products(products: list[ProductConfig], additions: list[ProductConfig]) -> list[ProductConfig]:
    """Append new products; one that already exists gains the aliases and keeps its vendor."""
    merged = {product.name: product for product in products}
    for added in additions:
        current = merged.get(added.name)
        merged[added.name] = (
            current.model_copy(
                update={
                    "vendor": current.vendor or added.vendor,
                    "aliases": _extended(current.aliases, added.aliases),
                    "exact_only": _extended(current.exact_only, added.exact_only),
                }
            )
            if current
            else added
        )
    return list(merged.values())


def apply_onboarded(
    sources: list[SourceConfig], products: list[ProductConfig], onboarded: OnboardedConfig
) -> tuple[list[SourceConfig], list[ProductConfig]]:
    by_name = {source.name: source for source in sources}
    for source in onboarded.sources:
        if source.name in by_name:
            raise ValueError(f"Source '{source.name}' is defined twice (config/onboarded.yaml)")
        by_name[source.name] = source
    for name, additions in onboarded.extend_sources.items():
        source = by_name.get(name)
        if source is None:
            logger.warning("config/onboarded.yaml extends unknown source %r; skipped", name)
            continue
        if source.indexes_everything:  # adding a name would narrow it from everything to that name
            continue
        field = source.selection_field
        by_name[name] = source.model_copy(update={field: _extended(getattr(source, field), additions)})
    return list(by_name.values()), merge_products(products, onboarded.products)


ONBOARDED_FILE = "onboarded.yaml"


def load_onboarded(config_dir: Path) -> OnboardedConfig:
    data = {
        section: {name: value for name, value in content.items() if value is not None}
        if isinstance(content, dict)
        else content
        for section, content in _read_yaml(config_dir / ONBOARDED_FILE, optional=True).items()
        if content is not None  # a section emptied by hand
    }
    return OnboardedConfig(**data)


def load_config(config_dir: Path, data_dir: Path, onboarded: OnboardedConfig | None = None) -> AtlasConfig:
    """Pass `onboarded` to check additions before they are saved; by default they are read from the file."""
    onboarded = onboarded if onboarded is not None else load_onboarded(config_dir)
    base_products = [
        ProductConfig(**entry) for entry in _read_yaml(config_dir / "products.yaml").get("products", [])
    ]
    sources, products = apply_onboarded(
        [SourceConfig(**entry) for entry in _read_yaml(config_dir / "sources.yaml").get("sources", [])],
        base_products,
        onboarded,
    )
    return AtlasConfig(
        sources=sources,
        products=products,
        links=onboarded.links,
        config_dir=config_dir,
        base_products=base_products,
        use_cases=_read_yaml(config_dir / "use_cases.yaml"),
        data_dir=data_dir,
        llm=_read_yaml(config_dir / "llm.yaml", optional=True),
        priority=_read_yaml(config_dir / "priority.yaml", optional=True),
        vendor_docs=_read_yaml(config_dir / "vendor_docs.yaml", optional=True),
        sample_questions=_read_yaml(config_dir / "sample_questions.yaml", optional=True).get("groups", []),
    )
