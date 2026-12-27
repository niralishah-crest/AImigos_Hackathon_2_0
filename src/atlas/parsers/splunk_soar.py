"""Splunk SOAR connector (app) parser (one unit = one repository of github.com/splunk-soar-connectors).

Two layouts exist:

- Classic apps: `<app>.json` manifest at the top level (name, app_version, product_vendor,
  product_name, publisher, `configuration` asset fields, `actions[]` with action / identifier /
  description / type), `<app>_connector.py` with `_handle_<identifier>` methods (or an `actions/`
  folder with one module per action), and endpoint constants in `<app>_consts.py`.
- SOAR SDK apps: `pyproject.toml` with `[tool.soar.app]`, `src/app.py` building `App(...)`, actions
  registered with `@app.action(...)` / `app.register_action(...)` and asset fields declared with
  `AssetField(...)`.

Both share `release_notes/<version>.md` (dated by a "Released <Month DD, YYYY>" line; `unreleased.md`
is skipped) and `README.md`.

Each action becomes a `connector_action` use case (`ingest` / `on poll` -> `data_connector`;
`test connectivity` is skipped). The REST calls its handler makes are found statically (see
`soar_code`); actions whose calls cannot be resolved get an `api_endpoints_from_code` gap.
"""

import ast
import re
import tomllib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from atlas.models import (
    ContentKind,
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
from atlas.normalize.endpoints import split_endpoint
from atlas.parsers.base import ParseError, UnitContext
from atlas.parsers.release_notes import version_key
from atlas.parsers.sentinel import _licence_tier
from atlas.parsers.soar_code import PLACEHOLDER, CallSite, CodeIndex, FunctionInfo, Resolved, code_files

DOC_CHUNK_SIZE = 2000
MAX_FIELD_MAPPINGS = 200
_SDK_DECORATORS = {"action", "on_poll", "make_request"}
_MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
_RELEASED = re.compile(rf"Released\s+(?:on\s+)?({_MONTHS})\s+(\d{{1,2}}),?\s+(\d{{4}})", re.IGNORECASE)
_ANY_DATE = re.compile(rf"\b({_MONTHS})\s+(\d{{1,2}}),?\s+(\d{{4}})", re.IGNORECASE)
_ASSET_FIELD = re.compile(r"^\s*(\w+)\s*:\s*[^=\n]+=\s*AssetField\(", re.MULTILINE)
_TAG = re.compile(r"<[^>]+>")
_LICENCE_SENTENCE = re.compile(
    r"[^.\n]*\b(?:requires?|required|needs?|needed|must have)\b[^.\n]*"
    r"\b(?:licen[cs]e[sd]?|subscription|premium|entitlement)\b[^.\n]*"
    r"|[^.\n]*\b(?:licen[cs]e[sd]?|subscription|entitlement)\b[^.\n]*\b(?:requires?|required|needed)\b[^.\n]*",
    re.IGNORECASE,
)
_PAGINATION: list[tuple[str, re.Pattern[str]]] = [
    ("link header", re.compile(r"""headers\[?\.?(?:get\()?\s*["']link["']|\.links\b""", re.IGNORECASE)),
    (
        "cursor",
        re.compile(
            r"""\bcursor\b|next_?page_?token|nextToken|next_cursor|["']after["']|scroll_id|continuation""",
            re.IGNORECASE,
        ),
    ),
    ("offset", re.compile(r"""["']offset["']|\boffset\s*\+?=|["']skip["']""", re.IGNORECASE)),
    (
        "page number",
        re.compile(r"""["']page(?:_?number|No|\[number\])?["']|per_page|page_number""", re.IGNORECASE),
    ),
    ("next link", re.compile(r"""["']next["']|next_url|nextLink|next_link|next_page""", re.IGNORECASE)),
]
# Calls to the SOAR platform's own REST API (containers, artifacts, vault) are plumbing, not the vendor API.
_SOAR_PLATFORM_PATH = re.compile(
    r"^/rest/(?:container|artifact|severity|asset|app_run|playbook_run|vault\w*|system_info|note|action_run"
    r"|label|ph_user|decided_list|indicator|version|container_attachment)\b"
)
_RETRY = re.compile(r"\bRetry\(|max_retries|\bretr(?:y|ies)\b|backoff", re.IGNORECASE)
_RETRY_COUNT = re.compile(
    r"\b(?:total|max_retries|retries|retry_count|retry_limit|max_retry|max_attempts)\s*=\s*(\d+)",
    re.IGNORECASE,
)
_RETRY_CONSTANT = re.compile(r"\b([A-Z][A-Z0-9_]*(?:RETR|ATTEMPT)[A-Z0-9_]*)\b")
_BACKOFF_FACTOR = re.compile(r"backoff_factor\s*=\s*([\d.]+)")
_EXPONENTIAL = re.compile(r"\*\*\s*\(?\s*(?:attempt|retry|retries|i|count)\b|exponential", re.IGNORECASE)
_LOGS_ERRORS = re.compile(
    r"debug_print|error_print|save_progress|logger\.(?:error|exception|warning)|logging\.(?:error|exception)"
)


@dataclass
class AppAction:
    name: str
    identifier: str
    description: str
    verbose: str
    action_type: str
    evidence: Evidence
    root_names: list[str] = field(default_factory=list)
    root_path: Path | None = None


@dataclass
class AppManifest:
    name: str
    version: str | None
    description: str | None
    publisher: str | None
    vendor: str | None
    product: str | None
    path: Path
    evidence: Evidence
    config_keys: list[tuple[str, Evidence]] = field(default_factory=list)
    actions: list[AppAction] = field(default_factory=list)
    sdk: bool = False


def strip_html(text: str | None) -> str:
    return " ".join(_TAG.sub(" ", text or "").split())


class SplunkSoarAppParser:
    name = "splunk_soar_app"
    version = "0.1.0"

    def parse(self, context: UnitContext) -> ParsedIntegration:
        return _AppExtraction(context).run()


class _AppExtraction:
    def __init__(self, context: UnitContext):
        self.ctx = context
        self.endpoint_index: dict[tuple[str | None, str | None, str], int] = {}
        self.result: ParsedIntegration | None = None
        self.index: CodeIndex | None = None
        self.auth_type: str | None = None
        self.auth_evidence: Evidence | None = None

    # Entry point ---------------------------------------------------------------

    def run(self) -> ParsedIntegration:
        manifest = self._classic_manifest() or self._sdk_manifest()
        if manifest is None:
            raise ParseError(
                self.ctx.rel(self.ctx.unit_dir), "no app JSON manifest or SOAR SDK pyproject.toml"
            )
        self.index = CodeIndex(self.ctx.unit_dir, self._code_files(manifest))

        product_names = [manifest.product, self._vendor_product(manifest), manifest.name]
        self.result = ParsedIntegration(
            name=manifest.name,
            version=manifest.version,
            description=manifest.description,
            support_tier=manifest.publisher,
            raw_product_names=list(dict.fromkeys(name for name in product_names if name)),
            vendor_hint=manifest.vendor,
            evidence=[manifest.evidence],
        )
        self.auth_type, self.auth_evidence = _auth_from_config(manifest.config_keys)
        self._parse_releases()
        for action in manifest.actions:
            self._parse_action(action)
        self._parse_field_mappings()
        self._parse_readme()
        self._assign_chronology()
        return self.result

    @staticmethod
    def _vendor_product(manifest: AppManifest) -> str | None:
        if not manifest.vendor or not manifest.product:
            return None
        if manifest.product.lower().startswith(manifest.vendor.lower()):
            return manifest.product
        return f"{manifest.vendor} {manifest.product}"

    def _code_files(self, manifest: AppManifest) -> list[Path]:
        src = self.ctx.unit_dir / "src"
        if manifest.sdk and src.is_dir():
            return code_files(src)
        return code_files(self.ctx.unit_dir)

    # Classic manifest ------------------------------------------------------------

    def _classic_manifest(self) -> AppManifest | None:
        for path in sorted(self.ctx.unit_dir.glob("*.json")):
            document = self.ctx.try_json(path)
            if (
                isinstance(document, dict)
                and isinstance(document.get("actions"), list)
                and "appid" in document
            ):
                return self._manifest_from_json(path, document)
        return None

    def _manifest_from_json(self, path: Path, document: dict) -> AppManifest:
        name = str(document.get("name") or self.ctx.unit_dir.name)
        manifest = AppManifest(
            name=name,
            version=_text(document.get("app_version")),
            description=strip_html(document.get("description"))[:4000] or None,
            publisher=_text(document.get("publisher")),
            vendor=_text(document.get("product_vendor")),
            product=_text(document.get("product_name")),
            path=path,
            evidence=self.ctx.evidence(path, f'"name": "{name}"'),
        )
        configuration = document.get("configuration")
        if isinstance(configuration, dict):
            manifest.config_keys = [(key, self.ctx.evidence(path, f'"{key}"')) for key in configuration]
        for action in document["actions"]:
            if not isinstance(action, dict) or not action.get("action"):
                continue
            action_name = str(action["action"])
            identifier = str(action.get("identifier") or action_name.replace(" ", "_"))
            manifest.actions.append(
                AppAction(
                    name=action_name,
                    identifier=identifier,
                    description=strip_html(action.get("description")),
                    verbose=strip_html(action.get("verbose")),
                    action_type=str(action.get("type") or "generic"),
                    evidence=self.ctx.evidence(path, f'"action": "{action_name}"'),
                )
            )
        return manifest

    # SDK manifest ----------------------------------------------------------------

    def _sdk_manifest(self) -> AppManifest | None:
        pyproject = self.ctx.find("pyproject.toml")
        src = self.ctx.unit_dir / "src"
        if pyproject is None or not src.is_dir():
            return None
        try:
            project_toml = tomllib.loads(self.ctx.text(pyproject))
        except tomllib.TOMLDecodeError:
            return None
        if "soar" not in (project_toml.get("tool") or {}):
            return None
        project = project_toml.get("project") or {}
        files = code_files(src)
        app_kwargs, app_path, app_line = self._sdk_app_call(files)
        name = app_kwargs.get("name") or str(project.get("name") or self.ctx.unit_dir.name)
        evidence = (
            self._line_evidence(app_path, app_line)
            if app_path
            else self.ctx.evidence(pyproject, f'name = "{project.get("name", "")}"')
        )
        manifest = AppManifest(
            name=name,
            version=_text(project.get("version")),
            description=_text(project.get("description")),
            publisher=app_kwargs.get("publisher"),
            vendor=app_kwargs.get("product_vendor"),
            product=app_kwargs.get("product_name"),
            path=pyproject,
            evidence=evidence,
            sdk=True,
        )
        for path in files:
            text = self.ctx.text(path)
            for match in _ASSET_FIELD.finditer(text):
                line = text.count("\n", 0, match.start(1)) + 1
                manifest.config_keys.append((match.group(1), self._line_evidence(path, line)))
            manifest.actions.extend(self._sdk_actions(path))
        return manifest

    def _sdk_app_call(self, files: list[Path]) -> tuple[dict[str, str], Path | None, int]:
        for path in files:
            tree = _parse_python(self.ctx.text(path))
            for node in ast.walk(tree) if tree else []:
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "App":
                    return _literal_kwargs(node), path, node.lineno
        return {}, None, 0

    def _sdk_actions(self, path: Path) -> list[AppAction]:
        tree = _parse_python(self.ctx.text(path))
        if tree is None:
            return []
        actions = []
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                actions.extend(self._decorated_actions(path, node))
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "register_action"
                and node.args
                and isinstance(node.args[0], ast.Name)
            ):
                actions.append(
                    self._sdk_action(path, node.args[0].id, _literal_kwargs(node), node.lineno, None)
                )
        return actions

    def _decorated_actions(
        self, path: Path, function: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> list[AppAction]:
        actions = []
        for decorator in function.decorator_list:
            call = decorator if isinstance(decorator, ast.Call) else None
            target = call.func if call else decorator
            if not isinstance(target, ast.Attribute) or target.attr not in _SDK_DECORATORS:
                continue
            kwargs = _literal_kwargs(call) if call else {}
            if target.attr == "on_poll":
                kwargs = {"name": "on poll", "identifier": "on_poll", "action_type": "ingest", **kwargs}
            elif target.attr == "make_request":
                kwargs = {
                    "name": "make request",
                    "identifier": "make_request",
                    "action_type": "generic",
                    **kwargs,
                }
            docstring = ast.get_docstring(function) or ""
            actions.append(self._sdk_action(path, function.name, kwargs, decorator.lineno, docstring))
        return actions

    def _sdk_action(
        self, path: Path, function_name: str, kwargs: dict[str, str], line: int, docstring: str | None
    ) -> AppAction:
        return AppAction(
            name=kwargs.get("name") or function_name.replace("_", " "),
            identifier=kwargs.get("identifier") or function_name,
            description=strip_html(kwargs.get("description") or (docstring or "").split("\n\n")[0]),
            verbose=strip_html(kwargs.get("verbose")),
            action_type=kwargs.get("action_type") or "generic",
            evidence=self._line_evidence(path, line),
            root_names=[function_name],
            root_path=path,
        )

    # Actions -----------------------------------------------------------------------

    def _parse_action(self, action: AppAction) -> None:
        if action.identifier == "test_connectivity" or action.action_type == "test":
            return
        kind: ContentKind = (
            "data_connector"
            if action.action_type == "ingest" or action.identifier == "on_poll"
            else "connector_action"
        )
        description = action.description
        if action.verbose:
            description = f"{description} {action.verbose}".strip()
        use_case_index = len(self.result.use_cases)
        self.result.use_cases.append(
            ParsedUseCase(
                native_name=action.name,
                content_kind=kind,
                description=description[:1000] or None,
                classification_text=f"{action.name} {action.description}".strip(),
                chronology_names=[action.name],
                evidence=[action.evidence],
            )
        )
        roots = self._handler_roots(action)
        visits = self.index.walk(roots) if roots else []
        functions = _unique_functions([function for function, _ in visits])
        sites = self.index.rest_calls(visits)
        pagination = self._pagination(functions) or self._wrapper_pagination(sites)
        indexes: list[int] = []
        unresolved = 0
        for site in sites:
            usable = [item for item in site.endpoints if _usable(item.text)]
            if usable and all(_is_platform_call(item.text) for item in usable):
                continue
            unresolved += not usable
            indexes.extend(self._add_endpoint(site, item, pagination) for item in usable)
        use_case = self.result.use_cases[use_case_index]
        use_case.endpoint_indexes = sorted(set(indexes))
        if not indexes:
            self._add_gap(action, roots, functions, sites, unresolved, use_case_index)

    def _handler_roots(self, action: AppAction) -> list[FunctionInfo]:
        roots: list[FunctionInfo] = []
        if action.root_names:
            for name in action.root_names:
                roots.extend(self.index.lookup(name, action.root_path))
            return _unique_functions(roots)
        identifier = action.identifier
        for name in (f"_handle_{identifier}", f"handle_{identifier}", f"_{identifier}", identifier):
            roots.extend(self.index.functions.get(name, []))
        roots.extend(self._dispatched(identifier))
        for path in self.index.trees:
            if "actions" in path.parent.name.lower() and (
                path.stem == identifier or path.stem.endswith(f"_{identifier}")
            ):
                roots.extend(self.index.functions_in(path))
        return _unique_functions(roots)

    def _dispatched(self, identifier: str) -> list[FunctionInfo]:
        """Methods called from `handle_action` branches such as `if action_id == "list_users":`."""
        found: list[FunctionInfo] = []
        for name in ("handle_action", "_handle_action"):
            for function in self.index.functions.get(name, []):
                for node in ast.walk(function.node):
                    if isinstance(node, ast.If) and _compares_to(node.test, identifier):
                        for statement in node.body:
                            for call in (c for c in ast.walk(statement) if isinstance(c, ast.Call)):
                                callee = call.func.attr if isinstance(call.func, ast.Attribute) else None
                                if isinstance(call.func, ast.Name):
                                    callee = call.func.id
                                if callee:
                                    found.extend(self.index.lookup(callee, function.path))
                    elif isinstance(node, ast.Dict):
                        for key, value in zip(node.keys, node.values, strict=True):
                            if isinstance(key, ast.Constant) and key.value == identifier:
                                callee = (
                                    value.attr
                                    if isinstance(value, ast.Attribute)
                                    else getattr(value, "id", None)
                                )
                                if callee:
                                    found.extend(self.index.lookup(callee, function.path))
        return found

    def _add_gap(
        self,
        action: AppAction,
        roots: list[FunctionInfo],
        functions: list[FunctionInfo],
        sites: list[CallSite],
        unresolved: int,
        use_case_index: int,
    ) -> None:
        if not roots:
            reason = "no handler function was found"
            files = sorted({self.ctx.rel(path) for path in self.index.trees})
        elif not sites:
            reason = "the handler makes no recognisable REST call (it may use a vendor SDK client)"
            files = sorted({self.ctx.rel(function.path) for function in functions})
        else:
            reason = f"{unresolved} REST call(s) have endpoints that could not be resolved statically"
            files = sorted({self.ctx.rel(function.path) for function in functions})
        self.result.gaps.append(
            ExtractionGap(
                kind="api_endpoints_from_code",
                detail=(
                    f"Action '{action.name}' ({action.identifier}): {reason}; "
                    "extract API calls, auth, pagination, retry."
                ),
                files=files[:20],
                use_case_index=use_case_index,
            )
        )

    # Endpoints -----------------------------------------------------------------------

    def _add_endpoint(self, site: CallSite, item: Resolved, pagination: tuple[str, Evidence] | None) -> int:
        host, path_normalized = split_endpoint(item.text)
        evidence = [self._line_evidence(site.path, site.line)]
        evidence.extend(self._line_evidence(source.path, source.line) for source in item.sources)
        key = (site.method, host, path_normalized)
        if key in self.endpoint_index:
            existing = self.result.endpoints[self.endpoint_index[key]]
            known = {(entry.file_path, entry.line_start) for entry in existing.evidence}
            existing.evidence.extend(
                entry for entry in evidence if (entry.file_path, entry.line_start) not in known
            )
            if pagination and not existing.pagination:
                existing.pagination = pagination[0]
            return self.endpoint_index[key]

        resilience = self._resilience(site)
        if pagination:
            evidence.append(pagination[1])
        endpoint = ParsedEndpoint(
            method=site.method,
            host=host,
            path_raw=item.text,
            path_normalized=path_normalized,
            auth_type=self.auth_type,
            pagination=pagination[0] if pagination else None,
            evidence=evidence,
            **resilience,
        )
        self.result.endpoints.append(endpoint)
        self.endpoint_index[key] = len(self.result.endpoints) - 1
        return self.endpoint_index[key]

    def _pagination(self, functions: list[FunctionInfo]) -> tuple[str, Evidence] | None:
        for label, pattern in _PAGINATION:
            for function in functions:
                source = self.index.source(function)
                match = pattern.search(source)
                if match:
                    line = function.node.lineno + source.count("\n", 0, match.start())
                    return label, self._line_evidence(function.path, line, confidence=0.8)
        return None

    def _wrapper_pagination(self, sites: list[CallSite]) -> tuple[str, Evidence] | None:
        """Calls through a paging helper (`paged_request`, `_paginator`) are paginated."""
        for site in sites:
            if re.search(r"pag(?:ed|inat)", site.callee, re.IGNORECASE):
                return f"paginated ({site.callee})", self._line_evidence(site.path, site.line, confidence=0.8)
        return None

    def _resilience(self, site: CallSite) -> dict:
        functions = (
            self.index.reachable(site.wrappers, include_rest=True, max_depth=2) if site.wrappers else []
        )
        wrapper_text = "\n".join(self.index.source(function) for function in functions)
        text = wrapper_text or self.index.source(site.caller)
        has_retry = bool(_RETRY.search(text))
        rate_limit = [
            note
            for note, present in (
                ("handles HTTP 429", re.search(r"\b429\b", text)),
                ("honours Retry-After header", re.search(r"retry-after", text, re.IGNORECASE)),
            )
            if present
        ]
        return {
            "has_retry": has_retry,
            "retry_count": self._retry_count(text) if has_retry else None,
            "backoff": _backoff(text) if has_retry else None,
            "rate_limit_handling": "; ".join(rate_limit) or None,
            "logs_errors": bool(
                _LOGS_ERRORS.search(text) or _LOGS_ERRORS.search(self.index.source(site.caller))
            ),
        }

    def _retry_count(self, text: str) -> int | None:
        match = _RETRY_COUNT.search(text)
        if match:
            return int(match.group(1))
        for name in _RETRY_CONSTANT.findall(text):
            constant = self.index.constant(name, None)
            if constant and constant.value.isdigit():
                return int(constant.value)
        return None

    # Field mappings, releases, docs ----------------------------------------------------

    def _parse_field_mappings(self) -> None:
        seen: set[tuple[str, str]] = set()
        for source, target, function, line in self.index.cef_mappings():
            if (source, target) in seen or len(seen) >= MAX_FIELD_MAPPINGS:
                continue
            seen.add((source, target))
            self.result.field_mappings.append(
                ParsedFieldMapping(
                    src_field=source,
                    dst_field=target,
                    target_schema="CEF",
                    context=f"SOAR artifact cef built in {function.name}",
                    evidence=[self._line_evidence(function.path, line)],
                )
            )

    def _parse_releases(self) -> None:
        folder = self.ctx.find("release_notes")
        if folder is None or not folder.is_dir():
            return
        for path in folder.glob("*.md"):
            if not re.fullmatch(r"\d+(?:\.\d+)+", path.stem):
                continue
            text = self.ctx.text(path)
            match = _RELEASED.search(text) or _ANY_DATE.search(text)
            release_date = _parse_long_date(*match.groups()) if match else None
            anchor = "Version" if "Version" in text else None
            notes = "\n".join(
                line.strip()
                for line in text.splitlines()
                if line.strip() and not line.strip().startswith("**")
            )
            self.result.releases.append(
                ParsedRelease(
                    version=path.stem,
                    release_date=release_date,
                    notes=notes[:4000],
                    evidence=[self.ctx.evidence(path, anchor) if anchor else self._line_evidence(path, 1)],
                )
            )
        self.result.releases.sort(key=lambda release: version_key(release.version))
        dated = sorted(release.release_date for release in self.result.releases if release.release_date)
        if dated:
            self.result.first_release_date, self.result.last_release_date = dated[0], dated[-1]

    def _parse_readme(self) -> None:
        readme = self.ctx.find("README.md")
        if readme is None or not readme.is_file():
            return
        text = self.ctx.text(readme)
        cleaned = re.sub(r"[ \t]+", " ", _TAG.sub(" ", text)).strip()
        for start in range(0, len(cleaned), DOC_CHUNK_SIZE):
            self.result.doc_chunks.append(
                DocChunk(
                    file_path=self.ctx.rel(readme),
                    title=f"{self.result.name} README",
                    text=cleaned[start : start + DOC_CHUNK_SIZE],
                )
            )
        self._parse_licences(readme, text)

    def _parse_licences(self, readme: Path, text: str) -> None:
        seen: set[str] = set()
        for match in _LICENCE_SENTENCE.finditer(text):
            sentence = strip_html(match.group(0)).strip(" *-#|")
            lowered = sentence.lower()
            if not sentence or "apache" in lowered or "copyright" in lowered or lowered in seen:
                continue
            seen.add(lowered)
            self.result.licences.append(
                ParsedLicence(
                    requirement=sentence[:300],
                    tier=_licence_tier(sentence),
                    evidence=[self.ctx.evidence(readme, match.group(0).strip()[:80])],
                )
            )
            if len(seen) >= 5:
                return

    def _assign_chronology(self) -> None:
        for use_case in self.result.use_cases:
            mention = _first_mention(self.result.releases, use_case.native_name)
            if mention is None:
                continue
            release, line_text = mention
            use_case.version_added = release.version
            use_case.date_added = release.release_date
            use_case.date_source = "release_notes"
            path = self.ctx.repo_root / release.evidence[0].file_path
            use_case.evidence.append(self.ctx.evidence(path, line_text))

    # Helpers -----------------------------------------------------------------------

    def _line_evidence(self, path: Path, line: int, confidence: float = 1.0) -> Evidence:
        lines = self.ctx.text(path).splitlines()
        quote = lines[line - 1].strip()[:500] if 0 < line <= len(lines) else None
        return Evidence(
            file_path=self.ctx.rel(path), line_start=line, line_end=line, quote=quote, confidence=confidence
        )


# Module helpers -----------------------------------------------------------------------


def _text(value: object) -> str | None:
    return str(value).strip() or None if value is not None else None


def _parse_python(text: str) -> ast.Module | None:
    try:
        return ast.parse(text)
    except SyntaxError:
        return None


def _literal_kwargs(call: ast.Call) -> dict[str, str]:
    values = {}
    for keyword in call.keywords:
        if keyword.arg is None:
            continue
        value = keyword.value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            values[keyword.arg] = value.value
        elif isinstance(value, ast.JoinedStr) and all(
            isinstance(part, ast.Constant) for part in value.values
        ):
            values[keyword.arg] = "".join(str(part.value) for part in value.values)
    return values


def _compares_to(test: ast.expr, identifier: str) -> bool:
    for node in ast.walk(test):
        if isinstance(node, ast.Compare):
            for operand in [node.left, *node.comparators]:
                if isinstance(operand, ast.Constant) and operand.value == identifier:
                    return True
    return False


def _unique_functions(functions: list[FunctionInfo]) -> list[FunctionInfo]:
    seen: dict[tuple[Path, int], FunctionInfo] = {}
    for function in functions:
        seen.setdefault((function.path, function.node.lineno), function)
    return list(seen.values())


def _usable(text: str) -> bool:
    if not text or any(character.isspace() for character in text) or "\x00" in text:
        return False
    if not re.fullmatch(r"[\w\-./{}:?=&%,~+@$]+", text):
        return False
    _, path = split_endpoint(text)
    literal_segments = [
        segment for segment in path.split("/") if segment and segment not in ("{param}", "{id}")
    ]
    return bool(literal_segments) and (
        "/" in text.replace(PLACEHOLDER, "") or text.lower().startswith(("http://", "https://"))
    )


def _auth_from_config(keys: list[tuple[str, Evidence]]) -> tuple[str | None, Evidence | None]:
    """Auth type implied by the asset configuration fields (client_id/secret, api_key, username/password)."""
    lowered = [(key.lower().replace("-", "_"), evidence) for key, evidence in keys]

    def first(pattern: str) -> Evidence | None:
        return next((evidence for key, evidence in lowered if re.search(pattern, key)), None)

    if (evidence := first(r"client_secret")) and first(r"client_id"):
        return "OAuth2", evidence
    if evidence := first(r"api_?key|apikey|api_?token|access_?key|auth_?token|^token$|secret_?key|api_id"):
        return "APIKey", evidence
    if (evidence := first(r"password")) and first(r"user"):
        return "Basic", evidence
    return None, None


def _backoff(text: str) -> str | None:
    factor = _BACKOFF_FACTOR.search(text)
    if factor:
        return f"exponential (backoff_factor={factor.group(1)})"
    if _EXPONENTIAL.search(text):
        return "exponential"
    if "sleep(" in text:
        return "fixed delay (sleep between attempts)"
    return None


def _parse_long_date(month: str, day: str, year: str) -> str | None:
    try:
        return datetime.strptime(f"{month} {day} {year}", "%B %d %Y").date().isoformat()
    except ValueError:
        return None


def _first_mention(releases: list[ParsedRelease], action_name: str) -> tuple[ParsedRelease, str] | None:
    """Earliest release naming the action (quoted 'get user' first, then as a bounded phrase), with
    the notes line that names it."""
    name = re.escape(action_name.lower())
    quoted = re.compile(rf"""['"`]{name}['"`]""")
    bounded = re.compile(rf"(?<![\w-]){name}(?![\w-])(?!\s+(?!actions?\b)[a-z])")
    for pattern in (quoted, bounded):
        for release in releases:
            for line in release.notes.splitlines():
                if pattern.search(line.lower()):
                    return release, line.strip()
    return None


def _is_platform_call(text: str) -> bool:
    host, path = split_endpoint(text)
    return host is None and bool(_SOAR_PLATFORM_PATH.match(path))
