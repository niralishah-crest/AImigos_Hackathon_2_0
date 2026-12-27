"""Orchestrates stages 1-7 for each configured source, processing only new or changed units."""

import hashlib
import json
import logging
import sqlite3
from collections import Counter
from dataclasses import dataclass, field

from atlas.analytics.priority import refresh_priorities
from atlas.config import AtlasConfig, SourceConfig
from atlas.normalize.use_cases import UseCaseClassifier
from atlas.parsers import get_parser
from atlas.parsers.base import ParseError, UnitContext
from atlas.pipeline.acquire import AcquireError, acquire
from atlas.pipeline.discover import discover_units
from atlas.pipeline.relink import ProductLinker, apply_relinks, plan_relinks
from atlas.store import repository

logger = logging.getLogger(__name__)


@dataclass
class RunReport:
    run_id: int
    counters: Counter = field(default_factory=Counter)
    failures: list[str] = field(default_factory=list)
    failed_sources: list[str] = field(default_factory=list)


class IngestPipeline:
    def __init__(self, config: AtlasConfig, connection: sqlite3.Connection):
        self.config = config
        self.connection = connection
        self.linker = ProductLinker(config)
        self.classifier = UseCaseClassifier(config.use_cases)
        normalisation_config = json.dumps(
            config.use_cases.model_dump(), sort_keys=True
        )  # products are left out: relink.py applies product changes without re-processing units
        self.normalisation_fingerprint = hashlib.sha256(normalisation_config.encode()).hexdigest()[:16]

    def run(
        self, source_names: list[str] | None = None, force: bool = False, run_id: int | None = None
    ) -> RunReport:
        """Index the sources (None: all of them; an empty list: none, only product links are refreshed).

        Pass `run_id` to continue a run row created earlier (the API does this).
        """
        sources = (
            self.config.sources
            if source_names is None
            else [self.config.source(name) for name in source_names]
        )
        repository.init_schema(self.connection)
        repository.sync_reference_data(self.connection, self.config.use_cases.taxonomy, self.config.products)

        report = RunReport(
            run_id or repository.start_run(self.connection, "ingest", [source.name for source in sources])
        )
        status = "ok"
        try:
            for source in sources:
                try:
                    self._run_source(source, force, report)
                except (AcquireError, OSError) as error:  # one unreachable platform must not stop the others
                    logger.error("[%s] could not be indexed: %s", source.name, error)
                    report.failed_sources.append(source.name)
                    report.failures.append(f"{source.name}: {error}")
            report.counters["units_relinked"] = apply_relinks(
                self.connection, plan_relinks(self.connection, self.config)
            )
            repository.prune_unlinked_review_products(self.connection)
            report.counters["priority_rows"] = refresh_priorities(self.connection, self.config.priority)
        except Exception as error:
            status = "error"
            report.failures.append(str(error))
            raise
        finally:
            if report.failures and status == "ok":
                status = "partial"
            repository.finish_run(
                self.connection, report.run_id, status, dict(report.counters), report.failures
            )
        return report

    def _run_source(self, source: SourceConfig, force: bool, report: RunReport) -> None:
        parser = get_parser(source.parser)
        acquired = acquire(source, self.config.data_dir / "raw")
        report.failures.extend(acquired.failures)
        report.counters["units_failed"] += len(acquired.failures)
        source_id = repository.upsert_source(self.connection, source, acquired.commit_sha)
        linker = repository.make_linker(source, acquired.commit_sha)
        stored_hashes = repository.stored_unit_hashes(self.connection, source_id)
        current_products = repository.stored_unit_products(self.connection, source_id)

        fingerprint = f"{parser.name}@{parser.version}|{self.normalisation_fingerprint}"
        units = discover_units(source, acquired.root, fingerprint)
        logger.info("[%s] %d units discovered", source.name, len(units))
        for unit in units:
            report.counters["units_seen"] += 1
            if not force and stored_hashes.get(unit.path) == unit.content_hash:
                report.counters["units_skipped"] += 1
                continue
            try:
                parsed = parser.parse(UnitContext(repo_root=acquired.root, unit_dir=unit.directory))
            except (
                Exception
            ) as error:  # repositories can be added by users: one bad unit must not end the run
                expected = isinstance(error, (ParseError, OSError, ValueError))
                logger.warning("[%s] %s: %s", source.name, unit.path, error, exc_info=not expected)
                report.counters["units_failed"] += 1
                reason = str(error) if expected else f"unexpected content ({type(error).__name__}: {error})"
                report.failures.append(f"{unit.path}: {reason}")
                continue

            taxonomy_ids = [
                use_case.taxonomy_id
                or self.classifier.classify(
                    use_case.content_kind, use_case.classification_text, use_case.description
                )
                for use_case in parsed.use_cases
            ]
            repository.replace_integration(
                self.connection,
                source_id=source_id,
                unit_path=unit.path,
                content_hash=unit.content_hash,
                parsed=parsed,
                product=self.linker.product_for(
                    source.name,
                    unit.directory.name,
                    parsed.raw_product_names,
                    parsed.vendor_hint,
                    current_products.get(unit.path),
                ),
                taxonomy_ids=taxonomy_ids,
                categories=[self.classifier.category(taxonomy_id) for taxonomy_id in taxonomy_ids],
                linker=linker,
            )
            report.counters["units_changed"] += 1
            if unit.path not in stored_hashes:
                report.counters["units_new"] += 1  # also counted in units_changed
            report.counters["gaps"] += len(parsed.gaps)
            logger.info(
                "[%s] indexed %s (%d use cases, %d endpoints, %d mappings)",
                source.name,
                parsed.name,
                len(parsed.use_cases),
                len(parsed.endpoints),
                len(parsed.field_mappings),
            )
