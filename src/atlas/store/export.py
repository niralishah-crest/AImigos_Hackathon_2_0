"""Export a copy of the knowledge store that is safe to publish with a deployment.

Indexed facts stay. Questions, answers, traces and cached LLM replies are removed.
"""

import gzip
import hashlib
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

_REMOVE_PRIVATE_ROWS = """
DELETE FROM agent_steps;
DELETE FROM agent_runs;
DELETE FROM llm_calls WHERE run_id IN (SELECT id FROM runs WHERE kind = 'ask');
DELETE FROM runs WHERE kind = 'ask';
DELETE FROM llm_cache;
"""


def export_public_db(source: Path, target: Path) -> str:
    """Write a gzipped, cleaned copy of `source` to `target`; return the SHA-256 of the gzip file."""
    if not source.exists():
        raise FileNotFoundError(f"Knowledge store not found: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="atlas-export-") as scratch:
        copy = Path(scratch) / "atlas.db"
        with (
            closing(sqlite3.connect(f"file:{source.resolve().as_posix()}?mode=ro", uri=True)) as original,
            closing(sqlite3.connect(copy)) as cleaned,
        ):
            original.backup(cleaned)
            cleaned.executescript(_REMOVE_PRIVATE_ROWS)
            # Deleted rows stay readable in free pages until the file is rebuilt.
            cleaned.execute("VACUUM")
        with (
            copy.open("rb") as plain,
            target.open("wb") as raw,
            gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as packed,
        ):
            shutil.copyfileobj(plain, packed)
    with target.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()
