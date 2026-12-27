"""Splunkbase app parser (one unit = one app record saved by acquire as <uid>/app.json).

Splunkbase packages need a Splunk login, so only catalogue facts are available: the app's title,
description, author and dated releases. Each app becomes one use case (an add-on collects data,
an app ships dashboards); endpoints and field mappings are not available from the catalogue.
"""

import html
import re

from atlas.models import ContentKind, DocChunk, ParsedIntegration, ParsedRelease, ParsedUseCase
from atlas.parsers.base import ParseError, UnitContext
from atlas.parsers.release_notes import version_key

_TAG = re.compile(r"<[^>]+>")
_KIND_BY_TYPE: dict[str, ContentKind] = {"addon": "data_connector", "app": "workbook"}
DOC_CHUNK_SIZE = 2000


def strip_html(text: str | None) -> str:
    return " ".join(html.unescape(_TAG.sub(" ", text or "")).split())


class SplunkbaseAppParser:
    name = "splunkbase_app"
    version = "0.1.0"

    def parse(self, context: UnitContext) -> ParsedIntegration:
        path = context.find("app.json")
        if path is None:
            raise ParseError(context.rel(context.unit_dir), "app.json is missing")
        app = context.json(path)
        title = (app.get("title") or "").strip()
        if not title:
            raise ParseError(context.rel(path), "the app record has no title")

        description = (app.get("description") or "").strip() or None
        author = app.get("created_by") if isinstance(app.get("created_by"), dict) else {}
        author_name = (author or {}).get("display_name") or None

        releases = []
        for release in app.get("releases") or []:
            version = str(release.get("title") or "").strip()
            if not version:
                continue
            published = (release.get("published_time") or release.get("created_time") or "")[:10] or None
            releases.append(
                ParsedRelease(
                    version=version,
                    release_date=published,
                    notes=strip_html(release.get("notes"))[:4000],
                    evidence=[context.evidence(path, f'"title": "{version}"')],
                )
            )
        releases.sort(key=lambda release: version_key(release.version))
        dates = sorted(release.release_date for release in releases if release.release_date)
        first_date = dates[0] if dates else (app.get("published_time") or "")[:10] or None

        kind = _KIND_BY_TYPE.get(app.get("type", ""), "data_connector")
        app_evidence = context.evidence(path, '"title"')
        use_case = ParsedUseCase(
            native_name=title,
            content_kind=kind,
            description=description[:1000] if description else None,
            classification_text=f"{title}. {description or ''}"[:600],
            chronology_names=[title],
            version_added=releases[0].version if releases else None,
            date_added=first_date,
            date_source="catalog_release" if first_date else None,
            evidence=[app_evidence],
        )

        doc_chunks = []
        if description:
            for start in range(0, len(description), DOC_CHUNK_SIZE):
                doc_chunks.append(
                    DocChunk(
                        file_path=context.rel(path),
                        title=title,
                        text=description[start : start + DOC_CHUNK_SIZE],
                    )
                )

        return ParsedIntegration(
            name=title,
            version=releases[-1].version if releases else None,
            description=description,
            first_release_date=first_date,
            last_release_date=dates[-1] if dates else first_date,
            support_tier=f"Built by {author_name}" if author_name else None,
            raw_product_names=[title, app.get("matched_query") or title],
            vendor_hint=author_name,
            use_cases=[use_case],
            releases=releases,
            doc_chunks=doc_chunks,
            evidence=[app_evidence],
        )
