"""Static (AST) analysis of Splunk SOAR app code: constants, functions and REST call sites.

Used by the Splunk SOAR parser. Nothing is imported or executed; Python files are parsed with `ast`.

- Module-level string/int constants are collected from every code file (`OKTA_USERS = "/users"`,
  `BASE = "/api"; USERS = BASE + "/users"`), so endpoint expressions can be resolved to literals.
- A "REST call" is a call to a function whose name looks like an HTTP wrapper (`_make_rest_call`,
  `_make_rest_call_helper_oauth2`, `wapi_request`, ...) or a verb on an HTTP client
  (`requests.get`, `self._session.post`, `httpx.request`). Its endpoint argument is resolved through
  string literals, f-strings, `+`, `%`, `.format()`, local assignments and constants. Unknown pieces
  become `{param}`.
- Functions reachable from an action handler are found by following calls by name (same file
  preferred), without descending into the HTTP wrappers themselves.
"""

import ast
import itertools
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

PLACEHOLDER = "{param}"
_SENTINEL = "\x00"
HTTP_VERBS = {"get", "post", "put", "patch", "delete", "head", "options"}
_REST_FUNCTION = re.compile(
    r"rest_call|make_request|make_call|api_call|call_api|_request$|^request_|http_request|_rest$",
    re.IGNORECASE,
)
_HTTP_CLIENT = re.compile(r"^(requests|httpx|_?session|_?http|_?http_client|_?client|_?rest_client)$")
_ENDPOINT_PARAMS = (
    "endpoint",
    "url",
    "uri",
    "path",
    "api_endpoint",
    "endpoint_url",
    "api_path",
    "end_point",
    "api_url",
    "request_url",
    "url_path",
    "resource",
)
_SKIP_DESCENT = {
    "__init__",
    "handle_action",
    "_handle_action",
    "initialize",
    "finalize",
    "main",
    "login",
    "logout",
    "_logout",
    "close",
}
_EXCLUDED_DIRS = {"tests", "test", "wheels", "__pycache__", ".venv", "venv", "test_params", "node_modules"}
_MAX_CANDIDATES = 6
_MAX_DEPTH = 5


@dataclass(frozen=True)
class Constant:
    value: str
    path: Path
    line: int


@dataclass
class FunctionInfo:
    name: str
    path: Path
    node: ast.FunctionDef | ast.AsyncFunctionDef
    class_name: str | None = None

    @property
    def params(self) -> list[str]:
        args = [arg.arg for arg in [*self.node.args.posonlyargs, *self.node.args.args]]
        return args[1:] if args and args[0] in ("self", "cls") else args

    def default_for(self, param: str) -> ast.expr | None:
        arguments = self.node.args
        positional = [*arguments.posonlyargs, *arguments.args]
        offset = len(positional) - len(arguments.defaults)
        for index, arg in enumerate(positional):
            if arg.arg == param and index >= offset:
                return arguments.defaults[index - offset]
        for arg, default in zip(arguments.kwonlyargs, arguments.kw_defaults, strict=True):
            if arg.arg == param:
                return default
        return None


@dataclass(frozen=True)
class Resolved:
    """A resolved string template and the constant definitions it was built from."""

    text: str
    sources: tuple[Constant, ...] = ()


@dataclass
class CallSite:
    path: Path
    line: int
    callee: str
    caller: FunctionInfo
    endpoints: list[Resolved]
    method: str | None
    wrappers: list[FunctionInfo] = field(default_factory=list)


def code_files(root: Path) -> list[Path]:
    return sorted(
        path
        for path in root.rglob("*.py")
        if not _EXCLUDED_DIRS.intersection(part.lower() for part in path.relative_to(root).parts[:-1])
    )


def callee_name(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None


def _receiver_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def is_rest_name(name: str) -> bool:
    return bool(_REST_FUNCTION.search(name))


class CodeIndex:
    """Functions and constants of every code file below `root`."""

    def __init__(self, root: Path, files: list[Path] | None = None):
        self.root = root
        self.files = files if files is not None else code_files(root)
        self.texts: dict[Path, list[str]] = {}
        self.trees: dict[Path, ast.Module] = {}
        self.functions: dict[str, list[FunctionInfo]] = {}
        self.constants: dict[str, list[Constant]] = {}
        for path in self.files:
            self._load(path)
        self._collect_constants()

    # Loading -------------------------------------------------------------------

    def _load(self, path: Path) -> None:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        try:
            tree = ast.parse(text, filename=str(path))
        except SyntaxError as error:
            logger.warning("Skipping unparseable Python %s: %s", path, error)
            return
        self.texts[path] = text.splitlines()
        self.trees[path] = tree
        self._collect_functions(path, tree, None)

    def _collect_functions(self, path: Path, node: ast.AST, class_name: str | None) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                self._collect_functions(path, child, child.name)
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                info = FunctionInfo(child.name, path, child, class_name)
                self.functions.setdefault(child.name, []).append(info)
                self._collect_functions(path, child, class_name)

    def _collect_constants(self) -> None:
        pending: list[tuple[str, ast.expr, Path, int]] = []
        for path, tree in self.trees.items():
            for statement in tree.body:
                target, value = _simple_assignment(statement)
                if target is None or value is None:
                    continue
                if isinstance(value, ast.Constant) and isinstance(value.value, str | int | float):
                    if not isinstance(value.value, bool):
                        self._add_constant(target, str(value.value), path, statement.lineno)
                else:
                    pending.append((target, value, path, statement.lineno))
        for _ in range(2):  # constants built from other constants, possibly defined later
            for target, value, path, line in pending:
                if any(constant.path == path for constant in self.constants.get(target, [])):
                    continue
                if not isinstance(value, ast.JoinedStr | ast.BinOp | ast.Call):
                    continue
                candidates = self.resolve(value, None, path)
                if len(candidates) == 1 and _has_literal(candidates[0].text):
                    self._add_constant(target, candidates[0].text, path, line)

    def _add_constant(self, name: str, value: str, path: Path, line: int) -> None:
        self.constants.setdefault(name, []).append(Constant(value, path, line))

    # Lookups -------------------------------------------------------------------

    def line(self, path: Path, number: int) -> str:
        lines = self.texts.get(path, [])
        return lines[number - 1].strip()[:500] if 0 < number <= len(lines) else ""

    def source(self, function: FunctionInfo) -> str:
        lines = self.texts.get(function.path, [])
        return "\n".join(lines[function.node.lineno - 1 : function.node.end_lineno or function.node.lineno])

    def constant(self, name: str, path: Path | None) -> Constant | None:
        candidates = self.constants.get(name, [])
        same_file = [constant for constant in candidates if constant.path == path]
        return (same_file or candidates or [None])[0]

    def lookup(self, name: str, path: Path | None) -> list[FunctionInfo]:
        """Definitions of `name`, preferring the caller's file; ambiguous names are not followed."""
        candidates = self.functions.get(name, [])
        same_file = [function for function in candidates if function.path == path]
        if same_file:
            return same_file
        return candidates if len(candidates) <= 2 else []

    def functions_in(self, path: Path) -> list[FunctionInfo]:
        return [
            function
            for functions in self.functions.values()
            for function in functions
            if function.path == path
        ]

    # Expression resolution -------------------------------------------------------

    def resolve(
        self,
        node: ast.expr | None,
        function: FunctionInfo | None,
        path: Path | None,
        bindings: dict[str, Resolved] | None = None,
        depth: int = 0,
    ) -> list[Resolved]:
        """Possible string values of `node`; unknown parts become {param}."""
        if node is None or depth > _MAX_DEPTH:
            return [Resolved(PLACEHOLDER)]
        bindings = bindings or {}
        resolve = self._resolver(function, path, bindings, depth)

        if isinstance(node, ast.Constant):
            return (
                [Resolved(str(node.value))] if isinstance(node.value, str | int) else [Resolved(PLACEHOLDER)]
            )
        if isinstance(node, ast.JoinedStr):
            return _concat([resolve(value) for value in node.values])
        if isinstance(node, ast.FormattedValue):
            return resolve(node.value)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return _concat([resolve(node.left), resolve(node.right)])
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
            return [
                Resolved(re.sub(r"%(?:\([^)]*\))?[sdif]", PLACEHOLDER, item.text), item.sources)
                for item in resolve(node.left)
            ]
        if isinstance(node, ast.Call):
            return self._resolve_call(node, resolve)
        if isinstance(node, ast.Name):
            return self._resolve_name(node.id, function, path, bindings, depth)
        if isinstance(node, ast.Attribute):
            constant = self.constant(node.attr, None) if node.attr.isupper() else None
            return [Resolved(constant.value, (constant,))] if constant else [Resolved(PLACEHOLDER)]
        return [Resolved(PLACEHOLDER)]

    def _resolver(
        self, function: FunctionInfo | None, path: Path | None, bindings: dict[str, Resolved], depth: int
    ):
        def resolve(child: ast.expr) -> list[Resolved]:
            return self.resolve(child, function, path, bindings, depth + 1)

        return resolve

    @staticmethod
    def _resolve_call(node: ast.Call, resolve) -> list[Resolved]:
        if isinstance(node.func, ast.Attribute) and node.func.attr == "format":
            return [
                Resolved(re.sub(r"\{[^{}]*\}", PLACEHOLDER, item.text), item.sources)
                for item in resolve(node.func.value)
            ]
        name = callee_name(node)
        if name == "str" and len(node.args) == 1:
            return resolve(node.args[0])
        if name in ("strip", "rstrip", "lstrip") and isinstance(node.func, ast.Attribute):
            return resolve(node.func.value)
        if name == "urljoin" and len(node.args) == 2:
            return _concat([resolve(node.args[0]), resolve(node.args[1])])
        return [Resolved(PLACEHOLDER)]

    def _resolve_name(
        self,
        name: str,
        function: FunctionInfo | None,
        path: Path | None,
        bindings: dict[str, Resolved],
        depth: int,
    ) -> list[Resolved]:
        if name in bindings:
            return [bindings[name]]
        if function is not None:
            assigned = [
                value
                for value in _local_assignments(function.node, name)
                if not any(isinstance(child, ast.Name) and child.id == name for child in ast.walk(value))
            ]
            if assigned:
                results: list[Resolved] = []
                for value in assigned:
                    results.extend(self.resolve(value, function, path, bindings, depth + 1))
                return _unique(results)
            if name in function.params:
                return [Resolved(PLACEHOLDER)]
        constant = self.constant(name, path)
        if constant:
            return [Resolved(constant.value, (constant,))]
        return [Resolved(PLACEHOLDER)]

    # Call graph ------------------------------------------------------------------

    def walk(
        self, roots: list[FunctionInfo], include_rest: bool = False, max_depth: int = 4
    ) -> list[tuple[FunctionInfo, dict[str, Resolved]]]:
        """Functions reachable from `roots` by name, with their parameters bound to the caller's
        resolved arguments (so `_paginate("/users")` resolves inside `_paginate`). HTTP wrappers are
        not entered unless include_rest."""
        seen: set[tuple[Path, int, tuple]] = set()
        visits: list[tuple[FunctionInfo, dict[str, Resolved]]] = []
        frontier: list[tuple[FunctionInfo, dict[str, Resolved], int]] = [(root, {}, 0) for root in roots]
        while frontier and len(visits) < 200:
            function, bindings, depth = frontier.pop(0)
            key = (
                function.path,
                function.node.lineno,
                tuple(sorted((k, v.text) for k, v in bindings.items())),
            )
            if key in seen:
                continue
            seen.add(key)
            visits.append((function, bindings))
            if depth >= max_depth:
                continue
            for call in _calls(function.node):
                name = callee_name(call)
                if not name or name in _SKIP_DESCENT:
                    continue
                if not include_rest and (is_rest_name(name) or self._is_http_client_call(call)):
                    continue
                for callee in self.lookup(name, function.path):
                    if callee.node is function.node:
                        continue
                    frontier.append((callee, self._bind(call, callee, function, bindings), depth + 1))
                for reference in self._function_references(call, function):
                    frontier.append((reference, {}, depth + 1))
        return visits

    def reachable(
        self, roots: list[FunctionInfo], include_rest: bool = False, max_depth: int = 4
    ) -> list[FunctionInfo]:
        unique: dict[tuple[Path, int], FunctionInfo] = {}
        for function, _ in self.walk(roots, include_rest, max_depth):
            unique.setdefault((function.path, function.node.lineno), function)
        return list(unique.values())

    def _function_references(self, call: ast.Call, function: FunctionInfo) -> list[FunctionInfo]:
        """Functions passed as arguments (`run_action(params, asset, _list_hosts_handler)`)."""
        references = []
        for argument in [*call.args, *(keyword.value for keyword in call.keywords)]:
            if isinstance(argument, ast.Name) and argument.id not in _SKIP_DESCENT:
                references.extend(self.lookup(argument.id, function.path))
        return references

    def _bind(
        self, call: ast.Call, callee: FunctionInfo, caller: FunctionInfo, bindings: dict[str, Resolved]
    ) -> dict[str, Resolved]:
        """Callee parameters whose argument resolves to a single literal-bearing string."""
        arguments: dict[str, ast.expr] = dict(zip(callee.params, call.args, strict=False))
        arguments.update(
            {keyword.arg: keyword.value for keyword in call.keywords if keyword.arg in callee.params}
        )
        bound = {}
        for param, node in arguments.items():
            if isinstance(node, ast.Starred):
                continue
            values = self.resolve(node, caller, caller.path, bindings)
            if len(values) == 1 and _has_literal(values[0].text):
                origin = Constant(values[0].text, caller.path, call.lineno)
                bound[param] = Resolved(values[0].text, (origin, *values[0].sources))
        return bound

    @staticmethod
    def _is_http_client_call(call: ast.Call) -> bool:
        if not isinstance(call.func, ast.Attribute):
            return False
        receiver = _receiver_name(call.func.value)
        return (
            (call.func.attr in HTTP_VERBS or call.func.attr == "request")
            and receiver is not None
            and bool(_HTTP_CLIENT.match(receiver))
        )

    def rest_calls(self, visits: list[tuple[FunctionInfo, dict[str, Resolved]]]) -> list[CallSite]:
        sites: list[CallSite] = []
        for function, bindings in visits:
            for call in _calls(function.node):
                site = self._call_site(function, call, bindings)
                if site:
                    sites.append(site)
        return sites

    def _call_site(
        self, function: FunctionInfo, call: ast.Call, bindings: dict[str, Resolved]
    ) -> CallSite | None:
        name = callee_name(call)
        if not name:
            return None
        if self._is_http_client_call(call):
            endpoint_node, method = self._client_call_parts(call)
            endpoints = self.resolve(endpoint_node, function, function.path, bindings)
            return CallSite(function.path, call.lineno, name, function, endpoints, method)
        if not is_rest_name(name) or name == function.name:
            return None
        wrappers = [
            wrapper for wrapper in self.lookup(name, function.path) if wrapper.node is not function.node
        ]
        endpoint_node = self._endpoint_argument(call, wrappers[0] if wrappers else None)
        if endpoint_node is None:
            return None
        endpoints = self.resolve(endpoint_node, function, function.path, bindings)
        if wrappers:
            endpoints = [self._apply_prefix(wrappers[0], item) for item in endpoints]
        method = self._call_method(call, wrappers[0] if wrappers else None, function, bindings)
        return CallSite(function.path, call.lineno, name, function, endpoints, method, wrappers)

    def _client_call_parts(self, call: ast.Call) -> tuple[ast.expr | None, str | None]:
        verb = call.func.attr if isinstance(call.func, ast.Attribute) else ""
        keywords = {keyword.arg: keyword.value for keyword in call.keywords if keyword.arg}
        if verb == "request":
            method_node = keywords.get("method") or (call.args[0] if call.args else None)
            endpoint = keywords.get("url") or (call.args[1] if len(call.args) > 1 else None)
            method = _literal(method_node)
            return endpoint, method.upper() if method and method.lower() in HTTP_VERBS else None
        endpoint = keywords.get("url") or (call.args[0] if call.args else None)
        return endpoint, verb.upper()

    @staticmethod
    def _endpoint_argument(call: ast.Call, wrapper: FunctionInfo | None) -> ast.expr | None:
        keywords = {keyword.arg: keyword.value for keyword in call.keywords if keyword.arg}
        for name in _ENDPOINT_PARAMS:
            if name in keywords:
                return keywords[name]
        if wrapper is not None:
            params = wrapper.params
            for name in _ENDPOINT_PARAMS:
                if name in params:
                    index = params.index(name)
                    return call.args[index] if index < len(call.args) else None
        return call.args[0] if call.args else None

    def _call_method(
        self,
        call: ast.Call,
        wrapper: FunctionInfo | None,
        function: FunctionInfo,
        bindings: dict[str, Resolved],
    ) -> str | None:
        keywords = {keyword.arg: keyword.value for keyword in call.keywords if keyword.arg}
        node = keywords.get("method") or keywords.get("http_method") or keywords.get("request_type")
        if node is None and wrapper is not None:
            for param in ("method", "http_method", "request_type"):
                if param in wrapper.params:
                    index = wrapper.params.index(param)
                    node = call.args[index] if index < len(call.args) else wrapper.default_for(param)
                    break
        if node is None:
            return None
        values = {item.text.lower() for item in self.resolve(node, function, function.path, bindings)}
        verbs = [value for value in values if value in HTTP_VERBS]
        return verbs[0].upper() if len(verbs) == 1 and len(values) == 1 else None

    def _apply_prefix(self, wrapper: FunctionInfo, item: Resolved) -> Resolved:
        """Prepend the path the wrapper adds before the endpoint (f"{base}/api/v1{endpoint}")."""
        if item.text.lower().startswith(("http://", "https://")) or not _has_literal(item.text):
            return item
        param = next((name for name in _ENDPOINT_PARAMS if name in wrapper.params), None)
        if param is None:
            return item
        for node in ast.walk(wrapper.node):
            if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.JoinedStr | ast.BinOp):
                continue
            if not any(isinstance(child, ast.Name) and child.id == param for child in ast.walk(node.value)):
                continue
            built = self.resolve(node.value, wrapper, wrapper.path, {param: Resolved(_SENTINEL)})
            if len(built) != 1 or _SENTINEL not in built[0].text:
                continue
            prefix = built[0].text.split(_SENTINEL, 1)[0]
            prefix = prefix.removeprefix(PLACEHOLDER)
            if prefix.startswith("/") and len(prefix) > 1 and PLACEHOLDER not in prefix:
                separator = "" if item.text.startswith("/") else "/"
                return Resolved(prefix.rstrip("/") + separator + item.text, item.sources + built[0].sources)
            return item
        return item

    # CEF mappings ----------------------------------------------------------------

    def cef_mappings(self) -> Iterator[tuple[str, str, FunctionInfo, int]]:
        """(vendor field, CEF field, function, line) from dicts built for SOAR artifacts."""
        for functions in self.functions.values():
            for function in functions:
                yield from _cef_in_function(function)


CEF_FIELDS = {
    "sourceAddress",
    "destinationAddress",
    "sourceHostName",
    "destinationHostName",
    "sourceUserName",
    "destinationUserName",
    "sourcePort",
    "destinationPort",
    "sourceMacAddress",
    "destinationMacAddress",
    "deviceAddress",
    "deviceHostname",
    "deviceExternalId",
    "deviceEventClassId",
    "fileHash",
    "fileHashMd5",
    "fileHashSha1",
    "fileHashSha256",
    "fileName",
    "filePath",
    "fileSize",
    "requestURL",
    "requestMethod",
    "emailSender",
    "fromEmail",
    "toEmail",
    "act",
    "msg",
    "suser",
    "duser",
    "src",
    "dst",
    "shost",
    "dhost",
    "startTime",
    "endTime",
    "cs1",
    "cs2",
    "cs3",
    "cs1Label",
    "cs2Label",
    "cs3Label",
}


def _cef_in_function(function: FunctionInfo) -> Iterator[tuple[str, str, FunctionInfo, int]]:
    cef_dicts: set[int] = set()
    for node in ast.walk(function.node):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
            if any("cef" in (_target_name(target) or "").lower() for target in node.targets):
                cef_dicts.add(id(node.value))
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=True):
                if isinstance(key, ast.Constant) and key.value == "cef" and isinstance(value, ast.Dict):
                    cef_dicts.add(id(value))
        elif isinstance(node, ast.keyword) and node.arg == "cef" and isinstance(node.value, ast.Dict):
            cef_dicts.add(id(node.value))
    for node in ast.walk(function.node):
        if isinstance(node, ast.Dict):
            keys = [
                key.value for key in node.keys if isinstance(key, ast.Constant) and isinstance(key.value, str)
            ]
            if id(node) not in cef_dicts and len(CEF_FIELDS.intersection(keys)) < 2:
                continue
            for key, value in zip(node.keys, node.values, strict=True):
                source = _source_field(value)
                if isinstance(key, ast.Constant) and isinstance(key.value, str) and source:
                    yield source, key.value, function, value.lineno
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if (
                not isinstance(target, ast.Subscript)
                or "cef" not in (_target_name(target.value) or "").lower()
            ):
                continue
            key = _literal(target.slice)
            source = _source_field(node.value)
            if key and source:
                yield source, key, function, node.lineno


def _target_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript):
        return _literal(node.slice)
    return None


def _source_field(node: ast.expr) -> str | None:
    """Vendor field read by `event["a"]["b"]` or `event.get("a", {}).get("b")` -> "a.b"."""
    parts: list[str] = []
    current = node
    while True:
        if isinstance(current, ast.Subscript):
            key = _literal(current.slice)
            if key is None:
                return None
            parts.append(key)
            current = current.value
        elif (
            isinstance(current, ast.Call)
            and isinstance(current.func, ast.Attribute)
            and current.func.attr == "get"
            and current.args
        ):
            key = _literal(current.args[0])
            if key is None:
                return None
            parts.append(key)
            current = current.func.value
        else:
            break
    return ".".join(reversed(parts)) or None


# Helpers -----------------------------------------------------------------------


def _calls(node: ast.AST) -> Iterator[ast.Call]:
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            yield child


def _literal(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _simple_assignment(statement: ast.stmt) -> tuple[str | None, ast.expr | None]:
    if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
        target = statement.targets[0]
        return (target.id, statement.value) if isinstance(target, ast.Name) else (None, None)
    if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
        return statement.target.id, statement.value
    return None, None


def _local_assignments(function: ast.AST, name: str) -> list[ast.expr]:
    """Values assigned to `name` in the function, including `endpoint, method = (X, "get")`."""
    values = []
    for node in ast.walk(function):
        target, value = _simple_assignment(node) if isinstance(node, ast.stmt) else (None, None)
        if target == name and value is not None:
            values.append(value)
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            values.extend(_tuple_assignment(node.targets[0], node.value, name))
    return values


def _tuple_assignment(target: ast.expr, value: ast.expr, name: str) -> list[ast.expr]:
    if not isinstance(target, ast.Tuple) or not isinstance(value, ast.Tuple):
        return []
    if len(target.elts) != len(value.elts):
        return []
    return [
        element_value
        for element, element_value in zip(target.elts, value.elts, strict=True)
        if isinstance(element, ast.Name) and element.id == name
    ]


def _concat(parts: list[list[Resolved]]) -> list[Resolved]:
    results = []
    for combination in itertools.islice(itertools.product(*parts), _MAX_CANDIDATES):
        text = "".join(item.text for item in combination)
        sources = tuple(source for item in combination for source in item.sources)
        results.append(Resolved(re.sub(r"(?:\{param\})+", PLACEHOLDER, text), sources))
    return _unique(results)


def _unique(items: list[Resolved]) -> list[Resolved]:
    seen: dict[str, Resolved] = {}
    for item in items:
        seen.setdefault(item.text, item)
    return list(seen.values())[:_MAX_CANDIDATES]


def _has_literal(text: str) -> bool:
    return bool(text.replace(PLACEHOLDER, "").strip())
