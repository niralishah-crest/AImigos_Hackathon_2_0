"""Parser output: platform-neutral facts, each carrying the evidence that supports it."""

from typing import Literal

from pydantic import BaseModel, Field

ContentKind = Literal[
    "data_connector", "analytic_rule", "hunting_query", "playbook", "connector_action", "workbook", "parser"
]
LicenceTier = Literal["trial", "nfr", "licensed", "unknown"]


class Evidence(BaseModel):
    file_path: str
    line_start: int | None = None
    line_end: int | None = None
    quote: str | None = None
    method: Literal["deterministic", "llm"] = "deterministic"
    confidence: float = 1.0


class ParsedEndpoint(BaseModel):
    method: str | None
    host: str | None
    path_raw: str
    path_normalized: str
    auth_type: str | None = None
    pagination: str | None = None
    rate_limit_handling: str | None = None
    has_retry: bool | None = None
    retry_count: int | None = None
    backoff: str | None = None
    logs_errors: bool | None = None
    evidence: list[Evidence]


class ParsedUseCase(BaseModel):
    native_name: str
    content_kind: ContentKind
    description: str | None = None
    classification_text: str = Field(description="Primary text used for taxonomy classification")
    chronology_names: list[str] = Field(
        default_factory=list, description="Names to look for in release notes when dating this use case"
    )
    taxonomy_id: str | None = None
    endpoint_indexes: list[int] = Field(
        default_factory=list, description="Indexes into ParsedIntegration.endpoints"
    )
    version_added: str | None = None
    date_added: str | None = None
    date_source: str | None = None
    evidence: list[Evidence]


class ParsedFieldMapping(BaseModel):
    src_field: str
    dst_field: str
    target_schema: str | None = None
    transform: str | None = None
    context: str | None = None
    evidence: list[Evidence]


class ParsedLicence(BaseModel):
    requirement: str
    tier: LicenceTier = "unknown"
    note: str | None = None
    use_case_index: int | None = None
    evidence: list[Evidence]


class ParsedRelease(BaseModel):
    version: str
    release_date: str | None
    notes: str
    evidence: list[Evidence]


class DocChunk(BaseModel):
    file_path: str
    title: str
    text: str


class ExtractionGap(BaseModel):
    """Something deterministic parsing could not extract; input for the LLM gap-fill stage."""

    kind: str
    detail: str
    files: list[str]
    use_case_index: int | None = None


class ParsedIntegration(BaseModel):
    name: str
    version: str | None = None
    description: str | None = None
    first_release_date: str | None = None
    last_release_date: str | None = None
    support_tier: str | None = None
    raw_product_names: list[str]
    vendor_hint: str | None = None
    use_cases: list[ParsedUseCase] = Field(default_factory=list)
    endpoints: list[ParsedEndpoint] = Field(default_factory=list)
    field_mappings: list[ParsedFieldMapping] = Field(default_factory=list)
    licences: list[ParsedLicence] = Field(default_factory=list)
    releases: list[ParsedRelease] = Field(default_factory=list)
    doc_chunks: list[DocChunk] = Field(default_factory=list)
    gaps: list[ExtractionGap] = Field(default_factory=list)
    evidence: list[Evidence]
