"""Does a folder, repository or integration name look like the product a user typed?

Looser than ProductResolver, because a person confirms every match: names are also split at capitals, so
"ZscalerZPA" matches the alias "zpa".
"""

import re
from typing import Literal

from atlas.normalize.products import COMPACT_MIN_LENGTH, normalise_name

Strength = Literal["strong", "weak"]
_CAPITAL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def _contains(candidate: str, name: str) -> bool:
    wanted = normalise_name(name)
    if not wanted:
        return False
    plain = normalise_name(candidate)
    split = normalise_name(_CAPITAL_BOUNDARY.sub(" ", candidate))
    if f" {wanted} " in f" {plain} " or f" {wanted} " in f" {split} ":
        return True
    compact = wanted.replace(" ", "")
    return len(compact) >= COMPACT_MIN_LENGTH and compact in plain.replace(" ", "")


def vendor_hint(names: list[str], vendor: str | None) -> str | None:
    """The vendor, or the first word of a longer product name."""
    words = names[0].split() if names else []
    return vendor or (words[0] if len(words) > 1 else None)


def match_strength(candidate: str, names: list[str], vendor: str | None = None) -> Strength | None:
    """strong: the product name or an alias; weak: only the vendor (or the first word of the name)."""
    if any(_contains(candidate, name) for name in names):
        return "strong"
    hint = vendor_hint(names, vendor)
    return "weak" if hint and _contains(candidate, hint) else None
