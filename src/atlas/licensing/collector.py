"""Stage G: vendor licensing collector (design section 11).

Fetches the vendor pages listed in config/vendor_docs.yaml, stores their text (searchable through
FTS), and asks the extraction model which features each licence tier includes. Every feature needs
a quote found verbatim in the page, and vendor tier names are mapped onto trial / nfr / licensed by
config. Pages whose content did not change since the last run are skipped.
"""

import hashlib
import logging
import re
import sqlite3
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from html.parser import HTMLParser

from pydantic import BaseModel, ValidationError

from atlas.config import AtlasConfig
from atlas.llm.client import LLMClient, LLMError

logger = logging.getLogger(__name__)

CHUNK_CHARS = 2000
LLM_CONFIDENCE = 0.8
Fetcher = Callable[[str], str]


class _TextExtractor(HTMLParser):
    _SKIP = {"script", "style", "noscript", "svg", "head"}
    _BLOCK = {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "br", "section", "td", "th"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in self._SKIP:
            self._skip_depth += 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP and self._skip_depth:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    extractor = _TextExtractor()
    extractor.feed(html)
    text = "".join(extractor.parts)
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def chunk_text(text: str, size: int = CHUNK_CHARS) -> list[str]:
    chunks, current = [], ""
    for line in text.split("\n"):
        if current and len(current) + len(line) + 1 > size:
            chunks.append(current)
            current = ""
        current = f"{current}\n{line}" if current else line
        while len(current) > size:
            chunks.append(current[:size])
            current = current[size:]
    if current:
        chunks.append(current)
    return chunks


def http_fetch(url: str) -> str:
    import httpx

    response = httpx.get(
        url,
        timeout=20.0,
        follow_redirects=True,
        headers={"User-Agent": "IntegrationAtlas/0.1 (licence collector)"},
    )
    response.raise_for_status()
    return response.text


class LLMFeature(BaseModel):
    vendor_tier: str
    feature: str
    taxonomy_id: str | None
    quote: str


class LLMFeatures(BaseModel):
    features: list[LLMFeature]


FEATURES_SYSTEM = """You read a vendor's public pricing or packaging page and list which features each
licence tier or edition includes.

For each feature:
- vendor_tier: the tier, edition or bundle name exactly as the page writes it (for example "Free Trial",
  "Enterprise", "Falcon Insight").
- feature: the capability, in a few words.
- taxonomy_id: the closest id from the allowed list, or null if none fits.
- quote: one sentence or table cell copied exactly, character for character, from the page text,
  that shows this tier includes this feature.

Report only what the page states. If the page lists no tiers or features, return an empty list."""


def _features_schema(taxonomy_ids: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {
            "features": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "vendor_tier": {"type": "string"},
                        "feature": {"type": "string"},
                        "taxonomy_id": {
                            "anyOf": [{"type": "string", "enum": taxonomy_ids}, {"type": "null"}]
                        },
                        "quote": {"type": "string"},
                    },
                    "required": ["vendor_tier", "feature", "taxonomy_id", "quote"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["features"],
        "additionalProperties": False,
    }


def bucket_tier(vendor_tier: str, buckets: dict[str, list[str]]) -> str:
    """Map a vendor tier name onto trial / nfr / licensed; checked in that order."""
    name = vendor_tier.lower()
    for bucket in ("trial", "nfr", "licensed"):
        if any(re.search(rf"\b{re.escape(keyword.lower())}\b", name) for keyword in buckets.get(bucket, [])):
            return bucket
    return "unknown"


def _normalise_ws(text: str) -> str:
    return " ".join(text.split())


class LicenceCollector:
    def __init__(
        self,
        config: AtlasConfig,
        connection: sqlite3.Connection,
        llm: LLMClient | None,
        fetch: Fetcher = http_fetch,
    ):
        self.config = config
        self.connection = connection
        self.llm = llm
        self.fetch = fetch
        self.counters: Counter = Counter()

    def run(self, force: bool = False) -> Counter:
        taxonomy_ids = [
            row[0] for row in self.connection.execute("SELECT id FROM use_case_taxonomy ORDER BY id")
        ]
        for source in self.config.vendor_docs.vendor_docs:
            product = self.connection.execute(
                "SELECT id FROM products WHERE canonical_name = ?", (source.product,)
            ).fetchone()
            if not product:
                logger.warning("Vendor docs: unknown product %r (add it to products.yaml)", source.product)
                self.counters["unknown_product"] += 1
                continue
            for url in source.urls:
                try:
                    self._collect(product[0], url, taxonomy_ids, force)
                except Exception as error:  # one bad page must not stop the others
                    logger.warning("Vendor docs: %s failed: %s", url, error)
                    self.counters["pages_failed"] += 1
        return self.counters

    def _collect(self, product_id: int, url: str, taxonomy_ids: list[str], force: bool) -> None:
        text = html_to_text(self.fetch(url))
        content_hash = hashlib.sha256(text.encode()).hexdigest()
        stored = self.connection.execute(
            "SELECT id, content_hash FROM vendor_docs WHERE url = ?", (url,)
        ).fetchone()
        if stored and stored[1] == content_hash and not force:
            self.counters["pages_unchanged"] += 1
            return

        chunks = chunk_text(text)
        with self.connection:
            if stored:
                self.connection.execute("DELETE FROM vendor_docs WHERE id = ?", (stored[0],))
            doc_id = self.connection.execute(
                "INSERT INTO vendor_docs (product_id, url, content_hash, fetched_at, text) VALUES (?, ?, ?, ?, ?)",
                (product_id, url, content_hash, datetime.now(UTC).isoformat(timespec="seconds"), text),
            ).lastrowid
            title = text.split("\n", 1)[0][:200] or url
            self.connection.executemany(
                "INSERT INTO vendor_doc_chunks (vendor_doc_id, title, text) VALUES (?, ?, ?)",
                [(doc_id, title, chunk) for chunk in chunks],
            )
        self.counters["pages_stored"] += 1
        if self.llm is None:
            return

        page = _normalise_ws(text)
        schema = _features_schema(taxonomy_ids)
        max_chars = self.config.llm.extraction.max_input_chars
        for start in range(0, len(text), max_chars):
            part = text[start : start + max_chars]
            try:
                data = self.llm.extract_json(
                    "licence_features", FEATURES_SYSTEM, f"Page: {url}\n\n{part}", schema
                )
                features = LLMFeatures.model_validate(data).features
            except (LLMError, ValidationError) as error:
                logger.warning("Vendor docs: extraction failed for %s: %s", url, error)
                self.counters["extractions_failed"] += 1
                continue
            self._store_features(product_id, doc_id, features, page, set(taxonomy_ids))

    def _store_features(
        self, product_id: int, doc_id: int, features: list[LLMFeature], page: str, taxonomy_ids: set[str]
    ) -> None:
        buckets = self.config.vendor_docs.tier_buckets
        with self.connection:
            for feature in features:
                if not feature.quote.strip() or _normalise_ws(feature.quote) not in page:
                    self.counters["features_dropped_unverified"] += 1
                    continue
                taxonomy_id = feature.taxonomy_id if feature.taxonomy_id in taxonomy_ids else None
                self.connection.execute(
                    "INSERT INTO product_licence_features (product_id, vendor_doc_id, tier, vendor_tier, feature, "
                    "taxonomy_id, quote, confidence) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        product_id,
                        doc_id,
                        bucket_tier(feature.vendor_tier, buckets),
                        feature.vendor_tier,
                        feature.feature,
                        taxonomy_id,
                        feature.quote.strip()[:500],
                        LLM_CONFIDENCE,
                    ),
                )
                self.counters["features_added"] += 1
