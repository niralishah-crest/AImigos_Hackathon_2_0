"""Elastic integration package parser (one unit = one folder under packages/ of elastic/integrations).

Package layout used (everything under `_dev/` and `img/` is test data or artwork and is ignored):

    manifest.yml                         name, title, version, owner, conditions.elastic.subscription,
                                         policy_templates[].inputs[].vars (shared var defaults)
    changelog.yml                        undated releases: version + changes[].description
    data_stream/<ds>/manifest.yml        title, streams[] (input type, template_path, vars)
    data_stream/<ds>/agent/stream/*.hbs  Elastic Agent input config: httpjson (`request.url`, ...),
                                         CEL (`program:` calling request()/post_request()/...),
                                         streaming (`url:`), or non-API inputs (tcp, udp, aws-s3, ...)
    data_stream/<ds>/elasticsearch/ingest_pipeline/*.yml
                                         processors (rename/set copy_from/convert/date) = field mappings
    kibana/dashboard/*.json              dashboards -> workbook use cases
    kibana/security_rule/*.json          prebuilt detection rules -> analytic_rule use cases
    docs/README.md                       documentation chunks and vendor licence statements

Agent stream templates are Handlebars, not YAML, so they are read line by line with regexes.
Every data stream becomes one `data_connector` use case linked to the endpoints of its API streams.
"""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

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

DOC_CHUNK_SIZE = 2000
API_INPUTS = {"httpjson", "cel", "streaming"}
DEFAULT_TEMPLATE = "stream.yml.hbs"
# httpjson and CEL inputs retry failed requests by default (request/resource.retry.*).

_SUPPORT_TIERS = {"elastic": "Elastic", "partner": "Partner", "community": "Community"}
_PACKAGE_PREFIXES = ("ti_", "entityanalytics_")
_GENERIC_TITLE_WORDS = {
    "logs", "log", "events", "event", "alerts", "alert", "data", "collect", "from", "the", "and", "via",
    "api", "v2", "deprecated", "-", "of", "feed", "s", "vulnerability", "vulnerabilities", "audit", "system",
}  # fmt: skip
ECS_ROOTS = {
    "@timestamp", "agent", "as", "client", "cloud", "container", "data_stream", "destination", "device",
    "dll", "dns", "ecs", "email", "entity", "error", "event", "faas", "file", "gen_ai", "group", "host",
    "http", "interface", "labels", "log", "message", "network", "observer", "orchestrator", "organization",
    "package", "process", "registry", "related", "risk", "rule", "server", "service", "source", "span",
    "tags", "threat", "tls", "trace", "transaction", "url", "user", "user_agent", "vlan", "volume",
    "vulnerability",
}  # fmt: skip

_CEL_CALL = re.compile(r"(?<![\w.?])(request|get_request|post_request|get|post|head)\s*\(")
_CEL_METHODS = {"get_request": "GET", "get": "GET", "post_request": "POST", "post": "POST", "head": "HEAD"}
_TOKEN_PATH = re.compile(r"/oauth2?/(?:v\d+/)?token\b|/(?:access_)?token/?$", re.IGNORECASE)
_BASE_REFERENCE = re.compile(r"state\.url(?:\.trim_right\([^)]*\))?")
_VAR_REF = re.compile(r"\{\{\s*([\w.]+)\s*\}\}")
_MUSTACHE_COPY = re.compile(r"^\{\{\{?\s*([\w.@]+)\s*\}?\}\}$")
_PROCESSOR_ITEM = re.compile(r"^(\s*)-\s+(\w+):\s*$")
_OPTION = re.compile(r"^([\w.]+):\s*(\S.*)$")
_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)  # libyaml is ~10x faster on big manifests
_PATH_LITERAL = re.compile(r"\"(/[A-Za-z][\w.{}-]*(?:/[\w.{}-]+)+)/?[?\"]")
_README_LICENCE = re.compile(r"\b(subscription|licen[cs]e[sd]?|premium|trial)\b", re.IGNORECASE)


# Template helpers --------------------------------------------------------------


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _top_level_value(text: str, key: str) -> tuple[str, int] | None:
    """Value and 1-based line of a top-level `key: value` line in a Handlebars YAML template."""
    match = re.search(rf"^{re.escape(key)}:[ \t]*(\S.*)$", text, re.MULTILINE)
    if not match:
        return None
    return match.group(1).strip(), text.count("\n", 0, match.start()) + 1


def _block_lines(text: str, header: str) -> list[str]:
    """Indented lines following a top-level `header:` line."""
    match = re.search(rf"^{re.escape(header)}:\s*$", text, re.MULTILINE)
    if not match:
        return []
    lines = []
    for line in text[match.end() :].splitlines()[1:]:
        if line.strip() and not line[0].isspace() and not line.startswith("{{"):
            break
        lines.append(line)
    return lines


def _scan_balanced(text: str, start: int, limit: int = 6000) -> int:
    """Index of the parenthesis closing the one opened just before `start` (CEL strings/comments aware)."""
    depth, index, end = 1, start, min(len(text), start + limit)
    while index < end:
        char = text[index]
        if char in "\"'":
            index = _skip_string(text, index)
            continue
        if text.startswith("//", index):
            newline = text.find("\n", index)
            index = end if newline < 0 else newline
            continue
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return end


def _skip_string(text: str, index: int) -> int:
    quote, index = text[index], index + 1
    while index < len(text) and text[index] != quote and text[index] != "\n":
        index += 2 if text[index] == "\\" else 1
    return index + 1


def _split_top_level(expression: str, separator: str) -> list[tuple[int, str]]:
    """Split on `separator` outside strings and brackets; returns (offset, part) pairs."""
    parts, depth, start, index = [], 0, 0, 0
    while index < len(expression):
        char = expression[index]
        if char in "\"'":
            index = _skip_string(expression, index)
            continue
        if expression.startswith("//", index):
            newline = expression.find("\n", index)
            index = len(expression) if newline < 0 else newline
            continue
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char == separator and depth == 0:
            parts.append((start, expression[start:index]))
            start = index + 1
        index += 1
    parts.append((start, expression[start:]))
    return parts


def _string_literal(operand: str) -> str | None:
    operand = re.sub(r"//[^\n]*", "", operand).strip()
    match = re.fullmatch(r"\"((?:[^\"\\]|\\.)*)\"|'((?:[^'\\]|\\.)*)'", operand, re.DOTALL)
    if not match:
        return None
    return match.group(1) if match.group(1) is not None else match.group(2)


def _scan_processors(text: str) -> Iterator[tuple[str, dict[str, str], dict[str, int]]]:
    """Top-level ingest processors read line by line: (type, scalar options, option -> line).

    Much faster than loading the YAML and yields line numbers for evidence. Only scalar options at the
    processor's own indentation are kept; nested blocks (`on_failure`, multi-line `if`) are skipped.
    """
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if re.match(r"^processors:\s*$", line)), None)
    if start is None:
        return
    item_indent: int | None = None
    current: tuple[str, dict[str, str], dict[str, int]] | None = None
    key_indent: int | None = None
    for number, line in enumerate(lines[start + 1 :], start=start + 2):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        item = _PROCESSOR_ITEM.match(line)
        if item and (item_indent is None or indent == item_indent):
            if current:
                yield current
            item_indent, key_indent = indent, None
            current = (item.group(2), {}, {})
            continue
        if item_indent is None or indent <= item_indent:
            break
        if current is None:
            continue
        if key_indent is None:
            key_indent = indent
        option = _OPTION.match(stripped)
        if indent == key_indent and option:
            current[1][option.group(1)] = _unquote(re.sub(r"\s+#.*$", "", option.group(2)))
            current[2][option.group(1)] = number
    if current:
        yield current


def _mapping_from_processor(kind: str, config: dict[str, str]) -> tuple[str, str] | None:
    source = config.get("field")
    if not source:
        return None
    if kind in ("rename", "convert"):
        target = config.get("target_field")
    elif kind == "date":
        target = config.get("target_field") or "@timestamp"
    elif kind == "set":
        target, source = source, config.get("copy_from")
        if not isinstance(source, str):
            match = _MUSTACHE_COPY.match(str(config.get("value") or "").strip())
            source = match.group(1) if match else None
    else:
        return None
    if not isinstance(source, str) or not isinstance(target, str) or source == target:
        return None
    if source.startswith("_") or target.startswith("_") or "event.original" in (source, target):
        return None
    return source, target


def _target_schema(field: str) -> str | None:
    return "ECS" if field.split(".", 1)[0] in ECS_ROOTS else None


class ElasticPackageParser:
    name = "elastic_package"
    version = "0.1.0"

    def parse(self, context: UnitContext) -> ParsedIntegration:
        return _PackageExtraction(context).run()


class _PackageExtraction:
    def __init__(self, context: UnitContext):
        self.ctx = context
        self.endpoint_index: dict[tuple[str | None, str], int] = {}
        self.package_vars: dict[str, dict] = {}
        self.lines_cache: dict[Path, list[str]] = {}
        self.rel_cache: dict[Path, str] = {}
        self.result: ParsedIntegration | None = None

    # Package -------------------------------------------------------------------

    def run(self) -> ParsedIntegration:
        manifest_path = self.ctx.find("manifest.yml")
        if manifest_path is None or not manifest_path.is_file():
            raise ParseError(self.ctx.unit_dir.name, "manifest.yml is missing")
        manifest = self._yaml(manifest_path)
        if not isinstance(manifest, dict):
            raise ParseError(self.ctx.unit_dir.name, "manifest.yml is not a mapping")

        package = str(manifest.get("name") or self.ctx.unit_dir.name)
        title = _unquote(str(manifest.get("title") or package))
        owner = manifest.get("owner") if isinstance(manifest.get("owner"), dict) else {}
        self.package = package
        self.categories = [str(category) for category in manifest.get("categories") or []]
        self.package_vars = self._collect_vars(manifest)
        self.result = ParsedIntegration(
            name=title,
            version=str(manifest["version"]) if manifest.get("version") is not None else None,
            description=str(manifest.get("description") or "").strip() or None,
            support_tier=_SUPPORT_TIERS.get(str(owner.get("type", "")).lower(), owner.get("type")),
            raw_product_names=self._product_names(title, package),
            vendor_hint=title.split()[0] if title.split() else None,
            evidence=[self.ctx.evidence(manifest_path, "title:")],
        )
        self._parse_subscription(manifest_path, manifest)
        self._parse_changelog()
        data_stream_root = self.ctx.find("data_stream")
        if data_stream_root and data_stream_root.is_dir():
            for folder in sorted(path for path in data_stream_root.iterdir() if path.is_dir()):
                self._parse_data_stream(folder)
        self._parse_kibana()
        self._parse_readme()
        self._assign_chronology()
        return self.result

    def _product_names(self, title: str, package: str) -> list[str]:
        names = [title, package.replace("_", " ")]
        for prefix in _PACKAGE_PREFIXES:
            if package.startswith(prefix):
                names.append(package.removeprefix(prefix).replace("_", " "))
        return list(dict.fromkeys(name for name in names if name))

    def _add_product_words(self, *titles: str) -> None:
        """Vendor-led product names in data stream titles, e.g. 'CrowdStrike Falcon events' -> 'CrowdStrike Falcon'."""
        vendor = self.result.vendor_hint
        if not vendor:
            return
        known = {name.lower() for name in self.result.raw_product_names}
        pattern = re.compile(rf"\b{re.escape(vendor)}(?:\s+[A-Z0-9][\w.-]*)*")
        for title in titles:
            for match in pattern.finditer(title):
                words = match.group(0).split()
                while len(words) > 1 and words[-1].lower() in _GENERIC_TITLE_WORDS:
                    words.pop()
                candidate = " ".join(words).strip(" .,:;-")
                if candidate.lower() not in known:
                    known.add(candidate.lower())
                    self.result.raw_product_names.append(candidate)

    @staticmethod
    def _collect_vars(manifest: dict) -> dict[str, dict]:
        found: dict[str, dict] = {}
        groups = [manifest.get("vars")]
        for template in manifest.get("policy_templates") or []:
            if not isinstance(template, dict):
                continue
            groups.append(template.get("vars"))
            groups.extend(item.get("vars") for item in template.get("inputs") or [] if isinstance(item, dict))
        for group in groups:
            for var in group or []:
                if isinstance(var, dict) and var.get("name"):
                    found.setdefault(str(var["name"]), var)
        return found

    def _parse_subscription(self, path: Path, manifest: dict) -> None:
        conditions = manifest.get("conditions") if isinstance(manifest.get("conditions"), dict) else {}
        elastic = conditions.get("elastic") or manifest.get("elastic") or {}
        subscription = str((elastic or {}).get("subscription") or "").strip().lower()
        if subscription and subscription != "basic":
            self.result.licences.append(
                ParsedLicence(
                    requirement=f"Elastic {subscription} subscription",
                    tier="licensed",
                    note="Required by the package manifest (conditions.elastic.subscription).",
                    evidence=[self.ctx.evidence(path, "subscription:")],
                )
            )

    def _parse_changelog(self) -> None:
        path = self.ctx.find("changelog.yml")
        if path is None:
            return
        entries = self._yaml(path)
        text = self.ctx.text(path)
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict) or entry.get("version") is None:
                continue
            version = str(entry["version"])
            changes = [change for change in entry.get("changes") or [] if isinstance(change, dict)]
            notes = "; ".join(str(change.get("description") or "").strip() for change in changes)
            match = re.search(rf"^-\s*version:\s*[\"']?{re.escape(version)}[\"']?\s*$", text, re.MULTILINE)
            line = text.count("\n", 0, match.start()) + 1 if match else None
            self.result.releases.append(
                ParsedRelease(
                    version=version,
                    release_date=None,
                    notes=notes[:4000],
                    evidence=[self._evidence_at(path, line)],
                )
            )
        self.result.releases.sort(key=lambda release: version_key(release.version))

    # Data streams --------------------------------------------------------------

    def _parse_data_stream(self, folder: Path) -> None:
        manifest_path = folder / "manifest.yml"
        manifest = self._yaml(manifest_path) if manifest_path.is_file() else None
        if not isinstance(manifest, dict):
            return
        title = str(manifest.get("title") or folder.name).strip()
        streams = [stream for stream in manifest.get("streams") or [] if isinstance(stream, dict)]
        stream_titles = [
            re.sub(r"^DEPRECATED\s*-\s*", "", str(stream.get("title") or "")).strip() for stream in streams
        ]
        descriptions = [str(stream.get("description") or "").strip() for stream in streams]
        self._add_product_words(title, *stream_titles)

        endpoint_indexes: list[int] = []
        missing: list[str] = []
        for stream in streams:
            indexes, gap_file = self._parse_stream(folder, stream)
            endpoint_indexes.extend(indexes)
            if gap_file:
                missing.append(gap_file)

        hint = "threat intelligence" if "threat_intel" in self.categories else ""
        classification = " ".join(
            part for part in [title, *dict.fromkeys(stream_titles + descriptions), hint] if part
        )
        description = "; ".join(dict.fromkeys(part for part in descriptions if part)) or None
        use_case_index = self._add_use_case(
            ParsedUseCase(
                native_name=title,
                content_kind="data_connector",
                description=description[:1000] if description else None,
                classification_text=classification[:600],
                chronology_names=list(
                    dict.fromkeys([folder.name, folder.name.replace("_", " "), title, *stream_titles])
                ),
                endpoint_indexes=sorted(set(endpoint_indexes)),
                evidence=[self.ctx.evidence(manifest_path, "title:")],
            )
        )
        if missing and not endpoint_indexes:
            self.result.gaps.append(
                ExtractionGap(
                    kind="api_endpoints_from_code",
                    detail=f"Data stream '{folder.name}' collects from an API but no request path was "
                    "found in its agent stream template; extract API calls, auth, pagination, retry.",
                    files=sorted(set(missing)),
                    use_case_index=use_case_index,
                )
            )
        self._parse_pipelines(folder)

    def _parse_stream(self, folder: Path, stream: dict) -> tuple[list[int], str | None]:
        """Endpoints of one stream; second value is the template path when an API stream yields none."""
        input_type = str(stream.get("input") or "")
        template = folder / "agent" / "stream" / str(stream.get("template_path") or DEFAULT_TEMPLATE)
        if input_type not in API_INPUTS:
            return [], None
        if not template.is_file():
            return [], self.ctx.rel(folder / "agent" / "stream")
        variables = {**self.package_vars, **self._stream_vars(stream)}
        text = self.ctx.text(template)
        if re.search(r"^program:", text, re.MULTILINE):
            indexes = self._cel_endpoints(template, text, variables)
        else:
            indexes = self._url_endpoint(template, text, variables)
        return indexes, None if indexes else self.ctx.rel(template)

    @staticmethod
    def _stream_vars(stream: dict) -> dict[str, dict]:
        return {
            str(var["name"]): var
            for var in stream.get("vars") or []
            if isinstance(var, dict) and "name" in var
        }

    def _resolve(self, value: str, variables: dict[str, dict]) -> tuple[str, float]:
        """Substitute `{{var}}` with string defaults (or a documented example URL); returns confidence."""
        confidence = 1.0

        def replace(match: re.Match[str]) -> str:
            nonlocal confidence
            var = variables.get(match.group(1)) or {}
            default = var.get("default")
            if isinstance(default, int) and not isinstance(default, bool):
                return str(default)
            if isinstance(default, str) and default.strip():
                return default.strip().rstrip("/")
            if match.start() == 0 and not value[match.end() :].strip("/"):
                example = re.search(r"https?://[^\s`'\"<>)]+", str(var.get("description") or ""))
                if example and "<" not in example.group(0):
                    confidence = 0.8
                    return example.group(0).rstrip(".,")
            return match.group(0)

        return _VAR_REF.sub(replace, _unquote(value)), confidence

    @staticmethod
    def _real_host(host: str | None, confidence: float) -> str | None:
        """Hosts taken from documentation examples or placeholder defaults are not real API hosts."""
        if host is None or confidence < 1.0 or "example" in host or "<" in host:
            return None
        return host

    def _url_endpoint(self, path: Path, text: str, variables: dict[str, dict]) -> list[int]:
        """httpjson (`request.url`) and streaming (`url`) templates."""
        found = _top_level_value(text, "request.url") or _top_level_value(text, "url")
        if not found:
            return []
        raw_value, line = found
        raw, confidence = self._resolve(raw_value, variables)
        host, path_normalized = split_endpoint(raw)
        if path_normalized in ("/", "/{id}"):
            return []
        host = self._real_host(host, confidence)
        method_value = _top_level_value(text, "request.method")
        method = _unquote(method_value[0]).upper() if method_value else "GET"
        has_retry, retry_count, backoff = self._retry(text, variables)
        endpoint = ParsedEndpoint(
            method=method,
            host=host,
            path_raw=raw_value,
            path_normalized=path_normalized,
            auth_type=normalise_auth_type(self._auth_type(text)),
            pagination=self._httpjson_pagination(text),
            rate_limit_handling=self._rate_limit(text, variables),
            has_retry=has_retry,
            retry_count=retry_count,
            backoff=backoff,
            evidence=[self._evidence_at(path, line, confidence)],
        )
        return [self._add_endpoint(endpoint)]

    def _cel_endpoints(self, path: Path, text: str, variables: dict[str, dict]) -> list[int]:
        base_value = _top_level_value(text, "resource.url") or _top_level_value(text, "url")
        base, confidence = self._resolve(base_value[0], variables) if base_value else ("", 1.0)
        state_values = self._state_paths(text)
        has_retry, retry_count, backoff = self._retry(text, variables)
        common = {
            "auth_type": normalise_auth_type(self._auth_type(text)),
            "pagination": self._cel_pagination(text),
            "rate_limit_handling": self._rate_limit(text, variables),
            "has_retry": has_retry,
            "retry_count": retry_count,
            "backoff": backoff,
            "logs_errors": True if re.search(r"\"error\"\s*:", text) else None,
        }
        indexes = []
        for match in _CEL_CALL.finditer(text):
            close = _scan_balanced(text, match.end())
            arguments = _split_top_level(text[match.end() : close], ",")
            function = match.group(1)
            if function == "request":
                if len(arguments) < 2:
                    continue
                method = (_string_literal(arguments[0][1]) or "GET").upper()
                offset, expression = arguments[1]
            else:
                method = _CEL_METHODS[function]
                offset, expression = arguments[0]
            relative, literal_offset = self._path_from_expression(expression, state_values)
            if relative is None and _BASE_REFERENCE.fullmatch(expression.strip()):
                relative, literal_offset = "", len(expression) - len(expression.lstrip())
            if relative is None or _TOKEN_PATH.search(relative.split("?")[0]):
                continue
            raw = relative if "://" in relative else base.rstrip("/") + relative
            host, path_normalized = split_endpoint(raw)
            if path_normalized in ("/", "/{id}"):
                continue
            host = self._real_host(host, confidence if "://" not in relative else 1.0)
            line = text.count("\n", 0, match.end() + offset + literal_offset) + 1
            evidence = self._evidence_at(path, line, confidence if "://" not in relative else 1.0)
            indexes.append(
                self._add_endpoint(
                    ParsedEndpoint(
                        method=method,
                        host=host,
                        path_raw=raw,
                        path_normalized=path_normalized,
                        evidence=[evidence],
                        **common,
                    )
                )
            )
        if not indexes:
            indexes = self._cel_literal_paths(path, text, base, confidence, common)
        if not indexes and base_value:
            host, path_normalized = split_endpoint(base)
            if path_normalized not in ("/", "/{id}"):
                method = "POST" if re.search(r"(?<![\w.])post(?:_request)?\s*\(", text) else "GET"
                evidence = self._evidence_at(path, base_value[1], confidence)
                endpoint = ParsedEndpoint(
                    method=method,
                    host=self._real_host(host, confidence),
                    path_raw=base_value[0],
                    path_normalized=path_normalized,
                    evidence=[evidence],
                    **common,
                )
                indexes.append(self._add_endpoint(endpoint))
        return indexes

    def _cel_literal_paths(
        self, path: Path, text: str, base: str, confidence: float, common: dict[str, Any]
    ) -> list[int]:
        """Fallback when URLs are built away from the call (job queues, conditionals): API-like path literals."""
        indexes = []
        for match in _PATH_LITERAL.finditer(text):
            line_start = text.rfind("\n", 0, match.start()) + 1
            line_text = text[line_start : text.find("\n", match.start())]
            if line_text.lstrip().startswith(("#", "//")) or '"message"' in line_text:
                continue
            if _TOKEN_PATH.search(match.group(1)):
                continue
            host, path_normalized = split_endpoint(base.rstrip("/") + match.group(1))
            line = text.count("\n", 0, match.start()) + 1
            indexes.append(
                self._add_endpoint(
                    ParsedEndpoint(
                        method="GET",
                        host=self._real_host(host, confidence),
                        path_raw=match.group(1),
                        path_normalized=path_normalized,
                        evidence=[self._evidence_at(path, line, min(confidence, 0.7))],
                        **common,
                    )
                )
            )
        return sorted(set(indexes))

    @staticmethod
    def _state_paths(text: str) -> dict[str, str]:
        values = {}
        for line in _block_lines(text, "state"):
            match = re.match(r"^\s+(\w+):\s*[\"']?(/[^\"'\s]*)[\"']?\s*$", line)
            if match:
                values[match.group(1)] = match.group(2)
        return values

    @staticmethod
    def _path_from_expression(expression: str, state_values: dict[str, str]) -> tuple[str | None, int]:
        """Join the literal path pieces of a CEL URL expression; dynamic pieces become `{param}`."""
        pieces: list[str] = []
        first_offset = 0
        for offset, operand in _split_top_level(expression, "+"):
            literal = _string_literal(operand)
            name = operand.strip()
            if literal is None and name.startswith("state.") and name[6:] in state_values:
                literal = state_values[name[6:]]
            if literal is None:
                if pieces:
                    pieces.append("{param}")
                continue
            if not pieces:
                if not (literal.startswith("/") or "://" in literal):
                    continue
                first_offset = offset + len(operand) - len(operand.lstrip())
            if "?" in literal:
                pieces.append(literal.split("?", 1)[0])
                break
            pieces.append(literal)
        if not pieces:
            return None, 0
        return "".join(pieces), first_offset

    # Endpoint properties -------------------------------------------------------

    @staticmethod
    def _auth_type(text: str) -> str | None:
        if re.search(r"^auth\.oauth2|^\s*oauth2:|grant_type|token_url|/oauth2?/(?:v\d+/)?token", text, re.M):
            return "OAuth2"
        if re.search(r"^auth\.basic|\"Basic ", text, re.MULTILINE):
            return "Basic"
        if re.search(
            r"api[_-]?key|api[_-]?token|auth[_-]token|x-api-key|X-ApiKeys|SSWS|\"Token ", text, re.IGNORECASE
        ):
            return "APIKey"
        if "Bearer" in text:
            return "Bearer"
        return None

    @staticmethod
    def _httpjson_pagination(text: str) -> str | None:
        lines = _block_lines(text, "response.pagination")
        if not lines:
            return None
        block = "\n".join(lines)
        targets = list(dict.fromkeys(re.findall(r"target:\s*(\S+)", block)))
        summary = "httpjson response.pagination" + (f" sets {', '.join(targets)}" if targets else "")
        if "getRFC5988Link" in block:
            summary += " (RFC 5988 Link header)"
        return summary

    @staticmethod
    def _cel_pagination(text: str) -> str | None:
        if "want_more" not in text:
            return None
        kinds = [
            label
            for label, pattern in (
                ("page token", r"page_?token|pageToken|next_?page|nextCursor|\.next\b"),
                ("cursor", r"cursor"),
                ("offset", r"\boffset\b"),
                ("Link header", r"\bLink\b"),
            )
            if re.search(pattern, text)
        ]
        return "CEL want_more loop" + (f" ({', '.join(kinds)})" if kinds else "")

    def _retry(self, text: str, variables: dict[str, dict]) -> tuple[bool | None, int | None, str | None]:
        attempts = re.search(r"^(?:request\.|resource\.)?retry\.max_attempts:\s*(.+)$", text, re.MULTILINE)
        if not attempts:
            # The input may still retry by default, but the package does not say so: leave it unknown.
            return None, None, None
        value, _ = self._resolve(attempts.group(1), variables)
        count = int(value) if value.strip().isdigit() else None
        waits = {
            key: self._resolve(match.group(1), variables)[0]
            for key in ("wait_min", "wait_max")
            if (match := re.search(rf"^(?:request\.|resource\.)?retry\.{key}:\s*(.+)$", text, re.MULTILINE))
        }
        backoff = "exponential" + (
            f" ({', '.join(f'{key} {value}' for key, value in waits.items())})" if waits else ""
        )
        return (count is None or count > 0), count, backoff

    def _rate_limit(self, text: str, variables: dict[str, dict]) -> str | None:
        parts = []
        block = "\n".join(_block_lines(text, "request.rate_limit"))
        if block:
            headers = re.findall(r"Get \"([^\"]+)\"", block)
            parts.append("header-based" + (f" ({', '.join(headers)})" if headers else ""))
        for key in ("limit", "burst"):
            match = re.search(rf"^resource\.rate_limit\.{key}:\s*(.+)$", text, re.MULTILINE)
            if match:
                parts.append(f"resource.rate_limit.{key}={self._resolve(match.group(1), variables)[0]}")
        if re.search(r"\b429\b", text):
            parts.append("handles HTTP 429")
        return "; ".join(parts) or None

    # Field mappings ------------------------------------------------------------

    def _parse_pipelines(self, folder: Path) -> None:
        pipeline_dir = folder / "elasticsearch" / "ingest_pipeline"
        if not pipeline_dir.is_dir():
            return
        context = f"data_stream {folder.name}"
        seen = {(item.src_field, item.dst_field, item.context) for item in self.result.field_mappings}
        for path in sorted(pipeline_dir.iterdir()):
            if path.suffix.lower() not in (".yml", ".yaml"):
                continue
            for kind, config, lines in _scan_processors(self.ctx.text(path)):
                mapping = _mapping_from_processor(kind, config)
                if mapping is None or (*mapping, context) in seen:
                    continue
                seen.add((*mapping, context))
                source, target = mapping
                self.result.field_mappings.append(
                    ParsedFieldMapping(
                        src_field=source,
                        dst_field=target,
                        target_schema=_target_schema(target),
                        transform=kind,
                        context=context,
                        evidence=[self._evidence_at(path, lines.get("field"))],
                    )
                )

    # Kibana content ------------------------------------------------------------

    def _parse_kibana(self) -> None:
        kibana = self.ctx.find("kibana")
        if kibana is None or not kibana.is_dir():
            return
        for path in sorted((kibana / "dashboard").glob("*.json")):
            attributes = self._attributes(path)
            title = str(attributes.get("title") or path.stem)
            description = str(attributes.get("description") or "").strip()
            self._add_use_case(
                ParsedUseCase(
                    native_name=title,
                    content_kind="workbook",
                    description=description[:1000] or None,
                    classification_text=f"{title} {description}"[:600],
                    chronology_names=[title],
                    evidence=[self.ctx.evidence(path, f'"title": "{title}"')],
                )
            )
        for path in sorted((kibana / "security_rule").glob("*.json")):
            attributes = self._attributes(path)
            name = str(attributes.get("name") or path.stem)
            description = str(attributes.get("description") or "").strip()
            self._add_use_case(
                ParsedUseCase(
                    native_name=name,
                    content_kind="analytic_rule",
                    description=description[:1000] or None,
                    classification_text=name,
                    chronology_names=[name],
                    evidence=[self.ctx.evidence(path, f'"name": "{name}"')],
                )
            )

    def _attributes(self, path: Path) -> dict:
        document = self.ctx.try_json(path)
        attributes = document.get("attributes") if isinstance(document, dict) else None
        return attributes if isinstance(attributes, dict) else {}

    # README --------------------------------------------------------------------

    def _parse_readme(self) -> None:
        path = self.ctx.find("docs/README.md")
        if path is None or not path.is_file():
            return
        text = self.ctx.text(path).strip()
        for start in range(0, len(text), DOC_CHUNK_SIZE):
            self.result.doc_chunks.append(
                DocChunk(
                    file_path=self.ctx.rel(path),
                    title=f"{self.result.name} README",
                    text=text[start : start + DOC_CHUNK_SIZE],
                )
            )
        statements = 0
        for number, line in enumerate(self.ctx.text(path).splitlines(), start=1):
            stripped = line.strip()
            if (
                not stripped
                or stripped[0] in '|#{"'
                or len(stripped) > 600
                or not _README_LICENCE.search(line)
            ):
                continue
            tier = _licence_tier(stripped)
            if tier == "unknown":
                continue
            self.result.licences.append(
                ParsedLicence(
                    requirement=re.sub(r"[*`]", "", stripped)[:300],
                    tier=tier,
                    note="Vendor licence statement in docs/README.md",
                    evidence=[self._evidence_at(path, number)],
                )
            )
            statements += 1
            if statements >= 5:
                break

    # Chronology ----------------------------------------------------------------

    def _assign_chronology(self) -> None:
        releases = self.result.releases
        if not releases:
            return
        lowered = [release.notes.lower() for release in releases]
        for use_case in self.result.use_cases:
            patterns = [
                re.compile(rf"\b{re.escape(name.lower())}\b")
                for name in use_case.chronology_names
                if name and len(name) > 3
            ]
            index = next(
                (i for i, notes in enumerate(lowered) if any(pattern.search(notes) for pattern in patterns)),
                None,
            )
            if index is None and use_case.content_kind == "data_connector":
                index = 0
            if index is None:
                continue
            use_case.version_added = releases[index].version
            use_case.evidence.extend(releases[index].evidence)

    # Shared helpers ------------------------------------------------------------

    def _yaml(self, path: Path) -> Any | None:
        try:
            return yaml.load(self.ctx.text(path), Loader=_YAML_LOADER)  # noqa: S506 - safe loader
        except (OSError, yaml.YAMLError):
            return None

    def _rel(self, path: Path) -> str:
        if path not in self.rel_cache:
            self.rel_cache[path] = self.ctx.rel(path)
        return self.rel_cache[path]

    def _evidence_at(self, path: Path, line: int | None, confidence: float = 1.0) -> Evidence:
        if path not in self.lines_cache:
            self.lines_cache[path] = self.ctx.text(path).splitlines()
        lines = self.lines_cache[path]
        quote = lines[line - 1].strip()[:500] if line and 0 < line <= len(lines) else None
        return Evidence(
            file_path=self._rel(path),
            line_start=line,
            line_end=line,
            quote=quote,
            confidence=confidence,
        )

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
            existing.host = existing.host or endpoint.host
            return self.endpoint_index[key]
        self.result.endpoints.append(endpoint)
        self.endpoint_index[key] = len(self.result.endpoints) - 1
        return self.endpoint_index[key]
