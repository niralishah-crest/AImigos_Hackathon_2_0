"""Parser registry. A source selects its parser by name in config/sources.yaml."""

from atlas.parsers.base import UnitParser
from atlas.parsers.sentinel import SentinelSolutionParser

_PARSERS: dict[str, UnitParser] = {parser.name: parser for parser in [SentinelSolutionParser()]}


def get_parser(name: str) -> UnitParser:
    if name not in _PARSERS:
        raise KeyError(f"Unknown parser '{name}'. Available: {sorted(_PARSERS)}")
    return _PARSERS[name]
