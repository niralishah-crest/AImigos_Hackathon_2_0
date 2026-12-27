import demistomock as demisto  # noqa: F401
from CommonServerPython import *  # noqa: F401

from ContentClientApiModule import *  # noqa: E402


def main():
    run_collector(demisto.params())


if __name__ in ("__main__", "__builtin__", "builtins"):
    main()
