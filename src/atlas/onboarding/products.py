"""Find a target product on every configured platform and build the configuration that adds it."""

import re
import sqlite3
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from atlas.config import AtlasConfig, OnboardedConfig, ProductConfig, SourceConfig, merge_products
from atlas.normalize.products import normalise_name
from atlas.onboarding import LookupFailed, OnboardingError
from atlas.onboarding.catalog import Catalog
from atlas.onboarding.matching import match_strength, vendor_hint
from atlas.pipeline.relink import Relink, plan_relinks

MAX_WEAK_PER_SOURCE = 20
MIN_NAME_LENGTH = 2
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

Status = Literal["new", "indexed", "unassigned", "other_product"]


def clean_name(value: str) -> str:
    value = " ".join(value.split())
    if _CONTROL.search(value) or len(value) > 100:
        raise ValueError("must be at most 100 plain characters")
    return value


class ProductDraft(BaseModel):
    name: str
    vendor: str | None = None
    aliases: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("name")
    @classmethod
    def usable_name(cls, value: str) -> str:
        value = clean_name(value)
        if len(normalise_name(value)) < MIN_NAME_LENGTH:
            raise ValueError("must have at least two letters or digits")
        return value

    @field_validator("vendor")
    @classmethod
    def usable_vendor(cls, value: str | None) -> str | None:
        return clean_name(value) or None if value else None

    @field_validator("aliases")
    @classmethod
    def usable_aliases(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(cls.usable_name(value) for value in values if value.strip()))

    @property
    def names(self) -> list[str]:
        return [self.name, *self.aliases]


class Selection(BaseModel):
    source: str
    name: str


@dataclass
class Match:
    """One tickable row. `name` is a folder, a repository or, for Splunkbase, a search term."""

    source: str
    platform: str
    name: str
    title: str
    status: Status
    selected: bool
    reason: str
    current_product: str | None = None
    apps: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class _Indexed:
    title: str
    product: str
    needs_review: bool


def _indexed_units(connection: sqlite3.Connection) -> dict[str, dict[str, _Indexed]]:
    units: dict[str, dict[str, _Indexed]] = defaultdict(dict)
    for row in connection.execute(
        "SELECT s.name AS source, u.path, i.name, p.canonical_name, p.needs_review FROM integrations i "
        "JOIN integration_units u ON u.id = i.unit_id JOIN sources s ON s.id = u.source_id "
        "JOIN integration_products ip ON ip.integration_id = i.id JOIN products p ON p.id = ip.product_id"
    ):
        unit = row["path"].rsplit("/", 1)[-1]
        units[row["source"]][unit] = _Indexed(row["name"], row["canonical_name"], bool(row["needs_review"]))
    return units


def conflicts(config: AtlasConfig, draft: ProductDraft) -> list[dict]:
    """Names in the draft that already belong to a different product."""
    owners = {
        normalise_name(name): product.name
        for product in config.products
        for name in [product.name, *product.aliases]
    }
    found = []
    for name in draft.names:
        owner = owners.get(normalise_name(name))
        if owner and owner != draft.name:
            found.append({"name": name, "product": owner})
    return found


def _with_product(config: AtlasConfig, draft: ProductDraft) -> AtlasConfig:
    added = ProductConfig(name=draft.name, vendor=draft.vendor, aliases=draft.aliases)
    return config.model_copy(update={"products": merge_products(config.products, [added])})


def _moves(connection: sqlite3.Connection, config: AtlasConfig, draft: ProductDraft) -> list[Relink]:
    """Indexed integrations the new names would move to this product."""
    unrestricted = _with_product(config, draft).model_copy(update={"base_products": None})
    relinks = plan_relinks(connection, unrestricted)
    return [relink for relink in relinks if relink.target.canonical_name == draft.name]


class ProductFinder:
    def __init__(
        self, config: AtlasConfig, connection: sqlite3.Connection, catalog: Catalog, draft: ProductDraft
    ):
        self.config = config
        self.catalog = catalog
        self.draft = draft
        self.indexed = _indexed_units(connection)
        self.moves = {(move.source, move.unit) for move in _moves(connection, config, draft)}

    def _match(self, source: SourceConfig, unit: str, strength: str | None) -> Match:
        known = self.indexed[source.name].get(unit) if source.name in self.indexed else None
        status: Status = "new"
        reason = "" if strength == "strong" else "vendor match only"
        if known and known.product == self.draft.name:
            status, reason = "indexed", "already indexed"
        elif known and known.needs_review:
            status, reason = "unassigned", "indexed, not assigned to a known product"
        elif known:
            status, reason = "other_product", f"now counted under {known.product}"
        return Match(
            source=source.name,
            platform=source.platform,
            name=unit,
            title=known.title if known else unit,
            status=status,
            selected=status in ("new", "unassigned") and strength == "strong",
            reason=reason,
            current_product=known.product if known else None,
        )

    def folders(self, source: SourceConfig) -> list[Match]:
        indexed = self.indexed.get(source.name, {})
        matches = []
        for unit in dict.fromkeys([*self.catalog.units(source), *indexed]):
            strength = match_strength(unit, self.draft.names, self.draft.vendor)
            if (source.name, unit) in self.moves:
                strength = "strong"
            elif unit in indexed and strength != "strong":
                strength = match_strength(indexed[unit].title, self.draft.names, self.draft.vendor)
            if strength:
                matches.append((strength, self._match(source, unit, strength)))
        strong = [match for strength, match in matches if strength == "strong"]
        weak = [match for strength, match in matches if strength == "weak"]
        return [*strong, *weak[:MAX_WEAK_PER_SOURCE]]

    def terms(self, source: SourceConfig) -> list[Match]:
        """Splunkbase is configured by search term, so each term that finds add-ons is one row."""
        indexed = self.indexed.get(source.name, {})
        configured = {query.casefold() for query in source.queries}
        matches = []
        listed: set[str] = set()
        names = {name.casefold() for name in self.draft.names}
        vendor = vendor_hint(self.draft.names, self.draft.vendor)
        vendor_terms = [vendor] if vendor and vendor.casefold() not in names else []
        for term in [*self.draft.names, *vendor_terms]:
            apps = self.catalog.apps(source, term)
            if not apps:
                continue
            for app in apps:
                known = indexed.get(app["uid"])
                app["product"] = known.product if known else None
            listed |= {app["uid"] for app in apps}
            products = {app["product"] for app in apps}
            others = sorted(
                {
                    indexed[app["uid"]].product
                    for app in apps
                    if app["uid"] in indexed
                    and not indexed[app["uid"]].needs_review
                    and app["product"] != self.draft.name
                }
            )
            count = f"{len(apps)} add-on{'s' if len(apps) != 1 else ''}"
            if term.casefold() in configured and products == {self.draft.name}:
                status, reason = "indexed", f"{count}, already indexed"
            elif others:
                status, reason = "other_product", f"{count}, some now counted under {', '.join(others)}"
            else:
                status, reason = "new", count
            if term in vendor_terms and status != "indexed":
                reason += ", vendor match only"
            matches.append(
                Match(
                    source=source.name,
                    platform=source.platform,
                    name=term,
                    title=f'Search "{term}"',
                    status=status,
                    selected=status == "new" and term not in vendor_terms,
                    reason=reason,
                    current_product=", ".join(others) or None,
                    apps=apps,
                )
            )
        # Add-ons that would move although no term finds them.
        for unit in indexed:
            if (source.name, unit) in self.moves and unit not in listed:
                matches.append(self._match(source, unit, "strong"))
        return matches

    def find(self, source: SourceConfig) -> list[Match]:
        return self.terms(source) if source.type == "splunkbase" else self.folders(source)


def preview_product(
    config: AtlasConfig, connection: sqlite3.Connection, catalog: Catalog, draft: ProductDraft
) -> dict:
    finder = ProductFinder(config, connection, catalog, draft)

    def search(source: SourceConfig) -> dict:
        result = {"source": source.name, "platform": source.platform, "matches": [], "error": None}
        try:
            result["matches"] = [asdict(match) for match in finder.find(source)]
        except LookupFailed as error:
            result["error"] = str(error)
        return result

    with ThreadPoolExecutor(max_workers=4) as pool:
        platforms = list(pool.map(search, config.sources))
    return {
        "product": draft.model_dump(),
        "exists": any(product.name == draft.name for product in config.products),
        "conflicts": conflicts(config, draft),
        "platforms": platforms,
    }


def product_addition(
    config: AtlasConfig,
    connection: sqlite3.Connection,
    catalog: Catalog,
    draft: ProductDraft,
    selections: list[Selection],
) -> tuple[OnboardedConfig, list[str]]:
    """The configuration to add, and the sources that have something new to index."""
    taken = conflicts(config, draft)
    if taken:
        raise OnboardingError(f"'{taken[0]['name']}' already belongs to {taken[0]['product']}.")
    finder = ProductFinder(config, connection, catalog, draft)
    chosen: dict[str, set[str]] = defaultdict(set)
    for selection in selections:
        chosen[selection.source].add(selection.name)

    known_sources = {source.name: source for source in config.sources}
    links: dict[str, dict[str, str]] = defaultdict(dict)
    extend: dict[str, list[str]] = {}
    to_index = []
    for source_name, names in chosen.items():
        source = known_sources.get(source_name)
        if source is None:
            raise OnboardingError(f"Unknown source: {source_name}")
        offered = {match.name: match for match in finder.find(source)}
        unknown = sorted(names - offered.keys())
        if unknown:
            raise OnboardingError(f"{source.platform} no longer offers: {', '.join(unknown)}. Search again.")
        for name in sorted(names):
            units = [app["uid"] for app in offered[name].apps] or [name]
            links[source_name].update(dict.fromkeys(units, draft.name))
        additions = sorted(
            name for name in names if offered[name].apps or name not in finder.indexed.get(source_name, {})
        )
        configured = {value.casefold() for value in getattr(source, source.selection_field)}
        if additions and not source.indexes_everything:
            missing = [name for name in additions if name.casefold() not in configured]
            if missing:
                extend[source_name] = missing
        if additions:
            to_index.append(source_name)

    # What the user saw and left unticked stays where it is.
    for move in _moves(connection, config, draft):
        links[move.source].setdefault(move.unit, move.current)

    addition = OnboardedConfig(
        products=[ProductConfig(name=draft.name, vendor=draft.vendor, aliases=draft.aliases)],
        extend_sources=extend,
        links=dict(links),
    )
    return addition, to_index
