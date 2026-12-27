"""Cortex XSOAR content pack parser (one unit = one folder under Packs/ of demisto/content).

Pack layout used:
    pack_metadata.json                         name, description, support, currentVersion, created, author
    Integrations/<Name>/<Name>.yml             configuration[] (URL, credentials), script.commands[],
                                               script.isfetch / isfetchevents / isfetchassets / feed
    Integrations/<Name>/<Name>.py              HTTP calls and command dispatch (see xsoar_code)
    Playbooks/*.yml (+ *_README.md)            playbooks (TestPlaybooks/ is ignored)
    ModelingRules|AssetsModelingRules|ParsingRules/<Rule>/<Rule>.yml + .xif
                                               XDM normalisation; only the current rule version is kept
    Classifiers/classifier-mapper-*.json       incident field mappers
    ReleaseNotes/<x_y_z>.md (+ .json)          one undated file per pack version
    README.md                                  documentation

Deprecated integrations, commands and playbooks are skipped, as are generic built-in commands
(test-module, fetch-incidents, mirroring hooks). Release notes carry no dates: the pack's `created`
date is used for version 1.0.0 only, and use cases dated from it are marked `pack_first_release`.
"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from atlas.models import (
    DocChunk,
    Evidence,
    ExtractionGap,
    ParsedEndpoint,
    ParsedFieldMapping,
    ParsedIntegration,
    ParsedLicence,
    ParsedRelease,
    ParsedUseCase,
)
from atlas.normalize.endpoints import normalise_auth_type, split_endpoint
from atlas.parsers.base import ParseError, UnitContext
from atlas.parsers.release_notes import version_key
from atlas.parsers.sentinel import _licence_tier
from atlas.parsers.xsoar_code import CodeAnalysis, HttpCall, analyse_python

DOC_CHUNK_SIZE = 2000
INITIAL_VERSION = "1.0.0"
CODE_SUFFIXES = {".py", ".js", ".ps1"}
BUILTIN_COMMANDS = {
    "test-module",
    "fetch-incidents",
    "fetch-events",
    "fetch-indicators",
    "fetch-assets",
    "long-running-execution",
    "get-mapping-fields",
    "get-remote-data",
    "get-modified-remote-data",
    "update-remote-system",
    "update-remote-data",
    "iam-get-integration-configuration",
}
FETCH_COMMANDS = {
    "isfetch": ("fetch-incidents", "fetch incidents"),
    "isfetchevents": ("fetch-events", "fetch events"),
    "isfetchassets": ("fetch-assets", "fetch assets"),
}
_URL_PARAMS = {"url", "server", "server_url", "base_url", "host", "api_url", "serverurl", "baseurl"}
_PLACEHOLDER_HOST = re.compile(r"[{}<>]|example\.(com|net|org)$|^localhost$|\byour|\bxxx", re.IGNORECASE)
_RULE_FOLDERS = ("ModelingRules", "AssetsModelingRules", "ParsingRules")
_ADDED = re.compile(r"\b(added|adds|add|new|introduc\w*)\b", re.IGNORECASE)
_XIF_ASSIGNMENT = re.compile(r"^[ \t]*(?P<dst>[A-Za-z_][\w.]*)[ \t]*=(?!=)[ \t]*", re.MULTILINE)
_XIF_MODEL = re.compile(r"\[MODEL:\s*dataset\s*=\s*\"?(?P<dataset>[\w-]+)", re.IGNORECASE)
_XIF_JSON_EXTRACT = re.compile(r"json_extract\w*\s*\(\s*`?(?P<base>[\w.]+)`?\s*,\s*\"\$\.?(?P<path>[^\"]*)\"")
_XIF_IDENTIFIER = re.compile(r"`?(?<![\w.$@])(?P<name>[A-Za-z_][\w.]*)\b`?(?!\s*\()")
_XIF_KEYWORDS = {"and", "or", "not", "in", "true", "false", "null", "if", "to_string", "contains"}
_LICENCE_SENTENCE = re.compile(r"[^.]*\b(licen[cs]\w*|subscription|premium|paid)\b[^.]*", re.IGNORECASE)
_OPEN_SOURCE = re.compile(r"\b(apache|mit licen|gnu|open[- ]source|bsd)\b", re.IGNORECASE)


@dataclass
class _ReleaseLine:
    number: int
    text: str
    added: bool


@dataclass
class _ReleaseFile:
    release: ParsedRelease
    path: Path
    lines: list[_ReleaseLine]


class XsoarPackParser:
    name = "xsoar_pack"
    version = "0.1.1"

    def parse(self, context: UnitContext) -> ParsedIntegration:
        return _PackExtraction(context).run()


class _PackExtraction:
    def __init__(self, context: UnitContext):
        self.ctx = context
        self.endpoint_index: dict[tuple[str | None, str], int] = {}
        self.release_files: list[_ReleaseFile] = []
        self.integration_names: set[str] = set()
        self.result: ParsedIntegration | None = None

    # Pack ------------------------------------------------------------------------

    def run(self) -> ParsedIntegration:
        metadata_path = self.ctx.find("pack_metadata.json")
        if metadata_path is None or not metadata_path.is_file():
            raise ParseError(self.ctx.rel(self.ctx.unit_dir), "pack_metadata.json is missing")
        metadata = self.ctx.json(metadata_path)
        if not isinstance(metadata, dict):
            raise ParseError(self.ctx.rel(metadata_path), "pack_metadata.json is not an object")

        name = str(metadata.get("name") or self.ctx.unit_dir.name)
        created = str(metadata.get("created") or "")[:10] or None
        self.result = ParsedIntegration(
            name=name,
            version=metadata.get("currentVersion"),
            description=_clean(str(metadata.get("description") or ""))[:4000] or None,
            first_release_date=created,
            support_tier=metadata.get("support"),
            raw_product_names=[name],
            vendor_hint=metadata.get("author") or None,
            evidence=[self.ctx.evidence(metadata_path, '"name"')],
        )
        self._add_doc(metadata_path, f"{name} pack", self._metadata_summary(metadata))

        self._parse_release_notes(metadata_path, created)
        for path in self._integration_files():
            self._parse_integration(path)
        for path in self._files("Playbooks", "*.yml"):
            self._parse_playbook(path)
        self._parse_rules()
        for path in self._files("Classifiers", "classifier-mapper-*.json"):
            self._parse_mapper(path)
        self._parse_readmes()
        self._parse_licences(metadata_path)
        self._assign_chronology()
        return self.result

    def _metadata_summary(self, metadata: dict) -> str:
        parts = [self.result.description or ""]
        for key, label in (("categories", "Categories"), ("useCases", "Use cases"), ("keywords", "Keywords")):
            values = [str(value) for value in metadata.get(key) or [] if value]
            if values:
                parts.append(f"{label}: {', '.join(values)}.")
        parts.append(f"Support: {metadata.get('support')}. Author: {metadata.get('author')}.")
        return " ".join(part for part in parts if part)

    def _files(self, folder: str, pattern: str) -> list[Path]:
        directory = self.ctx.find(folder)
        if directory is None or not directory.is_dir():
            return []
        return sorted(directory.glob(pattern))

    # Release notes -----------------------------------------------------------------

    def _parse_release_notes(self, metadata_path: Path, created: str | None) -> None:
        for path in self._files("ReleaseNotes", "*.md"):
            version = path.stem.replace("_", ".")
            if not re.fullmatch(r"\d+(\.\d+)+", version):
                continue
            text = self.ctx.text(path)
            notes = _clean_release_text(text)
            breaking = self._breaking_changes(path.with_suffix(".json"))
            if breaking:
                notes = f"{notes} Breaking changes: {breaking}"
            first_line = next((n for n, line in enumerate(text.splitlines(), 1) if line.strip()), None)
            release = ParsedRelease(
                version=version,
                release_date=created if version == INITIAL_VERSION else None,
                notes=notes[:4000],
                evidence=[self._line_evidence(path, first_line)],
            )
            self.release_files.append(_ReleaseFile(release, path, _release_lines(text)))

        if created and not any(item.release.version == INITIAL_VERSION for item in self.release_files):
            release = ParsedRelease(
                version=INITIAL_VERSION,
                release_date=created,
                notes="Initial release (pack created).",
                evidence=[self.ctx.evidence(metadata_path, '"created"')],
            )
            self.release_files.append(_ReleaseFile(release, metadata_path, []))
        self.release_files.sort(key=lambda item: version_key(item.release.version))
        self.result.releases = [item.release for item in self.release_files]

    def _breaking_changes(self, path: Path) -> str | None:
        if not path.is_file():
            return None
        document = self.ctx.try_json(path)
        if isinstance(document, dict) and document.get("breakingChanges"):
            return _clean(str(document.get("breakingChangesNotes") or "yes"))
        return None

    # Integrations -------------------------------------------------------------------

    def _integration_files(self) -> list[Path]:
        files = []
        for path in self._files("Integrations", "**/*.yml"):
            if path.stem.endswith(("_test", "_unified")) or "test_data" in path.parts:
                continue
            files.append(path)
        return files

    def _parse_integration(self, path: Path) -> None:
        document = self.ctx.try_yaml(path)
        if not isinstance(document, dict) or not isinstance(document.get("script"), dict):
            return
        if document.get("deprecated") is True:
            return
        script = document["script"]
        display = str(document.get("display") or document.get("name") or path.stem)
        self.integration_names.add(display)
        if display not in self.result.raw_product_names:
            self.result.raw_product_names.append(display)

        commands = [
            command
            for command in script.get("commands") or []
            if isinstance(command, dict)
            and command.get("name")
            and command.get("deprecated") is not True
            and command["name"] not in BUILTIN_COMMANDS
        ]
        code_path = self._code_file(path)
        analysis = self._analyse(code_path, [*(c["name"] for c in commands), *BUILTIN_COMMANDS])
        defaults = _IntegrationDefaults(document, self.ctx.text(code_path) if code_path else "")

        first_use_case = len(self.result.use_cases)
        endpoint_count = len(self.result.endpoints)
        for flag, (command_name, label) in FETCH_COMMANDS.items():
            if script.get(flag) is True:
                self._add_fetch_use_case(
                    path, document, display, (flag, command_name, label), analysis, code_path, defaults
                )
        if script.get("feed") is True:
            self._add_feed_use_case(path, document, display, analysis, code_path, defaults)
        for command in commands:
            self._add_command_use_case(path, command, display, analysis, code_path, defaults)
        if analysis and code_path:
            for call in analysis.calls:
                self._add_endpoint_from_call(code_path, call, defaults)

        if (
            code_path
            and len(self.result.endpoints) == endpoint_count
            and not self._has_endpoints_from(code_path)
        ):
            self._add_code_gap(path, display, code_path, analysis, first_use_case)
        readme = path.parent / "README.md"
        if not readme.is_file():
            readme = None
        description = _clean(str(document.get("description") or ""))
        if description and readme is None:
            self._add_doc(path, f"{display} integration", description)

    def _code_file(self, yml_path: Path) -> Path | None:
        for suffix in (".py", ".js", ".ps1"):
            candidate = yml_path.with_suffix(suffix)
            if candidate.is_file():
                return candidate
        others = [
            file
            for file in sorted(yml_path.parent.iterdir())
            if file.suffix in CODE_SUFFIXES
            and not file.stem.endswith("_test")
            and "test" not in file.stem.lower()
        ]
        return others[0] if others else None

    def _analyse(self, code_path: Path | None, command_names: list[str]) -> CodeAnalysis | None:
        if code_path is None or code_path.suffix != ".py":
            return None
        return analyse_python(self.ctx.text(code_path), command_names)

    def _has_endpoints_from(self, code_path: Path) -> bool:
        relative = self.ctx.rel(code_path)
        return any(
            item.file_path == relative for endpoint in self.result.endpoints for item in endpoint.evidence
        )

    def _add_code_gap(
        self, path: Path, display: str, code_path: Path, analysis: CodeAnalysis | None, use_case_index: int
    ) -> None:
        modules = ", ".join(analysis.imported_modules) if analysis and analysis.imported_modules else ""
        detail = (
            f"Integration '{display}' is implemented in code; extract API calls, auth, pagination, retry."
        )
        if modules:
            detail += f" HTTP logic lives in shared module(s) not in this pack: {modules}."
        self.result.gaps.append(
            ExtractionGap(
                kind="api_endpoints_from_code",
                detail=detail,
                files=[self.ctx.rel(code_path), self.ctx.rel(path)],
                use_case_index=use_case_index if use_case_index < len(self.result.use_cases) else None,
            )
        )

    def _command_endpoints(
        self,
        analysis: CodeAnalysis | None,
        code_path: Path | None,
        command_name: str,
        defaults: "_IntegrationDefaults",
        extra_handlers: tuple[str, ...] = (),
    ) -> list[int]:
        if analysis is None or code_path is None:
            return []
        handlers = set(analysis.dispatch.get(command_name, set())) | set(extra_handlers)
        if not handlers:
            return []
        indexes = {
            self._add_endpoint_from_call(code_path, call, defaults)
            for call in analysis.reachable_calls(handlers)
        }
        return sorted(index for index in indexes if index is not None)

    def _add_command_use_case(
        self,
        path: Path,
        command: dict,
        display: str,
        analysis: CodeAnalysis | None,
        code_path: Path | None,
        defaults: "_IntegrationDefaults",
    ) -> None:
        name = str(command["name"])
        description = _clean(str(command.get("description") or ""))
        self._add_use_case(
            ParsedUseCase(
                native_name=name,
                content_kind="connector_action",
                description=description[:1000] or None,
                classification_text=f"{name.replace('-', ' ')} {description}"[:600],
                chronology_names=[name, display],
                endpoint_indexes=self._command_endpoints(analysis, code_path, name, defaults),
                evidence=[
                    self._pattern_evidence(path, rf"^\s*(-\s+)?name:\s*['\"]?{re.escape(name)}['\"]?\s*$")
                ],
            )
        )

    def _add_fetch_use_case(
        self,
        path: Path,
        document: dict,
        display: str,
        fetch: tuple[str, str, str],
        analysis: CodeAnalysis | None,
        code_path: Path | None,
        defaults: "_IntegrationDefaults",
    ) -> None:
        flag, command_name, label = fetch
        description = _clean(str(document.get("description") or ""))
        category = str(document.get("category") or "")
        handlers = ("fetch_incidents", "fetch_events") if flag != "isfetchassets" else ("fetch_assets",)
        present = tuple(name for name in handlers if analysis and name in analysis.call_graph)
        self._add_use_case(
            ParsedUseCase(
                native_name=f"{display}: {label}",
                content_kind="data_connector",
                description=description[:1000] or None,
                classification_text=f"{display} {label} {description} {category}"[:600],
                chronology_names=[display],
                endpoint_indexes=self._command_endpoints(
                    analysis, code_path, command_name, defaults, present
                ),
                evidence=[self._pattern_evidence(path, rf"^\s*{flag}:\s*true\s*$")],
            )
        )

    def _add_feed_use_case(
        self,
        path: Path,
        document: dict,
        display: str,
        analysis: CodeAnalysis | None,
        code_path: Path | None,
        defaults: "_IntegrationDefaults",
    ) -> None:
        description = _clean(str(document.get("description") or ""))
        present = tuple(
            name
            for name in ("fetch_indicators", "fetch_indicators_command")
            if analysis and name in analysis.call_graph
        )
        self._add_use_case(
            ParsedUseCase(
                native_name=f"{display}: indicator feed",
                content_kind="data_connector",
                description=description[:1000] or None,
                classification_text=f"{display} threat intelligence indicator feed IOC {description}"[:600],
                chronology_names=[display],
                endpoint_indexes=self._command_endpoints(
                    analysis, code_path, "fetch-indicators", defaults, present
                ),
                evidence=[self._pattern_evidence(path, r"^\s*feed:\s*true\s*$")],
            )
        )

    def _add_endpoint_from_call(
        self, code_path: Path, call: HttpCall, defaults: "_IntegrationDefaults"
    ) -> int | None:
        host, path_normalized = split_endpoint(call.path)
        if path_normalized in ("/", "/{param}", "/{id}"):
            return None
        return self._add_endpoint(
            ParsedEndpoint(
                method=call.method,
                host=host or defaults.host,
                path_raw=call.path,
                path_normalized=path_normalized,
                auth_type=defaults.auth_type,
                pagination=call.pagination,
                rate_limit_handling="handles HTTP 429 / Retry-After" if call.handles_rate_limit else None,
                has_retry=call.retry.has_retry,
                retry_count=call.retry.retry_count,
                backoff=call.retry.backoff,
                evidence=[self._line_evidence(code_path, line) for line in call.lines],
            )
        )

    # Playbooks -------------------------------------------------------------------------

    def _parse_playbook(self, path: Path) -> None:
        document = self.ctx.try_yaml(path)
        if (
            not isinstance(document, dict)
            or document.get("deprecated") is True
            or document.get("hidden") is True
        ):
            return
        name = str(document.get("name") or path.stem)
        if re.search(r"\btest\b", name, re.IGNORECASE):
            return
        description = _clean(str(document.get("description") or ""))
        self._add_use_case(
            ParsedUseCase(
                native_name=name,
                content_kind="playbook",
                description=description[:1000] or None,
                classification_text=f"{name} {description}"[:600],
                chronology_names=[name],
                evidence=[self._pattern_evidence(path, rf"^name:\s*['\"]?{re.escape(name)}")],
            )
        )
        readme = path.with_name(f"{path.stem}_README.md")
        if readme.is_file():
            self._add_doc(readme, f"{name} playbook", self.ctx.text(readme))

    # Modeling / parsing rules -------------------------------------------------------------

    def _parse_rules(self) -> None:
        for folder in _RULE_FOLDERS:
            documents = []
            for path in self._files(folder, "*/*.yml"):
                document = self.ctx.try_yaml(path)
                if isinstance(document, dict):
                    documents.append((path, document))
            for path, document in _current_rules(documents):
                self._parse_rule(folder, path, document)

    def _parse_rule(self, folder: str, path: Path, document: dict) -> None:
        name = str(document.get("name") or path.stem)
        xif = path.with_suffix(".xif")
        datasets = _XIF_MODEL.findall(self.ctx.text(xif)) if xif.is_file() else []
        kind = "parsing rule" if folder == "ParsingRules" else "modeling rule"
        self._add_use_case(
            ParsedUseCase(
                native_name=name,
                content_kind="parser",
                description=f"XSIAM {kind} normalising to the XDM data model"
                + (f" ({', '.join(datasets)})" if datasets else ""),
                classification_text=f"{name} normalization parser XDM {kind} {' '.join(datasets)}",
                chronology_names=[name],
                evidence=[self._pattern_evidence(path, r"^name:")],
            )
        )
        if xif.is_file() and folder != "ParsingRules":
            self._parse_xif(xif)

    def _parse_xif(self, path: Path) -> None:
        text = self.ctx.text(path)
        models = [(match.start(), match.group("dataset")) for match in _XIF_MODEL.finditer(text)]
        aliases: dict[str, str] = {}
        current_model = None
        for match in _XIF_ASSIGNMENT.finditer(text):
            model = next((name for start, name in reversed(models) if start < match.start()), None)
            if model != current_model:
                aliases, current_model = {}, model
            destination = match.group("dst")
            expression = _read_xif_expression(text, match.end())
            if not destination.startswith("xdm."):
                aliases[destination] = expression
                continue
            source = _xif_source(expression, aliases)
            if not source:
                continue
            line = text.count("\n", 0, match.start()) + 1
            simple = re.fullmatch(r"`?[\w.]+`?", expression.strip()) is not None
            self._add_mapping(
                ParsedFieldMapping(
                    src_field=source,
                    dst_field=destination,
                    target_schema="XDM",
                    transform=None if simple else re.sub(r"\s+", " ", expression)[:300],
                    context=f"Modeling rule {path.stem}" + (f" (dataset {model})" if model else ""),
                    evidence=[self._line_evidence(path, line)],
                )
            )

    # Classifier mappers ----------------------------------------------------------------

    def _parse_mapper(self, path: Path) -> None:
        document = self.ctx.try_json(path)
        if not isinstance(document, dict) or not isinstance(document.get("mapping"), dict):
            return
        mapper = str(document.get("name") or document.get("id") or path.stem)
        outgoing = "outgoing" in str(document.get("type") or "")
        schema = f"{self.result.name} API" if outgoing else "XSOAR incident"
        for block in document["mapping"].values():
            internal = (block or {}).get("internalMapping") if isinstance(block, dict) else None
            if not isinstance(internal, dict):
                continue
            for field_name, value in internal.items():
                source = _mapper_source(value)
                if not source:
                    continue
                self._add_mapping(
                    ParsedFieldMapping(
                        src_field=source,
                        dst_field=str(field_name),
                        target_schema=schema,
                        context=f"Mapper {mapper}",
                        evidence=[self.ctx.evidence(path, f'"{field_name}"', confidence=0.9)],
                    )
                )

    # Docs and licences -------------------------------------------------------------------

    def _parse_readmes(self) -> None:
        readme = self.ctx.find("README.md")
        if readme and readme.is_file():
            self._add_doc(readme, f"{self.result.name} README", self.ctx.text(readme))
        for readme in self._files("Integrations", "*/README.md"):
            self._add_doc(readme, f"{self.result.name} - {readme.parent.name} README", self.ctx.text(readme))

    def _parse_licences(self, metadata_path: Path) -> None:
        sources = [metadata_path]
        readme = self.ctx.find("README.md")
        if readme and readme.is_file():
            sources.append(readme)
        sources += self._files("Integrations", "*/*_description.md")
        seen: set[str] = set()
        for path in sources:
            for number, line in enumerate(self.ctx.text(path).splitlines(), start=1):
                if line.lstrip().startswith("#"):
                    continue
                for match in _LICENCE_SENTENCE.finditer(_clean(line).lstrip("*-> ")):
                    sentence = match.group(0).strip()
                    key = sentence.lower()
                    if len(sentence) < 15 or key in seen or _OPEN_SOURCE.search(sentence):
                        continue
                    seen.add(key)
                    self.result.licences.append(
                        ParsedLicence(
                            requirement=sentence[:300],
                            tier=_licence_tier(sentence),
                            note=f"Stated in {self.ctx.rel(path)}",
                            evidence=[self._line_evidence(path, number)],
                        )
                    )

    # Chronology ------------------------------------------------------------------------------

    def _assign_chronology(self) -> None:
        for use_case in self.result.use_cases:
            hit = self._first_added(use_case.chronology_names)
            if hit:
                release_file, line = hit
                use_case.version_added = release_file.release.version
                use_case.evidence.append(self._line_evidence(release_file.path, line.number))
            if use_case.version_added in (None, INITIAL_VERSION) and self.result.first_release_date:
                use_case.date_added = self.result.first_release_date
                use_case.date_source = "pack_first_release"

    def _first_added(self, names: list[str]) -> tuple[_ReleaseFile, _ReleaseLine] | None:
        """Earliest release line announcing one of `names` (tried in order).

        Integration display names are generic ("CrowdStrike Falcon"), so they only match a
        `New: <name>` heading; command, playbook and rule names match any "added" line.
        """
        for name in names:
            if not name or len(name) <= 4:
                continue
            if name in self.integration_names:
                pattern = re.compile(rf"^#+\s*New:\s*{re.escape(name)}\s*(\(|$)", re.IGNORECASE)
            else:
                pattern = re.compile(rf"(?<![\w-]){re.escape(name)}(?![\w-])", re.IGNORECASE)
            for release_file in self.release_files:
                line = next(
                    (line for line in release_file.lines if line.added and pattern.search(line.text)), None
                )
                if line:
                    return release_file, line
        return None

    # Shared helpers ----------------------------------------------------------------------------

    def _add_use_case(self, use_case: ParsedUseCase) -> int:
        self.result.use_cases.append(use_case)
        return len(self.result.use_cases) - 1

    def _add_endpoint(self, endpoint: ParsedEndpoint) -> int:
        key = (endpoint.method, endpoint.path_normalized)
        if key in self.endpoint_index:
            existing = self.result.endpoints[self.endpoint_index[key]]
            if existing.has_retry is None:  # another integration of the pack may state it
                existing.has_retry = endpoint.has_retry
                existing.retry_count = endpoint.retry_count
                existing.backoff = endpoint.backoff
            known = {(item.file_path, item.line_start) for item in existing.evidence}
            existing.evidence.extend(
                item for item in endpoint.evidence if (item.file_path, item.line_start) not in known
            )
            return self.endpoint_index[key]
        self.result.endpoints.append(endpoint)
        self.endpoint_index[key] = len(self.result.endpoints) - 1
        return self.endpoint_index[key]

    def _add_mapping(self, mapping: ParsedFieldMapping) -> None:
        key = (mapping.src_field, mapping.dst_field, mapping.context)
        if any((m.src_field, m.dst_field, m.context) == key for m in self.result.field_mappings):
            return
        self.result.field_mappings.append(mapping)

    def _add_doc(self, path: Path, title: str, text: str) -> None:
        text = text.strip()
        for start in range(0, len(text), DOC_CHUNK_SIZE):
            self.result.doc_chunks.append(
                DocChunk(file_path=self.ctx.rel(path), title=title, text=text[start : start + DOC_CHUNK_SIZE])
            )

    def _line_evidence(self, path: Path, line: int | None, confidence: float = 1.0) -> Evidence:
        lines = self.ctx.text(path).splitlines()
        quote = lines[line - 1].strip()[:500] if line and 0 < line <= len(lines) else None
        return Evidence(
            file_path=self.ctx.rel(path),
            line_start=line if quote is not None else None,
            line_end=line if quote is not None else None,
            quote=quote,
            confidence=confidence,
        )

    def _pattern_evidence(self, path: Path, pattern: str) -> Evidence:
        compiled = re.compile(pattern)
        for number, line in enumerate(self.ctx.text(path).splitlines(), start=1):
            if compiled.search(line):
                return self._line_evidence(path, number)
        return self._line_evidence(path, None)


class _IntegrationDefaults:
    """Facts shared by all endpoints of one integration: default host and auth type."""

    def __init__(self, document: dict, code: str):
        configuration = [param for param in document.get("configuration") or [] if isinstance(param, dict)]
        self.host = _default_host(configuration)
        self.auth_type = normalise_auth_type(_auth_type(configuration, code))


def _default_host(configuration: list[dict]) -> str | None:
    for param in configuration:
        name = str(param.get("name") or "").lower()
        default = str(param.get("defaultvalue") or "")
        if name in _URL_PARAMS and default.startswith(("http://", "https://")):
            host = urlparse(default).hostname
            if host and not _PLACEHOLDER_HOST.search(host):
                return host.lower()
    return None


def _auth_type(configuration: list[dict], code: str) -> str | None:
    names = " ".join(
        f"{param.get('name', '')} {param.get('display', '')} {param.get('displaypassword', '')}".lower()
        for param in configuration
    )
    has_client_id = re.search(r"\b(client_id|client id|app_id|application id)\b", names) is not None
    if has_client_id or "client_credentials" in code or re.search(r"oauth2?/token", code):
        return "OAuth2"
    if re.search(r"[\"']Bearer\s", code):
        return "Bearer"
    if re.search(r"api[\s_-]?key|apikey|api[\s_-]?token|\btoken\b", names):
        return "APIKey"
    credentials = [param for param in configuration if param.get("type") == 9]
    if credentials and not all(param.get("hiddenusername") for param in credentials):
        return "Basic"
    return None


def _current_rules(documents: list[tuple[Path, dict]]) -> list[tuple[Path, dict]]:
    """Rules valid on the newest platform: no `toversion`, else the highest `fromversion`."""
    current = [(path, doc) for path, doc in documents if not doc.get("toversion")]
    if current or not documents:
        return current
    newest = max(documents, key=lambda item: version_key(str(item[1].get("fromversion") or "0")))
    return [newest]


def _release_lines(text: str) -> list[_ReleaseLine]:
    """Lines of a release note, flagged when they announce something new.

    A line counts as "added" when it says so itself, sits under a `New:` heading, or is nested
    under an intro line such as "- Added the following commands:".
    """
    lines = []
    in_new_section = False
    intro_indent: int | None = None
    for number, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            in_new_section = "new:" in stripped.lower()
            intro_indent = None
            lines.append(_ReleaseLine(number, stripped, in_new_section))
            continue
        indent = len(raw.expandtabs(4)) - len(raw.expandtabs(4).lstrip())
        if intro_indent is not None and indent <= intro_indent:
            intro_indent = None
        own = _ADDED.search(stripped) is not None
        lines.append(_ReleaseLine(number, stripped, own or in_new_section or intro_indent is not None))
        if own and stripped.endswith(":"):
            intro_indent = indent
    return lines


def _read_xif_expression(text: str, start: int) -> str:
    """The expression after `x =` up to the next top-level ',' or ';' or a new `|` stage."""
    depth = 0
    quote: str | None = None
    index = start
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in "\"'`":
            quote = char
        elif char in "([":
            depth += 1
        elif char in ")]":
            depth -= 1
        elif depth <= 0 and _ends_xif_expression(text, index):
            break
        index += 1
    return text[start:index].strip()


def _ends_xif_expression(text: str, index: int) -> bool:
    if text[index] in ",;" or text.startswith("//", index):
        return True
    return text[index] == "\n" and re.match(r"\s*(\||//|\[|$)", text[index + 1 : index + 200]) is not None


def _xif_source(expression: str, aliases: dict[str, str], depth: int = 0) -> str | None:
    expression = expression.strip()
    if not expression or depth > 3:
        return None
    match = _XIF_JSON_EXTRACT.search(expression)
    if match:
        base = match.group("base")
        if base in aliases:
            base = _xif_source(aliases[base], aliases, depth + 1) or base
        path = match.group("path").strip(".")
        return f"{base}.{path}" if path else base
    without_strings = re.sub(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'", " ", expression)
    for candidate in _XIF_IDENTIFIER.finditer(without_strings):
        name = candidate.group("name")
        if name.lower() in _XIF_KEYWORDS or name.startswith(("XDM_CONST", "xdm.")) or name.isdigit():
            continue
        if name in aliases:
            return _xif_source(aliases[name], aliases, depth + 1) or name
        return name
    return None


def _mapper_source(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    if isinstance(value.get("simple"), str) and value["simple"].strip():
        return value["simple"].strip()
    complex_value = value.get("complex")
    if isinstance(complex_value, dict) and complex_value.get("root"):
        accessor = complex_value.get("accessor")
        return f"{complex_value['root']}.{accessor}" if accessor else str(complex_value["root"])
    return None


def _clean(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def _clean_release_text(text: str) -> str:
    lines = [line.strip().lstrip("#-* ").strip() for line in text.splitlines()]
    return " ".join(line for line in lines if line)
