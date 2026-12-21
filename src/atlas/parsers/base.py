import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import yaml

from atlas.models import Evidence, ParsedIntegration

logger = logging.getLogger(__name__)


class ParseError(Exception):
    def __init__(self, unit: str, reason: str):
        self.unit = unit
        super().__init__(f"Cannot parse {unit}: {reason}")


@dataclass
class UnitContext:
    """One integration unit (a folder) inside a checked-out source."""

    repo_root: Path
    unit_dir: Path
    _text_cache: dict[Path, str] = field(default_factory=dict)

    def rel(self, path: Path) -> str:
        return path.relative_to(self.repo_root).as_posix()

    def find(self, relative: str) -> Path | None:
        """Case-insensitive lookup of a path below the unit (Sentinel mixes `Data/` and `data/`)."""
        current = self.unit_dir
        for part in Path(relative).parts:
            exact = current / part
            if exact.exists():
                current = exact
                continue
            matches = [child for child in current.iterdir() if child.name.lower() == part.lower()]
            if not matches:
                return None
            current = matches[0]
        return current

    def text(self, path: Path) -> str:
        if path not in self._text_cache:
            self._text_cache[path] = path.read_text(encoding="utf-8-sig", errors="replace")
        return self._text_cache[path]

    def json(self, path: Path) -> Any:
        return json.loads(self.text(path))

    def yaml(self, path: Path) -> Any:
        return yaml.safe_load(self.text(path))

    def try_json(self, path: Path) -> Any | None:
        try:
            return self.json(path)
        except (OSError, ValueError) as error:
            logger.warning("Skipping unreadable JSON %s: %s", self.rel(path), error)
            return None

    def try_yaml(self, path: Path) -> Any | None:
        try:
            return self.yaml(path)
        except (OSError, yaml.YAMLError) as error:
            logger.warning("Skipping unreadable YAML %s: %s", self.rel(path), error)
            return None

    def evidence(self, path: Path, needle: str | None = None, confidence: float = 1.0) -> Evidence:
        """Evidence pointing at the first line of `path` containing `needle` (whole file if absent)."""
        line = find_line(self.text(path), needle) if needle else None
        quote = _line_at(self.text(path), line) if line else None
        return Evidence(
            file_path=self.rel(path),
            line_start=line,
            line_end=line,
            quote=quote,
            confidence=confidence,
        )


def find_line(text: str, needle: str) -> int | None:
    for candidate in (needle, json.dumps(needle)[1:-1]):
        index = text.find(candidate)
        if index >= 0:
            return text.count("\n", 0, index) + 1
    return None


def _line_at(text: str, line: int) -> str:
    lines = text.splitlines()
    return lines[line - 1].strip()[:500] if 0 < line <= len(lines) else ""


class UnitParser(Protocol):
    name: str
    version: str

    def parse(self, context: UnitContext) -> ParsedIntegration: ...
