"""Static analysis of Python integration code: HTTP calls, string constants and call reachability.

Used by parsers whose integrations are plain Python (Netskope CE plugins, and reusable for
XSOAR / Splunk SOAR style code). Nothing is executed; `ast` is used to

* collect module-level constants (strings, ints, dicts) across all files of a unit,
* resolve URL expressions (f-strings, concatenation, constants, local variables) into a string where
  unknown parts become `{name}` placeholders,
* find HTTP call sites: direct `requests.<verb>()` / `requests.request()` / `getattr(requests, m)()`
  calls, and calls to wrapper functions ("transports") that pass a URL parameter through to them,
* describe retry / rate-limit / logging behaviour of the transport that performs a call,
* compute which functions are reachable from an entry point (`pull`, `execute_action`, ...), and which
  calls sit under `if x == "<literal>"` branches (action / entity dispatch).
"""

import ast
import logging
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

HTTP_VERBS = {"get", "post", "put", "patch", "delete", "head", "options"}
MAX_DEPTH = 8
ELSE_PREFIX = "!"  # branch_targets key for the plain `else:` of `if x == "<literal>"`
_PLACEHOLDER = re.compile(r"\{[^{}]*\}")
_RATE_LIMIT_HEADER = re.compile(
    r"[\"']((?:x-)?rate-?limit[-\w]*|retry-after|x-ratelimit[-\w]*)[\"']", re.IGNORECASE
)
_SESSION_NAMES = re.compile(r"session$", re.IGNORECASE)


@dataclass
class SourceFile:
    path: Path
    rel: str
    text: str
    tree: ast.Module

    @property
    def lines(self) -> list[str]:
        return self.text.splitlines()


@dataclass
class Function:
    name: str
    node: ast.FunctionDef | ast.AsyncFunctionDef
    file: SourceFile
    assigns: dict[str, list[tuple[int, ast.expr]]] = field(default_factory=dict)

    @property
    def params(self) -> list[str]:
        names = [arg.arg for arg in [*self.node.args.posonlyargs, *self.node.args.args]]
        return names[1:] if names and names[0] in {"self", "cls"} else names

    def defaults(self) -> dict[str, ast.expr]:
        positional = [*self.node.args.posonlyargs, *self.node.args.args]
        values = (
            dict(
                zip(
                    [arg.arg for arg in positional[-len(self.node.args.defaults) :]],
                    self.node.args.defaults,
                    strict=False,
                )
            )
            if self.node.args.defaults
            else {}
        )
        for arg, default in zip(self.node.args.kwonlyargs, self.node.args.kw_defaults, strict=True):
            if default is not None:
                values[arg.arg] = default
        return values

    def source(self) -> str:
        return "\n".join(self.file.lines[self.node.lineno - 1 : self.node.end_lineno])


@dataclass
class Transport:
    """A function that performs (or forwards to) an HTTP request with a URL taken from a parameter."""

    function: Function
    url_param: str
    method_param: str | None
    fixed_method: str | None
    root: "Transport | None" = None  # the transport that finally calls `requests`
    request_call: ast.Call | None = None


@dataclass
class CallSite:
    function: Function
    call: ast.Call
    url: str
    method: str | None
    transport: Transport | None  # None when `requests` is called directly


@dataclass
class RetryInfo:
    has_retry: bool
    retry_count: int | None
    backoff: str | None
    rate_limit_handling: str | None
    logs_errors: bool


def _attr_chain(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_attr_chain(node.value)}.{node.attr}"
    return ""


def called_name(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None


def placeholder_name(node: ast.expr) -> str:
    """A readable name for an unresolved part of a URL: `{base_url}`, `{group_id}`."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
        return str(node.slice.value)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        if node.func.attr == "get" and node.args and isinstance(node.args[0], ast.Constant):
            return str(node.args[0].value)
        return placeholder_name(node.func.value)
    return "param"


def literal_chunks(value: str) -> list[str]:
    """The literal (non-placeholder) parts of a resolved string."""
    return [chunk for chunk in _PLACEHOLDER.split(value) if chunk]


def has_literal_path(value: str) -> bool:
    """True when a resolved URL contains a real path, not only placeholders."""
    literal = "".join(literal_chunks(value))
    return "/" in literal and bool(re.search(r"/[A-Za-z]", literal))


class PythonIndex:
    """Functions, constants and HTTP call sites of the Python files of one unit."""

    def __init__(self, files: list[SourceFile]):
        self.files = files
        self.functions: dict[str, list[Function]] = {}
        self.constants: dict[str, tuple[ast.expr, SourceFile]] = {}
        for source in files:
            self._index_file(source)
        self._nested = False
        self.transports = self._find_transports()
        self._call_sites: list[CallSite] | None = None

    @classmethod
    def load(cls, paths: Iterable[tuple[Path, str, str]]) -> tuple["PythonIndex", list[str]]:
        """Build from (path, rel, text) triples; returns the index and rel paths that failed to parse."""
        files, failed = [], []
        for path, rel, text in paths:
            try:
                files.append(SourceFile(path, rel, text, ast.parse(text)))
            except (SyntaxError, ValueError) as error:
                logger.warning("Cannot parse %s: %s", rel, error)
                failed.append(rel)
        return cls(files), failed

    # Indexing ------------------------------------------------------------------

    def _index_file(self, source: SourceFile) -> None:
        for statement in source.tree.body:
            target, value = _single_assignment(statement)
            if target and value is not None and target not in self.constants:
                self.constants[target] = (value, source)
        for node in ast.walk(source.tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                function = Function(node.name, node, source, _local_assignments(node))
                self.functions.setdefault(node.name, []).append(function)

    def all_functions(self) -> Iterator[Function]:
        for functions in self.functions.values():
            yield from functions

    def function(self, name: str) -> Function | None:
        functions = self.functions.get(name)
        return functions[0] if functions else None

    # Literal resolution --------------------------------------------------------

    def literal(
        self, node: ast.expr | None, scope: Function | None = None, line: int | None = None, depth: int = 0
    ) -> str | None:
        """Resolve an expression to a string; unknown parts inside it become `{name}` placeholders."""
        if node is None or depth > MAX_DEPTH:
            return None
        if isinstance(node, ast.Constant):
            return node.value if isinstance(node.value, str) else None
        if isinstance(node, ast.JoinedStr):
            return "".join(self._render(part, scope, line, depth + 1) for part in node.values)
        if isinstance(node, ast.FormattedValue):
            return self._render(node.value, scope, line, depth + 1)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left = self.literal(node.left, scope, line, depth + 1)
            right = self.literal(node.right, scope, line, depth + 1)
            if left is None and right is None:
                return None
            return self._render(node.left, scope, line, depth + 1) + self._render(
                node.right, scope, line, depth + 1
            )
        if isinstance(node, ast.Name):
            return self._resolve_name(node.id, scope, line, depth)
        if isinstance(node, ast.Attribute):
            owner = _attr_chain(node.value)
            if owner and not owner.startswith("self") and node.attr in self.constants:
                value, _ = self.constants[node.attr]
                return self.literal(value, None, None, depth + 1)
            return None
        if isinstance(node, ast.Call):
            return self._literal_call(node, scope, line, depth)
        if isinstance(node, ast.Subscript):
            return self._literal_lookup(node.value, node.slice, depth)
        return None

    def _literal_lookup(self, container: ast.expr, key_node: ast.expr, depth: int) -> str | None:
        """`API_ENDPOINTS["companies"]` / `.get("companies")` on a module-level dict literal."""
        key = self.literal(key_node, None, None, depth + 1)
        resolved = self.dict_value(container, depth + 1)
        if key is None or resolved is None:
            return None
        mapping, _ = resolved
        for key_node, value_node in zip(mapping.keys, mapping.values, strict=True):
            if key_node is not None and self.literal(key_node, None, None, depth + 1) == key:
                return self.literal(value_node, None, None, depth + 1)
        return None

    def _render(self, node: ast.expr, scope: Function | None, line: int | None, depth: int) -> str:
        """Resolve a part of a larger string; calls inside it are never guessed to return a URL."""
        nested, self._nested = self._nested, True
        try:
            value = self.literal(node, scope, line, depth)
        finally:
            self._nested = nested
        return value if value is not None else "{" + placeholder_name(node) + "}"

    def _resolve_name(self, name: str, scope: Function | None, line: int | None, depth: int) -> str | None:
        if scope is not None and name in scope.assigns:
            candidates = scope.assigns[name]
            before = [item for item in candidates if line is None or item[0] < line]
            _, value = (before or candidates)[-1]
            return self.literal(value, scope, value.lineno, depth + 1)
        if scope is not None and name in scope.params:
            return None
        if name in self.constants:
            value, _ = self.constants[name]
            return self.literal(value, None, None, depth + 1)
        return None

    def _literal_call(
        self, node: ast.Call, scope: Function | None, line: int | None, depth: int
    ) -> str | None:
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in {"strip", "rstrip", "lstrip", "lower"}:
            return self.literal(func.value, scope, line, depth + 1)
        if isinstance(func, ast.Attribute) and func.attr == "format":
            return self._literal_format(node, scope, line, depth)
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "get"
            and node.args
            and self.dict_value(func.value)
        ):
            return self._literal_lookup(func.value, node.args[0], depth)
        if self._nested:
            return None
        # `url, headers = self._prepare(configuration, "/api/x")`: assume the call builds a URL from the path
        for argument in [*node.args, *(keyword.value for keyword in node.keywords)]:
            value = self.literal(argument, scope, line, depth + 1)
            if value and has_literal_path(value):
                return value if re.match(r"^\w+://|^\{", value) else "{base_url}" + value
        return None

    def _literal_format(
        self, node: ast.Call, scope: Function | None, line: int | None, depth: int
    ) -> str | None:
        """`"{}/api/x/{id}".format(base_url, id=...)`: substitute the arguments that resolve."""
        template = self.literal(node.func.value, scope, line, depth + 1)
        if template is None:
            return None
        positional = iter(node.args)
        keywords = {item.arg: item.value for item in node.keywords if item.arg}

        def substitute(match: re.Match) -> str:
            name = match.group(1)
            if name == "":
                argument = next(positional, None)
            elif name.isdigit():
                index = int(name)
                argument = node.args[index] if index < len(node.args) else None
            else:
                argument = keywords.get(name)
            return self._render(argument, scope, line, depth + 1) if argument is not None else match.group(0)

        return re.sub(r"\{(\w*)\}", substitute, template)

    def int_value(self, node: ast.expr | None, depth: int = 0) -> int | None:
        if node is None or depth > MAX_DEPTH:
            return None
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, int)
            and not isinstance(node.value, bool)
        ):
            return node.value
        name = (
            node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None
        )
        if name and name in self.constants:
            return self.int_value(self.constants[name][0], depth + 1)
        return None

    def dict_value(self, node: ast.expr | None, depth: int = 0) -> tuple[ast.Dict, SourceFile] | None:
        """Follow names to a module-level dict literal."""
        if node is None or depth > MAX_DEPTH:
            return None
        name = (
            node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None
        )
        if name and name in self.constants:
            value, source = self.constants[name]
            if isinstance(value, ast.Dict):
                return value, source
            return self.dict_value(value, depth + 1)
        return None

    # HTTP calls ----------------------------------------------------------------

    def _direct_request(
        self, call: ast.Call, function: Function
    ) -> tuple[ast.expr | None, str | None, ast.expr | None] | None:
        """(url node, fixed method, method node) when `call` calls `requests` directly."""
        func = call.func
        if isinstance(func, ast.Attribute):
            owner = _attr_chain(func.value)
            is_requests = owner == "requests" or bool(
                _SESSION_NAMES.search(owner.split(".")[-1] if owner else "")
            )
            if is_requests and func.attr in HTTP_VERBS:
                return _argument(call, "url", 0), func.attr.upper(), None
            if is_requests and func.attr == "request":
                return _argument(call, "url", 1), None, _argument(call, "method", 0)
        getattr_call = func if isinstance(func, ast.Call) else None
        if isinstance(func, ast.Name) and func.id in function.assigns:
            value = function.assigns[func.id][-1][1]
            getattr_call = value if isinstance(value, ast.Call) else None
        if (
            getattr_call is not None
            and isinstance(getattr_call.func, ast.Name)
            and getattr_call.func.id == "getattr"
            and len(getattr_call.args) >= 2
            and _attr_chain(getattr_call.args[0]) == "requests"
        ):
            return _argument(call, "url", 0), None, getattr_call.args[1]
        return None

    def _find_transports(self) -> dict[str, Transport]:
        transports: dict[str, Transport] = {}
        for function in self.all_functions():
            for call in _calls(function.node):
                direct = self._direct_request(call, function)
                if direct is None:
                    continue
                url_node, fixed, method_node = direct
                url_param = _param_name(url_node, function)
                if url_param and function.name not in transports:
                    transports[function.name] = Transport(
                        function, url_param, _param_name(method_node, function), fixed, request_call=call
                    )
                    transports[function.name].root = transports[function.name]
        changed = True
        while changed:
            changed = False
            for function in self.all_functions():
                if function.name in transports:
                    continue
                for call in _calls(function.node):
                    target = transports.get(called_name(call) or "")
                    if target is None:
                        continue
                    bound = _bind(call, target.function)
                    url_param = _param_name(bound.get(target.url_param), function)
                    if not url_param:
                        continue
                    method_param = _param_name(bound.get(target.method_param or ""), function)
                    fixed = target.fixed_method or self._method(
                        bound.get(target.method_param or ""), function, call.lineno
                    )
                    transports[function.name] = Transport(
                        function, url_param, method_param, fixed, root=target.root
                    )
                    changed = True
                    break
        return transports

    def _method(self, node: ast.expr | None, scope: Function | None, line: int | None) -> str | None:
        value = self.literal(node, scope, line) if node is not None else None
        return value.upper() if value and value.lower() in HTTP_VERBS else None

    def call_sites(self) -> list[CallSite]:
        """Every HTTP call whose URL resolves to a literal path, in source order."""
        if self._call_sites is not None:
            return self._call_sites
        sites: list[CallSite] = []
        for function in self.all_functions():
            for call in _calls(function.node):
                site = self._call_site(function, call)
                if site is not None:
                    sites.append(site)
        sites.sort(key=lambda site: (site.function.file.rel, site.call.lineno))
        self._call_sites = sites
        return sites

    def _call_site(self, function: Function, call: ast.Call) -> CallSite | None:
        direct = self._direct_request(call, function)
        transport: Transport | None = None
        if direct is not None:
            url_node, method, method_node = direct
            method = method or self._method(method_node, function, call.lineno)
        else:
            transport = self.transports.get(called_name(call) or "")
            if transport is None or transport.function is function:
                return None
            bound = _bind(call, transport.function)
            url_node = bound.get(transport.url_param)
            method_node = bound.get(transport.method_param or "")
            method = self._method(method_node, function, call.lineno) or transport.fixed_method
            if method is None and transport.method_param:
                default = transport.function.defaults().get(transport.method_param)
                method = self._method(default, None, None)
        url = self.literal(url_node, function, call.lineno) if url_node is not None else None
        if not url or not has_literal_path(url):
            return None
        return CallSite(function, call, url, method, transport)

    # Behaviour -----------------------------------------------------------------

    def retry_info(self, site: CallSite) -> RetryInfo:
        chain: list[tuple[Function, ast.Call | None]] = []
        if site.transport is not None:
            chain.append((site.transport.function, None))
            root = site.transport.root
            if root is not None and root is not site.transport:
                chain.append((root.function, root.request_call))
            elif root is not None:
                chain[-1] = (root.function, root.request_call)
        else:
            chain.append((site.function, site.call))

        has_retry, retry_count, backoffs, rate_limit = False, None, [], []
        for function, request_call in chain:
            source = function.source()
            loop_count, in_loop = self._retry_loop(function, request_call)
            handles_429 = "429" in source
            sleeps = self._sleep_descriptions(function)
            recursive_retry = any(
                called_name(call) == function.name and "retry" in ast.unparse(call).lower()
                for call in _calls(function.node)
            )
            if loop_count is not None or recursive_retry or (in_loop and (handles_429 or sleeps)):
                has_retry = True
                retry_count = retry_count or loop_count
            backoffs.extend(sleeps)
            if handles_429:
                headers = sorted({match.group(1) for match in _RATE_LIMIT_HEADER.finditer(source)})
                rate_limit.append("HTTP 429 retry" + (f" honouring {', '.join(headers)}" if headers else ""))
        logs_errors = any("logger.error" in function.source() for function, _ in chain) or (
            "logger.error" in site.function.source()
        )
        return RetryInfo(
            has_retry=has_retry,
            retry_count=retry_count,
            backoff="; ".join(dict.fromkeys(backoffs)) or None,
            rate_limit_handling="; ".join(dict.fromkeys(rate_limit)) or None,
            logs_errors=logs_errors,
        )

    def _retry_loop(self, function: Function, request_call: ast.Call | None) -> tuple[int | None, bool]:
        """(attempt count of a `for _ in range(N)` loop around the request, whether any loop surrounds it)."""
        in_loop = False
        for node in ast.walk(function.node):
            if not isinstance(node, ast.For | ast.While):
                continue
            if request_call is not None and request_call not in ast.walk(node):
                continue
            in_loop = True
            if (
                isinstance(node, ast.For)
                and isinstance(node.iter, ast.Call)
                and called_name(node.iter) == "range"
                and node.iter.args
            ):
                count = self.int_value(node.iter.args[-1] if len(node.iter.args) <= 2 else node.iter.args[1])
                if count is not None:
                    return count, True
        return None, in_loop

    def _sleep_descriptions(self, function: Function) -> list[str]:
        descriptions = []
        for call in _calls(function.node):
            if called_name(call) != "sleep" or not call.args:
                continue
            argument = call.args[0]
            text = ast.unparse(argument)
            if isinstance(argument, ast.BinOp) and isinstance(argument.op, ast.Pow) or "**" in text:
                descriptions.append("exponential")
            elif re.search(r"retry.?after|reset", text, re.IGNORECASE):
                descriptions.append("Retry-After header")
            elif (seconds := self.int_value(argument)) is not None:
                descriptions.append(f"fixed {seconds}s")
            else:
                descriptions.append(f"sleep({text[:40]})")
        return descriptions

    # Reachability --------------------------------------------------------------

    def referenced_names(self, node: ast.AST) -> set[str]:
        """Names of plugin functions called (or referenced as `self.x`) inside `node`."""
        names = set()
        for child in ast.walk(node):
            if isinstance(child, ast.Call):
                name = called_name(child)
                if name in self.functions:
                    names.add(name)
            elif isinstance(child, ast.Attribute) and child.attr in self.functions:
                names.add(child.attr)
        return names

    def reachable(self, roots: Iterable[str], exclude: Iterable[str] = ()) -> set[str]:
        excluded = set(exclude)
        seen: set[str] = set()
        queue = [root for root in roots if root in self.functions]
        while queue:
            name = queue.pop()
            if name in seen or name in excluded:
                continue
            seen.add(name)
            for function in self.functions.get(name, []):
                queue.extend(self.referenced_names(function.node) - seen)
        return seen

    def branch_targets(self, function: Function) -> dict[str, set[str]]:
        """Lower-cased string literals compared in `if` tests -> functions referenced in that branch.

        The plain `else:` of such a test is stored under ELSE_PREFIX + literal.
        """
        branches: dict[str, set[str]] = {}
        for node in ast.walk(function.node):
            if not isinstance(node, ast.If):
                continue
            literals = self._compared_literals(node.test, function)
            if not literals:
                continue
            names: set[str] = set()
            for statement in node.body:
                names |= self.referenced_names(statement)
            otherwise: set[str] = set()
            if node.orelse and not (len(node.orelse) == 1 and isinstance(node.orelse[0], ast.If)):
                for statement in node.orelse:
                    otherwise |= self.referenced_names(statement)
            for literal in literals:
                branches.setdefault(literal.lower(), set()).update(names)
                if otherwise:
                    branches.setdefault(ELSE_PREFIX + literal.lower(), set()).update(otherwise)
        return branches

    def _compared_literals(self, test: ast.expr, function: Function) -> set[str]:
        literals = set()
        for node in ast.walk(test):
            if not isinstance(node, ast.Compare) or not all(
                isinstance(op, ast.Eq | ast.In | ast.Is) for op in node.ops
            ):
                continue
            for operand in [node.left, *node.comparators]:
                candidates = (
                    operand.elts if isinstance(operand, ast.List | ast.Tuple | ast.Set) else [operand]
                )
                for candidate in candidates:
                    value = self._constant_literal(candidate, function)
                    if value and not _PLACEHOLDER.search(value):
                        literals.add(value)
        return literals

    def _constant_literal(self, node: ast.expr, function: Function) -> str | None:
        """A string literal or module constant; local variables and parameters are not constants."""
        if isinstance(node, ast.Constant):
            return node.value if isinstance(node.value, str) else None
        if isinstance(node, ast.Name):
            if node.id in function.assigns or node.id in function.params:
                return None
            return self.literal(node)
        if isinstance(node, ast.Attribute) and not _attr_chain(node).startswith("self"):
            return self.literal(node)
        return None

    # Evidence helpers ----------------------------------------------------------

    def locate(self, needle: str, preferred: SourceFile, start: int, end: int) -> tuple[SourceFile, int]:
        """File and 1-based line where `needle` (or its longest segment) appears, preferring a line range."""
        candidates = [needle]
        segments = sorted(
            (part for part in re.split(r"(?=/)", needle) if len(part) > 2), key=len, reverse=True
        )
        candidates.extend(segments)
        for candidate in candidates:
            for source, low, high in [(preferred, start, end), (preferred, 1, None)] + [
                (other, 1, None) for other in self.files if other is not preferred
            ]:
                lines = source.lines
                stop = len(lines) if high is None else min(high, len(lines))
                for number in range(max(low, 1), stop + 1):
                    if candidate in lines[number - 1]:
                        return source, number
        return preferred, start


def _single_assignment(statement: ast.stmt) -> tuple[str | None, ast.expr | None]:
    if (
        isinstance(statement, ast.Assign)
        and len(statement.targets) == 1
        and isinstance(statement.targets[0], ast.Name)
    ):
        return statement.targets[0].id, statement.value
    if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
        return statement.target.id, statement.value
    return None, None


def _local_assignments(node: ast.AST) -> dict[str, list[tuple[int, ast.expr]]]:
    assigns: dict[str, list[tuple[int, ast.expr]]] = {}
    for child in ast.walk(node):
        if isinstance(child, ast.Assign | ast.AnnAssign):
            target, value = _single_assignment(child)
            if target and value is not None:
                assigns.setdefault(target, []).append((child.lineno, value))
            elif isinstance(child, ast.Assign) and isinstance(child.value, ast.Call):
                # `url, headers = self._build(configuration, "/api/x")`: every name gets the call
                for element in getattr(child.targets[0], "elts", []):
                    if isinstance(element, ast.Name):
                        assigns.setdefault(element.id, []).append((child.lineno, child.value))
    for values in assigns.values():
        values.sort(key=lambda item: item[0])
    return assigns


def _calls(node: ast.AST) -> Iterator[ast.Call]:
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            yield child


def _argument(call: ast.Call, keyword: str, position: int) -> ast.expr | None:
    for item in call.keywords:
        if item.arg == keyword:
            return item.value
    positional = [arg for arg in call.args if not isinstance(arg, ast.Starred)]
    return positional[position] if len(positional) > position else None


def _bind(call: ast.Call, target: Function) -> dict[str, ast.expr]:
    bound = {item.arg: item.value for item in call.keywords if item.arg}
    for name, value in zip(target.params, call.args, strict=False):
        if isinstance(value, ast.Starred):
            break
        bound.setdefault(name, value)
    return bound


def _param_name(node: ast.expr | None, function: Function) -> str | None:
    if isinstance(node, ast.Name) and node.id in function.params:
        return node.id
    return None
