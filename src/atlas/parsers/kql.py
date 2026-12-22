"""Extract field mappings from KQL `project` / `extend` / `project-rename` clauses.

Only high-precision cases are extracted: `Target = source.path` optionally wrapped in a single
cast such as `tostring(...)`. Complex expressions (iff, case, parse_json...) are skipped and left
for the LLM gap-fill stage.
"""

import re
from dataclasses import dataclass

_CLAUSE = re.compile(r"\|\s*(project-rename|project|extend)\b", re.IGNORECASE)
_ASSIGNMENT = re.compile(r"^\s*(?P<dst>[A-Za-z_][\w]*)\s*=\s*(?P<expr>.+?)\s*$", re.DOTALL)
_SIMPLE_SOURCE = re.compile(
    r"^(?:(?P<cast>to\w+)\(\s*)?"
    r"(?P<src>(?:[A-Za-z_][\w]*|\[\s*['\"][^'\"]+['\"]\s*\])"
    r"(?:\.[A-Za-z_][\w]*|\[\s*['\"][^'\"]+['\"]\s*\])*)"
    r"(?(cast)\s*\))$"
)
_LITERALS = {"true", "false", "null", "dynamic", "now"}


@dataclass(frozen=True)
class KqlMapping:
    src_field: str
    dst_field: str
    transform: str | None
    expression: str


def _split_top_level(clause_body: str) -> list[str]:
    parts, depth, quote, current = [], 0, "", []
    for char in clause_body:
        if quote:
            current.append(char)
            if char == quote:
                quote = ""
            continue
        if char in "'\"":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append("".join(current))
            current = []
            continue
        current.append(char)
    parts.append("".join(current))
    return parts


def _clause_bodies(query: str) -> list[str]:
    matches = list(_CLAUSE.finditer(query))
    bodies = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(query)
        body = query[match.end() : end]
        body = re.split(r"\|(?=\s*[a-z-]+\b)", body, maxsplit=1)[0]
        bodies.append(body)
    return bodies


def _normalise_source(src: str) -> str:
    # A bracket-quoted root column (`['cs-bytes']`) has no leading identifier, so drop the dot it gains.
    return re.sub(r"\[\s*['\"]([^'\"]+)['\"]\s*\]", r".\1", src).removeprefix(".")


def extract_mappings(query: str) -> list[KqlMapping]:
    mappings: list[KqlMapping] = []
    seen: set[tuple[str, str]] = set()
    for body in _clause_bodies(query):
        for part in _split_top_level(body):
            assignment = _ASSIGNMENT.match(part)
            if not assignment:
                continue
            expression = " ".join(assignment.group("expr").split())
            simple = _SIMPLE_SOURCE.match(expression)
            if not simple:
                continue
            src = _normalise_source(simple.group("src"))
            dst = assignment.group("dst")
            if src == dst or src.lower() in _LITERALS or (src, dst) in seen:
                continue
            seen.add((src, dst))
            mappings.append(KqlMapping(src, dst, simple.group("cast"), expression))
    return mappings
