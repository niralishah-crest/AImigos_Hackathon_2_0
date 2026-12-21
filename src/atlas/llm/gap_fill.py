"""LLM gap-fill stage (stage 5). Not implemented yet: the pipeline records gaps in
`extraction_gaps` and this interface is where a model-backed implementation plugs in.

Contract for implementations:
  * Input: one gap plus the small slice of source files it names.
  * Output: facts in the same Parsed* models, each with Evidence(method="llm") whose `quote`
    is copied verbatim from the source file.
  * `verify_quote` must pass for every fact; facts that fail are dropped.
"""

from pathlib import Path
from typing import Protocol

from atlas.models import ExtractionGap, ParsedIntegration


class GapFiller(Protocol):
    def fill(
        self, integration: ParsedIntegration, gap: ExtractionGap, repo_root: Path
    ) -> ParsedIntegration: ...


class NoopGapFiller:
    """Leaves gaps open; they stay queued in the database for a later run."""

    def fill(self, integration: ParsedIntegration, gap: ExtractionGap, repo_root: Path) -> ParsedIntegration:
        return integration


def verify_quote(repo_root: Path, file_path: str, quote: str) -> bool:
    """Reject hallucinated facts: the quote must appear (whitespace-insensitive) in the cited file."""
    if not quote.strip():
        return False
    text = (repo_root / file_path).read_text(encoding="utf-8-sig", errors="replace")
    return " ".join(quote.split()) in " ".join(text.split())
