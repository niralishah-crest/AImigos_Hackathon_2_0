"""Stage F: prioritisation (design section 10).

Ranks (product, taxonomy use case) pairs into P1 / P2 / P3 from indexed data only. Weights,
bands and signal mappings come from config/priority.yaml, so the method is documented and tunable.

Signals (0..1):
  prevalence            With several platforms indexed: platforms implementing the use case for this
                        product / platforms with any integration for it. With one platform (today:
                        Sentinel only): products implementing the use case / all products (peer demand).
  momentum              Share of all implementations of the use case added in the last N months.
  licence_accessibility Worst licence tier found for the use case (licensed < unknown < trial/none).
  foundation            Ingestion before detection/enrichment before response actions.
  gap                   1 if the target platform lacks it for this product while peers have it there.
"""

import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from atlas.config import PriorityConfig

_TIER_ORDER = ["licensed", "unknown", "trial", "nfr"]  # worst first


@dataclass
class PriorityRow:
    product_id: int
    taxonomy_id: str
    implemented: bool
    prevalence: float
    momentum: float
    licence_accessibility: float
    foundation: float
    gap: float
    score: float
    band: str
    explanation: str


def _months_before(today: date, months: int) -> str:
    year, month = today.year, today.month - months
    while month <= 0:
        month += 12
        year -= 1
    return date(year, month, min(today.day, 28)).isoformat()


def compute_priorities(
    connection: sqlite3.Connection, config: PriorityConfig, today: date | None = None
) -> list[PriorityRow]:
    today = today or date.today()
    cutoff = _months_before(today, config.momentum_window_months)

    # (product_id, platform, taxonomy_id) implementations, with dates.
    rows = connection.execute(
        "SELECT ip.product_id, pl.name AS platform, uc.taxonomy_id, uc.date_added "
        "FROM use_cases uc JOIN integrations i ON i.id = uc.integration_id "
        "JOIN platforms pl ON pl.id = i.platform_id "
        "JOIN integration_products ip ON ip.integration_id = i.id"
    ).fetchall()
    product_platforms: dict[int, set[str]] = defaultdict(set)
    for row in connection.execute(
        "SELECT ip.product_id, pl.name FROM integration_products ip JOIN integrations i ON i.id = ip.integration_id "
        "JOIN platforms pl ON pl.id = i.platform_id"
    ):
        product_platforms[row[0]].add(row[1])
    products = sorted(product_platforms)
    if not products:
        return []

    implemented: dict[tuple[int, str], set[str]] = defaultdict(set)  # (product, taxonomy) -> platforms
    implementers: dict[str, set[int]] = defaultdict(set)  # taxonomy -> products
    implementers_on: dict[tuple[str, str], set[int]] = defaultdict(set)  # (taxonomy, platform) -> products
    dated: dict[str, list[str]] = defaultdict(list)  # taxonomy -> dates of implementations
    for row in rows:
        key = (row["product_id"], row["taxonomy_id"])
        implemented[key].add(row["platform"])
        implementers[row["taxonomy_id"]].add(row["product_id"])
        implementers_on[(row["taxonomy_id"], row["platform"])].add(row["product_id"])
        if row["date_added"]:
            dated[row["taxonomy_id"]].append(row["date_added"])

    licence_tiers = _licence_tiers(connection)
    all_platforms = {platform for platforms in product_platforms.values() for platform in platforms}
    multi_platform = len(all_platforms) > 1
    target = config.target_platform
    taxonomy_ids = sorted(t for t in implementers if t not in config.exclude_taxonomy)

    results = []
    for product_id in products:
        for taxonomy_id in taxonomy_ids:
            platforms_with_it = implemented.get((product_id, taxonomy_id), set())
            is_implemented = bool(platforms_with_it)

            if multi_platform:
                prevalence = len(platforms_with_it) / len(product_platforms[product_id])
                prevalence_note = f"{len(platforms_with_it)}/{len(product_platforms[product_id])} platforms"
            else:
                prevalence = len(implementers[taxonomy_id]) / len(products)
                prevalence_note = f"{len(implementers[taxonomy_id])}/{len(products)} products"

            dates = dated.get(taxonomy_id, [])
            recent = sum(1 for value in dates if value >= cutoff)
            momentum = recent / len(dates) if dates else 0.0

            tier = licence_tiers.get((product_id, taxonomy_id)) or licence_tiers.get((product_id, None))
            licence_key = tier or "none_noted"
            licence = config.licence_scores.get(licence_key, 0.5)

            foundation = config.foundation_value(taxonomy_id)

            gap = 0.0
            gap_note = "implemented" if is_implemented else "not implemented"
            if target and target not in platforms_with_it:
                peers = implementers_on.get((taxonomy_id, target), set()) - {product_id}
                if peers:
                    gap = 1.0
                    gap_note = f"missing on {target}; {len(peers)} peer products have it"

            weights = config.weights
            score = (
                weights.get("prevalence", 0) * prevalence
                + weights.get("momentum", 0) * momentum
                + weights.get("licence_accessibility", 0) * licence
                + weights.get("foundation", 0) * foundation
                + weights.get("gap", 0) * gap
            )
            explanation = (
                f"prevalence {prevalence:.2f} ({prevalence_note}); "
                f"momentum {momentum:.2f} ({recent}/{len(dates)} implementations dated since {cutoff}); "
                f"licence {licence:.2f} ({licence_key}); foundation {foundation:.2f}; gap {gap:.0f} ({gap_note})"
            )
            results.append(
                PriorityRow(
                    product_id=product_id,
                    taxonomy_id=taxonomy_id,
                    implemented=is_implemented,
                    prevalence=round(prevalence, 4),
                    momentum=round(momentum, 4),
                    licence_accessibility=licence,
                    foundation=foundation,
                    gap=gap,
                    score=round(score, 4),
                    band=config.band(score),
                    explanation=explanation,
                )
            )
    return results


def _licence_tiers(connection: sqlite3.Connection) -> dict[tuple[int, str | None], str]:
    """Worst tier per (product, taxonomy id); key (product, None) holds integration-level requirements.

    Vendor documentation (product_licence_features) overrides connector-derived tiers when it names
    the use case.
    """
    found: dict[tuple[int, str | None], set[str]] = defaultdict(set)
    for row in connection.execute(
        "SELECT ip.product_id, uc.taxonomy_id, lr.tier FROM licence_requirements lr "
        "JOIN integration_products ip ON ip.integration_id = lr.integration_id "
        "LEFT JOIN use_cases uc ON uc.id = lr.use_case_id"
    ):
        found[(row[0], row[1])].add(row[2])
    vendor: dict[tuple[int, str | None], set[str]] = defaultdict(set)
    for row in connection.execute(
        "SELECT product_id, taxonomy_id, tier FROM product_licence_features WHERE taxonomy_id IS NOT NULL"
    ):
        vendor[(row[0], row[1])].add(row[2])
    found.update(vendor)
    return {key: next(t for t in _TIER_ORDER if t in tiers) for key, tiers in found.items() if tiers}


def store_priorities(
    connection: sqlite3.Connection, rows: list[PriorityRow], target_platform: str | None
) -> int:
    with connection:
        connection.execute("DELETE FROM priority_scores")
        connection.executemany(
            "INSERT INTO priority_scores (product_id, taxonomy_id, target_platform, implemented, prevalence, momentum, "
            "licence_accessibility, foundation, gap, score, band, explanation) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    row.product_id,
                    row.taxonomy_id,
                    target_platform,
                    int(row.implemented),
                    row.prevalence,
                    row.momentum,
                    row.licence_accessibility,
                    row.foundation,
                    row.gap,
                    row.score,
                    row.band,
                    row.explanation,
                )
                for row in rows
            ],
        )
    return len(rows)


def refresh_priorities(
    connection: sqlite3.Connection, config: PriorityConfig, today: date | None = None
) -> int:
    return store_priorities(connection, compute_priorities(connection, config, today), config.target_platform)
