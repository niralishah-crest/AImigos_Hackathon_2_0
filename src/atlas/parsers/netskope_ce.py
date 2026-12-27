"""Netskope Cloud Exchange plugin parser (one unit = one plugin folder of ta_cloud_exchange_plugins).

Unit layout:

    <plugin>/manifest.json   name, id, version, description, module (CTE / CRE / URE / CLS / ITSM;
                             missing on older plugins, then inferred from the `netskope.integrations.<x>`
                             import), configuration[] (base URL, API key, client id/secret, ...),
                             push_supported, minimum_version, type (older CRE plugins: ["user"], ["host"])
    <plugin>/main.py         the plugin class: pull() / push() (Threat Exchange), fetch_records() /
                             fetch_scores() (Risk Exchange v1), get_entities() / fetch_records(entity) /
                             update_records() (Risk Exchange v2, "_ztre" folders), get_actions() +
                             execute_action(s)() (actions), validate()
    <plugin>/utils/*.py      API helper (requests wrapper with retries / 429 handling) and constants
                             (endpoint paths, page sizes, `*_MAPPING` entity field mappings)
    <plugin>/lib/            vendored third-party libraries: ignored
    <plugin>/CHANGELOG.md    "# 1.2.0" headings followed by "## Added" / "## Changed" bullet lists
    <plugin>/README.md, docs/README.md (rare)

Use cases: pull of indicators -> data_connector (threat intelligence); pulled entities / records
(users, hosts, devices, applications, scores) -> data_connector; each get_actions() action (and
push without actions) -> connector_action; CLS push -> "Forward Netskope logs"; ITSM tasks -> tickets.
HTTP calls are found with `ast` (see atlas.parsers.python_calls) and linked to use cases through the
functions reachable from the entry point (or from the `if action.value == "<value>"` branch).
"""

import ast
import re
from pathlib import Path

from atlas.models import (
    DocChunk,
    Evidence,
    ExtractionGap,
    ParsedEndpoint,
    ParsedFieldMapping,
    ParsedIntegration,
    ParsedRelease,
    ParsedUseCase,
)
from atlas.normalize.endpoints import normalise_auth_type, split_endpoint
from atlas.parsers.base import ParseError, UnitContext
from atlas.parsers.python_calls import (
    ELSE_PREFIX,
    CallSite,
    Function,
    PythonIndex,
    SourceFile,
    called_name,
    has_literal_path,
)
from atlas.parsers.release_notes import parse_date, version_key

DOC_CHUNK_SIZE = 2000
TARGET_SCHEMA = "Netskope CE"
IGNORED_DIRS = {"lib", "libs", "vendor", "vendored", "tests", "test", "__pycache__"}
FOLDER_SUFFIXES = ("_cte", "_cre", "_ure", "_ztre", "_cls", "_itsm", "_edm", "_plugin")
MODULE_LABELS = {
    "CTE": "Cloud Threat Exchange (CTE)",
    "CRE": "Cloud Risk Exchange (CRE)",
    "URE": "User Risk Exchange (URE)",
    "ZTRE": "Cloud Risk Exchange (CRE)",
    "CLS": "Cloud Log Shipper (CLS)",
    "ITSM": "Cloud Ticket Orchestrator (ITSM)",
    "EDM": "Exact Data Match (EDM)",
}
_IMPORT_MODULES = {"cte": "CTE", "cre": "CRE", "crev2": "CRE", "cls": "CLS", "itsm": "ITSM", "edm": "EDM"}
NO_ACTION_VALUES = {"generate", "no_action", "noaction"}
ACTION_ENTRY_POINTS = ("execute_action", "execute_actions")
RECORD_CLASSES = {"Indicator", "Record"}
_VERSION_HEADING = re.compile(r"^#{1,3}\s*\[?v?(?P<version>\d+(?:\.\d+)+(?:-[\w.]+)?)\]?(?P<rest>.*)$")
_DATE_IN_TEXT = re.compile(r"\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/-]\d{1,2}[/-]\d{4}")
_MARKDOWN_HEADING = re.compile(r"^(#{1,4})\s+(.*)$")
_NON_WORD = re.compile(r"[^a-z0-9]+")


class NetskopeCePluginParser:
    name = "netskope_ce_plugin"
    version = "0.1.0"

    def parse(self, context: UnitContext) -> ParsedIntegration:
        return _PluginExtraction(context).run()


def _strip_markdown(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    return re.sub(r"\s+", " ", text.replace("**", "")).strip()


def _normalised(text: str) -> str:
    return " " + _NON_WORD.sub(" ", text.lower()).strip() + " "


def _unique_names(names: list[str]) -> list[str]:
    """Drop empty and case-insensitive duplicate names, keeping the first spelling."""
    unique: dict[str, str] = {}
    for name in names:
        if name and name.lower() not in unique:
            unique[name.lower()] = name
    return list(unique.values())


def _is_empty_value(value: ast.expr | None) -> bool:
    if value is None or isinstance(value, ast.Constant):
        return True
    if isinstance(value, ast.List | ast.Tuple | ast.Set):
        return not value.elts
    return isinstance(value, ast.Dict) and not value.keys


def product_from_folder(folder: str) -> str:
    """`crowdstrike_ztre` -> `crowdstrike`, `armis_centrix_ztre` -> `armis centrix`."""
    name = folder.lower()
    for suffix in FOLDER_SUFFIXES:
        name = name.removesuffix(suffix)
    return name.replace("_", " ").strip()


class _PluginExtraction:
    def __init__(self, context: UnitContext):
        self.ctx = context
        self.endpoint_keys: dict[tuple[str | None, str], int] = {}
        self.site_endpoint: dict[int, int] = {}  # id(CallSite) -> endpoint index
        self.result: ParsedIntegration | None = None
        self.index: PythonIndex | None = None
        self.code_files: list[str] = []
        self.manifest_path: Path | None = None
        self.added_lines: dict[str, list[tuple[int, str]]] = {}
        self.changelog_lines: list[str] = []
        self.changelog_rel = ""

    # Plugin --------------------------------------------------------------------

    def run(self) -> ParsedIntegration:
        self.manifest_path = self.ctx.find("manifest.json")
        if self.manifest_path is None or not self.manifest_path.is_file():
            raise ParseError(self.ctx.unit_dir.name, "manifest.json is missing")
        manifest = self.ctx.try_json(self.manifest_path)
        if not isinstance(manifest, dict) or not manifest.get("name"):
            raise ParseError(self.ctx.rel(self.manifest_path), "manifest has no name")

        name = str(manifest["name"]).strip()
        failed = self._load_code()
        module = self._module(manifest)
        self.module_label = MODULE_LABELS.get(module or "", module or "Cloud Exchange")
        description = _strip_markdown(str(manifest.get("description") or ""))
        full_description = f"{description} (Netskope Cloud Exchange module: {self.module_label})".strip()
        folder_product = product_from_folder(self.ctx.unit_dir.name)
        # Several plugins share a vendor name ("CrowdStrike" for CTE, CRE and ZTRE); the module tells them apart.
        short_module = MODULE_LABELS.get(module or "", "").rsplit("(", 1)[-1].rstrip(")") or module
        display_name = f"{name} ({short_module})" if short_module and short_module not in name else name
        self.result = ParsedIntegration(
            name=display_name,
            version=str(manifest.get("version")) if manifest.get("version") else None,
            description=full_description[:4000],
            support_tier=str(manifest.get("publisher") or manifest.get("support") or "Netskope"),
            raw_product_names=_unique_names([name, folder_product.title()]),
            vendor_hint=name,
            evidence=[self.ctx.evidence(self.manifest_path, '"name"')],
        )
        self.product = name
        self.auth_type = self._auth_type(manifest)
        if description:
            self._add_doc(self.manifest_path, f"{name} plugin ({self.module_label})", full_description)

        self._parse_changelog()
        if self.index is not None:
            self._build_endpoints()
            self._build_use_cases(manifest, module)
            self._parse_field_mappings()
        if failed:
            self._regex_fallback(failed)
        self._parse_readmes()
        self._assign_versions()
        dated = sorted(release.release_date for release in self.result.releases if release.release_date)
        if dated:
            self.result.first_release_date, self.result.last_release_date = dated[0], dated[-1]
        return self.result

    def _load_code(self) -> list[str]:
        triples = []
        for path in sorted(
            self.ctx.unit_dir.rglob("*.py"), key=lambda item: (item.name != "main.py", str(item))
        ):
            relative_parts = path.relative_to(self.ctx.unit_dir).parts[:-1]
            if any(part.lower() in IGNORED_DIRS for part in relative_parts):
                continue
            triples.append((path, self.ctx.rel(path), self.ctx.text(path)))
        self.code_files = [rel for _, rel, _ in triples if not rel.endswith("__init__.py")]
        if not triples:
            return []
        self.index, failed = PythonIndex.load(triples)
        if not self.index.files:
            self.index = None
        return failed

    def _module(self, manifest: dict) -> str | None:
        module = manifest.get("module")
        if isinstance(module, str) and module.strip():
            return module.strip().upper()
        for rel in self.code_files:
            match = re.search(r"netskope\.integrations\.(\w+)\.", self.ctx.text(self.ctx.repo_root / rel))
            if match and match.group(1) in _IMPORT_MODULES:
                return _IMPORT_MODULES[match.group(1)]
        return None

    def _auth_type(self, manifest: dict) -> str | None:
        keys = {
            str(param.get("key", "")).lower()
            for param in manifest.get("configuration") or []
            if isinstance(param, dict)
        }
        code = "\n".join(self.ctx.text(self.ctx.repo_root / rel) for rel in self.code_files)
        if any("client_id" in key for key in keys) and any("secret" in key for key in keys):
            return normalise_auth_type("OAuth2")
        if re.search(r"HTTPBasicAuth|\bauth\s*=\s*\(|[\"']Basic ", code):
            return normalise_auth_type("Basic")
        if any(
            re.search(
                r"api_?key|token|access_key|app_key|key_id|key_secret|secret_key|api_?id|api_?secret|password",
                key,
            )
            for key in keys
        ):
            return normalise_auth_type("Bearer" if re.search(r"[\"']Bearer ", code) else "APIKey")
        return None

    # Endpoints -----------------------------------------------------------------

    def _build_endpoints(self) -> None:
        for site in self.index.call_sites():
            self.site_endpoint[id(site)] = self._add_endpoint(site)

    def _add_endpoint(self, site: CallSite) -> int:
        url = site.url
        host, path_normalized = split_endpoint(re.sub(r"\{([^{}]*)\}", r"{{\1}}", url))
        evidence = self._site_evidence(site)
        key = (site.method, path_normalized)
        if key in self.endpoint_keys:
            existing = self.result.endpoints[self.endpoint_keys[key]]
            known = {(item.file_path, item.line_start) for item in existing.evidence}
            existing.evidence.extend(
                item for item in evidence if (item.file_path, item.line_start) not in known
            )
            return self.endpoint_keys[key]
        retry = self.index.retry_info(site)
        self.result.endpoints.append(
            ParsedEndpoint(
                method=site.method,
                host=host,
                path_raw=url,
                path_normalized=path_normalized,
                auth_type=self.auth_type,
                pagination=self._pagination(site),
                rate_limit_handling=retry.rate_limit_handling,
                has_retry=retry.has_retry,
                retry_count=retry.retry_count,
                backoff=retry.backoff,
                logs_errors=retry.logs_errors,
                evidence=evidence,
            )
        )
        self.endpoint_keys[key] = len(self.result.endpoints) - 1
        return self.endpoint_keys[key]

    def _site_evidence(self, site: CallSite) -> list[Evidence]:
        chunks = [
            chunk for chunk in re.split(r"\{[^{}]*\}", site.url) if has_literal_path(chunk) or "/" in chunk
        ]
        needle = max(chunks, key=len) if chunks else site.url
        function = site.function
        source, line = self.index.locate(needle, function.file, function.node.lineno, site.call.lineno + 3)
        evidence = [self._line_evidence(source, line)]
        if (source.rel, line) != (function.file.rel, site.call.lineno):
            evidence.append(self._line_evidence(function.file, site.call.lineno, confidence=0.9))
        return evidence

    @staticmethod
    def _line_evidence(source: SourceFile, line: int, confidence: float = 1.0) -> Evidence:
        lines = source.lines
        quote = lines[line - 1].strip()[:500] if 0 < line <= len(lines) else None
        return Evidence(
            file_path=source.rel, line_start=line, line_end=line, quote=quote, confidence=confidence
        )

    @staticmethod
    def _pagination(site: CallSite) -> str | None:
        loops = [
            node
            for node in ast.walk(site.function.node)
            if isinstance(node, ast.While | ast.For) and site.call in ast.walk(node)
        ]
        if not loops:
            return None
        source = site.function.source()
        if re.search(r"\boffset\b", source, re.IGNORECASE):
            return "Offset"
        if re.search(
            r"rel=\\?[\"']?next|\blinks?\b[^\n]*next|headers\.get\([\"']link", source, re.IGNORECASE
        ):
            return "LinkHeader"
        if re.search(
            r"next_?page_?token|page_?token|cursor|\bafter\b|[\"']next[\"']|next_?link|scroll",
            source,
            re.IGNORECASE,
        ):
            return "Cursor"
        if re.search(r"\bpage(_?number|_?num|_?no)?\b|[\"']page[\"']|pageNumber", source, re.IGNORECASE):
            return "Page"
        return None

    def _endpoints_for(self, function_names: set[str]) -> list[int]:
        indexes = [
            self.site_endpoint[id(site)]
            for site in self.index.call_sites()
            if site.function.name in function_names and id(site) in self.site_endpoint
        ]
        return sorted(set(indexes))

    # Use cases -----------------------------------------------------------------

    def _build_use_cases(self, manifest: dict, module: str | None) -> None:
        functions = self.index.functions
        push_enabled = manifest.get("push_supported") is not False
        if module == "CTE" or (module is None and "pull" in functions and self._mentions("Indicator")):
            if self._implemented("pull"):
                self._indicator_pull(manifest)
            if push_enabled:
                self._actions(entry_points=("push", *ACTION_ENTRY_POINTS), share_indicators=True)
        elif module == "CLS":
            self._log_shipping()
        elif module == "ITSM":
            self._ticketing()
        else:
            if "get_entities" in functions:
                self._entities()
            elif self._implemented("fetch_records") or self._implemented("fetch_scores"):
                self._records(manifest)
            elif self._implemented("pull"):
                self._indicator_pull(manifest)
            self._actions(entry_points=ACTION_ENTRY_POINTS, share_indicators=False)

    def _implemented(self, name: str) -> bool:
        """False for missing methods and stubs (`return []`, `pass`, `raise NotImplementedError`)."""
        function = self.index.function(name)
        if function is None:
            return False
        body = [
            statement
            for statement in function.node.body
            if not (isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant))
        ]
        if len(body) != 1:
            return bool(body)
        statement = body[0]
        if isinstance(statement, ast.Pass | ast.Raise):
            return False
        if isinstance(statement, ast.Return):
            return not _is_empty_value(statement.value)
        return True

    def _mentions(self, word: str) -> bool:
        return any(re.search(rf"\b{word}\b", source.text) for source in self.index.files)

    def _def_evidence(self, name: str) -> list[Evidence]:
        function = self.index.function(name)
        if function is None:
            return [self.ctx.evidence(self.manifest_path, '"name"')]
        return [self._line_evidence(function.file, function.node.lineno)]

    def _add_use_case(self, use_case: ParsedUseCase, roots: list[str] | None, entry: str) -> int:
        self.result.use_cases.append(use_case)
        position = len(self.result.use_cases) - 1
        if roots is not None:
            use_case.endpoint_indexes = self._endpoints_for(self.index.reachable(roots, exclude={"validate"}))
        if not use_case.endpoint_indexes and roots is not None:
            self.result.gaps.append(
                ExtractionGap(
                    kind="api_endpoints_from_code",
                    detail=(
                        f"{self.module_label} use case '{use_case.native_name}' ({entry}): API calls could not "
                        "be resolved statically; extract endpoints, auth, pagination and retry behaviour."
                    ),
                    files=self.code_files,
                    use_case_index=position,
                )
            )
        return position

    def _indicator_pull(self, manifest: dict) -> None:
        roots = [name for name in ("pull", "_pull") if name in self.index.functions]
        sources = self._config_options(manifest, "indicator_source_page")
        detail = f" Sources: {', '.join(sources)}." if sources else ""
        self._add_use_case(
            ParsedUseCase(
                native_name="Pull indicators",
                content_kind="data_connector",
                description=f"{self.module_label}: pull threat intelligence indicators (IoCs) from {self.product}.{detail}",
                classification_text=f"Pull threat intelligence indicators (IoCs) from {self.product}",
                chronology_names=[],
                evidence=self._def_evidence("pull"),
            ),
            roots,
            "pull()",
        )

    @staticmethod
    def _config_options(manifest: dict, key: str) -> list[str]:
        for param in manifest.get("configuration") or []:
            if isinstance(param, dict) and param.get("key") == key:
                return [
                    str(choice.get("key"))
                    for choice in param.get("choices") or []
                    if isinstance(choice, dict)
                ]
        return []

    def _records(self, manifest: dict) -> None:
        """Risk Exchange v1: fetch_records() + fetch_scores() for users or hosts."""
        record_types = [str(item).lower() for item in manifest.get("type") or [] if item]
        if not record_types:
            fetch = self.index.function("fetch_records")
            source = fetch.source().lower() if fetch else ""
            record_types = ["host"] if source.count("host") > source.count("user") else ["user"]
        roots = [name for name in ("fetch_records", "fetch_scores") if self._implemented(name)]
        for record_type in record_types:
            noun = (
                "users" if record_type == "user" else "hosts" if record_type == "host" else f"{record_type}s"
            )
            self._add_use_case(
                ParsedUseCase(
                    native_name=f"Fetch {noun}",
                    content_kind="data_connector",
                    description=f"{self.module_label}: ingest {noun} and their risk scores from {self.product}.",
                    classification_text=f"Ingest {noun} and {record_type} risk scores from {self.product}",
                    chronology_names=[noun],
                    evidence=self._def_evidence("fetch_records"),
                ),
                roots,
                "fetch_records()",
            )

    def _entities(self) -> None:
        """Risk Exchange v2: one use case per Entity(name=...) returned by get_entities()."""
        get_entities = self.index.function("get_entities")
        entities = self._entity_definitions(get_entities) if get_entities else []
        roots = [name for name in ("fetch_records", "update_records") if name in self.index.functions]
        branches = self._branches(roots)
        for entity_name, fields, line in entities:
            scored = [field for field in fields if re.search(r"score|rating|risk", field, re.IGNORECASE)]
            what = f"{entity_name} records" + (" with risk scores" if scored else "")
            noun = entity_name.lower()
            entity_roots = self._branch_roots(
                branches, entity_name, roots, [entity[0] for entity in entities]
            )
            field_text = f" Fields: {', '.join(fields[:25])}." if fields else ""
            self._add_use_case(
                ParsedUseCase(
                    native_name=f"Fetch {entity_name}",
                    content_kind="data_connector",
                    description=f"{self.module_label}: ingest {what} from {self.product}.{field_text}"[:1000],
                    classification_text=f"Ingest {noun} inventory"
                    + (" and risk scores" if scored else "")
                    + f" from {self.product}",
                    chronology_names=[entity_name],
                    evidence=[self._line_evidence(get_entities.file, line)],
                ),
                entity_roots,
                "fetch_records()",
            )

    def _entity_definitions(self, function: Function) -> list[tuple[str, list[str], int]]:
        entities = []
        for call in ast.walk(function.node):
            if not isinstance(call, ast.Call) or called_name(call) != "Entity":
                continue
            name_node = next((item.value for item in call.keywords if item.arg == "name"), None)
            name = self.index.literal(name_node, function, call.lineno)
            if not name:
                continue
            fields = []
            for child in ast.walk(call):
                if isinstance(child, ast.Call) and called_name(child) == "EntityField":
                    field_node = next((item.value for item in child.keywords if item.arg == "name"), None)
                    field_name = self.index.literal(field_node, function, child.lineno)
                    if field_name:
                        fields.append(field_name)
            entities.append((name, fields, name_node.lineno))
        return entities

    def _branches(self, entry_points: list[str] | tuple[str, ...]) -> dict[str, set[str]]:
        """Literal -> handler functions, from `if x == "<literal>"` tests in code reachable from the entry points."""
        branches: dict[str, set[str]] = {}
        for name in sorted(self.index.reachable(entry_points, exclude={"validate"})):
            for function in self.index.functions.get(name, []):
                for literal, targets in self.index.branch_targets(function).items():
                    branches.setdefault(literal, set()).update(targets)
        return branches

    @staticmethod
    def _branch_roots(
        branches: dict[str, set[str]], value: str, entry_points: list[str], others: list[str]
    ) -> list[str] | None:
        """Functions handling `value`; all entry points when it is the only value; None if unknown.

        `others` are the sibling values: the `else:` of `if v == "<other>"` handles `value` too.
        """
        if branches.get(value.lower()):
            return sorted(branches[value.lower()])
        for other in others:
            targets = branches.get(ELSE_PREFIX + other.lower())
            if other.lower() != value.lower() and targets and other.lower() not in NO_ACTION_VALUES:
                return sorted(targets)
        if len(others) <= 1:
            return list(entry_points)
        return None

    def _actions(self, entry_points: tuple[str, ...], share_indicators: bool) -> None:
        present = [name for name in entry_points if name in self.index.functions]
        actions = self._action_definitions()
        real_actions = [
            action
            for action in actions
            if action[1].lower() not in NO_ACTION_VALUES
            and not re.fullmatch(r"no actions?", action[0], re.IGNORECASE)
        ]
        if not real_actions and share_indicators and self._implemented("push"):
            real_actions = [("Share indicators", "push", None)]
        if not real_actions or not present:
            return
        branches = self._branches(present)
        for label, value, evidence in real_actions:
            roots = self._branch_roots(branches, value, present, [action[1] for action in real_actions])
            unresolved = roots is None
            if unresolved:
                roots = []  # recorded as a gap below
            text = (
                f"{label}. Share threat indicators (IoCs) with {self.product}" if share_indicators else label
            )
            self._add_use_case(
                ParsedUseCase(
                    native_name=label,
                    content_kind="connector_action",
                    description=f"{self.module_label} action '{label}' (value '{value}') on {self.product}.",
                    classification_text=text,
                    chronology_names=[label],
                    evidence=[evidence] if evidence else self._def_evidence("push"),
                ),
                roots,
                f"action '{value}' in {'/'.join(present)}()",
            )

    def _action_definitions(self) -> list[tuple[str, str, Evidence | None]]:
        function = self.index.function("get_actions")
        if function is None:
            return []
        actions: list[tuple[str, str, Evidence | None]] = []
        for call in ast.walk(function.node):
            if not isinstance(call, ast.Call) or called_name(call) not in {"ActionWithoutParams", "Action"}:
                continue
            keywords = {item.arg: item.value for item in call.keywords}
            label = self.index.literal(keywords.get("label"), function, call.lineno)
            value = self.index.literal(keywords.get("value"), function, call.lineno)
            if label and value is not None:
                node = keywords["label"]
                actions.append((label, value, self._line_evidence(function.file, node.lineno)))
            elif isinstance(keywords.get("label"), ast.Subscript):
                actions.extend(self._actions_from_label_dict(keywords["label"]))
        return list({(label, value): (label, value, evidence) for label, value, evidence in actions}.values())

    def _actions_from_label_dict(self, node: ast.Subscript) -> list[tuple[str, str, Evidence | None]]:
        """`ActionWithoutParams(label=CONST.ACTION_LABELS[value], value=value) for value in ...`."""
        resolved = self.index.dict_value(node.value)
        if resolved is None:
            return []
        mapping, source = resolved
        actions = []
        for key_node, value_node in zip(mapping.keys, mapping.values, strict=True):
            value = self.index.literal(key_node) if key_node is not None else None
            label = self.index.literal(value_node)
            if value and label:
                actions.append((label, value, self._line_evidence(source, value_node.lineno)))
        return actions

    def _log_shipping(self) -> None:
        roots = [name for name in ("push", "transform") if name in self.index.functions]
        self._add_use_case(
            ParsedUseCase(
                native_name=f"Forward logs to {self.product}",
                content_kind="connector_action",
                description=f"{self.module_label}: ship Netskope alerts, events and logs to {self.product}.",
                classification_text=f"Forward Netskope logs and events to {self.product}",
                chronology_names=["push"],
                evidence=self._def_evidence("push"),
            ),
            roots or None,
            "push()",
        )

    def _ticketing(self) -> None:
        for method, label in (
            ("create_task", "Create ticket"),
            ("update_task", "Update ticket"),
            ("sync_states", "Sync ticket states"),
        ):
            if method not in self.index.functions:
                continue
            self._add_use_case(
                ParsedUseCase(
                    native_name=f"{label} in {self.product}",
                    content_kind="connector_action",
                    description=f"{self.module_label}: {label.lower()} in {self.product}.",
                    classification_text=f"{label} in {self.product}",
                    chronology_names=[label],
                    evidence=self._def_evidence(method),
                ),
                [method],
                f"{method}()",
            )

    # Field mappings ------------------------------------------------------------

    def _parse_field_mappings(self) -> None:
        seen: set[tuple[str, str, str | None]] = set()
        for name, (value, source) in self.index.constants.items():
            if "MAPPING" in name.upper() and isinstance(value, ast.Dict):
                self._dict_mapping(name, value, source, seen)
        for function in self.index.all_functions():
            for call in ast.walk(function.node):
                if isinstance(call, ast.Call) and called_name(call) in RECORD_CLASSES:
                    self._constructor_mapping(function, call, seen)

    def _dict_mapping(self, name: str, mapping: ast.Dict, source: SourceFile, seen: set) -> None:
        """`{"Host ID": {"key": "device_id", "transformation": ...}}` entity field mapping constants."""
        for key_node, value_node in zip(mapping.keys, mapping.values, strict=True):
            dst = self.index.literal(key_node) if key_node is not None else None
            if not dst or not isinstance(value_node, ast.Dict):
                continue
            spec = {
                self.index.literal(inner_key): inner_value
                for inner_key, inner_value in zip(value_node.keys, value_node.values, strict=True)
                if inner_key is not None
            }
            src = self.index.literal(spec.get("key") or spec.get("api_key"))
            if not src:
                continue
            transform = self.index.literal(spec.get("transformation"))
            self._add_mapping(src, dst, transform, name, source, key_node.lineno, seen)

    def _constructor_mapping(self, function: Function, call: ast.Call, seen: set) -> None:
        """`Indicator(value=ioc.get("sha256"), severity=...)`: vendor key -> CE model field."""
        target = called_name(call)
        for keyword in call.keywords:
            if not keyword.arg:
                continue
            src = self._vendor_key(keyword.value, function, keyword.value.lineno)
            if src:
                self._add_mapping(
                    src,
                    f"{target}.{keyword.arg}",
                    None,
                    f"{target} in {function.name}()",
                    function.file,
                    keyword.value.lineno,
                    seen,
                )

    def _vendor_key(self, node: ast.expr, function: Function, line: int, depth: int = 0) -> str | None:
        if depth > 2:
            return None
        for child in ast.walk(node):
            key_node = None
            if (
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)
                and child.func.attr == "get"
            ):
                key_node = child.args[0] if child.args else None
            elif isinstance(child, ast.Subscript):
                key_node = child.slice
            if isinstance(key_node, ast.Constant) and isinstance(key_node.value, str):
                return key_node.value
        if isinstance(node, ast.Name) and node.id in function.assigns:
            candidates = [value for number, value in function.assigns[node.id] if number <= line]
            if candidates:
                return self._vendor_key(candidates[-1], function, line, depth + 1)
        return None

    def _add_mapping(
        self,
        src: str,
        dst: str,
        transform: str | None,
        context: str,
        source: SourceFile,
        line: int,
        seen: set,
    ) -> None:
        key = (src, dst, context)
        if key in seen:
            return
        seen.add(key)
        self.result.field_mappings.append(
            ParsedFieldMapping(
                src_field=src,
                dst_field=dst,
                target_schema=TARGET_SCHEMA,
                transform=transform,
                context=context,
                evidence=[self._line_evidence(source, line)],
            )
        )

    # Fallback ------------------------------------------------------------------

    def _regex_fallback(self, failed: list[str]) -> None:
        """Files `ast` cannot parse: take URL-looking string assignments, unlinked, and record a gap."""
        pattern = re.compile(
            r"(\w*(?:url|endpoint|path)\w*)\s*=\s*f?[\"']([^\"']*/[A-Za-z][^\"']*)[\"']", re.IGNORECASE
        )
        for rel in failed:
            path = self.ctx.repo_root / rel
            for number, line in enumerate(self.ctx.text(path).splitlines(), start=1):
                match = pattern.search(line)
                if not match:
                    continue
                url = match.group(2)
                host, path_normalized = split_endpoint(re.sub(r"\{([^{}]*)\}", r"{{\1}}", url))
                if (None, path_normalized) in self.endpoint_keys:
                    continue
                self.result.endpoints.append(
                    ParsedEndpoint(
                        method=None,
                        host=host,
                        path_raw=url,
                        path_normalized=path_normalized,
                        auth_type=self.auth_type,
                        evidence=[
                            Evidence(
                                file_path=rel,
                                line_start=number,
                                line_end=number,
                                quote=line.strip()[:500],
                                confidence=0.6,
                            )
                        ],
                    )
                )
                self.endpoint_keys[(None, path_normalized)] = len(self.result.endpoints) - 1
        self.result.gaps.append(
            ExtractionGap(
                kind="api_endpoints_from_code",
                detail="Python files could not be parsed; extract use cases and API calls (method, path, auth, retry).",
                files=failed,
            )
        )

    # Changelog, docs, chronology -----------------------------------------------

    def _parse_changelog(self) -> None:
        path = self.ctx.find("CHANGELOG.md")
        if path is None or not path.is_file():
            return
        self.changelog_rel = self.ctx.rel(path)
        lines = self.ctx.text(path).splitlines()
        entries: list[tuple[str, str, int, list[tuple[int, str, bool]]]] = []
        in_added = False
        for number, raw in enumerate(lines, start=1):
            line = raw.strip()
            match = _VERSION_HEADING.match(line)
            if match:
                entries.append((match.group("version"), match.group("rest").strip(), number, []))
                in_added = False
            elif entries and line:
                if line.startswith("#"):
                    in_added = line.lstrip("# ").lower().startswith("added")
                entries[-1][3].append((number, line, in_added))
        for version, rest, number, body in entries:
            date_match = _DATE_IN_TEXT.search(rest)
            notes = " ".join(
                [rest.strip(" ()-"), *(text.lstrip("#- ").strip() for _, text, _ in body)]
            ).strip()
            self.added_lines[version] = [
                (line, text) for line, text, added in body if added and not text.startswith("#")
            ]
            self.result.releases.append(
                ParsedRelease(
                    version=version,
                    release_date=parse_date(date_match.group(0)) if date_match else None,
                    notes=notes[:4000],
                    evidence=[self._changelog_evidence(lines, number)],
                )
            )
        self.result.releases.sort(key=lambda release: version_key(release.version))
        self.changelog_lines = lines

    def _changelog_evidence(self, lines: list[str], number: int) -> Evidence:
        return Evidence(
            file_path=self.changelog_rel,
            line_start=number,
            line_end=number,
            quote=lines[number - 1].strip()[:500],
        )

    def _assign_versions(self) -> None:
        """Version of the earliest "Added" changelog line naming the use case; data connectors fall back
        to the initial release."""
        releases = self.result.releases
        if not releases:
            return
        initial = releases[0] if "initial release" in releases[0].notes.lower() else None
        for use_case in self.result.use_cases:
            names = [
                _normalised(name)
                for name in [use_case.native_name, *use_case.chronology_names]
                if name and len(name) > 4
            ]
            found = self._first_added(names)
            if found is None and use_case.content_kind == "data_connector" and initial is not None:
                found = (initial, initial.evidence[0])
            if found is None:
                continue
            release, evidence = found
            use_case.version_added = release.version
            if release.release_date:
                use_case.date_added = release.release_date
                use_case.date_source = "release_notes"
            use_case.evidence.append(evidence)

    def _first_added(self, names: list[str]) -> tuple[ParsedRelease, Evidence] | None:
        for release in self.result.releases:
            for line, text in self.added_lines.get(release.version, []):
                if any(name in _normalised(text) for name in names):
                    return release, self._changelog_evidence(self.changelog_lines, line)
        return None

    def _parse_readmes(self) -> None:
        for path in sorted(self.ctx.unit_dir.rglob("*.md")):
            relative_parts = path.relative_to(self.ctx.unit_dir).parts
            if path.name.lower() == "changelog.md" or any(
                part.lower() in IGNORED_DIRS for part in relative_parts[:-1]
            ):
                continue
            for title, text in _markdown_sections(self.ctx.text(path)):
                self._add_doc(path, f"{self.result.name} - {title}", text)

    def _add_doc(self, path: Path, title: str, text: str) -> None:
        text = text.strip()
        for start in range(0, len(text), DOC_CHUNK_SIZE):
            self.result.doc_chunks.append(
                DocChunk(file_path=self.ctx.rel(path), title=title, text=text[start : start + DOC_CHUNK_SIZE])
            )


def _markdown_sections(markdown: str) -> list[tuple[str, str]]:
    """Split a README at level 1-2 headings; returns (title, text) pairs with non-empty text."""
    sections: list[tuple[str, list[str]]] = [("README", [])]
    for line in markdown.splitlines():
        match = _MARKDOWN_HEADING.match(line)
        if match and len(match.group(1)) <= 2:
            sections.append((match.group(2).strip(), []))
        else:
            sections[-1][1].append(line)
    result = []
    for title, body in sections:
        text = "\n".join(body).strip()
        if text:
            result.append((title, text))
    return result
