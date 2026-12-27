"""Re-resolve the product of indexed integrations from their stored names, without fetching or parsing.

Product names and aliases are therefore not part of a unit's fingerprint: changing them costs one pass
over the store instead of re-processing every unit.
"""

import json
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache

from atlas.config import AtlasConfig, ProductConfig
from atlas.normalize.products import ProductMatch, ProductResolver
from atlas.store import repository

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Relink:
    integration_id: int
    source: str
    unit: str
    integration: str
    platform: str
    current: str
    current_needs_review: bool
    target: ProductMatch


class ProductLinker:
    """Decides which product an integration belongs to.

    A link made in the UI comes first, then name matching. An integration that is already indexed joins a
    product through a name added in the UI only by a link: the user was told that nothing else moves.
    """

    def __init__(self, config: AtlasConfig):
        self._links = config.links
        self._vendors = {product.name: product.vendor for product in config.products}
        self._resolve = self._cached(config.products)
        self._resolve_base = (
            self._resolve if config.base_products is None else self._cached(config.base_products)
        )

    @staticmethod
    def _cached(products: list[ProductConfig]) -> Callable[[tuple[str, ...], str | None], ProductMatch]:
        resolver = ProductResolver(products)
        return cache(lambda names, vendor: resolver.resolve_first(list(names), vendor))

    def linked(self, source: str, unit: str, raw_name: str) -> ProductMatch | None:
        name = self._links.get(source, {}).get(unit)
        if name is None:
            return None
        if name not in self._vendors:  # a placeholder, or a product since renamed or removed by hand
            return ProductMatch(name, None, "unresolved", raw_name)
        # "exact": the table's CHECK constraint predates links and cannot be widened in place.
        return ProductMatch(name, self._vendors[name], "exact", raw_name)

    def product_for(
        self, source: str, unit: str, names: list[str], vendor: str | None, current: str | None
    ) -> ProductMatch:
        """`current` is the product the integration is indexed under, None for a new integration."""
        linked = self.linked(source, unit, names[0])
        if linked:
            return linked
        target = self._resolve(tuple(names), vendor)
        if current is None or target.canonical_name == current:
            return target
        return self._resolve_base(tuple(names), vendor)


def plan_relinks(connection: sqlite3.Connection, config: AtlasConfig) -> list[Relink]:
    linker = ProductLinker(config)
    rows = connection.execute(
        "SELECT i.id, i.name, s.name AS source, u.path, u.raw_names, u.vendor_hint, pl.name AS platform, "
        "p.canonical_name, p.needs_review, ip.raw_name FROM integrations i "
        "JOIN integration_units u ON u.id = i.unit_id JOIN sources s ON s.id = u.source_id "
        "JOIN platforms pl ON pl.id = i.platform_id JOIN integration_products ip ON ip.integration_id = i.id "
        "JOIN products p ON p.id = ip.product_id ORDER BY pl.name, i.name"
    ).fetchall()
    relinks = []
    stale_links = set()
    for row in rows:
        unit = row["path"].rsplit("/", 1)[-1]
        names = json.loads(row["raw_names"]) if row["raw_names"] else [row["raw_name"]]
        target = linker.product_for(row["source"], unit, names, row["vendor_hint"], row["canonical_name"])
        linked = linker.linked(row["source"], unit, names[0]) is not None
        if target.method == "unresolved" and not row["raw_names"] and not linked:
            continue  # only one of its names is known, so "no match" proves nothing
        if target.canonical_name == row["canonical_name"]:
            if linked and target.method == "unresolved" and not row["needs_review"]:
                stale_links.add(target.canonical_name)
            continue
        relinks.append(
            Relink(
                integration_id=row["id"],
                source=row["source"],
                unit=unit,
                integration=row["name"],
                platform=row["platform"],
                current=row["canonical_name"],
                current_needs_review=bool(row["needs_review"]),
                target=target,
            )
        )
    for name in sorted(stale_links):
        logger.warning("config/onboarded.yaml links integrations to %r, which is not configured", name)
    return relinks


def apply_relinks(connection: sqlite3.Connection, relinks: list[Relink]) -> int:
    with connection:
        for relink in relinks:
            repository.replace_product_link(connection, relink.integration_id, relink.target)
    return len(relinks)
