import argparse
import logging
import sys
from pathlib import Path

from atlas.config import load_config
from atlas.pipeline.runner import IngestPipeline
from atlas.store import repository

STATS_QUERIES = {
    "integrations": "SELECT COUNT(*) FROM integrations",
    "products": "SELECT COUNT(DISTINCT product_id) FROM integration_products",
    "products needing review": "SELECT COUNT(*) FROM products WHERE needs_review = 1",
    "use cases": "SELECT COUNT(*) FROM use_cases",
    "api endpoints": "SELECT COUNT(*) FROM api_endpoints",
    "field mappings": "SELECT COUNT(*) FROM field_mappings",
    "licence requirements": "SELECT COUNT(*) FROM licence_requirements",
    "evidence rows": "SELECT COUNT(*) FROM evidence",
    "open extraction gaps": "SELECT COUNT(*) FROM extraction_gaps WHERE status = 'open'",
}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="atlas", description="IntegrationAtlas pipeline")
    parser.add_argument("--config-dir", type=Path, default=Path("config"))
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--db", type=Path, default=None, help="Defaults to <data-dir>/atlas.db")
    parser.add_argument("-v", "--verbose", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("init-db", help="Create the database schema")

    ingest = commands.add_parser("ingest", help="Fetch, extract and index sources (incremental)")
    ingest.add_argument("--source", action="append", help="Only this source (repeatable)")
    ingest.add_argument("--force", action="store_true", help="Re-process units even if unchanged")

    commands.add_parser("stats", help="Show counts of indexed facts")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    db_path = args.db or args.data_dir / "atlas.db"
    connection = repository.connect(db_path)
    try:
        if args.command == "init-db":
            repository.init_schema(connection)
            print(f"Schema ready at {db_path}")
        elif args.command == "ingest":
            config = load_config(args.config_dir, args.data_dir)
            report = IngestPipeline(config, connection).run(args.source, force=args.force)
            print(f"Run {report.run_id}: {dict(report.counters)}")
            for failure in report.failures:
                print(f"  failed: {failure}")
        elif args.command == "stats":
            repository.init_schema(connection)
            for label, query in STATS_QUERIES.items():
                print(f"{label:>24}: {connection.execute(query).fetchone()[0]}")
    finally:
        connection.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
