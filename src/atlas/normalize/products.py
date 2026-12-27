"""Product entity resolution: map raw names ("Falcon", "CrowdStrike Falcon Endpoint Protection")
to one canonical product so counts are correct."""

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Literal

from atlas.config import ProductConfig

MatchMethod = Literal["exact", "contains", "fuzzy", "unresolved"]
FUZZY_THRESHOLD = 0.9
COMPACT_MIN_LENGTH = 6


@dataclass(frozen=True)
class ProductMatch:
    canonical_name: str
    vendor: str | None
    method: MatchMethod
    raw_name: str


def normalise_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()


class ProductResolver:
    def __init__(self, products: list[ProductConfig]):
        self._alias_to_product: dict[str, ProductConfig] = {}
        for product in products:
            for alias in [product.name, *product.aliases]:
                self._alias_to_product[normalise_name(alias)] = product
        exact_only = {normalise_name(alias) for product in products for alias in product.exact_only}
        self._aliases_longest_first = sorted(
            self._alias_to_product.keys() - exact_only, key=lambda alias: (-len(alias), alias)
        )

    def resolve(self, raw_name: str, vendor_hint: str | None = None) -> ProductMatch:
        name = normalise_name(raw_name)

        exact = self._alias_to_product.get(name)
        if exact:
            return ProductMatch(exact.name, exact.vendor, "exact", raw_name)

        padded = f" {name} "
        for alias in self._aliases_longest_first:
            if f" {alias} " in padded:
                product = self._alias_to_product[alias]
                return ProductMatch(product.name, product.vendor, "contains", raw_name)

        # Names written without spaces ("CrowdStrikeFalcon", "CorelightZeek", "carbonblackcloud"). Only long
        # aliases are matched this way, so a short one such as "nios" cannot hit inside an unrelated word.
        compact = name.replace(" ", "")
        for alias in self._aliases_longest_first:
            compact_alias = alias.replace(" ", "")
            if len(compact_alias) >= COMPACT_MIN_LENGTH and compact_alias in compact:
                product = self._alias_to_product[alias]
                return ProductMatch(product.name, product.vendor, "contains", raw_name)

        best_alias, best_score = None, 0.0
        for alias in self._alias_to_product:
            matcher = SequenceMatcher(None, name, alias)
            # Cheap upper bounds: most aliases can't reach the threshold, and ratio() is slow.
            if matcher.real_quick_ratio() < FUZZY_THRESHOLD or matcher.quick_ratio() < FUZZY_THRESHOLD:
                continue
            score = matcher.ratio()
            if score > best_score:
                best_alias, best_score = alias, score
        if best_alias and best_score >= FUZZY_THRESHOLD:
            product = self._alias_to_product[best_alias]
            return ProductMatch(product.name, product.vendor, "fuzzy", raw_name)

        return ProductMatch(raw_name.strip(), vendor_hint, "unresolved", raw_name)

    def resolve_first(self, raw_names: list[str], vendor_hint: str | None = None) -> ProductMatch:
        """Resolve the first name that matches a known product; otherwise the first name unresolved."""
        if not raw_names:
            raise ValueError("raw_names cannot be empty")
        for raw_name in raw_names:
            match = self.resolve(raw_name, vendor_hint)
            if match.method != "unresolved":
                return match
        return self.resolve(raw_names[0], vendor_hint)
