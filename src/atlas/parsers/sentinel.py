"""Microsoft Sentinel solution parser (one unit = one folder under Solutions/).

Only content listed in the solution manifest (Data/Solution_*.json) is parsed, so deprecated
files left in the folder are ignored. "XDR Detections" / "XDR Workbooks" duplicate the analytic
rules and workbooks and are skipped to avoid double counting.
"""

import logging
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from atlas.models import (
    ContentKind,
    DocChunk,
    Evidence,
    ExtractionGap,
    LicenceTier,
    ParsedEndpoint,
    ParsedFieldMapping,
    ParsedIntegration,
    ParsedLicence,
    ParsedRelease,
    ParsedUseCase,
)
from atlas.normalize.endpoints import split_endpoint
from atlas.parsers.base import ParseError, UnitContext
from atlas.parsers.kql import extract_mappings
from atlas.parsers.release_notes import parse_release_table

logger = logging.getLogger(__name__)

CODE_SUFFIXES = {".py", ".ps1", ".cs", ".js", ".ts", ".java", ".go"}
MICROSOFT_CONNECTIONS = {
    "azuresentinel",
    "teams",
    "office365",
    "keyvault",
    "azuremonitorlogs",
    "azureloganalyticsdatacollector",
    "azureblob",
    "azuread",
    "microsoftgraphsecurity",
    "wdatp",
    "outlook",
    "sharepointonline",
    "arm",
}
MICROSOFT_HOSTS = ("microsoft.com", "azure.com", "windows.net", "azure.net", "office.com", "office365.com")
LOGIC_APPS_DEFAULT_RETRIES = 4
# Calls a playbook makes to Microsoft itself (Sentinel incidents and entities, Azure Monitor ingestion,
# ARM, Key Vault, Storage) are plumbing, not the vendor's API. Hosts are often templated, so the raw URI
# and the path are checked too.
_MICROSOFT_PATH_PREFIXES = (
    "/datacollectionrules/",
    "/incidents",
    "/entities/",
    "/subscriptions/",
    "/secrets/",
)
_MICROSOFT_RAW_MARKERS = (
    ".azure.com",
    ".windows.net",
    ".azure.net",
    ".blob.",
    "management.azure",
    "graph.microsoft",
)
DOC_CHUNK_SIZE = 2000

_TIER_PATTERNS: list[tuple[LicenceTier, re.Pattern[str]]] = [
    ("trial", re.compile(r"\b(free trial|trial)\b", re.IGNORECASE)),
    ("nfr", re.compile(r"\b(nfr|not for resale)\b", re.IGNORECASE)),
    (
        "licensed",
        re.compile(r"\b(licen[cs]e[sd]?|subscription|premium|enterprise edition|add-on)\b", re.IGNORECASE),
    ),
]
# The customer's own Azure subscription is a deployment prerequisite, not a vendor licence.
_AZURE_SUBSCRIPTION = re.compile(
    r"\b(?:azure|same|your|the|this|that)\s+subscriptions?\b|\bsubscriptions?\s+(?:id|ids|permissions?)\b"
    r"|\bevent grid\b[^.]*?\bsubscriptions?\b",
    re.IGNORECASE,
)
_ASIM_NAME = re.compile(r"^(?:Custom-|Microsoft-)?(?:_?ASim|_?Im|vim)", re.IGNORECASE)


def is_microsoft_endpoint(raw: str, host: str | None, path: str, auth_type: str | None) -> bool:
    if host and host.endswith(MICROSOFT_HOSTS):
        return True
    if (auth_type or "").lower() == "managedserviceidentity":
        return True
    lowered = raw.lower()
    if any(marker in lowered for marker in _MICROSOFT_RAW_MARKERS):
        return True
    return path.lower().startswith(_MICROSOFT_PATH_PREFIXES)


def _walk(node: Any) -> Iterator[dict]:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def _as_list(value: Any) -> list:
    """Manifests sometimes give a single string where a list is expected; never iterate its characters."""
    if value is None or value == "":
        return []
    return value if isinstance(value, list) else [value]


def _licence_tier(text: str) -> LicenceTier:
    text = _AZURE_SUBSCRIPTION.sub(" ", text)
    for tier, pattern in _TIER_PATTERNS:
        if pattern.search(text):
            return tier
    return "unknown"


def _strip_markdown(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    return re.sub(r"\s+", " ", text.replace("\\r", " ").replace("\\n", " ")).strip()


class SentinelSolutionParser:
    name = "sentinel_solution"
    version = "0.2.6"

    def parse(self, context: UnitContext) -> ParsedIntegration:
        return _SolutionExtraction(context).run()


class _SolutionExtraction:
    def __init__(self, context: UnitContext):
        self.ctx = context
        self.endpoint_index: dict[tuple[str | None, str], int] = {}
        self.result: ParsedIntegration | None = None

    # Solution ------------------------------------------------------------------

    def run(self) -> ParsedIntegration:
        manifest_path = self._manifest_path()
        manifest = self.ctx.json(manifest_path)
        metadata_path = self.ctx.find(manifest.get("Metadata") or "SolutionMetadata.json")
        metadata = (self.ctx.try_json(metadata_path) if metadata_path else None) or {}

        name = manifest.get("Name") or self.ctx.unit_dir.name
        providers = [provider for provider in metadata.get("providers", []) if provider]
        self.result = ParsedIntegration(
            name=name,
            version=manifest.get("Version") or metadata.get("version"),
            description=_strip_markdown(manifest.get("Description", ""))[:4000] or None,
            first_release_date=metadata.get("firstPublishDate"),
            last_release_date=metadata.get("lastPublishDate"),
            support_tier=(metadata.get("support") or {}).get("tier"),
            raw_product_names=[name, *providers],
            vendor_hint=providers[0] if providers else None,
            evidence=[self.ctx.evidence(manifest_path, f'"Name": "{name}"')],
        )
        if self.result.description:
            self._add_doc(manifest_path, f"{name} solution", self.result.description)

        self._parse_release_notes()
        handlers = {
            "Data Connectors": self._parse_data_connector,
            "Analytic Rules": lambda path: self._parse_query_item(path, "analytic_rule"),
            "Hunting Queries": lambda path: self._parse_query_item(path, "hunting_query"),
            "Playbooks": self._parse_playbook,
            "Workbooks": self._parse_workbook,
            "Parsers": self._parse_parser,
        }
        for key, handler in handlers.items():
            for relative in self._manifest_items(manifest, key):
                path = self._find_item(relative)
                if path is None:
                    logger.warning("[%s] %s item not found: %s", self.ctx.unit_dir.name, key, relative)
                    continue
                handler(path)
        self._parse_readmes()
        self._assign_chronology()
        return self.result

    @staticmethod
    def _manifest_items(manifest: dict, section: str) -> list[str]:
        """Paths listed under a section, whatever its spelling ("AnalyticsRules", "playbooks")."""

        def normalise(key: str) -> str:
            return key.lower().replace(" ", "").replace("analytics", "analytic")

        return [
            item
            for key, items in manifest.items()
            if normalise(key) == normalise(section) and isinstance(items, list)
            for item in items
            if isinstance(item, str)
        ]

    def _find_item(self, listed: str) -> Path | None:
        """Resolve a manifest path. Most are relative to the solution folder, but some start with
        "Solutions/<name>/", "<name>/" or "/", and a few name a file that was since moved or converted."""
        parts = [part for part in listed.replace("\\", "/").split("/") if part not in ("", ".")]
        if parts and parts[0].lower() == "solutions":
            parts = parts[1:]
        if len(parts) > 1 and parts[0].lower() == self.ctx.unit_dir.name.lower():
            parts = parts[1:]
        if not parts:
            return None
        path = self.ctx.find("/".join(parts))
        if path is not None and path.is_file():
            return path

        names = {parts[-1].lower()}
        if parts[-1].lower().endswith(".txt"):  # parsers converted from .txt to .yaml
            names.add(parts[-1].split(".")[0].lower() + ".yaml")
        matches = [
            file for file in self.ctx.unit_dir.rglob("*") if file.name.lower() in names and file.is_file()
        ]
        return matches[0] if len(matches) == 1 else None

    def _manifest_path(self) -> Path:
        data_dir = self.ctx.find("Data")
        candidates = sorted(data_dir.glob("Solution_*.json")) if data_dir and data_dir.is_dir() else []
        if not candidates and data_dir and data_dir.is_dir():
            # A few solutions name the manifest differently (CTM360.json, Panorays_Input.json).
            candidates = [path for path in sorted(data_dir.glob("*.json")) if self._looks_like_manifest(path)]
        if not candidates:
            raise ParseError(self.ctx.unit_dir.name, "no Data/Solution_*.json manifest")
        return candidates[0]

    def _looks_like_manifest(self, path: Path) -> bool:
        document = self.ctx.try_json(path)
        return (
            isinstance(document, dict)
            and "Name" in document
            and ("BasePath" in document or "Version" in document)
        )

    def _parse_release_notes(self) -> None:
        path = self.ctx.find("ReleaseNotes.md")
        if path is None:
            return
        for row in parse_release_table(self.ctx.text(path)):
            quote = self.ctx.text(path).splitlines()[row.line - 1].strip()[:500]
            evidence = Evidence(
                file_path=self.ctx.rel(path), line_start=row.line, line_end=row.line, quote=quote
            )
            self.result.releases.append(
                ParsedRelease(
                    version=row.version, release_date=row.release_date, notes=row.notes, evidence=[evidence]
                )
            )
        dated = [release.release_date for release in self.result.releases if release.release_date]
        if dated and not self.result.last_release_date:
            self.result.last_release_date = max(dated)

    # Data connectors -----------------------------------------------------------

    def _parse_data_connector(self, path: Path) -> None:
        document = self.ctx.try_json(path)
        if document is None:
            return
        ui_config = self._find_ui_config(document)
        title = (ui_config or {}).get("title") or path.stem
        description = _strip_markdown((ui_config or {}).get("descriptionMarkdown", ""))
        folder = path.parent

        pollers = self._find_pollers(folder)
        data_types = [poller.get("dataType") for _, poller in pollers]
        stream_indexes: list[int] = []
        for poller_path, poller in pollers:
            data_type = poller.get("dataType")
            unique = bool(data_type) and data_types.count(data_type) == 1
            name = data_type if unique else self._stream_name(poller) or data_type or title
            stream_indexes.append(self._add_poller_use_case(poller_path, poller, name, title, description))
        if not pollers:
            stream_indexes.append(
                self._add_use_case(
                    ParsedUseCase(
                        native_name=title,
                        content_kind="data_connector",
                        description=description[:1000] or None,
                        classification_text=" ".join([title, *self._data_type_names(ui_config)]),
                        chronology_names=[title],
                        evidence=[self.ctx.evidence(path, f'"title": "{title}"')],
                    )
                )
            )
            code_files = self._code_files(folder)
            if code_files:
                self.result.gaps.append(
                    ExtractionGap(
                        kind="api_endpoints_from_code",
                        detail=f"Connector '{title}' is implemented in code; extract API calls, auth, pagination, retry.",
                        files=code_files,
                        use_case_index=stream_indexes[-1],
                    )
                )

        self._parse_dcr_mappings(folder)
        self._parse_permissions(path, ui_config, title)
        if description:
            self._add_doc(path, f"{title} data connector", description)

    @staticmethod
    def _find_ui_config(document: Any) -> dict | None:
        for node in _walk(document):
            if isinstance(node.get("connectorUiConfig"), dict):
                return node["connectorUiConfig"]
            if "title" in node and ("instructionSteps" in node or "permissions" in node):
                return node
        return None

    @staticmethod
    def _data_type_names(ui_config: dict | None) -> list[str]:
        names = []
        for data_type in _as_list((ui_config or {}).get("dataTypes")):
            name = data_type.get("name", "") if isinstance(data_type, dict) else ""
            if name and "{{" not in name:
                names.append(name)
        return names

    def _find_pollers(self, folder: Path) -> list[tuple[Path, dict]]:
        found: list[tuple[Path, dict]] = []
        seen: set[tuple[str, str]] = set()
        files = sorted(folder.glob("*.json"), key=lambda file: ("poll" not in file.name.lower(), file.name))
        for file in files:
            document = self.ctx.try_json(file)
            for node in _walk(document):
                if node.get("kind") != "RestApiPoller" or not isinstance(node.get("properties"), dict):
                    continue
                properties = node["properties"]
                request = properties.get("request") or {}
                raw_endpoint = request.get("apiEndpoint")
                key = (
                    self._stream_name(properties) or "",
                    split_endpoint(raw_endpoint)[1] if isinstance(raw_endpoint, str) else "",
                )
                if key in seen:
                    continue
                seen.add(key)
                found.append((file, properties))
        return found

    @staticmethod
    def _stream_name(properties: dict) -> str | None:
        stream = (properties.get("dcrConfig") or {}).get("streamName")
        return stream.removeprefix("Custom-") if isinstance(stream, str) else None

    def _add_poller_use_case(
        self, path: Path, properties: dict, stream: str, title: str, description: str
    ) -> int:
        request = properties.get("request") or {}
        auth = properties.get("auth") or {}
        paging = properties.get("paging") or {}

        endpoint_indexes = []
        raw_endpoint = request.get("apiEndpoint")
        if raw_endpoint:
            host, path_normalized = split_endpoint(raw_endpoint)
            retry_count = request.get("retryCount")
            endpoint_indexes.append(
                self._add_endpoint(
                    ParsedEndpoint(
                        method=(request.get("httpMethod") or "GET").upper(),
                        host=host,
                        path_raw=raw_endpoint,
                        path_normalized=path_normalized,
                        auth_type=auth.get("type") or auth.get("authType"),
                        pagination=paging.get("pagingType"),
                        rate_limit_handling=self._rate_limit_summary(request),
                        has_retry=None if retry_count is None else retry_count > 0,
                        retry_count=retry_count,
                        backoff="platform-managed (CCF RestApiPoller)" if retry_count else None,
                        evidence=[self.ctx.evidence(path, raw_endpoint)],
                    )
                )
            )

        return self._add_use_case(
            ParsedUseCase(
                native_name=stream,
                content_kind="data_connector",
                description=f"{title}: {description}"[:1000],
                classification_text=f"{stream} {raw_endpoint or ''}",
                chronology_names=[title, stream],
                endpoint_indexes=endpoint_indexes,
                evidence=[self.ctx.evidence(path, raw_endpoint or stream)],
            )
        )

    @staticmethod
    def _rate_limit_summary(request: dict) -> str | None:
        parts = []
        if request.get("rateLimitQPS") or request.get("rateLimitQps"):
            parts.append(f"rateLimitQPS={request.get('rateLimitQPS') or request.get('rateLimitQps')}")
        config = request.get("rateLimitConfig")
        if isinstance(config, dict):
            headers = ((config.get("extraction") or {}).get("headers") or {}).values()
            names = [
                header.get("name") for header in headers if isinstance(header, dict) and header.get("name")
            ]
            parts.append("header-based" + (f" ({', '.join(names)})" if names else ""))
            if (config.get("retryStrategy") or {}).get("useResetOrRetryAfterHeaders"):
                parts.append("honours reset/Retry-After headers")
        return "; ".join(parts) or None

    def _parse_dcr_mappings(self, folder: Path) -> None:
        for file in sorted(folder.rglob("*.json")):
            document = self.ctx.try_json(file)
            for node in _walk(document):
                query = node.get("transformKql")
                if not isinstance(query, str) or not query.strip():
                    continue
                output_stream = node.get("outputStream") or ""
                schema = "ASIM" if _ASIM_NAME.match(output_stream) else None
                self._add_mappings(file, query, schema, f"DCR transform -> {output_stream}".strip())

    def _add_mappings(self, path: Path, query: str, schema: str | None, context: str) -> None:
        existing = {
            (mapping.src_field, mapping.dst_field, mapping.context) for mapping in self.result.field_mappings
        }
        text = self.ctx.text(path)
        for mapping in extract_mappings(query):
            if (mapping.src_field, mapping.dst_field, context) in existing:
                continue
            assignment = f"{mapping.dst_field} = {mapping.expression}"
            evidence = (
                self.ctx.evidence(path, assignment)
                if assignment in text
                else self.ctx.evidence(path, mapping.dst_field, confidence=0.9)
            )
            self.result.field_mappings.append(
                ParsedFieldMapping(
                    src_field=mapping.src_field,
                    dst_field=mapping.dst_field,
                    target_schema=schema,
                    transform=mapping.transform,
                    context=context,
                    evidence=[evidence],
                )
            )

    def _parse_permissions(self, path: Path, ui_config: dict | None, title: str) -> None:
        permissions = (ui_config or {}).get("permissions") or {}
        for custom in _as_list(permissions.get("customs")):
            requirement = custom.get("name")
            if not requirement:
                continue
            note = _strip_markdown(custom.get("description", ""))
            self.result.licences.append(
                ParsedLicence(
                    requirement=f"{title}: {requirement}",
                    tier=_licence_tier(f"{requirement} {note}"),
                    note=note[:1000] or None,
                    evidence=[self.ctx.evidence(path, requirement)],
                )
            )

    def _code_files(self, folder: Path) -> list[str]:
        return sorted(
            self.ctx.rel(file) for file in folder.rglob("*") if file.suffix.lower() in CODE_SUFFIXES
        )

    # Analytic rules, hunting queries, workbooks, parsers ------------------------

    def _parse_query_item(self, path: Path, kind: ContentKind) -> None:
        document = self.ctx.try_yaml(path)
        if not isinstance(document, dict):
            return
        name = str(document.get("name") or path.stem)
        self._add_use_case(
            ParsedUseCase(
                native_name=name,
                content_kind=kind,
                description=_strip_markdown(str(document.get("description") or ""))[:1000] or None,
                classification_text=name,
                chronology_names=[name],
                evidence=[self.ctx.evidence(path, f"name: {name}")],
            )
        )

    def _parse_workbook(self, path: Path) -> None:
        self._add_use_case(
            ParsedUseCase(
                native_name=path.stem,
                content_kind="workbook",
                classification_text=path.stem,
                chronology_names=[path.stem],
                evidence=[self.ctx.evidence(path)],
            )
        )

    def _parse_parser(self, path: Path) -> None:
        document = self.ctx.try_yaml(path)
        if not isinstance(document, dict):
            return
        function_name = str(document.get("FunctionName") or path.stem)
        title = str((document.get("Function") or {}).get("Title") or function_name)
        self._add_use_case(
            ParsedUseCase(
                native_name=function_name,
                content_kind="parser",
                description=title,
                classification_text=f"{function_name} {title}",
                chronology_names=[function_name],
                evidence=[self.ctx.evidence(path, f"FunctionName: {function_name}")],
            )
        )
        query = document.get("FunctionQuery")
        if isinstance(query, str):
            schema = "ASIM" if _ASIM_NAME.match(function_name) else None
            self._add_mappings(path, query, schema, f"Parser {function_name}")

    # Playbooks -----------------------------------------------------------------

    def _parse_playbook(self, path: Path) -> None:
        document = self.ctx.try_json(path)
        if not isinstance(document, dict):
            return
        resources = _as_list(document.get("resources"))
        custom_apis = [r for r in resources if str(r.get("type", "")).lower().endswith("/customapis")]
        workflows = [r for r in resources if str(r.get("type", "")).lower() == "microsoft.logic/workflows"]
        for custom_api in custom_apis:
            self._parse_custom_connector(path, custom_api)
        if not workflows:
            return

        metadata = document.get("metadata") or {}
        title = metadata.get("title") or path.parent.name
        description = _strip_markdown(str(metadata.get("description") or ""))
        endpoint_indexes = []
        for workflow in workflows:
            definition = ((workflow.get("properties") or {}).get("definition")) or {}
            endpoint_indexes.extend(self._playbook_endpoints(path, definition.get("actions") or {}))

        use_case_index = self._add_use_case(
            ParsedUseCase(
                native_name=title,
                content_kind="playbook",
                description=description[:1000] or None,
                classification_text=f"{title} {path.parent.name}",
                chronology_names=[title, path.parent.name],
                endpoint_indexes=sorted(set(endpoint_indexes)),
                date_added=str(metadata.get("lastUpdateTime", ""))[:10] or None,
                evidence=[self.ctx.evidence(path, f'"title": "{title}"')],
            )
        )
        for prerequisite in _as_list(metadata.get("prerequisites")):
            text = _strip_markdown(str(prerequisite))
            if text:
                self.result.licences.append(
                    ParsedLicence(
                        requirement=f"{title}: {text[:300]}",
                        tier=_licence_tier(text),
                        use_case_index=use_case_index,
                        evidence=[self.ctx.evidence(path, str(prerequisite)[:80])],
                    )
                )
        readme = next((file for file in path.parent.iterdir() if file.name.lower() == "readme.md"), None)
        if readme:
            self._add_doc(readme, f"{title} playbook", self.ctx.text(readme))

    def _playbook_endpoints(self, path: Path, actions: dict) -> list[int]:
        indexes = []
        for node in _walk(actions):
            action_type = str(node.get("type", "")).lower()
            inputs = node.get("inputs")
            if action_type not in ("http", "apiconnection") or not isinstance(inputs, dict):
                continue
            raw = inputs.get("uri") if action_type == "http" else inputs.get("path")
            if not isinstance(raw, str) or not raw.strip():
                continue
            if action_type == "apiconnection" and self._is_microsoft_connection(inputs):
                continue
            host, path_normalized = split_endpoint(raw)
            authentication = inputs.get("authentication")
            auth_type = authentication.get("type") if isinstance(authentication, dict) else None
            if is_microsoft_endpoint(raw, host, path_normalized, auth_type) or path_normalized in (
                "/",
                "/{param}",
            ):
                continue
            retry_policy = inputs.get("retryPolicy")
            if isinstance(retry_policy, dict):
                has_retry = str(retry_policy.get("type", "")).lower() != "none"
                retry_count = retry_policy.get("count")
                backoff = retry_policy.get("type")
                confidence = 1.0
            else:
                has_retry, retry_count = True, LOGIC_APPS_DEFAULT_RETRIES
                backoff, confidence = "exponential (Logic Apps default retry policy)", 0.7
            indexes.append(
                self._add_endpoint(
                    ParsedEndpoint(
                        method=str(inputs.get("method") or "GET").upper(),
                        host=host,
                        path_raw=raw,
                        path_normalized=path_normalized,
                        auth_type=auth_type,
                        has_retry=has_retry,
                        retry_count=retry_count,
                        backoff=backoff,
                        evidence=[self.ctx.evidence(path, raw, confidence=confidence)],
                    )
                )
            )
        return indexes

    @staticmethod
    def _is_microsoft_connection(inputs: dict) -> bool:
        connection = str(((inputs.get("host") or {}).get("connection") or {}).get("name", "")).lower()
        return any(f"['{name}']" in connection or f"/{name}" in connection for name in MICROSOFT_CONNECTIONS)

    def _parse_custom_connector(self, path: Path, resource: dict) -> None:
        properties = resource.get("properties") or {}
        swagger = properties.get("swagger") or {}
        display_name = str(properties.get("displayName") or "")
        connector_name = display_name if display_name and "[" not in display_name else path.parent.name
        security = swagger.get("securityDefinitions") or {}
        auth_type = next((value.get("type") for value in security.values() if isinstance(value, dict)), None)
        host = swagger.get("host")
        for api_path, operations in (swagger.get("paths") or {}).items():
            if not isinstance(operations, dict):
                continue
            for method, operation in operations.items():
                if method.lower() not in ("get", "post", "put", "patch", "delete") or not isinstance(
                    operation, dict
                ):
                    continue
                _, path_normalized = split_endpoint(api_path)
                endpoint_index = self._add_endpoint(
                    ParsedEndpoint(
                        method=method.upper(),
                        host=host if host and "{" not in host else None,
                        path_raw=api_path,
                        path_normalized=path_normalized,
                        auth_type=auth_type,
                        evidence=[self.ctx.evidence(path, f'"{api_path}"')],
                    )
                )
                summary = (
                    operation.get("summary") or operation.get("operationId") or f"{method.upper()} {api_path}"
                )
                self._add_use_case(
                    ParsedUseCase(
                        native_name=f"{connector_name}: {summary}",
                        content_kind="connector_action",
                        description=_strip_markdown(str(operation.get("description") or ""))[:1000] or None,
                        classification_text=f"{summary} {operation.get('operationId', '')} {api_path}",
                        chronology_names=[connector_name],
                        endpoint_indexes=[endpoint_index],
                        evidence=[self.ctx.evidence(path, f'"{api_path}"')],
                    )
                )

    # Shared helpers ------------------------------------------------------------

    def _add_use_case(self, use_case: ParsedUseCase) -> int:
        self.result.use_cases.append(use_case)
        return len(self.result.use_cases) - 1

    def _add_endpoint(self, endpoint: ParsedEndpoint) -> int:
        key = (endpoint.method, endpoint.path_normalized)
        if key in self.endpoint_index:
            existing = self.result.endpoints[self.endpoint_index[key]]
            known = {(item.file_path, item.line_start) for item in existing.evidence}
            existing.evidence.extend(
                item for item in endpoint.evidence if (item.file_path, item.line_start) not in known
            )
            return self.endpoint_index[key]
        self.result.endpoints.append(endpoint)
        self.endpoint_index[key] = len(self.result.endpoints) - 1
        return self.endpoint_index[key]

    def _add_doc(self, path: Path, title: str, text: str) -> None:
        text = text.strip()
        for start in range(0, len(text), DOC_CHUNK_SIZE):
            self.result.doc_chunks.append(
                DocChunk(file_path=self.ctx.rel(path), title=title, text=text[start : start + DOC_CHUNK_SIZE])
            )

    def _parse_readmes(self) -> None:
        for readme in sorted(self.ctx.unit_dir.rglob("*")):
            if readme.name.lower() != "readme.md" or "playbooks" in readme.parent.as_posix().lower():
                continue
            self._add_doc(readme, f"{self.result.name} - {readme.parent.name} README", self.ctx.text(readme))

    def _assign_chronology(self) -> None:
        dated_releases = [release for release in self.result.releases if release.release_date]
        for use_case in self.result.use_cases:
            names = [name.lower() for name in use_case.chronology_names if name and len(name) > 4]
            release = next(
                (
                    release
                    for release in dated_releases
                    if any(name in release.notes.lower() for name in names)
                ),
                None,
            )
            if release:
                use_case.version_added = release.version
                use_case.date_added = release.release_date
                use_case.date_source = "release_notes"
                use_case.evidence.extend(release.evidence)
            elif use_case.date_added:
                use_case.date_source = "playbook_metadata"
            elif self.result.first_release_date:
                use_case.date_added = self.result.first_release_date
                use_case.date_source = "solution_first_publish"
