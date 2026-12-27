"""Parser registry. A source selects its parser by name in config/sources.yaml."""

from atlas.parsers.base import UnitParser
from atlas.parsers.datadog import DatadogIntegrationParser
from atlas.parsers.elastic import ElasticPackageParser
from atlas.parsers.netskope_ce import NetskopeCePluginParser
from atlas.parsers.sentinel import SentinelSolutionParser
from atlas.parsers.splunk_soar import SplunkSoarAppParser
from atlas.parsers.splunkbase import SplunkbaseAppParser
from atlas.parsers.xsoar import XsoarPackParser

_PARSERS: dict[str, UnitParser] = {
    parser.name: parser
    for parser in [
        SentinelSolutionParser(),
        XsoarPackParser(),
        SplunkSoarAppParser(),
        ElasticPackageParser(),
        DatadogIntegrationParser(),
        NetskopeCePluginParser(),
        SplunkbaseAppParser(),
    ]
}


def get_parser(name: str) -> UnitParser:
    if name not in _PARSERS:
        raise KeyError(f"Unknown parser '{name}'. Available: {sorted(_PARSERS)}")
    return _PARSERS[name]
