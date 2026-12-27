"""Datadog integration parser (one unit = one integration folder in DataDog/integrations-core).

Layout used:
- manifest.json: tile title/description/classifier tags, author, source type.
- assets/logs/<name>.yaml: the log pipeline. Each nested pipeline (filtered on an event type) is one
  ingestion use case; attribute remappers are field mappings onto Datadog's standard attributes.
- assets/dashboards/*.json: dashboards. assets/configuration/spec.yaml: Agent check settings.
- CHANGELOG.md: "## <version> / <YYYY-MM-DD>" headings give dated releases.

These integrations collect logs through the Datadog Agent or log forwarding, so there are no vendor API
calls to extract. Line numbers come from the YAML node positions, so every mapping cites its own line.
"""

import re
from pathlib import Path

import yaml

from atlas.models import (
    DocChunk,
    Evidence,
    ParsedFieldMapping,
    ParsedIntegration,
    ParsedRelease,
    ParsedUseCase,
)
from atlas.parsers.base import ParseError, UnitContext, _line_at
from atlas.parsers.release_notes import parse_date, version_key

_CHANGELOG_HEADING = re.compile(r"^##\s+(?P<version>\d+(?:\.\d+)+)\s*/\s*(?P<date>\d{4}-\d{2}-\d{2})")
_STREAM_FILTER = re.compile(r"^\s*@?(service|source|type|evt\.name|event\.type):", re.IGNORECASE)
DOC_CHUNK_SIZE = 2000
TARGET_SCHEMA = "Datadog standard attributes"


def _scalar(node: yaml.Node | None) -> str | None:
    return node.value if isinstance(node, yaml.ScalarNode) else None


def _mapping(node: yaml.Node) -> dict[str, yaml.Node]:
    if not isinstance(node, yaml.MappingNode):
        return {}
    return {key.value: value for key, value in node.value if isinstance(key, yaml.ScalarNode)}


def _sequence(node: yaml.Node | None) -> list[yaml.Node]:
    return list(node.value) if isinstance(node, yaml.SequenceNode) else []


def _is_stream_filter(pipeline: yaml.Node) -> bool:
    """A nested pipeline is an event type when it filters on a log stream, not on a computed value."""
    filter_node = _mapping(pipeline).get("filter")
    query = _scalar(_mapping(filter_node).get("query")) if filter_node else None
    return bool(query and _STREAM_FILTER.search(query))


class DatadogIntegrationParser:
    name = "datadog_integration"
    version = "0.1.0"

    def parse(self, context: UnitContext) -> ParsedIntegration:
        return _Extraction(context).run()


class _Extraction:
    def __init__(self, context: UnitContext):
        self.context = context
        self.use_cases: list[ParsedUseCase] = []
        self.mappings: list[ParsedFieldMapping] = []

    def run(self) -> ParsedIntegration:
        manifest_path = self.context.find("manifest.json")
        if manifest_path is None:
            raise ParseError(self.context.rel(self.context.unit_dir), "manifest.json is missing")
        manifest = self.context.json(manifest_path)
        tile = manifest.get("tile") or {}
        title = tile.get("title") or manifest.get("app_id") or self.context.unit_dir.name
        description = tile.get("description")
        source_type = ((manifest.get("assets") or {}).get("integration") or {}).get("source_type_name")
        author = (manifest.get("author") or {}).get("name")

        releases = self._releases()
        first_date = releases[0].release_date if releases else None
        for path in sorted((self.context.unit_dir / "assets" / "logs").glob("*.yaml")):
            if not path.name.endswith("_tests.yaml"):
                self._parse_log_pipeline(path, title)
        for path in sorted((self.context.unit_dir / "assets" / "dashboards").glob("*.json")):
            self._parse_dashboard(path)
        for use_case in self.use_cases:
            if releases:
                use_case.version_added = releases[0].version
                use_case.date_added = first_date
                use_case.date_source = "integration_first_release"

        return ParsedIntegration(
            name=title,
            version=releases[-1].version if releases else None,
            description=description,
            first_release_date=first_date,
            last_release_date=releases[-1].release_date if releases else None,
            support_tier=f"Built by {author}" if author else None,
            raw_product_names=[name for name in (title, source_type) if name],
            vendor_hint=None,
            use_cases=self.use_cases,
            field_mappings=self.mappings,
            releases=releases,
            doc_chunks=self._docs(title),
            evidence=[self.context.evidence(manifest_path, '"title"')],
        )

    def _evidence_at(self, path: Path, node: yaml.Node) -> Evidence:
        line = node.start_mark.line + 1
        return Evidence(
            file_path=self.context.rel(path),
            line_start=line,
            line_end=line,
            quote=_line_at(self.context.text(path), line),
        )

    def _parse_log_pipeline(self, path: Path, title: str) -> None:
        try:
            root = yaml.compose(self.context.text(path))
        except yaml.YAMLError as error:
            raise ParseError(self.context.rel(path), f"invalid YAML: {error}") from error
        pipeline = _mapping(root).get("pipeline")
        if pipeline is None:
            return
        nested = [
            processor
            for processor in _sequence(_mapping(pipeline).get("processors"))
            if _scalar(_mapping(processor).get("type")) == "pipeline" and _is_stream_filter(processor)
        ]
        if nested:
            for sub_pipeline in nested:
                self._add_pipeline_use_case(path, sub_pipeline, title)
        else:
            self._add_pipeline_use_case(path, pipeline, title)
        self._collect_remappers(path, pipeline, context=None)

    def _add_pipeline_use_case(self, path: Path, pipeline: yaml.Node, title: str) -> None:
        fields = _mapping(pipeline)
        name = _scalar(fields.get("name")) or title
        query = _scalar(_mapping(fields.get("filter")).get("query")) if fields.get("filter") else None
        description = f"Log pipeline for {query}" if query else f"Log pipeline for {title} logs"
        self.use_cases.append(
            ParsedUseCase(
                native_name=name,
                content_kind="data_connector",
                description=description,
                classification_text=f"{name} logs {query or ''}".strip(),
                chronology_names=[name],
                evidence=[self._evidence_at(path, fields.get("name") or pipeline)],
            )
        )

    def _collect_remappers(self, path: Path, pipeline: yaml.Node, context: str | None) -> None:
        fields = _mapping(pipeline)
        own_name = _scalar(fields.get("name"))
        for processor in _sequence(fields.get("processors")):
            processor_fields = _mapping(processor)
            kind = _scalar(processor_fields.get("type"))
            if kind == "pipeline":
                self._collect_remappers(path, processor, context=_scalar(processor_fields.get("name")))
            elif kind == "attribute-remapper":
                target_node = processor_fields.get("target")
                target = _scalar(target_node)
                if not target or target_node is None:
                    continue
                for source in _sequence(processor_fields.get("sources")):
                    if _scalar(source):
                        self.mappings.append(
                            ParsedFieldMapping(
                                src_field=source.value,
                                dst_field=target,
                                target_schema=TARGET_SCHEMA,
                                transform="attribute-remapper",
                                context=context or own_name,
                                evidence=[self._evidence_at(path, target_node)],
                            )
                        )

    def _parse_dashboard(self, path: Path) -> None:
        document = self.context.try_json(path)
        if not isinstance(document, dict) or not document.get("title"):
            return
        name = document["title"]
        self.use_cases.append(
            ParsedUseCase(
                native_name=name,
                content_kind="workbook",
                description=document.get("description") or None,
                classification_text=name,
                chronology_names=[name],
                evidence=[self.context.evidence(path, '"title"')],
            )
        )

    def _releases(self) -> list[ParsedRelease]:
        path = self.context.find("CHANGELOG.md")
        if path is None:
            return []
        lines = self.context.text(path).splitlines()
        headings = [
            (index, match)
            for index, line in enumerate(lines)
            if (match := _CHANGELOG_HEADING.match(line.strip()))
        ]
        releases = []
        for position, (index, match) in enumerate(headings):
            end = headings[position + 1][0] if position + 1 < len(headings) else len(lines)
            notes = " ".join(
                line.strip().lstrip("*").strip()
                for line in lines[index + 1 : end]
                if line.strip() and not line.strip().startswith("***")
            )
            releases.append(
                ParsedRelease(
                    version=match.group("version"),
                    release_date=parse_date(match.group("date")),
                    notes=notes[:4000],
                    evidence=[
                        Evidence(
                            file_path=self.context.rel(path),
                            line_start=index + 1,
                            line_end=index + 1,
                            quote=lines[index].strip(),
                        )
                    ],
                )
            )
        return sorted(releases, key=lambda release: version_key(release.version))

    def _docs(self, title: str) -> list[DocChunk]:
        path = self.context.find("README.md")
        if path is None:
            return []
        text = self.context.text(path)
        return [
            DocChunk(file_path=self.context.rel(path), title=title, text=text[start : start + DOC_CHUNK_SIZE])
            for start in range(0, len(text), DOC_CHUNK_SIZE)
        ]
