"""Static analysis of Cortex XSOAR integration Python code (AST only, nothing is executed).

Finds the HTTP calls an integration makes and which command reaches them:

* HTTP calls: `self._http_request(method=..., url_suffix=...)`, `requests.get(url)`,
  `session.request(method, url)` and any call that passes an HTTP verb plus a path-like argument.
  Integration-specific wrappers (`def http_request(method, url_suffix)` that forwards both to one of
  the above) are discovered and their call sites resolved, repeatedly, so wrappers of wrappers work.
* Path values: string literals, f-strings, concatenation, `.format`, `%`, local variables and module
  or class constants. Unknown parts become `{param}`.
* Retries: `retries=` / `status_list_to_retry=` on the call, the `RetryPolicy(max_attempts=...)` of a
  `ContentClient` subclass, and hand-written `while retry_count <= max_retries:` loops around the call.
* Command dispatch: `{"okta-get-user": get_user_command}` dicts, `if command == "...":` chains and
  `match command:` blocks. A command's endpoints are the HTTP calls reachable from its handler in
  the call graph (functions are keyed by bare name; method calls `client.x()` resolve to `x`).
"""

import ast
import itertools
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
PLACEHOLDER = "{param}"
MODULE_SCOPE = "<module>"
_PATH_KEYWORDS = (
    "url_suffix",
    "full_url",
    "url",
    "endpoint",
    "api_endpoint",
    "endpoint_url",
    "path",
    "uri",
    "suffix",
    "url_path",
    "api_path",
)
_MAX_CANDIDATES = 4
_MAX_DEPTH = 4
_MAX_WRAPPER_PASSES = 5
_CALL_GRAPH_DEPTH = 6
_RETRY_LOOP = re.compile(r"retr(?:y|ies)|attempt", re.IGNORECASE)
_VALID_PATH = re.compile(r"^[^\s<>\"']+$")
_PATH_LIKE = re.compile(r"url|uri|path|endpoint|suffix|route", re.IGNORECASE)
_PAGINATION = [
    ("NextPageToken", re.compile(r"next_?page_?token|page_?token|nextpagetoken", re.IGNORECASE)),
    ("Cursor", re.compile(r"\bcursor\b|next_?cursor|[\"']after[\"']|\bafter=|search_after", re.IGNORECASE)),
    (
        "NextLink",
        re.compile(r"next_?link|[\"']next[\"']\]|get\([\"']next[\"']\)|links?\b.*next", re.IGNORECASE),
    ),
    ("Offset", re.compile(r"\boffset\b|\bskip\b", re.IGNORECASE)),
    ("PageNumber", re.compile(r"\bpage_?(?:number|num|size)?\b", re.IGNORECASE)),
]


@dataclass(frozen=True)
class ArgSpec:
    """Where a call carries a value: a positional index and/or a keyword, or a fixed constant."""

    position: int | None = None
    keyword: str | None = None
    constant: str | None = None


@dataclass(frozen=True)
class RetryInfo:
    has_retry: bool | None = None
    retry_count: int | None = None
    backoff: str | None = None
    lines: tuple[int, ...] = ()  # where a setting outside the call itself is defined


@dataclass(frozen=True)
class Signature:
    method: ArgSpec
    paths: tuple[ArgSpec, ...]
    retry: RetryInfo = RetryInfo()


_BUILTIN_SIGNATURES: dict[str, Signature] = {
    # CommonServerPython BaseClient
    "_http_request": Signature(ArgSpec(0, "method"), (ArgSpec(1, "url_suffix"), ArgSpec(None, "full_url"))),
    "generic_http_request": Signature(
        ArgSpec(0, "method"), (ArgSpec(None, "url_suffix"), ArgSpec(None, "full_url"))
    ),
}


@dataclass
class HttpCall:
    function: str
    method: str | None
    path: str
    lines: tuple[int, ...]
    retry: RetryInfo
    pagination: str | None
    handles_rate_limit: bool


@dataclass
class _Function:
    name: str
    node: ast.AST
    params: list[str]
    assignments: dict[str, list[ast.expr]] = field(default_factory=dict)
    calls: list[ast.Call] = field(default_factory=list)
    text: str = ""
    defaults: dict[str, ast.expr] = field(default_factory=dict)
    owner: str | None = None  # enclosing class


@dataclass
class CodeAnalysis:
    calls: list[HttpCall]
    call_graph: dict[str, set[str]]
    wrappers: set[str]
    dispatch: dict[str, set[str]]
    imported_modules: list[str]

    def reachable_calls(self, handlers: Iterable[str]) -> list[HttpCall]:
        """HTTP calls made by the handlers or the functions they call (wrappers are not entered)."""
        seen: set[str] = set()
        frontier = list(handlers)
        for _ in range(_CALL_GRAPH_DEPTH):
            next_frontier = []
            for name in frontier:
                if name in seen:
                    continue
                seen.add(name)
                next_frontier.extend(
                    callee
                    for callee in self.call_graph.get(name, ())
                    if callee not in seen and callee not in self.wrappers
                )
            frontier = next_frontier
        return [call for call in self.calls if call.function in seen]


def analyse_python(source: str, command_names: Iterable[str]) -> CodeAnalysis | None:
    """Analyse one integration file; None when the code does not parse."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    return _Analyser(source, tree, set(command_names)).run()


class _Analyser:
    def __init__(self, source: str, tree: ast.Module, command_names: set[str]):
        self.lines = source.splitlines()
        self.tree = tree
        self.command_names = command_names
        self.functions: dict[str, list[_Function]] = {}
        self.module_constants: dict[str, list[ast.expr]] = {}
        self.attribute_constants: dict[str, list[ast.expr]] = {}
        self.signatures: dict[str, Signature] = dict(_BUILTIN_SIGNATURES)
        self.wrappers: set[str] = set()
        self.forwarding_calls: set[int] = set()
        self.retry_policies: dict[str, RetryInfo] = {}  # ContentClient subclass -> its RetryPolicy
        self.retry_loop_calls: set[int] = set()

    def run(self) -> CodeAnalysis:
        self._collect()
        self._collect_retry_policies()
        self._derive_wrappers()
        calls = list(self._extract_calls())
        return CodeAnalysis(
            calls=calls,
            call_graph=self._call_graph(),
            wrappers=self.wrappers,
            dispatch=self._dispatch(),
            imported_modules=self._api_modules(),
        )

    # Collection ----------------------------------------------------------------

    def _collect(self) -> None:
        module = _Function(MODULE_SCOPE, self.tree, [])
        self.functions[MODULE_SCOPE] = [module]
        self._visit(self.tree, module)
        for statement in self.tree.body:
            for name, value in _assigned_names(statement):
                self.module_constants.setdefault(name, []).append(value)

    def _collect_retry_policies(self) -> None:
        for function in self._all_functions():
            for call in function.calls:
                if function.owner and _callee_name(call.func) == "RetryPolicy":
                    self.retry_policies[function.owner] = self._retry_policy(call, function)

    def _retry_policy(self, call: ast.Call, function: _Function) -> RetryInfo:
        """ContentClient makes `max_attempts` calls in total, so one attempt means no retry."""
        setting = next((keyword.value for keyword in call.keywords if keyword.arg == "max_attempts"), None)
        attempts, line = self._integer(setting, function) if setting is not None else (None, call.lineno)
        if attempts is None:
            return RetryInfo(True, None, "exponential (RetryPolicy)", (line,))
        if attempts <= 1:
            return RetryInfo(False, 0, None, (line,))
        return RetryInfo(True, attempts - 1, f"exponential, up to {attempts} attempts in total", (line,))

    def _integer(self, expression: ast.expr, function: _Function) -> tuple[int | None, int]:
        """Value of an integer literal or single-valued constant, and the line that defines it."""
        value = self._constant_behind(expression, function)
        if isinstance(value, ast.Constant) and type(value.value) is int:
            return value.value, value.lineno
        return None, expression.lineno

    def _constant_behind(self, expression: ast.expr, function: _Function) -> ast.expr:
        """Follow a name to its value when it has exactly one."""
        for _ in range(_MAX_DEPTH):
            if isinstance(expression, ast.Name):
                name = expression.id
                values = function.assignments.get(name) or []
                if name in function.defaults:
                    values = [*values, function.defaults[name]]
                elif name in function.params:
                    return expression
                values = values or self.module_constants.get(name, [])
            elif isinstance(expression, ast.Attribute):
                values = self.attribute_constants.get(expression.attr, [])
            else:
                return expression
            if len(values) != 1:
                return expression
            expression = values[0]
        return expression

    def _retry_for(self, call: ast.Call, signature: Signature, function: _Function) -> RetryInfo:
        """Retry behaviour of a call: its own arguments win over the client's policy or a retry loop."""
        inherited = signature.retry
        if _callee_name(call.func) in _BUILTIN_SIGNATURES and function.owner in self.retry_policies:
            inherited = self.retry_policies[function.owner]
        elif inherited.has_retry is None and id(call) in self.retry_loop_calls:
            inherited = RetryInfo(True)
        return _merge_retry(inherited, self._retry_from_call(call, function))

    def _retry_from_call(self, call: ast.Call, function: _Function) -> RetryInfo:
        values = {keyword.arg: keyword.value for keyword in call.keywords if keyword.arg}
        retries = values.get("retries")
        backoff = values.get("backoff_factor")
        count = self._integer(retries, function)[0] if retries is not None else None
        has_retry = None
        if retries is not None:
            has_retry = count is None or count > 0
        elif "status_list_to_retry" in values:
            has_retry = True
        backoff_text = None
        if backoff is not None:
            resolved = self._constant_behind(backoff, function)
            factor = resolved.value if isinstance(resolved, ast.Constant) else ast.unparse(backoff)
            backoff_text = f"exponential (backoff_factor={factor})"
        return RetryInfo(has_retry, count, backoff_text)

    def _mark_retry_loop(self, loop: ast.For | ast.AsyncFor | ast.While) -> None:
        """Calls inside a loop that counts retries or attempts and catches errors."""
        counter = loop.test if isinstance(loop, ast.While) else loop.target
        if not _RETRY_LOOP.search(ast.unparse(counter)):
            return
        for node in ast.walk(loop):
            if isinstance(node, ast.Try):
                self.retry_loop_calls.update(
                    id(item) for item in ast.walk(node) if isinstance(item, ast.Call)
                )

    def _visit(self, node: ast.AST, scope: _Function, owner: str | None = None) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                function = self._new_function(child)
                function.owner = owner
                self.functions.setdefault(child.name, []).append(function)
                self._visit(child, function, owner)
                continue
            if isinstance(child, ast.For | ast.AsyncFor | ast.While):
                self._mark_retry_loop(child)
            if isinstance(child, ast.ClassDef):
                for statement in child.body:
                    for name, value in _assigned_names(statement):
                        self.attribute_constants.setdefault(name, []).append(value)
            if isinstance(child, ast.Call):
                scope.calls.append(child)
            for name, value in _assigned_names(child):
                scope.assignments.setdefault(name, []).append(value)
            for attribute, value in _assigned_attributes(child):
                self.attribute_constants.setdefault(attribute, []).append(value)
            self._visit(child, scope, child.name if isinstance(child, ast.ClassDef) else owner)

    def _new_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> _Function:
        params = [arg.arg for arg in [*node.args.posonlyargs, *node.args.args]]
        if params and params[0] in ("self", "cls"):
            params = params[1:]
        params += [arg.arg for arg in node.args.kwonlyargs]
        end = getattr(node, "end_lineno", node.lineno) or node.lineno
        text = "\n".join(self.lines[node.lineno - 1 : end])
        positional = [arg.arg for arg in [*node.args.posonlyargs, *node.args.args]]
        with_default = positional[len(positional) - len(node.args.defaults) :]
        defaults = dict(zip(with_default, node.args.defaults, strict=True))
        for arg, value in zip(node.args.kwonlyargs, node.args.kw_defaults, strict=True):
            if value is not None:
                defaults[arg.arg] = value
        return _Function(node.name, node, params, text=text, defaults=defaults)

    def _all_functions(self) -> Iterator[_Function]:
        for functions in self.functions.values():
            yield from functions

    # Signatures and wrappers -----------------------------------------------------

    def _signature_for(self, call: ast.Call) -> Signature | None:
        name = _callee_name(call.func)
        if name in self.signatures:
            return self.signatures[name]
        if isinstance(call.func, ast.Attribute):
            owner = _dotted(call.func.value).lower()
            if "request" in owner or "session" in owner:
                if call.func.attr.upper() in HTTP_METHODS:
                    return Signature(ArgSpec(constant=call.func.attr.upper()), (ArgSpec(0, "url"),))
                if call.func.attr == "request":
                    return Signature(ArgSpec(0, "method"), (ArgSpec(1, "url"),))
        return _heuristic_signature(call)

    def _derive_wrappers(self) -> None:
        for _ in range(_MAX_WRAPPER_PASSES):
            changed = False
            for function in self._all_functions():
                if function.name == MODULE_SCOPE or function.name in self.wrappers:
                    continue
                signature = self._wrapper_signature(function)
                if signature:
                    self.signatures[function.name] = signature
                    self.wrappers.add(function.name)
                    changed = True
            if not changed:
                return

    def _wrapper_signature(self, function: _Function) -> Signature | None:
        """A signature when the function forwards one of its parameters as the request path."""
        found: Signature | None = None
        for call in function.calls:
            signature = self._signature_for(call)
            if signature is None or _callee_name(call.func) == function.name:
                continue
            for spec in signature.paths:
                expression = _argument(call, spec)
                parameter = self._parameter_behind(expression, function) if expression is not None else None
                if parameter is None:
                    continue
                if self._valid_paths(expression, function) and not _PATH_LIKE.search(parameter):
                    continue
                self.forwarding_calls.add(id(call))
                found = found or Signature(
                    method=self._method_spec(call, signature, function),
                    paths=(ArgSpec(function.params.index(parameter), parameter),),
                    retry=self._retry_for(call, signature, function),
                )
        return found

    def _method_spec(self, call: ast.Call, signature: Signature, function: _Function) -> ArgSpec:
        if signature.method.constant:
            return signature.method
        expression = _argument(call, signature.method)
        if isinstance(expression, ast.Name) and expression.id in function.params:
            default = _constant_verb(function.defaults.get(expression.id))
            return ArgSpec(function.params.index(expression.id), expression.id, default)
        method = self._resolve_method(expression, function)
        return ArgSpec(constant=method) if method else ArgSpec()

    def _parameter_behind(self, expression: ast.expr, function: _Function, depth: int = 0) -> str | None:
        """The parameter whose value flows straight into `expression` (not through other calls)."""
        names = _flowing_names(expression)
        preferred = sorted(names, key=lambda name: (_PATH_LIKE.search(name) is None, -names.index(name)))
        for name in preferred:
            if name in function.params:
                return name
        if depth >= 2:
            return None
        for name in names:
            for value in function.assignments.get(name, []):
                found = self._parameter_behind(value, function, depth + 1)
                if found:
                    return found
        return None

    # Extraction ------------------------------------------------------------------

    def _extract_calls(self) -> Iterator[HttpCall]:
        seen: set[tuple[str, str | None, str, int]] = set()
        for function in self._all_functions():
            for call in function.calls:
                signature = self._signature_for(call)
                if (
                    signature is None
                    or id(call) in self.forwarding_calls
                    or _callee_name(call.func) == function.name
                ):
                    continue
                method = self._resolve_method(_argument(call, signature.method), function)
                method = method or signature.method.constant
                for spec in signature.paths:
                    expression = _argument(call, spec)
                    if expression is None:
                        continue
                    retry = self._retry_for(call, signature, function)
                    for path in self._valid_paths(expression, function):
                        key = (function.name, method, path, call.lineno)
                        if key in seen:
                            continue
                        seen.add(key)
                        yield HttpCall(
                            function=function.name,
                            method=method,
                            path=path,
                            lines=(*self._evidence_lines(path, function, expression), *retry.lines),
                            retry=retry,
                            pagination=_pagination(function.text),
                            handles_rate_limit="429" in function.text
                            or "retry-after" in function.text.lower(),
                        )

    def _resolve_method(self, expression: ast.expr | None, function: _Function) -> str | None:
        if expression is None:
            return None
        for value in self._resolve(expression, function):
            if value.upper() in HTTP_METHODS:
                return value.upper()
        return None

    def _valid_paths(self, expression: ast.expr, function: _Function) -> list[str]:
        return [value for value in self._resolve(expression, function) if _is_path(value)]

    def _resolve(self, expression: ast.expr, function: _Function, depth: int = 0) -> list[str]:
        if depth > _MAX_DEPTH:
            return []
        if isinstance(expression, ast.Constant):
            return [expression.value] if isinstance(expression.value, str) else []
        if isinstance(expression, ast.JoinedStr):
            return self._resolve_joined(expression, function, depth)
        if isinstance(expression, ast.BinOp):
            return self._resolve_binop(expression, function, depth)
        if isinstance(expression, ast.IfExp):
            return (
                self._resolve(expression.body, function, depth + 1)
                + self._resolve(expression.orelse, function, depth + 1)
            )[:_MAX_CANDIDATES]
        if isinstance(expression, ast.Call):
            return self._resolve_call(expression, function, depth)
        if isinstance(expression, ast.Name):
            values = function.assignments.get(expression.id) or self.module_constants.get(expression.id, [])
            return self._resolve_many(values, function, depth)
        if isinstance(expression, ast.Attribute):
            return self._resolve_many(self.attribute_constants.get(expression.attr, []), function, depth)
        if isinstance(expression, ast.Subscript):
            return self._resolve_subscript(expression, function, depth)
        return []

    def _resolve_subscript(self, expression: ast.Subscript, function: _Function, depth: int) -> list[str]:
        """`CONSTANTS["key"]` where CONSTANTS is a dict literal assigned in scope or at module level."""
        key = expression.slice
        if not isinstance(key, ast.Constant):
            return []
        containers: list[ast.expr] = []
        if isinstance(expression.value, ast.Name):
            name = expression.value.id
            containers = function.assignments.get(name) or self.module_constants.get(name, [])
        elif isinstance(expression.value, ast.Attribute):
            containers = self.attribute_constants.get(expression.value.attr, [])
        values = [
            value
            for container in containers
            if isinstance(container, ast.Dict)
            for item_key, value in zip(container.keys, container.values, strict=False)
            if isinstance(item_key, ast.Constant) and item_key.value == key.value
        ]
        return self._resolve_many(values, function, depth)

    def _resolve_many(self, values: list[ast.expr], function: _Function, depth: int) -> list[str]:
        results: list[str] = []
        for value in values:
            for candidate in self._resolve(value, function, depth + 1):
                if candidate not in results:
                    results.append(candidate)
        return results[:_MAX_CANDIDATES]

    def _part(self, expression: ast.expr, function: _Function, depth: int) -> list[str]:
        values = self._resolve(expression, function, depth + 1)
        return values if len(values) == 1 else [PLACEHOLDER]

    def _resolve_joined(self, expression: ast.JoinedStr, function: _Function, depth: int) -> list[str]:
        parts: list[str] = []
        for value in expression.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            elif isinstance(value, ast.FormattedValue):
                parts.append(self._part(value.value, function, depth)[0])
        return ["".join(parts)]

    def _resolve_binop(self, expression: ast.BinOp, function: _Function, depth: int) -> list[str]:
        if isinstance(expression.op, ast.Add):
            left = self._resolve(expression.left, function, depth + 1) or [PLACEHOLDER]
            right = self._resolve(expression.right, function, depth + 1) or [PLACEHOLDER]
            combined = ["".join(pair) for pair in itertools.product(left, right)]
            return combined[:_MAX_CANDIDATES]
        if isinstance(expression.op, ast.Mod):
            return [
                re.sub(r"%[sdr]", PLACEHOLDER, v) for v in self._resolve(expression.left, function, depth + 1)
            ]
        return []

    def _resolve_call(self, expression: ast.Call, function: _Function, depth: int) -> list[str]:
        func = expression.func
        if isinstance(func, ast.Attribute) and func.attr == "format":
            return [re.sub(r"\{\}", PLACEHOLDER, v) for v in self._resolve(func.value, function, depth + 1)]
        if _callee_name(func) == "urljoin" and len(expression.args) == 2:
            base = self._part(expression.args[0], function, depth)[0]
            return [
                f"{base.rstrip('/')}/{tail.lstrip('/')}"
                for tail in self._resolve(expression.args[1], function, depth + 1)
            ]
        return []

    def _evidence_lines(self, path: str, function: _Function, argument: ast.expr) -> tuple[int, ...]:
        """Lines showing where the path comes from.

        The argument's own line when it holds the path's longest literal piece; else the line in the
        function that builds it; else the argument line plus the constant's definition in the file.
        """
        pieces = sorted((piece for piece in path.split(PLACEHOLDER) if len(piece) > 2), key=len, reverse=True)
        first = argument.lineno
        if not pieces:
            return (first,)
        piece = pieces[0]
        last = getattr(argument, "end_lineno", None) or first
        if any(piece in self.lines[number - 1] for number in range(first, last + 1)):
            return (next(n for n in range(first, last + 1) if piece in self.lines[n - 1]),)
        if function.name != MODULE_SCOPE:
            body_start = function.node.lineno + 1
            body_end = getattr(function.node, "end_lineno", None) or len(self.lines)
            for number in range(body_start, body_end + 1):
                if _quotes(self.lines[number - 1], piece):
                    return (number,)
        definition = next(
            (number for number, line in enumerate(self.lines, start=1) if _quotes(line, piece)), None
        )
        return (first, definition) if definition else (first,)

    # Call graph and dispatch -------------------------------------------------------

    def _call_graph(self) -> dict[str, set[str]]:
        graph: dict[str, set[str]] = {}
        for function in self._all_functions():
            callees = graph.setdefault(function.name, set())
            for call in function.calls:
                name = _callee_name(call.func)
                if name in self.functions and name != function.name:
                    callees.add(name)
                callees.update(self._function_references(call))
        return graph

    def _function_references(self, node: ast.AST) -> set[str]:
        """Defined functions named anywhere in `node` (called or passed as a value)."""
        names = set()
        for child in ast.walk(node):
            if isinstance(child, ast.Name) and child.id in self.functions:
                names.add(child.id)
            elif isinstance(child, ast.Attribute) and child.attr in self.functions:
                names.add(child.attr)
        names.discard(MODULE_SCOPE)
        return names

    def _dispatch(self) -> dict[str, set[str]]:
        dispatch: dict[str, set[str]] = {}
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values, strict=False):
                    for command in self._command_keys(key):
                        dispatch.setdefault(command, set()).update(self._function_references(value))
            elif isinstance(node, ast.If):
                commands = [
                    value
                    for operand in _compared_operands(node.test)
                    for value in self._command_keys(operand)
                ]
                handlers = set().union(*(self._function_references(statement) for statement in node.body))
                for command in commands:
                    dispatch.setdefault(command, set()).update(handlers)
            elif isinstance(node, ast.Match):
                for case in node.cases:
                    handlers = set().union(*(self._function_references(statement) for statement in case.body))
                    for command in _pattern_strings(case.pattern):
                        if command in self.command_names:
                            dispatch.setdefault(command, set()).update(handlers)
        return dispatch

    def _command_keys(self, key: ast.expr | None) -> list[str]:
        if key is None or isinstance(key, ast.Constant) and not isinstance(key.value, str):
            return []
        module = self.functions[MODULE_SCOPE][0]
        return [value for value in self._resolve(key, module) if value in self.command_names]

    def _api_modules(self) -> list[str]:
        modules = []
        for node in self.tree.body:
            if isinstance(node, ast.ImportFrom) and node.module and node.module.endswith("ApiModule"):
                modules.append(node.module)
        return modules


# Helpers -----------------------------------------------------------------------------


def _assigned_names(node: ast.AST) -> Iterator[tuple[str, ast.expr]]:
    if isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Name):
                yield target.id, node.value
    elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
        yield node.target.id, node.value


def _assigned_attributes(node: ast.AST) -> Iterator[tuple[str, ast.expr]]:
    if isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
                yield target.attr, node.value


def _flowing_names(expression: ast.expr) -> list[str]:
    """Variable names whose value reaches `expression` unchanged or by string building."""
    if isinstance(expression, ast.Name):
        return [expression.id]
    if isinstance(expression, ast.JoinedStr):
        return [name for value in expression.values for name in _flowing_names(value)]
    if isinstance(expression, ast.FormattedValue):
        return _flowing_names(expression.value)
    if isinstance(expression, ast.BinOp) and isinstance(expression.op, ast.Add | ast.Mod):
        return _flowing_names(expression.left) + _flowing_names(expression.right)
    if isinstance(expression, ast.IfExp):
        return _flowing_names(expression.body) + _flowing_names(expression.orelse)
    if isinstance(expression, ast.Call) and _callee_name(expression.func) in ("urljoin", "format"):
        return [name for arg in expression.args for name in _flowing_names(arg)]
    return []


def _quotes(line: str, piece: str) -> bool:
    """True when `piece` appears inside a string literal on `line` (not in a name or comment)."""
    index = line.find(piece)
    return index >= 0 and any(quote in line[:index] for quote in "\"'") and not line.lstrip().startswith("#")


def _callee_name(func: ast.expr) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _dotted(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    if isinstance(node, ast.Call):
        return _dotted(node.func)
    return ""


def _argument(call: ast.Call, spec: ArgSpec) -> ast.expr | None:
    if spec.keyword:
        for keyword in call.keywords:
            if keyword.arg == spec.keyword:
                return keyword.value
    if spec.position is not None and spec.position < len(call.args):
        candidate = call.args[spec.position]
        if not isinstance(candidate, ast.Starred) and not any(
            isinstance(arg, ast.Starred) for arg in call.args[: spec.position]
        ):
            return candidate
    return None


def _constant_verb(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.upper() in HTTP_METHODS:
        return node.value.upper()
    return None


def _heuristic_signature(call: ast.Call) -> Signature | None:
    """Any call passing an HTTP verb literal together with a path-like argument."""
    method_keyword = next((kw.value for kw in call.keywords if kw.arg == "method"), None)
    if _constant_verb(method_keyword):
        method = ArgSpec(None, "method")
        positional_path = 0
    elif call.args and _constant_verb(call.args[0]):
        method = ArgSpec(0, "method")
        positional_path = 1
    else:
        return None
    keywords = {kw.arg for kw in call.keywords}
    path_keyword = next((name for name in _PATH_KEYWORDS if name in keywords), None)
    return Signature(method, (ArgSpec(positional_path, path_keyword),))


def _merge_retry(inherited: RetryInfo, own: RetryInfo) -> RetryInfo:
    if own.has_retry is not None and inherited.lines:  # the call overrides the client's policy
        return own
    return RetryInfo(
        own.has_retry if own.has_retry is not None else inherited.has_retry,
        own.retry_count if own.retry_count is not None else inherited.retry_count,
        own.backoff or inherited.backoff,
        inherited.lines,
    )


def _is_path(value: str) -> bool:
    if not value or not _VALID_PATH.match(value) or value.upper() in HTTP_METHODS:
        return False
    literal = value.replace(PLACEHOLDER, "")
    if not re.search(r"[A-Za-z]{2,}", literal):
        return False
    if "/" not in value and not re.fullmatch(r"[\w.\-{}]+", value):
        return False
    return not literal.lower().endswith((".py", ".json", ".yml", ".md"))


def _pagination(text: str) -> str | None:
    for name, pattern in _PAGINATION:
        if pattern.search(text):
            return name
    return None


def _compared_operands(test: ast.expr) -> list[ast.expr]:
    """Operands of comparisons in `test`, with tuple/list/set members flattened."""
    operands: list[ast.expr] = []
    for node in ast.walk(test):
        if not isinstance(node, ast.Compare):
            continue
        for operand in [node.left, *node.comparators]:
            if isinstance(operand, ast.Tuple | ast.List | ast.Set):
                operands.extend(operand.elts)
            elif isinstance(operand, ast.Constant | ast.JoinedStr | ast.BinOp):
                operands.append(operand)
    return operands


def _pattern_strings(pattern: ast.pattern) -> list[str]:
    if isinstance(pattern, ast.MatchValue) and isinstance(pattern.value, ast.Constant):
        return [pattern.value.value] if isinstance(pattern.value.value, str) else []
    if isinstance(pattern, ast.MatchOr):
        return [value for item in pattern.patterns for value in _pattern_strings(item)]
    return []
