import argparse
import json
import logging
import sqlite3
import sys
from pathlib import Path

from atlas.config import AtlasConfig, load_config
from atlas.llm.client import LLMClient, LLMUnavailable, load_dotenv
from atlas.pipeline.runner import IngestPipeline
from atlas.store import repository
from atlas.store.export import export_public_db

STATS_QUERIES = {
    "integrations": "SELECT COUNT(*) FROM integrations",
    "products": "SELECT COUNT(DISTINCT product_id) FROM integration_products",
    "products needing review": "SELECT COUNT(*) FROM products WHERE needs_review = 1",
    "use cases": "SELECT COUNT(*) FROM use_cases",
    "api endpoints": "SELECT COUNT(*) FROM api_endpoints",
    "  of which from LLM": "SELECT COUNT(DISTINCT fact_id) FROM evidence WHERE fact_table = 'api_endpoints' AND method = 'llm'",
    "field mappings": "SELECT COUNT(*) FROM field_mappings",
    "licence requirements": "SELECT COUNT(*) FROM licence_requirements",
    "vendor licence features": "SELECT COUNT(*) FROM product_licence_features",
    "evidence rows": "SELECT COUNT(*) FROM evidence",
    "open extraction gaps": "SELECT COUNT(*) FROM extraction_gaps WHERE status = 'open'",
    "filled extraction gaps": "SELECT COUNT(*) FROM extraction_gaps WHERE status = 'filled'",
    "priority rows (P1)": "SELECT COUNT(*) FROM priority_scores WHERE band = 'P1'",
    "questions answered": "SELECT COUNT(*) FROM agent_runs WHERE status = 'ok'",
}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atlas", description="IntegrationAtlas: map every connector, ask anything"
    )
    parser.add_argument("--config-dir", type=Path, default=Path("config"))
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--db", type=Path, default=None, help="Defaults to <data-dir>/atlas.db")
    parser.add_argument("-v", "--verbose", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("init-db", help="Create the database schema")

    ingest = commands.add_parser("ingest", help="Fetch, extract and index sources (incremental)")
    ingest.add_argument("--source", action="append", help="Only this source (repeatable)")
    ingest.add_argument("--force", action="store_true", help="Re-process units even if unchanged")
    ingest.add_argument("--fill-gaps", action="store_true", help="Run LLM gap-fill afterwards")

    fill = commands.add_parser("fill-gaps", help="LLM gap-fill for open extraction gaps (quote-verified)")
    fill.add_argument("--limit", type=int, default=None, help="At most this many gaps")

    commands.add_parser("prioritise", help="Recompute P1/P2/P3 priority scores")

    licences = commands.add_parser(
        "collect-licences", help="Fetch vendor licensing pages (config/vendor_docs.yaml)"
    )
    licences.add_argument("--force", action="store_true", help="Re-extract pages even if unchanged")
    licences.add_argument(
        "--no-llm", action="store_true", help="Store page text only; skip feature extraction"
    )

    ask = commands.add_parser("ask", help="Ask the Q&A agent a question")
    ask.add_argument("question")
    ask.add_argument("--json", action="store_true", help="Print the full JSON response")

    trace = commands.add_parser("trace", help="Show the trace of an answer")
    trace.add_argument("trace_id")

    serve = commands.add_parser("serve", help="Run the API and chat UI")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)

    export = commands.add_parser(
        "export-db", help="Write a gzipped copy without questions, answers and traces, for deployment"
    )
    export.add_argument("--out", type=Path, default=None, help="Defaults to <data-dir>/deploy/atlas.db.gz")

    commands.add_parser("stats", help="Show counts of indexed facts")
    return parser


def _fill_gaps(config: AtlasConfig, connection: sqlite3.Connection, limit: int | None) -> int:
    from atlas.llm.gap_fill import GapFillStage

    run_id = repository.start_run(connection, "fill_gaps", [])
    llm = LLMClient(config.llm, connection, run_id)
    status = "ok"
    try:
        counters = GapFillStage(config, connection, llm).run(limit)
    except LLMUnavailable as error:
        print(f"LLM unavailable: {error}", file=sys.stderr)
        status, counters = "error", {}
    usage = {"tokens_in": llm.tokens_in, "tokens_out": llm.tokens_out, "cost_usd": llm.cost_usd}
    repository.finish_run(connection, run_id, status, usage)
    print(f"Gap-fill run {run_id}: {dict(counters)}; tokens {llm.tokens_used}, ${llm.cost_usd:.4f}")
    if counters:
        from atlas.analytics.priority import refresh_priorities

        refresh_priorities(connection, config.priority)
    return 0 if status == "ok" else 1


def _collect_licences(config: AtlasConfig, connection: sqlite3.Connection, force: bool, use_llm: bool) -> int:
    from atlas.analytics.priority import refresh_priorities
    from atlas.licensing.collector import LicenceCollector

    if not config.vendor_docs.vendor_docs:
        print("No vendor pages configured. Add product URLs to config/vendor_docs.yaml first.")
        return 0
    run_id = repository.start_run(connection, "collect_licences", [])
    llm = LLMClient(config.llm, connection, run_id) if use_llm else None
    status = "ok"
    try:
        counters = LicenceCollector(config, connection, llm).run(force)
    except LLMUnavailable as error:
        print(f"LLM unavailable: {error}", file=sys.stderr)
        status, counters = "error", {}
    usage = (
        {"tokens_in": llm.tokens_in, "tokens_out": llm.tokens_out, "cost_usd": llm.cost_usd} if llm else {}
    )
    repository.finish_run(connection, run_id, status, usage)
    refresh_priorities(connection, config.priority)
    print(f"Licence collection run {run_id}: {dict(counters)}")
    return 0 if status == "ok" else 1


def _ask(config: AtlasConfig, db_path: Path, question: str, as_json: bool) -> int:
    from atlas.agent.loop import Agent, AgentUnavailableError

    connection = repository.connect(db_path)
    try:
        repository.init_schema(connection)
    finally:
        connection.close()

    try:
        answer = Agent(config, db_path).ask(question)
    except AgentUnavailableError as error:
        print(f"Agent unavailable: {error} (trace {error.trace_id})", file=sys.stderr)
        return 1
    if as_json:
        print(json.dumps(answer.to_dict(), indent=2))
        return 0
    print(answer.answer)
    if answer.citations:
        print("\nSources:")
        for citation in answer.citations:
            print(
                f"  [{citation['id']}] {citation['title']}  {citation['url'] or citation.get('file_path', '')}"
            )
    usage = answer.usage
    print(
        f"\n{usage['tool_calls']} tool calls, {usage['tokens_in']} in / {usage['tokens_out']} out tokens, "
        f"${usage['cost_usd']:.4f}, {usage['latency_ms'] / 1000:.1f}s. Trace: {answer.trace_id}"
    )
    return 0


def _trace(connection: sqlite3.Connection, trace_id: str) -> int:
    from atlas.agent.loop import load_trace

    data = load_trace(connection, trace_id)
    if data is None:
        print(f"Unknown trace {trace_id}", file=sys.stderr)
        return 1
    print(
        f"Q: {data['question']}\nStatus: {data['status']}, {data['tool_calls']} tool calls, ${data['cost_usd']:.4f}\n"
    )
    for step in data["steps"]:
        flag = " [error]" if step["is_error"] else ""
        rows = f" ({step['row_count']} rows)" if step["row_count"] is not None else ""
        print(f"{step['step']:>2}. {step['kind']}: {step['name']}{rows}{flag}")
        if step["input"]:
            print(f"    in:  {step['input'][:300]}")
        if step["output"]:
            print(f"    out: {step['output'][:300]}")
    print(f"\nA: {data['answer']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    for noisy in ("httpx", "httpx2", "anthropic", "openai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    load_dotenv()
    db_path = args.db or args.data_dir / "atlas.db"
    config = load_config(args.config_dir, args.data_dir)

    if args.command == "serve":
        import uvicorn

        from atlas.api.app import create_app

        uvicorn.run(create_app(config, db_path), host=args.host, port=args.port)
        return 0
    if args.command == "export-db":
        target = args.out or args.data_dir / "deploy" / "atlas.db.gz"
        checksum = export_public_db(db_path, target)
        print(f"Wrote {target} ({target.stat().st_size:,} bytes)\nATLAS_DB_SHA256={checksum}")
        return 0
    if args.command == "ask":
        return _ask(config, db_path, args.question, args.json)

    connection = repository.connect(db_path)
    try:
        repository.init_schema(connection)
        if args.command == "init-db":
            print(f"Schema ready at {db_path}")
        elif args.command == "ingest":
            report = IngestPipeline(config, connection).run(args.source, force=args.force)
            print(f"Run {report.run_id}: {dict(report.counters)}")
            for failure in report.failures:
                print(f"  failed: {failure}")
            if args.fill_gaps:
                return max(_fill_gaps(config, connection, None), int(bool(report.failed_sources)))
            return int(bool(report.failed_sources))
        elif args.command == "fill-gaps":
            return _fill_gaps(config, connection, args.limit)
        elif args.command == "prioritise":
            from atlas.analytics.priority import refresh_priorities

            print(f"{refresh_priorities(connection, config.priority)} priority rows written")
        elif args.command == "collect-licences":
            return _collect_licences(config, connection, args.force, not args.no_llm)
        elif args.command == "trace":
            return _trace(connection, args.trace_id)
        elif args.command == "stats":
            for label, query in STATS_QUERIES.items():
                print(f"{label:>26}: {connection.execute(query).fetchone()[0]}")
    finally:
        connection.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
